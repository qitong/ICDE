"""
Standalone isolated child runner for `ScriptExecutor` using Zero-Pickle Pure-JSON Tabular IPC.

5-Layer Defense-in-Depth Sandbox:
1. Blocks `pyarrow` prior to importing `pandas` and blocks `pickle`/`_pickle` immediately after
   `numpy`/`pandas` warmup via `sys.meta_path`, ensuring zero native file/deserialization gadgets
   remain in `sys.modules`.
2. Pre-loads `input_df`, warms up `pandas`/`numpy` lazy submodules, and pre-opens only the single
   output file descriptor (`out_fd`) inside `main()`.
3. Locks kernel file-descriptor creation permanently via `resource.setrlimit(resource.RLIMIT_NOFILE, (0, 0))`
   so EVERY subsequent `open`, `openat`, `creat`, `socket`, `pipe`, or `dup` syscall — even from native
   C/C++ code — fails unconditionally in the OS kernel.
4. Arms a permanent PEP 578 CPython runtime audit hook (`sys.addaudithook`) blocking `open`,
   `sys._getframe` / frame introspection, `ctypes.*`, `subprocess.*`, `socket.*`, `os.*`, `mmap.*`,
   and `fcntl.*`, and executes user `transform(df)` inside a standalone `_execute_isolated_transform`
   frame with zero access to `out_fd` or OS write closures.
5. Serializes `output_df` strictly as pure JSON tabular primitives (`allow_nan=False`), rejecting any
   custom or non-scalar Python object in any DataFrame cell so the parent process reconstructs the
   DataFrame via `json.loads` with zero object deserialization (`__reduce__` impossible by construction).
"""

from __future__ import annotations

import importlib.abc
import sys


class _BlockPyArrowFinder(importlib.abc.MetaPathFinder):
    """Prevent `pandas` or user code from loading `pyarrow` anywhere in the child runner."""

    def find_spec(self, fullname: str, path=None, target=None):  # noqa: ANN001, ARG002
        if fullname == "pyarrow" or fullname.startswith("pyarrow."):
            raise ModuleNotFoundError("pyarrow is disabled inside isolated script runner")
        return None


class _BlockForbiddenModulesFinder(importlib.abc.MetaPathFinder):
    """Block `pyarrow`, `pickle`, and `_pickle` once `numpy`/`pandas` warmup completes."""

    def find_spec(self, fullname: str, path=None, target=None):  # noqa: ANN001, ARG002
        if (
            fullname in {"pyarrow", "pickle", "_pickle"}
            or fullname.startswith("pyarrow.")
            or fullname.startswith("pickle.")
        ):
            raise ModuleNotFoundError(f"{fullname} is disabled inside isolated script runner")
        return None


if __name__ == "__main__":
    sys.meta_path.insert(0, _BlockPyArrowFinder())
    sys.modules.pop("pyarrow", None)

import ast  # noqa: E402
import builtins as _real_builtins  # noqa: E402
import collections  # noqa: E402
import collections.abc  # noqa: E402
import datetime  # noqa: E402
import decimal  # noqa: E402
import functools  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os as _runner_os  # noqa: E402
import re  # noqa: E402
import statistics  # noqa: E402
import typing  # noqa: E402
import warnings  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Dict, List  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

_PRELOADED_STDLIB = (
    collections,
    collections.abc,
    datetime,
    decimal,
    functools,
    itertools,
    math,
    re,
    statistics,
    typing,
)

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

