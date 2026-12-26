"""
Script execution service for running data transformation scripts in an isolated child process.

Uses Zero-Pickle Pure-JSON Tabular IPC between child `_script_runner.py` and parent so
arbitrary Python object deserialization (`__reduce__`) across the trust boundary is impossible.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy.orm import Session

from ..harness.workspace_guard import WorkspaceGuard
from ..models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from ..models.script import Script
from .file_parser import FileParser

# Exact full-module allowlist (arbitrary submodules like `numpy.ctypeslib` or `pandas.io` are forbidden)
ALLOWED_EXACT_MODULES = frozenset(
    {
        "pandas",
        "numpy",
        "math",
        "statistics",
        "datetime",
        "re",
        "decimal",
        "collections",
        "collections.abc",
        "itertools",
        "functools",
        "typing",
    }
)

FORBIDDEN_BUILTINS = frozenset(
    {
        "eval",
        "format",
        "exec",
        "compile",
        "__import__",
        "open",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
    }
)

FORBIDDEN_DUNDER_NAMES = frozenset(
    {
        "__builtins__",
        "__loader__",
        "__spec__",
        "__package__",
        "__file__",
        "__cached__",
        "__import__",
    }
)

FORBIDDEN_ATTRIBUTES = frozenset(
    {
        # Dangerous module escape / internal namespaces
        "ctypeslib",
        "ctypes",
        "f2py",
        "testing",
        "distutils",
        "io",
        "plotting",
        "core",
        "_libs",
        "compat",
        "util",
        "eval",
        "query",
        "format",
        "format_map",
        # Pandas / DataFrame / NumPy filesystem & external I/O methods
        "read_csv",
        "read_table",
        "read_fwf",
        "read_clipboard",
        "read_excel",
        "read_parquet",
        "read_orc",
        "read_feather",
        "read_gbq",
        "read_html",
        "read_xml",
        "read_json",
        "read_stata",
        "read_sas",
        "read_spss",
        "read_pickle",
        "read_hdf",
        "read_sql",
        "read_sql_table",
        "read_sql_query",
        "to_csv",
        "to_parquet",
        "to_pickle",
        "to_excel",
        "to_json",
        "to_html",
        "to_feather",
        "to_latex",
        "to_stata",
        "to_gbq",
        "to_hdf",
        "to_sql",
        "to_xml",
        "to_markdown",
        "to_clipboard",
        "fromfile",
        "tofile",
        "memmap",
        "load",
        "save",
        "savez",
        "savez_compressed",
        "loadtxt",
        "savetxt",
        "genfromtxt",
        "fromregex",
        "DataSource",
    }
)

_RUNNER_SCRIPT_PATH = Path(__file__).resolve().parent / "_script_runner.py"
_BACKEND_ROOT_DIR = Path(__file__).resolve().parent.parent.parent
logger = logging.getLogger(__name__)


def _reconstruct_tabular_dataframe(tabular: Dict[str, Any]) -> pd.DataFrame:
    """Reconstruct a DataFrame purely from validated JSON arrays and primitive dtype hints."""
    columns = tabular.get("columns")
    dtypes = tabular.get("dtypes")
    rows = tabular.get("rows")

    if not isinstance(columns, list) or not isinstance(rows, list):
        raise ValueError("Malformed JSON tabular payload from script runner")

    col_names = [str(c) for c in columns]
    df = pd.DataFrame(rows, columns=col_names)

    if isinstance(dtypes, list) and len(dtypes) == len(col_names):
        for col_name, dtype_hint in zip(col_names, dtypes):
            if dtype_hint == "datetime":
                df[col_name] = pd.to_datetime(df[col_name])
            elif len(rows) == 0:
                if dtype_hint == "int":
                    df[col_name] = df[col_name].astype("int64")
                elif dtype_hint == "float":
                    df[col_name] = df[col_name].astype("float64")
                elif dtype_hint == "bool":
                    df[col_name] = df[col_name].astype("bool")

    return df


@dataclass
class ExecutionResult:
    """Result of script execution."""

    success: bool
    output_df: Optional[pd.DataFrame] = None
    error: Optional[str] = None
    stats: Optional[dict] = None
    dataset: Optional[Dataset] = None
    runner_pid: Optional[int] = None
    pyarrow_loaded: Optional[bool] = None


class ScriptExecutor:
    """Service for executing data transformation scripts inside an isolated Python subprocess."""

    def __init__(self, timeout_seconds: Optional[float] = None) -> None:
        self._explicit_timeout = timeout_seconds

    def _get_timeout_seconds(self) -> float:
        if self._explicit_timeout is not None:
            return float(self._explicit_timeout)
        raw = os.getenv("ICDE_SCRIPT_TIMEOUT_SECONDS", "15")
        try:
            parsed = float(raw)
            return parsed if parsed > 0 else 15.0
        except ValueError:
            return 15.0

    @staticmethod
    def build_sanitized_env(temp_dir: Path) -> Dict[str, str]:
        """
        Construct an explicit minimal child process environment with single-threaded BLAS
        (compatible with `RLIMIT_NOFILE=(0, 0)`).
        Never forwards ICDE_AUTH_*, LLM_*, DATABASE_URL, or any *KEY*/*SECRET*/*TOKEN*/*PASSWORD* vars.
        """
        temp_str = str(temp_dir)
        return {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "PYTHONPATH": str(_BACKEND_ROOT_DIR),
            "HOME": temp_str,
            "TMPDIR": temp_str,
            "TEMP": temp_str,
            "TMP": temp_str,
            "PYTHONDONTWRITEBYTECODE": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "ICDE_SCRIPT_MAX_MEMORY_MB": os.environ.get("ICDE_SCRIPT_MAX_MEMORY_MB", "1024"),
            "ICDE_SCRIPT_MAX_PROCESSES": os.environ.get("ICDE_SCRIPT_MAX_PROCESSES", "256"),
        }

    def validate_safety(self, code: str) -> Tuple[bool, Optional[str]]:
        """
        Static AST security gate enforcing exact module allowlist, builtin blocklist,
        leading-underscore private/dunder blocklist (`_*`) on attributes, imports, functions,
        and classes, and forbidden escape/file-I/O attribute blocklist.

        Returns:
            Tuple of `(is_safe, error_message)`. `error_message` is prefixed with `SecurityPolicyError:`.
        """
        try:
            tree = ast.parse(code)
        except SyntaxError as exc:
            return False, f"SyntaxError: {exc}"

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name not in ALLOWED_EXACT_MODULES:
                        return (
                            False,
                            f"SecurityPolicyError: Import of module '{alias.name}' is not allowed",
                        )

            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    return (
                        False,
                        "SecurityPolicyError: Relative imports are not allowed",
                    )
                mod_name = node.module or ""
                if mod_name not in ALLOWED_EXACT_MODULES:
                    return (
                        False,
                        f"SecurityPolicyError: Import from module '{mod_name}' is not allowed",
                    )
                for alias in node.names:
                    if alias.name == "*":
                        return (
                            False,
                            "SecurityPolicyError: Wildcard star imports are not allowed",
                        )
                    if alias.name.startswith("_"):
                        return (
                            False,
                            f"SecurityPolicyError: Import of private/dunder attribute '{alias.name}' is not allowed",
                        )
                    if alias.name in FORBIDDEN_ATTRIBUTES or alias.name == "lib":
                        return (
                            False,
                            f"SecurityPolicyError: Import of restricted symbol '{alias.name}' from '{mod_name}' is not allowed",
                        )

            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name.startswith("_"):
                    return (
                        False,
                        f"SecurityPolicyError: Definition of private/dunder '{node.name}' is not allowed",
                    )

            elif isinstance(node, ast.MatchClass):
                for attribute in node.kwd_attrs:
                    if attribute.startswith("_") or attribute in FORBIDDEN_ATTRIBUTES:
                        return (
                            False,
                            f"SecurityPolicyError: Class pattern attribute '{attribute}' is not allowed",
                        )

            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("_"):
                    return (
                        False,
                        f"SecurityPolicyError: Access to private/dunder attribute '{node.attr}' is not allowed",
                    )
                if node.attr in FORBIDDEN_ATTRIBUTES:
                    return (
                        False,
                        f"SecurityPolicyError: Access to restricted attribute '{node.attr}' is not allowed",
                    )

            elif isinstance(node, ast.Name):
                if node.id in FORBIDDEN_BUILTINS:
                    return (
                        False,
                        f"SecurityPolicyError: Use of forbidden builtin '{node.id}' is not allowed",
                    )
                if node.id in FORBIDDEN_DUNDER_NAMES:
                    return (
                        False,
                        f"SecurityPolicyError: Reference to restricted identifier '{node.id}' is not allowed",
                    )

        return True, None

    def execute(
        self,
        code: str,
        input_file: Path,
    ) -> ExecutionResult:
        """
        Execute a transformation script on input data inside an isolated child subprocess.
        """
        try:
            parsed_ast = ast.parse(code)
        except SyntaxError as exc:
            return ExecutionResult(
                success=False,
                error=f"SyntaxError: {exc}",
            )

        is_safe, safety_error = self.validate_safety(code)
        if not is_safe:
            return ExecutionResult(
                success=False,
                error=safety_error,
            )

        has_transform_def = any(
            isinstance(stmt, ast.FunctionDef) and stmt.name == "transform"
            for stmt in parsed_ast.body
        )
        if not has_transform_def and "def transform" not in code:
            return ExecutionResult(
                success=False,
                error="Script must define a 'transform(df)' function",
            )

        lexical_strings_mode = any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "ICDE_READ_MODE" for t in stmt.targets)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value == "lexical_strings"
            for stmt in parsed_ast.body
        )

        try:
            if lexical_strings_mode:
                suffix = input_file.suffix.lower()
                if suffix == ".csv":
                    input_df = pd.read_csv(input_file, dtype=str, keep_default_na=False)
                elif suffix == ".xlsx":
                    input_df = pd.read_excel(
                        input_file,
                        engine="openpyxl",
                        dtype=str,
                        keep_default_na=False,
                    )
                elif suffix == ".xls":
                    input_df = pd.read_excel(
                        input_file,
                        engine="xlrd",
                        dtype=str,
                        keep_default_na=False,
                    )
                else:
                    input_df = FileParser.read_file(input_file)
            else:
                input_df = FileParser.read_file(input_file)
        except Exception as exc:
            return ExecutionResult(
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

        timeout_sec = self._get_timeout_seconds()
        cpu_limit_sec = max(2, int(timeout_sec) + 2)

        with tempfile.TemporaryDirectory(prefix="icde_script_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            code_file = tmp_dir / "script.py"
            code_file.write_text(code, encoding="utf-8")

            input_data_path = tmp_dir / "input.csv"
            input_df.to_csv(input_data_path, index=False)

            result_json_path = tmp_dir / "result.json"
            sanitized_env = self.build_sanitized_env(tmp_dir)

            cmd = [
                sys.executable,
                "-I",
                str(_RUNNER_SCRIPT_PATH),
                str(code_file),
                str(input_data_path),
                str(result_json_path),
                str(cpu_limit_sec),
            ]

            proc = subprocess.Popen(
                cmd,
                cwd=str(tmp_dir),
                env=sanitized_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )

            try:
                _, stderr_text = proc.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, AttributeError):
                    proc.kill()
                proc.communicate()
                return ExecutionResult(
                    success=False,
                    error=f"TimeoutError: Script execution exceeded {timeout_sec:g}s limit",
                )

            if not result_json_path.is_file() or result_json_path.stat().st_size == 0:
                if proc.returncode is not None and proc.returncode < 0:
                    sig_num = -proc.returncode
                    if sig_num in (
                        getattr(signal, "SIGXCPU", 24),
                        getattr(signal, "SIGKILL", 9),
                    ):
                        return ExecutionResult(
                            success=False,
                            error=f"TimeoutError: Script execution terminated by resource limit (signal {sig_num})",
                        )
                stderr_snippet = (stderr_text or "").strip()[-300:]
                detail = stderr_snippet or f"Subprocess exited with code {proc.returncode}"
                return ExecutionResult(
                    success=False,
                    error=f"RuntimeError: {detail}",
                )

            try:
                payload = json.loads(result_json_path.read_text(encoding="utf-8"))
            except Exception as exc:
                return ExecutionResult(
                    success=False,
                    error=f"RuntimeError: Invalid runner output ({exc})",
                )

            if "ResourceLimitWarning:" in (stderr_text or ""):
                logger.warning("Script runner: macOS rejected RLIMIT_AS; kernel address-space cap unavailable")

            if not payload.get("success"):
                return ExecutionResult(
                    success=False,
                    error=payload.get("error") or "RuntimeError: Unknown script failure",
                )

            tabular_payload = payload.get("tabular")
            if not isinstance(tabular_payload, dict):
                return ExecutionResult(
                    success=False,
                    error="RuntimeError: Script runner produced no JSON tabular output payload",
                )

            try:
                output_df = _reconstruct_tabular_dataframe(tabular_payload)
            except Exception as exc:
                return ExecutionResult(
                    success=False,
                    error=f"RuntimeError: Failed to reconstruct tabular output ({exc})",
                )

            input_rows = int(payload.get("input_rows", len(input_df)))
            output_rows = int(payload.get("output_rows", len(output_df)))

            return ExecutionResult(
                success=True,
                output_df=output_df,
                stats={
                    "input_rows": input_rows,
                    "output_rows": output_rows,
                    "rows_excluded": input_rows - output_rows,
                },
                runner_pid=int(payload["runner_pid"]) if payload.get("runner_pid") else proc.pid,
                pyarrow_loaded=bool(payload.get("pyarrow_loaded", False)),
            )

    async def execute_and_save_async(
        self,
        script: Script,
        source_dataset: Dataset,
        output_name: str,
        output_dir: Path,
        db: Session,
        **kwargs: Any,
    ) -> ExecutionResult:
        """Offload only the isolated child process; keep ORM and save work on the request thread."""
        override = kwargs.get("input_path_override")
        if override is None and not source_dataset.files:
            return ExecutionResult(success=False, error="Source dataset has no files")
        input_path = Path(override) if override is not None else Path(source_dataset.files[0].file_path)
        if not input_path.exists():
            return ExecutionResult(success=False, error=f"Source file not found: {input_path}")
        expected_sha = (WorkspaceGuard.compute_sha256(input_path)
                        if source_dataset.type == DatasetType.RAW else None)
        code = script.code
        result = await asyncio.to_thread(self.execute, code, input_path)
        return self.execute_and_save(
            script, source_dataset, output_name, output_dir, db,
            _execution_result=result, _expected_raw_sha256=expected_sha, **kwargs,
        )

    def execute_and_save(
        self,
        script: Script,
        source_dataset: Dataset,
        output_name: str,
        output_dir: Path,
        db: Session,
        *,
        dataset_id: Optional[str] = None,
        existing_dataset: Optional[Dataset] = None,
        input_path_override: Optional[Path] = None,
        final_output_dir: Optional[Path] = None,
        commit: bool = True,
        _execution_result: Optional[ExecutionResult] = None,
        _expected_raw_sha256: Optional[str] = None,
    ) -> ExecutionResult:
        """
        Execute a script and save the result as a derived dataset with parsed `DatasetFile`
        metadata and `DatasetLineage` record.

        Supports staged single-transaction execution (`commit=False`, `output_dir=staging_dir`,
        `final_output_dir=upload_dir`, `existing_dataset=...`) so callers can validate and stage
        outputs before committing atomically.
        """
        if input_path_override is not None:
            input_path = Path(input_path_override)
        else:
            if not source_dataset.files:
                return ExecutionResult(
                    success=False,
                    error="Source dataset has no files",
                )
            source_file = source_dataset.files[0]
            input_path = Path(source_file.file_path)

        if not input_path.exists():
            return ExecutionResult(
                success=False,
                error=f"Source file not found: {input_path}",
            )

        raw_input_sha256 = (
            WorkspaceGuard.compute_sha256(input_path)
            if source_dataset.type == DatasetType.RAW
            else None
        )
        if _expected_raw_sha256 is not None and raw_input_sha256 != _expected_raw_sha256:
            return ExecutionResult(success=False, error="SecurityPolicyError: Source RAW dataset file changed during execution")

        result = _execution_result if _execution_result is not None else self.execute(script.code, input_path)
        if not result.success or result.output_df is None:
            return result

        if raw_input_sha256 is not None:
            actual_sha256 = WorkspaceGuard.compute_sha256(input_path)
            if actual_sha256 != raw_input_sha256:
                return ExecutionResult(
                    success=False,
                    error="SecurityPolicyError: Source RAW dataset file was modified during execution",
                )

        target_dataset_id = (
            existing_dataset.id
            if existing_dataset is not None
            else (dataset_id or str(uuid.uuid4()))
        )
        dataset_dir = Path(output_dir) / target_dataset_id
        dataset_dir.mkdir(parents=True, exist_ok=True)
        logical_dir = (
            Path(final_output_dir) / target_dataset_id
            if final_output_dir is not None
            else dataset_dir
        )

        parquet_path = dataset_dir / f"{target_dataset_id}.parquet"
        csv_path = dataset_dir / f"{target_dataset_id}.csv"
        logical_csv_path = logical_dir / f"{target_dataset_id}.csv"

        clean_name = output_name.strip() or f"{source_dataset.name}_derived"
        derived_desc = (
            f"Derived from {source_dataset.name} via script "
            f"{script.display_name or script.name}"
        )

        try:
            result.output_df.to_parquet(parquet_path, index=False)
            result.output_df.to_csv(csv_path, index=False)

            row_count, column_count, _, column_info_json = FileParser.parse_file(csv_path)
            csv_size = csv_path.stat().st_size

            if existing_dataset is not None:
                derived_dataset = existing_dataset
                derived_dataset.name = clean_name
                derived_dataset.description = derived_desc
                derived_dataset.type = DatasetType.DERIVED
                derived_dataset.project_id = source_dataset.project_id
                derived_dataset.study_name = source_dataset.study_name
                derived_dataset.version_name = source_dataset.version_name
                derived_dataset.source_dataset_id = source_dataset.id
                derived_dataset.script_id = script.id
                derived_dataset.patient_id_column = source_dataset.patient_id_column or "SUBJID"
                derived_dataset.row_count = row_count
                derived_dataset.column_count = column_count
                derived_dataset.folder_path = str(logical_dir)
                derived_dataset.file_count = 1
                derived_dataset.total_size = csv_size
                derived_dataset.updated_at = datetime.utcnow()

                if derived_dataset.files:
                    primary_file = derived_dataset.files[0]
                    primary_file.file_name = logical_csv_path.name
                    primary_file.original_name = f"{clean_name}.csv"
                    primary_file.file_path = str(logical_csv_path)
                    primary_file.file_type = "csv"
                    primary_file.file_size = csv_size
                    primary_file.row_count = row_count
                    primary_file.column_count = column_count
                    primary_file.column_info = column_info_json
                    primary_file.parse_status = "parsed"
                    for extra_file in list(derived_dataset.files[1:]):
                        db.delete(extra_file)
                else:
                    db.add(
                        DatasetFile(
                            id=str(uuid.uuid4()),
                            dataset_id=target_dataset_id,
                            file_name=logical_csv_path.name,
                            original_name=f"{clean_name}.csv",
                            file_path=str(logical_csv_path),
                            file_type="csv",
                            file_size=csv_size,
                            row_count=row_count,
                            column_count=column_count,
                            column_info=column_info_json,
                            parse_status="parsed",
                        )
                    )

                existing_edge = (
                    db.query(DatasetLineage)
                    .filter(
                        DatasetLineage.parent_id == source_dataset.id,
                        DatasetLineage.child_id == target_dataset_id,
                        DatasetLineage.relationship == "DERIVED_FROM",
                    )
                    .first()
                )
                if existing_edge is not None:
                    existing_edge.script_id = script.id
                else:
                    db.add(
                        DatasetLineage(
                            id=str(uuid.uuid4()),
                            parent_id=source_dataset.id,
                            child_id=target_dataset_id,
                            relationship="DERIVED_FROM",
                            script_id=script.id,
                        )
                    )
            else:
                derived_dataset = Dataset(
                    id=target_dataset_id,
                    name=clean_name,
                    description=derived_desc,
                    type=DatasetType.DERIVED,
                    project_id=source_dataset.project_id,
                    study_name=source_dataset.study_name,
                    version_name=source_dataset.version_name,
                    source_dataset_id=source_dataset.id,
                    script_id=script.id,
                    patient_id_column=source_dataset.patient_id_column or "SUBJID",
                    row_count=row_count,
                    column_count=column_count,
                    folder_path=str(logical_dir),
                    file_count=1,
                    total_size=csv_size,
                )
                db.add(derived_dataset)

                derived_file = DatasetFile(
                    id=str(uuid.uuid4()),
                    dataset_id=target_dataset_id,
                    file_name=logical_csv_path.name,
                    original_name=f"{clean_name}.csv",
                    file_path=str(logical_csv_path),
                    file_type="csv",
                    file_size=csv_size,
                    row_count=row_count,
                    column_count=column_count,
                    column_info=column_info_json,
                    parse_status="parsed",
                )
                db.add(derived_file)

                lineage_record = DatasetLineage(
                    id=str(uuid.uuid4()),
                    parent_id=source_dataset.id,
                    child_id=target_dataset_id,
                    relationship="DERIVED_FROM",
                    script_id=script.id,
                )
                db.add(lineage_record)

            script.usage_count = (script.usage_count or 0) + 1
            script.last_used_at = datetime.utcnow()

            if commit:
                db.commit()
                db.refresh(derived_dataset)
            else:
                db.flush()
        except Exception as exc:
            if commit:
                db.rollback()
            WorkspaceGuard.unlock_for_deletion(dataset_dir)
            if dataset_dir.exists():
                shutil.rmtree(dataset_dir)
            return ExecutionResult(
                success=False,
                error=f"{type(exc).__name__}: {exc}",
            )

        result.dataset = derived_dataset
        return result

    def validate_syntax(self, code: str) -> Tuple[bool, Optional[str]]:
        """Validate script syntax without executing."""
        try:
            ast.parse(code)
            return True, None
        except SyntaxError as exc:
            return False, f"Line {exc.lineno}: {exc.msg}"

    def extract_referenced_columns(self, code: str) -> List[str]:
        """Extract column names referenced in the script."""
        pattern = r"df\[[\'\"]([^\'\"]+)[\'\"]\]"
        matches = re.findall(pattern, code)
        return list(set(matches))