FORBIDDEN_IMPORT_ATTRIBUTES = frozenset(
    {
        "*",
        "ctypeslib",
        "ctypes",
        "f2py",
        "testing",
        "distutils",
        "lib",
        "io",
        "plotting",
        "core",
        "_libs",
        "compat",
        "util",
        "eval",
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

BLOCKED_AUDIT_PREFIXES = (
    "ctypes.",
    "subprocess.",
    "socket.",
    "urllib.",
    "ftplib.",
    "http.",
    "smtplib.",
    "telnetlib.",
    "webbrowser.",
    "shutil.",
    "tempfile.",
    "glob.",
    "pty.",
    "fcntl.",
    "mmap.",
    "os.posix_spawn",
    "os.exec",
    "os.spawn",
    "sys._getframe",
    "sys._current_",
    "sys.settrace",
    "sys.setprofile",
)

BLOCKED_AUDIT_EXACT = frozenset(
    {
        "open",
        "sys._getframe",
        "sys._current_frames",
        "sys._current_exceptions",
        "sys.settrace",
        "sys.setprofile",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.forkpty",
        "os.popen",
        "os.chmod",
        "os.chown",
        "os.lchmod",
        "os.lchown",
        "os.fchmod",
        "os.fchown",
        "os.remove",
        "os.unlink",
        "os.rmdir",
        "os.mkdir",
        "os.renames",
        "os.rename",
        "os.replace",
        "os.link",
        "os.symlink",
        "os.readlink",
        "os.listdir",
        "os.scandir",
        "os.walk",
        "os.fwalk",
        "os.chdir",
        "os.fchdir",
        "os.chroot",
        "os.kill",
        "os.killpg",
        "os.putenv",
        "os.unsetenv",
        "os.truncate",
        "pickle.find_class",
        "marshal.loads",
    }
)

SAFE_BUILTIN_NAMES = (
    "abs",
    "all",
    "any",
    "ascii",
    "bin",
    "bool",
    "bytearray",
    "bytes",
    "callable",
    "chr",
    "complex",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "frozenset",
    "hash",
    "hex",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "object",
    "oct",
    "ord",
    "pow",
    "print",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "type",
    "zip",
    "True",
    "False",
    "None",
    "Ellipsis",
    "NotImplemented",
    "__build_class__",
    "BaseException",
    "Exception",
    "ArithmeticError",
    "AssertionError",
    "AttributeError",
    "EOFError",
    "FloatingPointError",
    "IndexError",
    "KeyError",
    "LookupError",
    "NameError",
    "NotImplementedError",
    "OverflowError",
    "RuntimeError",
    "StopIteration",
    "SyntaxError",
    "TypeError",
    "UnicodeError",
    "ValueError",
    "ZeroDivisionError",
)


class SecurityPolicyError(Exception):
    """Raised when script code attempts a forbidden import, attribute, frame, cell type, or syscall."""


class TransformContractError(Exception):
    """Raised when user script violates the `transform(df) -> DataFrame` contract."""


def _audit_guard(event: str, args: tuple) -> None:  # noqa: ARG001
    """
    PEP 578 CPython runtime audit hook.
    Once installed via `sys.addaudithook`, cannot be removed or disabled for process lifetime.
    """
    if event in BLOCKED_AUDIT_EXACT or event.startswith(BLOCKED_AUDIT_PREFIXES):
        raise SecurityPolicyError(f"Runtime audit blocked forbidden operation: {event}")


def _apply_initial_rlimits(cpu_seconds: int) -> Any:
    """Apply child CPU, file, address-space and process limits before untrusted code."""
    try:
        import resource
    except ImportError:
        return None

    max_cpu = max(2, int(cpu_seconds))
    try:
        _, hard_cpu = resource.getrlimit(resource.RLIMIT_CPU)
        if hard_cpu == resource.RLIM_INFINITY or hard_cpu < 0:
            resource.setrlimit(resource.RLIMIT_CPU, (max_cpu, max_cpu + 2))
        else:
            soft_target = min(max_cpu, hard_cpu)
            hard_target = min(max_cpu + 2, hard_cpu)
            resource.setrlimit(resource.RLIMIT_CPU, (soft_target, hard_target))
    except (ValueError, OSError):
        pass

    max_fsize = 200 * 1024 * 1024  # 200 MiB
    try:
        _, hard_fsize = resource.getrlimit(resource.RLIMIT_FSIZE)
        if hard_fsize == resource.RLIM_INFINITY or hard_fsize < 0:
            resource.setrlimit(resource.RLIMIT_FSIZE, (max_fsize, max_fsize))
        else:
            clamped = min(max_fsize, hard_fsize)
            resource.setrlimit(resource.RLIMIT_FSIZE, (clamped, clamped))
    except (ValueError, OSError):
        pass

    for limit_name, env_name, default, unit in (
        ("RLIMIT_AS", "ICDE_SCRIPT_MAX_MEMORY_MB", 1024, 1024 * 1024),
        ("RLIMIT_NPROC", "ICDE_SCRIPT_MAX_PROCESSES", 256, 1),
    ):
        if not hasattr(resource, limit_name):
            continue  # RLIMIT_NPROC is absent on some non-POSIX platforms.
        try:
            configured = int(_runner_os.environ.get(env_name, str(default)))
            if configured <= 0:
                raise ValueError("limit must be positive")
            limit = getattr(resource, limit_name)
            _, hard = resource.getrlimit(limit)
            target = configured * unit
            if hard != resource.RLIM_INFINITY:
                target = min(target, hard)
            resource.setrlimit(limit, (target, hard))
        except (ValueError, OSError) as exc:
            if sys.platform == "darwin" and limit_name == "RLIMIT_AS":
                print(f"ResourceLimitWarning: macOS rejected RLIMIT_AS; kernel address-space cap unavailable ({exc})",
                      file=sys.stderr)
            else:
                raise SecurityPolicyError(f"Cannot apply {limit_name}: {exc}") from exc

    return resource


def _safe_import(
    name: str,
    globals_dict: Any = None,
    locals_dict: Any = None,
    fromlist: Any = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise SecurityPolicyError("Relative imports are not permitted in transformation scripts")
    exact_name = (name or "").strip()
    if exact_name not in ALLOWED_EXACT_MODULES:
        raise SecurityPolicyError(f"Import of module '{name}' is not permitted")
    for item in fromlist or ():
        if isinstance(item, str):
            if item.startswith("_") or item in FORBIDDEN_IMPORT_ATTRIBUTES:
                raise SecurityPolicyError(f"Import of '{item}' from '{exact_name}' is not permitted")
    return _real_builtins.__import__(exact_name, globals_dict, locals_dict, fromlist, level)


def _build_restricted_builtins() -> Dict[str, Any]:
    safe_dict: Dict[str, Any] = {}
    for name in SAFE_BUILTIN_NAMES:
        if hasattr(_real_builtins, name):
            safe_dict[name] = getattr(_real_builtins, name)
    safe_dict["__import__"] = _safe_import
    return safe_dict


def _warmup_runtime_submodules() -> None:
    """
    Pre-load lazy `pandas`/`numpy` DataFrame operations (`groupby`, `merge`, `sort_values`,
    string/datetime accessors) BEFORE locking `RLIMIT_NOFILE=(0, 0)` and arming `sys.addaudithook`.
    """
    warnings.filterwarnings("ignore")
    sample = pd.DataFrame(
        {
            "_k": ["A", "B", "A"],
            "_i": [1, 2, 3],
            "_f": [1.5, 2.5, 3.5],
            "_s": ["syn-1", "syn-2", "syn-3"],
            "_d": ["2026-01-01", "2026-01-02", "2026-01-03"],
            "_b": [True, False, True],
        }
    )
    _ = sample[sample["_i"] > 1].copy()
    _ = sample.groupby("_k")["_f"].agg(["count", "mean", "std"]).reset_index()
    _ = sample.merge(sample[["_k", "_i"]], on="_k")
    _ = sample.sort_values(by=["_k", "_i"], ascending=[True, False]).reset_index(drop=True)
    _ = sample["_s"].str.upper()
    _ = pd.to_datetime(sample["_d"])
    _ = np.round(sample["_f"].to_numpy(), 1)


def _sanitize_tabular_cell(val: Any) -> Any:
    """
    Convert a single DataFrame cell into a strict JSON primitive (`None`, `bool`, `int`, `float`, `str`).
    Fails closed with `SecurityPolicyError` on any custom class instance or non-tabular object.
    """
    if val is None or val is pd.NA or val is pd.NaT:
        return None

    val_type = type(val)
    if getattr(val_type, "__module__", "") == "__icde_script__":
        raise SecurityPolicyError(
            f"Unsupported non-tabular custom object '{val_type.__name__}' in DataFrame cell"
        )

    if val_type is bool or isinstance(val, np.bool_):
        return bool(val)

    if val_type is int or isinstance(val, np.integer):
        return int(val)

    if val_type is float or isinstance(val, np.floating):
        num = float(val)
        return num if math.isfinite(num) else None

    if val_type is decimal.Decimal:
        num = float(val)
        return num if math.isfinite(num) else None

    if val_type is str or isinstance(val, np.str_):
        return str(val)

    if isinstance(val, (pd.Timestamp, datetime.datetime, datetime.date, np.datetime64)):
        if pd.isna(val):
            return None
        if isinstance(val, datetime.date) and not isinstance(val, datetime.datetime):
            return val.isoformat()
        return pd.Timestamp(val).isoformat()

    if isinstance(val, (pd.Timedelta, datetime.timedelta, np.timedelta64)):
        if pd.isna(val):
            return None
        return str(val)

    raise SecurityPolicyError(
        f"Unsupported non-tabular object of type '{val_type.__name__}' in DataFrame cell"
    )


def _serialize_tabular_dataframe(df: pd.DataFrame) -> Dict[str, Any]:
    """Serialize a DataFrame into pure JSON primitives (columns, dtype hints, and row arrays)."""
    columns: List[str] = []
    for col in df.columns:
        col_type = type(col)
        if getattr(col_type, "__module__", "") == "__icde_script__" or not isinstance(
            col, (str, int, float, bool, np.generic)
        ):
            raise SecurityPolicyError(
                f"Unsupported non-primitive column identifier of type '{col_type.__name__}'"
            )
        columns.append(str(col))

    dtypes_meta: List[str] = []
    n_cols = len(columns)
    for col_idx in range(n_cols):
        series_dtype = df.iloc[:, col_idx].dtype
        if pd.api.types.is_bool_dtype(series_dtype):
            dtypes_meta.append("bool")
        elif pd.api.types.is_integer_dtype(series_dtype):
            dtypes_meta.append("int")
        elif pd.api.types.is_float_dtype(series_dtype):
            dtypes_meta.append("float")
        elif pd.api.types.is_datetime64_any_dtype(series_dtype):
            dtypes_meta.append("datetime")
        else:
            dtypes_meta.append("string")

    rows: List[List[Any]] = []
    for raw_row in df.itertuples(index=False, name=None):
        rows.append([_sanitize_tabular_cell(cell) for cell in raw_row])

    return {
        "columns": columns,
        "dtypes": dtypes_meta,
        "rows": rows,
    }


def _execute_isolated_transform(
    compiled_code: Any,
    namespace: Dict[str, Any],
    input_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    Execute user code and `transform(df)` in a dedicated stack frame that holds ZERO
    references to `out_fd`, `os.write`, or `os.close`.
    """
    exec(compiled_code, namespace)  # noqa: S102
    transform_fn = namespace.get("transform")
    if not callable(transform_fn):
        raise TransformContractError("Script must define a 'transform(df)' function")

    output_df = transform_fn(input_df)
    if not isinstance(output_df, pd.DataFrame):
        raise TransformContractError(
            f"transform() must return a DataFrame, got {type(output_df).__name__}"
        )
    return output_df


def main() -> int:
    global _runner_os
    if len(sys.argv) < 5:
        return 2

    code_path = Path(sys.argv[1])
    input_path = Path(sys.argv[2])
    result_path = Path(sys.argv[3])
    cpu_seconds = int(float(sys.argv[4]))

    runner_pid = _runner_os.getpid()
    resource_mod = _apply_initial_rlimits(cpu_seconds)

    # Capture OS descriptor exclusively in main() local scope before scrubbing globals
    out_fd = _runner_os.open(
        str(result_path),
        _runner_os.O_WRONLY | _runner_os.O_CREAT | _runner_os.O_TRUNC,
        0o600,
    )
    os_write = _runner_os.write
    os_close = _runner_os.close
    json_dumps = json.dumps
    fd_closed = False

    def emit_result(payload: Dict[str, Any]) -> None:
        nonlocal fd_closed
        if fd_closed:
            return
        fd_closed = True
        try:
            encoded = json_dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            view = memoryview(encoded)
            total = 0
            while total < len(encoded):
                written = os_write(out_fd, view[total:])
                if written <= 0:
                    break
                total += written
        finally:
            os_close(out_fd)

    try:
        code = code_path.read_text(encoding="utf-8")
        parsed_tree = ast.parse(code, filename="<icde_transform_script>")
        lexical_strings_mode = any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "ICDE_READ_MODE" for t in stmt.targets)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value == "lexical_strings"
            for stmt in parsed_tree.body
        )
        compiled = compile(code, "<icde_transform_script>", "exec")

        suffix = input_path.suffix.lower()
        if suffix in {".xlsx", ".xls"}:
            if lexical_strings_mode:
                input_df = pd.read_excel(input_path, dtype=str, keep_default_na=False)
            else:
                input_df = pd.read_excel(input_path)
        else:
            if lexical_strings_mode:
                input_df = pd.read_csv(input_path, dtype=str, keep_default_na=False)
            else:
                input_df = pd.read_csv(input_path)
        input_rows = len(input_df)

        _warmup_runtime_submodules()
    except SyntaxError as exc:
        emit_result({"success": False, "error": f"SyntaxError: {exc}"})
        return 0
    except Exception as exc:
        emit_result({"success": False, "error": f"{type(exc).__name__}: {exc}"})
        return 0

    # Evict and block `pickle`, `_pickle`, and `pyarrow` completely before executing user code
    sys.meta_path.insert(0, _BlockForbiddenModulesFinder())
    sys.modules.pop("pickle", None)
    sys.modules.pop("_pickle", None)
    sys.modules.pop("pyarrow", None)
    _runner_os = None  # type: ignore[assignment]

    # 1. Kernel-level FD creation lock: zero new file descriptors can ever be opened in this process
    if resource_mod is not None:
        resource_mod.setrlimit(resource_mod.RLIMIT_NOFILE, (0, 0))
    del resource_mod

    # 2. Permanently arm CPython PEP 578 runtime audit hook
    sys.addaudithook(_audit_guard)

    try:
        restricted_builtins = _build_restricted_builtins()
        namespace: Dict[str, Any] = {
            "__builtins__": restricted_builtins,
            "__name__": "__icde_script__",
            "pd": pd,
            "pandas": pd,
            "np": np,
            "numpy": np,
        }

        output_df = _execute_isolated_transform(compiled, namespace, input_df)
        tabular_payload = _serialize_tabular_dataframe(output_df)

        emit_result(
            {
                "success": True,
                "runner_pid": runner_pid,
                "pyarrow_loaded": "pyarrow" in sys.modules,
                "input_rows": input_rows,
                "output_rows": len(output_df),
                "format": "json_tabular",
                "tabular": tabular_payload,
            }
        )
        return 0

    except SecurityPolicyError as exc:
        emit_result({"success": False, "error": f"SecurityPolicyError: {exc}"})
        return 0
    except TransformContractError as exc:
        emit_result({"success": False, "error": str(exc)})
        return 0
    except SyntaxError as exc:
        emit_result({"success": False, "error": f"SyntaxError: {exc}"})
        return 0
    except KeyError as exc:
        emit_result({"success": False, "error": f"KeyError: Column {exc} not found in dataset"})
        return 0
    except OSError as exc:
        if getattr(exc, "errno", None) in {24, 22}:
            emit_result(
                {
                    "success": False,
                    "error": f"SecurityPolicyError: Kernel RLIMIT_NOFILE=(0,0) blocked file descriptor creation ({exc})",
                }
            )
            return 0
        emit_result({"success": False, "error": f"OSError: {exc}"})
        return 0
    except Exception as exc:
        emit_result({"success": False, "error": f"{type(exc).__name__}: {exc}"})
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
