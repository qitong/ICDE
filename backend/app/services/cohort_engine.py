"""
Deterministic Dual-Track CONSORT Evaluation Engine, Partial-Date Manual Adjudication State Machine,
and Standalone Reproducible Python Script Generator (`PIS-F06` / `qitong/ICDE#6`).
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import math
from pathlib import Path
import pprint
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException
import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from app.config import DATASET_JSON_EXTENSIONS
from app.harness.workspace_guard import WorkspaceGuard
from app.models.cohort import CohortDateAdjudication
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.cohort import (
    COHORT_GOVERNANCE_NOTICE,
    CohortAtomicConditionSchema,
    CohortConsortSummaryResponse,
    CohortStepConsortResult,
    CohortSubjectDetailItem,
    CompiledCohortStepSchema,
    VALID_ADJUDICATION_DECISIONS,
)
from app.services.codebook_service import (
    CodebookService,
    CodebookValidationError,
    NON_NUMERIC_STRING_LITERALS,
    STANDARD_NA_STRINGS,
)
from app.services.cohort_compiler import (
    CohortCompiler,
    CohortValidationError,
    RANGE_OPERATORS,
    ResolvedColumnSpec,
    build_column_spec_from_profile,
    classify_clinical_date_cell,
    format_raw_cell_display,
    is_column_missing_cell,
    is_standard_null_cell,
)
from app.services.script_executor import ScriptExecutor


@dataclass
class LoadedCohortDatasetContext:
    """Read-only tabular DataFrame (lexical strings preserved), `#17` column specs, and validated subject keys."""

    dataset: Dataset
    ds_file: DatasetFile
    df: pd.DataFrame
    column_specs: Dict[str, ResolvedColumnSpec]
    subject_key: str
    subject_ids: List[str]


@dataclass(frozen=True)
class ActiveAdjudicationEntry:
    """Validated manual partial-date adjudication keyed by `(step_id, subject_id)`."""

    step_id: str
    step_signature_sha256: str
    subject_id: str
    column_name: str
    raw_date_value: str
    decision: str
    note: Optional[str] = None


class CohortEngine:
    """
    Executes deterministic boolean-mask CONSORT waterfall evaluation with:
    1. Sequential mutually-exclusive trunk deductions + full-source `N0` independent marginal hit counts;
    2. Separate `Missing` (`NaN` + `#17` `missing_codes`) vs. `Partial Date Pending Adjudication` branches;
    3. Step-wise and global mathematical conservation assertions;
    4. Zero-`eval/exec` standalone `.py` transformation script generation.
    """

    @staticmethod
    def read_tabular_lexical(file_path: Path) -> pd.DataFrame:
        """
        Read CSV / Excel read-only while preserving exact lexical strings (`"001"` != `"1"`,
        `"2025"` stays `"2025"`, undeclared `"NA"` stays `"NA"`).
        """
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="Dataset file not found on disk")

        suffix = file_path.suffix.lower()
        if suffix == ".csv":
            from app.services.file_parser import _detect_csv_file_encoding

            try:
                enc = _detect_csv_file_encoding(file_path)
            except UnicodeDecodeError as exc:
                raise CohortValidationError(
                    code="INVALID_CSV_ENCODING",
                    message="INVALID_CSV_ENCODING: CSV 数据文件字符编码无效或不受支持",
                ) from exc
            except (ValueError, OSError) as exc:
                raise CohortValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: CSV 数据文件为空、损坏或包含非法二进制字节",
                ) from exc

            try:
                return pd.read_csv(
                    file_path,
                    encoding=enc,
                    dtype=str,
                    keep_default_na=False,
                )
            except UnicodeDecodeError as exc:
                raise CohortValidationError(
                    code="INVALID_CSV_ENCODING",
                    message="INVALID_CSV_ENCODING: CSV 数据文件字符编码无效或不受支持",
                ) from exc
            except (pd.errors.ParserError, pd.errors.EmptyDataError, csv.Error, ValueError, OSError) as exc:
                raise CohortValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: CSV 数据文件格式损坏，无法解析表格结构",
                ) from exc

        if suffix == ".xlsx":
            try:
                return pd.read_excel(
                    file_path,
                    sheet_name=0,
                    engine="openpyxl",
                    dtype=str,
                    keep_default_na=False,
                )
            except Exception as exc:
                raise CohortValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Excel (.xlsx) 数据文件格式损坏，无法解析",
                ) from exc

        if suffix == ".xls":
            try:
                return pd.read_excel(
                    file_path,
                    sheet_name=0,
                    engine="xlrd",
                    dtype=str,
                    keep_default_na=False,
                )
            except Exception as exc:
                raise CohortValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Excel (.xls) 数据文件格式损坏，无法解析",
                ) from exc

        if suffix in {".sas7bdat", ".xpt", ".parquet"} | DATASET_JSON_EXTENSIONS:
            from app.services.file_parser import FileParser

            try:
                raw_df = FileParser.read_file(file_path)
            except Exception as exc:
                raise CohortValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message=f"MALFORMED_TABULAR_FILE: 数据文件 ({suffix}) 格式损坏，无法解析",
                ) from exc

            lexical_cols: Dict[str, List[str]] = {}
            for raw_col in raw_df.columns:
                col_key = str(raw_col)
                cells: List[str] = []
                for val in raw_df[raw_col].tolist():
                    if val is None or (not isinstance(val, (str, bytes)) and pd.isna(val)):
                        cells.append("")
                    elif isinstance(val, bytes):
                        cells.append(val.decode("utf-8", errors="replace"))
                    elif isinstance(val, str):
                        cells.append(val)
                    else:
                        cells.append(CodebookService.normalize_cell_key(val))
                lexical_cols[col_key] = cells
            return pd.DataFrame(lexical_cols)

        raise CohortValidationError(
            code="UNSUPPORTED_TABULAR_FILE",
            message=f"UNSUPPORTED_TABULAR_FILE: 不支持的表格文件后缀 '{suffix}'",
        )

    @classmethod
    def load_context(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        file_id: Optional[str] = None,
        explicit_subject_key: Optional[str] = None,
        upload_dir: Optional[Path] = None,
    ) -> LoadedCohortDatasetContext:
        """
        Load dataset tabular file + `#17` variable overlays while enforcing `WorkspaceGuard`
        read-only SHA-256 invariance on `RAW` datasets and validating unique lexical subject keys.
        """
        try:
            ds_file, _ = CodebookService.resolve_target_file(db, dataset, file_id=file_id)
            from app.services.storage_guard import resolve_confined_dataset_file

            file_path = resolve_confined_dataset_file(ds_file.file_path, upload_dir=upload_dir)
            profile_resp = CodebookService.get_variables_profile(db, dataset, file_id=ds_file.id)
        except CodebookValidationError as exc:
            raise CohortValidationError(
                code=exc.code,
                message=exc.message,
                extra=exc.extra,
            ) from exc

        guard = WorkspaceGuard(db)
        raw_snapshot = (
            guard.snapshot_raw_files([dataset.id])
            if dataset.type == DatasetType.RAW
            else None
        )

        df = cls.read_tabular_lexical(file_path)
        df.columns = [str(c) for c in df.columns]

        if raw_snapshot is not None:
            guard.verify_raw_files_unchanged(raw_snapshot)

        column_specs: Dict[str, ResolvedColumnSpec] = {
            prof.column_name: build_column_spec_from_profile(prof)
            for prof in profile_resp.variables
        }

        subject_key = cls._resolve_subject_key(
            db=db,
            dataset=dataset,
            ds_file=ds_file,
            column_specs=column_specs,
            explicit_subject_key=explicit_subject_key,
        )
        subject_ids = cls._validate_and_extract_subject_ids(
            df=df,
            subject_key=subject_key,
            subject_spec=column_specs[subject_key],
        )

        return LoadedCohortDatasetContext(
            dataset=dataset,
            ds_file=ds_file,
            df=df,
            column_specs=column_specs,
            subject_key=subject_key,
            subject_ids=subject_ids,
        )

    @staticmethod
    def _resolve_subject_key(
        *,
        db: Session,
        dataset: Dataset,
        ds_file: DatasetFile,
        column_specs: Dict[str, ResolvedColumnSpec],
        explicit_subject_key: Optional[str],
    ) -> str:
        if explicit_subject_key is not None and explicit_subject_key.strip():
            req_key = explicit_subject_key.strip()
            if req_key not in column_specs:
                raise CohortValidationError(
                    code="UNKNOWN_COLUMN",
                    message=f"UNKNOWN_COLUMN: 指定的主键列 '{req_key}' 在数据集中不存在",
                    extra={"subject_key": req_key, "available_columns": sorted(column_specs.keys())},
                )
            return req_key

        # 1. Prefer `#17` DatasetVariable explicitly assigned `clinical_role == "primary_key"`
        pk_overlay = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
                DatasetVariable.clinical_role == "primary_key",
            )
            .first()
        )
        if pk_overlay and pk_overlay.column_name in column_specs:
            return pk_overlay.column_name

        for spec in column_specs.values():
            if spec.clinical_role == "primary_key":
                return spec.column_name

        # 2. Fallback to `dataset.patient_id_column` or standard CDISC subject identifiers
        candidates = [
            (dataset.patient_id_column or "").strip(),
            "SUBJID",
            "USUBJID",
        ]
        for cand in candidates:
            if cand and cand in column_specs:
                return cand

        # Case-insensitive fallback for subjid / usubjid
        lower_map = {k.lower(): k for k in column_specs.keys()}
        for cand_lower in ("subjid", "usubjid", "subject_id", "patient_id"):
            if cand_lower in lower_map:
                return lower_map[cand_lower]

        raise CohortValidationError(
            code="MISSING_SUBJECT_KEY",
            message=(
                "MISSING_SUBJECT_KEY: 未找到受试者唯一主键列（请在 #17 临床变量字典中将受试者主键标记为 "
                "primary_key，或在请求中显式指定唯一无重复的 subject_key）"
            ),
            extra={"available_columns": sorted(column_specs.keys())},
        )

    @staticmethod
    def _validate_and_extract_subject_ids(
        *,
        df: pd.DataFrame,
        subject_key: str,
        subject_spec: ResolvedColumnSpec,
    ) -> List[str]:
        raw_values = df[subject_key].tolist()
        subject_ids: List[str] = []
        seen: Set[str] = set()
        duplicates: List[str] = []
        duplicate_set: Set[str] = set()
        missing_row_indices: List[int] = []

        for row_idx, raw_val in enumerate(raw_values):
            if is_column_missing_cell(raw_val, subject_spec):
                missing_row_indices.append(row_idx + 1)
                continue
            disp = format_raw_cell_display(raw_val)
            lex_id = (disp or "").strip()
            if not lex_id or is_standard_null_cell(lex_id):
                missing_row_indices.append(row_idx + 1)
                continue

            if lex_id in seen:
                if lex_id not in duplicate_set:
                    duplicate_set.add(lex_id)
                    duplicates.append(lex_id)
            else:
                seen.add(lex_id)
            subject_ids.append(lex_id)

        if missing_row_indices:
            raise CohortValidationError(
                code="MISSING_SUBJECT_KEY_VALUES",
                message=(
                    f"MISSING_SUBJECT_KEY_VALUES: 受试者主键列 '{subject_key}' 存在空值或缺失码"
                    f"（共 {len(missing_row_indices)} 行，示例行号 {missing_row_indices[:10]}）"
                ),
                extra={
                    "subject_key": subject_key,
                    "missing_count": len(missing_row_indices),
                    "sample_rows": missing_row_indices[:10],
                },
            )

        if duplicates:
            raise CohortValidationError(
                code="DUPLICATE_SUBJECT_KEY",
                message=(
                    f"DUPLICATE_SUBJECT_KEY: 受试者主键列 '{subject_key}' 存在重复键值 {duplicates[:10]} "
                    "（如纵向随访/不良事件表 ADAE）；入排 CONSORT 仅支持一例一行（1 row per subject）的受试者级表"
                ),
                extra={
                    "subject_key": subject_key,
                    "duplicate_subject_ids": duplicates[:20],
                    "duplicate_unique_count": len(duplicates),
                },
            )

        return subject_ids

    @classmethod
    def _precheck_referenced_columns(
        cls,
        ctx: LoadedCohortDatasetContext,
        steps: Sequence[CompiledCohortStepSchema],
    ) -> None:
        """
        Pre-validate all referenced structured columns across all `N0` rows so dirty date literals
        (e.g. `"abc_not_date"`, `"2025-02-30"`, undeclared `"UNK"`) or unparseable numeric cells
        fail closed with `HTTP 422` deterministically before screening.
        """
        checked_date_cols: Set[str] = set()
        checked_numeric_cols: Set[str] = set()

        for step in steps:
            for cond in step.conditions:
                col_name = cond.column_name
                spec = ctx.column_specs[col_name]
                eff = spec.effective_data_type

                if eff == "date" and col_name not in checked_date_cols:
                    checked_date_cols.add(col_name)
                    col_vals = ctx.df[col_name].tolist()
                    for idx, raw_val in enumerate(col_vals):
                        cat, raw_str, _ = classify_clinical_date_cell(raw_val, spec)
                        if cat == "INVALID_DATE":
                            subj_id = ctx.subject_ids[idx]
                            raise CohortValidationError(
                                code="INVALID_DATE_LITERAL",
                                message=(
                                    f"INVALID_DATE_LITERAL: 日期列 '{col_name}' 在受试者 '{subj_id}' "
                                    f"处存在无法识别的非法日期字面量 '{raw_str}'；请先清洗数据或在 #17 变量字典声明缺失码"
                                ),
                                extra={
                                    "column_name": col_name,
                                    "subject_id": subj_id,
                                    "invalid_literal": raw_str,
                                },
                            )

                needs_numeric_scan = (eff == "numeric") or (
                    eff == "ordinal" and cond.operator in RANGE_OPERATORS
                )
                if needs_numeric_scan and col_name not in checked_numeric_cols:
                    checked_numeric_cols.add(col_name)
                    col_vals = ctx.df[col_name].tolist()
                    for idx, raw_val in enumerate(col_vals):
                        if is_column_missing_cell(raw_val, spec):
                            continue
                        if isinstance(raw_val, (bool, np.bool_)):
                            subj_id = ctx.subject_ids[idx]
                            raise CohortValidationError(
                                code="TYPE_MISMATCH",
                                message=(
                                    f"TYPE_MISMATCH: 数值列 '{col_name}' 在受试者 '{subj_id}' 处包含非数值布尔字面量"
                                ),
                                extra={"column_name": col_name, "subject_id": subj_id},
                            )
                        s = (format_raw_cell_display(raw_val) or "").strip()
                        if not s or s.lower() in NON_NUMERIC_STRING_LITERALS:
                            subj_id = ctx.subject_ids[idx]
                            raise CohortValidationError(
                                code="TYPE_MISMATCH",
                                message=(
                                    f"TYPE_MISMATCH: 数值列 '{col_name}' 在受试者 '{subj_id}' "
                                    f"处包含非数值字面量 '{s}'；请先清洗或在 #17 变量字典声明缺失码"
                                ),
                                extra={
                                    "column_name": col_name,
                                    "subject_id": subj_id,
                                    "invalid_value": s,
                                },
                            )
                        try:
                            fv = float(s)
                            if not math.isfinite(fv):
                                raise ValueError("non-finite")
                        except ValueError as exc:
                            subj_id = ctx.subject_ids[idx]
                            raise CohortValidationError(
                                code="TYPE_MISMATCH",
                                message=(
                                    f"TYPE_MISMATCH: 数值列 '{col_name}' 在受试者 '{subj_id}' "
                                    f"处包含无法解析的文本 '{s}'；请先清洗或在 #17 变量字典声明缺失码"
                                ),
                                extra={
                                    "column_name": col_name,
                                    "subject_id": subj_id,
                                    "invalid_value": s,
                                },
                            ) from exc

    @staticmethod
    def _compare_scalar_operator(cell_val: Any, op: str, threshold: Any) -> bool:
        if op == "eq":
            return bool(cell_val == threshold)
        if op == "neq":
            return bool(cell_val != threshold)
        if op == "gt":
            return bool(cell_val > threshold)
        if op == "gte":
            return bool(cell_val >= threshold)
        if op == "lt":
            return bool(cell_val < threshold)
        if op == "lte":
            return bool(cell_val <= threshold)
        if op == "between":
            low, high = threshold[0], threshold[1]
            return bool(low <= cell_val <= high)
        if op == "in":
            return bool(cell_val in threshold)
        if op == "not_in":
            return bool(cell_val not in threshold)
        raise ValueError(f"Unsupported closed-set operator: {op}")

    @classmethod
    def _evaluate_complete_atomic_boolean(
        cls,
        raw_val: Any,
        cond: CohortAtomicConditionSchema,
        spec: ResolvedColumnSpec,
    ) -> bool:
        """
        Tier 3 boolean rule evaluation for an atomic condition whose cell is ALREADY verified
        to be non-missing and (if `date`) a complete valid calendar date.
        """
        if cond.operator == "is_null":
            return False
        if cond.operator == "not_null":
            return True

        eff = spec.effective_data_type
        if eff == "date":
            cat, _, iso_d = classify_clinical_date_cell(raw_val, spec)
            assert cat == "VALID_DATE" and iso_d is not None
            return cls._compare_scalar_operator(iso_d, cond.operator, cond.value)

        raw_disp = format_raw_cell_display(raw_val)
        if eff == "numeric" or (eff == "ordinal" and cond.operator in RANGE_OPERATORS):
            fv = float((raw_disp or "").strip())
            if cond.operator == "between":
                return bool(float(cond.value[0]) <= fv <= float(cond.value[1]))
            if cond.operator == "in":
                return any(fv == float(item) for item in cond.value)
            if cond.operator == "not_in":
                return all(fv != float(item) for item in cond.value)
            return cls._compare_scalar_operator(fv, cond.operator, float(cond.value))

        # Categorical / ordinal (equality/set) / boolean / identifier
        norm_cell = CodebookService.normalize_cell_key(raw_val).strip()
        if cond.operator in ("in", "not_in"):
            target_set = {str(x).strip() for x in cond.value}
            in_set = norm_cell in target_set
            return in_set if cond.operator == "in" else (not in_set)
        target_str = str(cond.value).strip()
        return (norm_cell == target_str) if cond.operator == "eq" else (norm_cell != target_str)

    @classmethod
    def _inspect_step_row_tiers(
        cls,
        row_idx: int,
        ctx: LoadedCohortDatasetContext,
        step: CompiledCohortStepSchema,
    ) -> Tuple[
        List[Tuple[str, str]],
        Optional[Tuple[str, Optional[str]]],
        Dict[str, Optional[str]],
    ]:
        """
        Inspect all columns referenced by `step` on `row_idx` to enforce strict 3-tier precedence:
        - Tier 1 (`partials`): ordered distinct `(column_name, normalized_raw_date)` pairs for any
          referenced `date` column holding a non-missing `PARTIAL_DATE` (regardless of operator!).
        - Tier 2 (`first_missing`): `(column_name, raw_display)` of the first referenced column
          whose value is empty (`NaN/null/""`) or matches `#17` `missing_codes` (regardless of operator!).
        - `col_values`: display map of all referenced columns on `row_idx`.
        """
        col_values: Dict[str, Optional[str]] = {}
        partials: List[Tuple[str, str]] = []
        seen_partial_cols: Set[str] = set()
        first_missing: Optional[Tuple[str, Optional[str]]] = None

        for cond in step.conditions:
            c_name = cond.column_name
            raw_val = ctx.df[c_name].iat[row_idx]
            raw_disp = format_raw_cell_display(raw_val)
            if c_name not in col_values:
                col_values[c_name] = raw_disp

            spec = ctx.column_specs[c_name]
            if is_column_missing_cell(raw_val, spec):
                if first_missing is None:
                    first_missing = (c_name, raw_disp)
                continue

            if spec.effective_data_type == "date" and c_name not in seen_partial_cols:
                cat, norm_raw, _ = classify_clinical_date_cell(raw_val, spec)
                if cat == "PARTIAL_DATE":
                    seen_partial_cols.add(c_name)
                    partials.append((c_name, norm_raw))

        return partials, first_missing, col_values

    @staticmethod
    def _format_partial_date_target(partials: Sequence[Tuple[str, str]]) -> Tuple[str, str]:
        if len(partials) == 1:
            return partials[0][0], partials[0][1]
        joined_cols = ";".join(p[0] for p in partials)
        joined_vals = "; ".join(f"{p[0]}={p[1]}" for p in partials)
        return joined_cols, joined_vals

    @classmethod
    def _evaluate_tier3_boolean_predicate(
        cls,
        row_idx: int,
        ctx: LoadedCohortDatasetContext,
        step: CompiledCohortStepSchema,
        *,
        adjudicated_pass_date_cols: Set[str],
    ) -> Tuple[bool, str, Optional[str]]:
        """
        Tier 3 boolean predicate evaluation across `step.conditions` once Tier 1 (`PARTIAL_DATE`)
        and Tier 2 (`MISSING`) have been cleared.
        Any date column in `adjudicated_pass_date_cols` was manually adjudicated `pass_step` and
        therefore takes the step's pass-direction boolean (`True` for inclusion, `False` for exclusion).
        """
        pass_direction_bool = step.criterion_type == "inclusion"
        bools: List[bool] = []
        first_col = step.conditions[0].column_name
        first_raw = format_raw_cell_display(ctx.df[first_col].iat[row_idx])

        for cond in step.conditions:
            c_name = cond.column_name
            raw_val = ctx.df[c_name].iat[row_idx]
            if c_name in adjudicated_pass_date_cols:
                bools.append(pass_direction_bool)
            else:
                spec = ctx.column_specs[c_name]
                bools.append(cls._evaluate_complete_atomic_boolean(raw_val, cond, spec))

        if step.logic == "AND":
            pred_true = all(bools)
        else:
            pred_true = any(bools)
        return pred_true, first_col, first_raw

    @staticmethod
    def build_active_adjudication_map(
        adjudications: Optional[Sequence[Any]],
        compiled_steps: Sequence[CompiledCohortStepSchema],
    ) -> Dict[Tuple[str, str], ActiveAdjudicationEntry]:
        """
        Index stored `CohortDateAdjudication` ORM instances or preview dicts by `(step_id, subject_id)`,
        retaining ONLY records whose `step_signature_sha256` matches the current compiled step
        (or preview entries without an explicit signature).
        """
        sig_by_step = {s.step_id: s.step_signature_sha256 for s in compiled_steps}
        active_map: Dict[Tuple[str, str], ActiveAdjudicationEntry] = {}

        for item in adjudications or []:
            if isinstance(item, CohortDateAdjudication):
                step_id = item.step_id
                step_sig = item.step_signature_sha256
                subject_id = item.subject_id
                col_name = item.column_name
                raw_date = item.raw_date_value
                decision = item.decision
                note = item.note
            elif isinstance(item, dict):
                step_id = str(item.get("step_id") or "").strip()
                expected_sig = sig_by_step.get(step_id)
                step_sig = str(item.get("step_signature_sha256") or expected_sig or "").strip()
                subject_id = str(item.get("subject_id") or "").strip()
                col_name = str(item.get("column_name") or "").strip()
                raw_date = str(item.get("raw_date_value") or "").strip()
                decision = str(item.get("decision") or "").strip()
                note = item.get("note")
            else:
                continue

            if not step_id or not subject_id or decision not in VALID_ADJUDICATION_DECISIONS:
                continue
            expected_sig = sig_by_step.get(step_id)
            if expected_sig is None or step_sig != expected_sig:
                # Step was deleted or its column/operator/threshold changed -> automatically invalidated!
                continue

            active_map[(step_id, subject_id)] = ActiveAdjudicationEntry(
                step_id=step_id,
                step_signature_sha256=step_sig,
                subject_id=subject_id,
                column_name=col_name,
                raw_date_value=raw_date,
                decision=decision,
                note=note if isinstance(note, str) and note.strip() else None,
            )

        return active_map

    @classmethod
    def evaluate_consort(
        cls,
        ctx: LoadedCohortDatasetContext,
        raw_or_compiled_criteria: Any,
        *,
        adjudications: Optional[Sequence[Any]] = None,
    ) -> Tuple[CohortConsortSummaryResponse, Set[Tuple[str, str]]]:
        """
        Execute dual-track CONSORT evaluation:
        - Track 1 (Full Source Table `N0`): computes `marginal_hit_count / N0` and full-table
          pass/rule/missing/partial breakdown independently for each step.
        - Track 2 (Sequential Mutually-Exclusive CONSORT Trunk): threads surviving indices from
          step 1 (`Inclusion`) through step `m` (`Exclusion`), enforces manual partial-date
          adjudications, and verifies step-wise & global conservation equations.

        Returns `(consort_response, active_used_adjudication_keys)`.
        """
        if (
            isinstance(raw_or_compiled_criteria, list)
            and raw_or_compiled_criteria
            and all(isinstance(x, CompiledCohortStepSchema) for x in raw_or_compiled_criteria)
        ):
            compiled_steps: List[CompiledCohortStepSchema] = list(raw_or_compiled_criteria)
        else:
            compiled_steps = CohortCompiler.compile_criteria(
                raw_or_compiled_criteria,
                ctx.column_specs,
                require_non_empty=False,
            )

        cls._precheck_referenced_columns(ctx, compiled_steps)

        active_adj_map = cls.build_active_adjudication_map(adjudications, compiled_steps)
        used_adj_keys: Set[Tuple[str, str]] = set()

        n0 = len(ctx.subject_ids)
        surviving_indices: List[int] = list(range(n0))

        step_results: List[CohortStepConsortResult] = []
        total_rule_excl = 0
        total_missing_excl = 0
        total_pending = 0
        total_partial_excl = 0

        for step in compiled_steps:
            surviving_set = set(surviving_indices)

            # Full-table N0 marginal counters
            marginal_hit = 0
            marginal_pass = 0
            marginal_rule_excl = 0
            marginal_missing = 0
            marginal_partial = 0

            # Sequential trunk buckets
            next_surviving: List[int] = []
            rule_excl_items: List[CohortSubjectDetailItem] = []
            missing_items: List[CohortSubjectDetailItem] = []
            pending_items: List[CohortSubjectDetailItem] = []
            partial_excl_items: List[CohortSubjectDetailItem] = []
            partial_pass_items: List[CohortSubjectDetailItem] = []

            is_inclusion = step.criterion_type == "inclusion"

            for row_idx in range(n0):
                partials, first_missing, col_vals = cls._inspect_step_row_tiers(row_idx, ctx, step)

                # --- Track 1: Independent Marginal Evaluation over Full Source N0 ---
                # Strict 3-tier precedence: PARTIAL_DATE > MISSING > BOOLEAN_RULE
                if partials:
                    marginal_partial += 1
                elif first_missing is not None:
                    marginal_missing += 1
                else:
                    pred_true_n0, _, _ = cls._evaluate_tier3_boolean_predicate(
                        row_idx,
                        ctx,
                        step,
                        adjudicated_pass_date_cols=set(),
                    )
                    if pred_true_n0:
                        marginal_hit += 1
                        if is_inclusion:
                            marginal_pass += 1
                        else:
                            marginal_rule_excl += 1
                    else:
                        if is_inclusion:
                            marginal_rule_excl += 1
                        else:
                            marginal_pass += 1

                # --- Track 2: Sequential Mutually-Exclusive CONSORT Trunk ---
                if row_idx not in surviving_set:
                    continue

                subj_id = ctx.subject_ids[row_idx]
                adjudicated_pass_cols: Set[str] = set()
                passed_via_adjudication: Optional[Tuple[str, str, Optional[str]]] = None

                # Tier 1: PARTIAL_DATE precedence (never bypassed by is_null, not_null, OR, or AND)
                if partials:
                    live_col_name, live_raw_date = cls._format_partial_date_target(partials)
                    adj = active_adj_map.get((step.step_id, subj_id))
                    if (
                        adj is not None
                        and adj.raw_date_value == live_raw_date
                        and (not adj.column_name or adj.column_name == live_col_name)
                    ):
                        used_adj_keys.add((step.step_id, subj_id))
                        if adj.decision == "exclude_at_step":
                            partial_excl_items.append(
                                CohortSubjectDetailItem(
                                    subject_id=subj_id,
                                    column_name=live_col_name,
                                    raw_value=live_raw_date,
                                    column_values=col_vals,
                                    adjudication_decision="exclude_at_step",
                                    adjudication_note=adj.note,
                                )
                            )
                            continue
                        # adj.decision == "pass_step" -> proceed through Tier 2 (MISSING) & Tier 3 (BOOLEAN_RULE)
                        adjudicated_pass_cols = {p[0] for p in partials}
                        passed_via_adjudication = (live_col_name, live_raw_date, adj.note)
                    else:
                        pending_items.append(
                            CohortSubjectDetailItem(
                                subject_id=subj_id,
                                column_name=live_col_name,
                                raw_value=live_raw_date,
                                column_values=col_vals,
                            )
                        )
                        continue

                # Tier 2: MISSING precedence (`NaN/null/""` or `#17` `missing_codes` default out of cohort)
                if first_missing is not None:
                    miss_col, miss_raw = first_missing
                    missing_items.append(
                        CohortSubjectDetailItem(
                            subject_id=subj_id,
                            column_name=miss_col,
                            raw_value=miss_raw,
                            column_values=col_vals,
                        )
                    )
                    continue

                # Tier 3: Deterministic BOOLEAN_RULE (`AND` / `OR` over complete non-missing values)
                pred_true, trig_col, trig_raw = cls._evaluate_tier3_boolean_predicate(
                    row_idx,
                    ctx,
                    step,
                    adjudicated_pass_date_cols=adjudicated_pass_cols,
                )
                step_passed = pred_true if is_inclusion else (not pred_true)
                if step_passed:
                    next_surviving.append(row_idx)
                    if passed_via_adjudication is not None:
                        p_col, p_raw, p_note = passed_via_adjudication
                        partial_pass_items.append(
                            CohortSubjectDetailItem(
                                subject_id=subj_id,
                                column_name=p_col,
                                raw_value=p_raw,
                                column_values=col_vals,
                                adjudication_decision="pass_step",
                                adjudication_note=p_note,
                            )
                        )
                else:
                    rule_excl_items.append(
                        CohortSubjectDetailItem(
                            subject_id=subj_id,
                            column_name=trig_col,
                            raw_value=trig_raw,
                            column_values=col_vals,
                        )
                    )

            assert (
                marginal_pass + marginal_rule_excl + marginal_missing + marginal_partial == n0
            ), "Full-table N0 marginal partition failed conservation"

            n_in = len(surviving_indices)
            n_out = len(next_surviving)
            k_rule = len(rule_excl_items)
            k_missing = len(missing_items)
            k_pending = len(pending_items)
            k_partial_excl = len(partial_excl_items)
            k_partial_pass = len(partial_pass_items)

            step_conserved = (n_in == n_out + k_rule + k_missing + k_pending + k_partial_excl)
            assert step_conserved, (
                f"Step {step.step_id} violated CONSORT conservation: "
                f"{n_in} != {n_out} + {k_rule} + {k_missing} + {k_pending} + {k_partial_excl}"
            )

            total_rule_excl += k_rule
            total_missing_excl += k_missing
            total_pending += k_pending
            total_partial_excl += k_partial_excl

            step_results.append(
                CohortStepConsortResult(
                    step_id=step.step_id,
                    step_order=step.step_order,
                    criterion_type=step.criterion_type,
                    label=step.label,
                    logic=step.logic,
                    conditions=step.conditions,
                    column_name=step.column_name,
                    operator=step.operator,
                    value=step.value,
                    step_signature_sha256=step.step_signature_sha256,
                    n_in=n_in,
                    n_out=n_out,
                    rule_excluded_count=k_rule,
                    missing_excluded_count=k_missing,
                    partial_date_pending_count=k_pending,
                    partial_date_excluded_count=k_partial_excl,
                    partial_date_passed_count=k_partial_pass,
                    conservation_holds=step_conserved,
                    n0=n0,
                    marginal_hit_count=marginal_hit,
                    marginal_pass_count=marginal_pass,
                    marginal_rule_excluded_count=marginal_rule_excl,
                    marginal_missing_count=marginal_missing,
                    marginal_partial_date_count=marginal_partial,
                    rule_excluded_subjects=rule_excl_items,
                    missing_subjects=missing_items,
                    partial_date_pending_subjects=pending_items,
                    partial_date_excluded_subjects=partial_excl_items,
                    partial_date_passed_subjects=partial_pass_items,
                )
            )

            surviving_indices = next_surviving

        n_final = len(surviving_indices)
        final_subject_ids = [ctx.subject_ids[idx] for idx in surviving_indices]

        global_conserved = (
            n0
            == n_final
            + total_rule_excl
            + total_missing_excl
            + total_pending
            + total_partial_excl
        )
        assert global_conserved, "Global CONSORT waterfall violated N0 conservation identity"

        has_criteria = len(compiled_steps) > 0
        confirm_ready = has_criteria and total_pending == 0
        blocked_reason: Optional[str] = None
        if not has_criteria:
            blocked_reason = "请至少添加 1 条结构化纳入或排除条件后再固化分析集。"
        elif total_pending > 0:
            blocked_reason = (
                f"当前仍有 {total_pending} 例「日期不完整·待评估组」受试者尚未完成人工裁定；"
                "请先在待评估组抽屉中逐例手动确定后再执行固化。"
            )

        summary = CohortConsortSummaryResponse(
            dataset_id=ctx.dataset.id,
            dataset_name=ctx.dataset.name,
            project_id=ctx.dataset.project_id or "",
            file_id=ctx.ds_file.id,
            filename=ctx.ds_file.original_name or ctx.ds_file.file_name,
            subject_key=ctx.subject_key,
            n0=n0,
            n_final=n_final,
            total_rule_excluded_count=total_rule_excl,
            total_missing_excluded_count=total_missing_excl,
            total_pending_adjudication_count=total_pending,
            total_partial_date_excluded_count=total_partial_excl,
            conservation_holds=global_conserved,
            confirm_ready=confirm_ready,
            confirm_blocked_reason=blocked_reason,
            final_subject_ids=final_subject_ids,
            steps=step_results,
            normalized_criteria=compiled_steps,
            governance_notice=COHORT_GOVERNANCE_NOTICE,
        )
        return summary, used_adj_keys

    @classmethod
    def generate_cohort_python_script(
        cls,
        *,
        ctx: LoadedCohortDatasetContext,
        compiled_steps: Sequence[CompiledCohortStepSchema],
        active_adjudications: Dict[Tuple[str, str], ActiveAdjudicationEntry],
        draft_name: str,
    ) -> str:
        """
        Generate a deterministic, standalone, zero-`eval/exec` Python transformation script
        compatible with `ScriptExecutor` 5-layer sandbox (`ICDE_READ_MODE = "lexical_strings"`).

        Embeds:
        - `SUBJECT_KEY`
        - `COLUMN_SPECS` (`effective_data_type` & `#17` `missing_codes`)
        - `COHORT_STEPS` (normalized `Inclusion -> Exclusion` rules)
        - `MANUAL_DATE_ADJUDICATIONS` (`(step_id, subject_id, raw_date_value): decision`)
          which verifies `raw_date_value` consistency at runtime and raises `ValueError` on any
          unresolved or mutated partial date (NEVER silently imputes dates).
        """
        referenced_cols: Set[str] = {ctx.subject_key}
        for step in compiled_steps:
            for cond in step.conditions:
                referenced_cols.add(cond.column_name)

        embedded_col_specs: Dict[str, Dict[str, Any]] = {}
        for col_name in sorted(referenced_cols):
            spec = ctx.column_specs[col_name]
            embedded_col_specs[col_name] = {
                "effective_data_type": spec.effective_data_type,
                "missing_codes": list(spec.missing_codes),
            }

        embedded_steps: List[Dict[str, Any]] = []
        for step in compiled_steps:
            embedded_steps.append(
                {
                    "step_id": step.step_id,
                    "step_order": step.step_order,
                    "criterion_type": step.criterion_type,
                    "label": step.label,
                    "logic": step.logic,
                    "conditions": [
                        {
                            "column_name": c.column_name,
                            "effective_data_type": c.effective_data_type,
                            "operator": c.operator,
                            "value": c.value,
                        }
                        for c in step.conditions
                    ],
                }
            )

        embedded_adjudications: Dict[Tuple[str, str, str], str] = {}
        embedded_adjudication_records: List[Dict[str, str]] = []
        for (step_id, subject_id), adj in sorted(active_adjudications.items()):
            embedded_adjudications[(step_id, subject_id, adj.raw_date_value)] = adj.decision
            embedded_adjudication_records.append(
                {
                    "step_id": step_id,
                    "subject_id": subject_id,
                    "column_name": adj.column_name,
                    "raw_date_value": adj.raw_date_value,
                    "decision": adj.decision,
                }
            )

        # R2 P1-1: Record confirm-time cell-level partial dates across all N0 rows of referenced
        # date columns: distinguish adjudicated `(col, subjid)` cells from upstream-excluded rows
        # that legitimately held a partial date at confirm time so ANY post-confirm partial-date
        # tamper on ANY row (even rows excluded at Step 1!) fails closed up-front before filtering.
        subj_to_row_idx: Dict[str, int] = {sid: idx for idx, sid in enumerate(ctx.subject_ids)}
        adjudicated_cell_partials: Dict[Tuple[str, str], str] = {}
        referenced_date_cols: List[str] = sorted(
            {
                cond.column_name
                for step in compiled_steps
                for cond in step.conditions
                if ctx.column_specs[cond.column_name].effective_data_type == "date"
            }
        )
        range_checked_ordinal_cols: List[str] = sorted(
            {
                cond.column_name
                for step in compiled_steps
                for cond in step.conditions
                if ctx.column_specs[cond.column_name].effective_data_type == "ordinal"
                and cond.operator in RANGE_OPERATORS
            }
        )

        for step in compiled_steps:
            for (adj_step_id, adj_subj_id) in active_adjudications:
                if adj_step_id != step.step_id or adj_subj_id not in subj_to_row_idx:
                    continue
                r_idx = subj_to_row_idx[adj_subj_id]
                for cond in step.conditions:
                    c_spec = ctx.column_specs[cond.column_name]
                    if c_spec.effective_data_type != "date":
                        continue
                    cat, norm_raw, _ = classify_clinical_date_cell(
                        ctx.df[cond.column_name].iat[r_idx],
                        c_spec,
                    )
                    if cat == "PARTIAL_DATE":
                        adjudicated_cell_partials[(cond.column_name, adj_subj_id)] = norm_raw

        upstream_excluded_partial_dates: Dict[Tuple[str, str], str] = {}
        for d_col in referenced_date_cols:
            d_spec = ctx.column_specs[d_col]
            for r_idx, sid in enumerate(ctx.subject_ids):
                cat, norm_raw, _ = classify_clinical_date_cell(ctx.df[d_col].iat[r_idx], d_spec)
                if cat == "PARTIAL_DATE" and (d_col, sid) not in adjudicated_cell_partials:
                    upstream_excluded_partial_dates[(d_col, sid)] = norm_raw

        safe_title = draft_name.replace('"""', "'''").replace("\n", " ").strip()
        col_specs_repr = pprint.pformat(embedded_col_specs, width=96, sort_dicts=True)
        steps_repr = pprint.pformat(embedded_steps, width=96, sort_dicts=False)
        adj_repr = pprint.pformat(embedded_adjudications, width=96, sort_dicts=True)
        adj_records_repr = pprint.pformat(embedded_adjudication_records, width=96, sort_dicts=True)
        upstream_partials_repr = pprint.pformat(
            upstream_excluded_partial_dates,
            width=96,
            sort_dicts=True,
        )
        range_ordinals_repr = pprint.pformat(range_checked_ordinal_cols, width=96)

        script_code = f'''"""
Deterministic Reproducible Cohort Derivation Script: {safe_title}
Generated by ICDE PIS-F06 CONSORT Engine (zero eval/exec, zero partial-date auto-imputation).
"""

import datetime
import math
import re
import pandas as pd

ICDE_READ_MODE = "lexical_strings"

SUBJECT_KEY = {ctx.subject_key!r}

STANDARD_NA_TOKENS = frozenset({{"", "NaN", "nan", "NAN", "null", "NULL"}})
NON_NUMERIC_TOKENS = frozenset(
    {{"true", "false", "nan", "inf", "-inf", "+inf", "infinity", "-infinity", "+infinity"}}
)
PARTIAL_UNKNOWN_TOKENS = frozenset(
    {{"UNK", "UNKNOWN", "UK", "XX", "X", "??", "?", "NA", "MM", "DD"}}
)
RANGE_OPS = frozenset({{"gt", "gte", "lt", "lte", "between"}})

FULL_DATE_RE = re.compile(
    r"^(\\d{{4}})[-/](\\d{{1,2}})[-/](\\d{{1,2}})(?:[T\\s](\\d{{1,2}}):(\\d{{2}})(?::(\\d{{2}})(?:\\.\\d+)?)?(?:Z|[+-]\\d{{2}}:?\\d{{2}})?)?$"
)
YEAR_ONLY_RE = re.compile(r"^(\\d{{4}})$")
YEAR_MONTH_RE = re.compile(r"^(\\d{{4}})[-/](\\d{{1,2}})$")
YEAR_DOUBLE_DASH_DAY_RE = re.compile(r"^(\\d{{4}})--(\\d{{1,2}})$")
YEAR_TWO_SEG_RE = re.compile(r"^(\\d{{4}})[-/]([A-Za-z0-9?]+)$")
YEAR_THREE_SEG_RE = re.compile(r"^(\\d{{4}})[-/]([A-Za-z0-9?]+)[-/]([A-Za-z0-9?]+)$")

COLUMN_SPECS = {col_specs_repr}

COHORT_STEPS = {steps_repr}

# Immutable (step_id, subject_id, raw_date_value) -> "pass_step" | "exclude_at_step"
MANUAL_DATE_ADJUDICATIONS = {adj_repr}

MANUAL_DATE_ADJUDICATION_RECORDS = {adj_records_repr}

# Confirm-time partial dates on rows deterministically excluded upstream before reaching a date step:
# (column_name, subject_id) -> raw_partial_date_at_confirm
UPSTREAM_EXCLUDED_PARTIAL_DATES = {upstream_partials_repr}

RANGE_CHECKED_ORDINAL_COLUMNS = frozenset({range_ordinals_repr})


def is_standard_null(val) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return val in STANDARD_NA_TOKENS
    if isinstance(val, float):
        return math.isnan(val)
    if pd.isna(val):
        return True
    return False


def format_cell_text(val) -> str:
    if is_standard_null(val):
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            return str(int(val))
        return str(val)
    return str(val)


def is_cell_missing(val, missing_codes) -> bool:
    if is_standard_null(val):
        return True
    if not missing_codes:
        return False
    exact_set = set(missing_codes)
    stripped_set = {{c.strip() for c in missing_codes if c.strip()}}
    num_list = []
    for code in stripped_set:
        if code.lower() not in NON_NUMERIC_TOKENS:
            try:
                 parsed_num = float(code)
                 if math.isfinite(parsed_num):
                     num_list.append(parsed_num)
            except ValueError:
                pass
    if isinstance(val, bool):
        b_txt = "True" if val else "False"
        return b_txt in exact_set or b_txt in stripped_set
    if isinstance(val, (int, float)):
        fv = float(val)
        return math.isfinite(fv) and any(fv == t for t in num_list)
    txt = str(val)
    if txt in exact_set or txt.strip() in stripped_set:
        return True
    s = txt.strip()
    if num_list and s and s.lower() not in NON_NUMERIC_TOKENS:
        try:
            fv = float(s)
            if math.isfinite(fv) and any(fv == t for t in num_list):
                return True
        except ValueError:
            pass
    return False


def classify_clinical_date(val, missing_codes):
    if is_cell_missing(val, missing_codes):
        return "MISSING", format_cell_text(val), None
    if isinstance(val, bool):
        return "INVALID_DATE", str(val), None
    raw_str = format_cell_text(val).strip()
    if not raw_str:
        return "MISSING", "", None

    m_full = FULL_DATE_RE.match(raw_str)
    if m_full:
        year = int(m_full.group(1))
        month = int(m_full.group(2))
        day = int(m_full.group(3))
        if year < 1900 or year > 2199:
            return "INVALID_DATE", raw_str, None
        try:
            dt = datetime.date(year, month, day)
        except ValueError:
            return "INVALID_DATE", raw_str, None
        return "VALID_DATE", raw_str, dt.isoformat()

    m_year = YEAR_ONLY_RE.match(raw_str)
    if m_year:
        year = int(m_year.group(1))
        return ("PARTIAL_DATE", raw_str, None) if 1900 <= year <= 2199 else ("INVALID_DATE", raw_str, None)

    m_ym = YEAR_MONTH_RE.match(raw_str)
    if m_ym:
        year = int(m_ym.group(1))
        month = int(m_ym.group(2))
        if 1900 <= year <= 2199 and 1 <= month <= 12:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    m_ydd = YEAR_DOUBLE_DASH_DAY_RE.match(raw_str)
    if m_ydd:
        year = int(m_ydd.group(1))
        day = int(m_ydd.group(2))
        if 1900 <= year <= 2199 and 1 <= day <= 31:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    m_two = YEAR_TWO_SEG_RE.match(raw_str)
    if m_two:
        year = int(m_two.group(1))
        seg2 = m_two.group(2).upper()
        if 1900 <= year <= 2199 and seg2 in PARTIAL_UNKNOWN_TOKENS:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    m_three = YEAR_THREE_SEG_RE.match(raw_str)
    if m_three:
        year = int(m_three.group(1))
        if not (1900 <= year <= 2199):
            return "INVALID_DATE", raw_str, None
        seg_m = m_three.group(2).upper()
        seg_d = m_three.group(3).upper()
        m_unk = seg_m in PARTIAL_UNKNOWN_TOKENS
        d_unk = seg_d in PARTIAL_UNKNOWN_TOKENS
        if not (m_unk or d_unk):
            return "INVALID_DATE", raw_str, None
        month_num = None
        if not m_unk:
            if not seg_m.isdigit():
                return "INVALID_DATE", raw_str, None
            month_num = int(seg_m)
            if not (1 <= month_num <= 12):
                return "INVALID_DATE", raw_str, None
        if not d_unk:
            if not seg_d.isdigit():
                return "INVALID_DATE", raw_str, None
            day_num = int(seg_d)
            if not (1 <= day_num <= 31):
                return "INVALID_DATE", raw_str, None
            if month_num is not None:
                try:
                    datetime.date(year, month_num, day_num)
                except ValueError:
                    return "INVALID_DATE", raw_str, None
        return "PARTIAL_DATE", raw_str, None

    return "INVALID_DATE", raw_str, None


def compare_closed_operator(cell_val, op: str, threshold) -> bool:
    if op == "eq":
        return bool(cell_val == threshold)
    if op == "neq":
        return bool(cell_val != threshold)
    if op == "gt":
        return bool(cell_val > threshold)
    if op == "gte":
        return bool(cell_val >= threshold)
    if op == "lt":
        return bool(cell_val < threshold)
    if op == "lte":
        return bool(cell_val <= threshold)
    if op == "between":
        return bool(threshold[0] <= cell_val <= threshold[1])
    if op == "in":
        return bool(cell_val in threshold)
    if op == "not_in":
        return bool(cell_val not in threshold)
    raise ValueError(f"INVALID_OPERATOR: {{op}}")


def inspect_step_tiers(row_cells: dict, step: dict):
    partials = []
    seen_partial_cols = set()
    has_missing = False

    for cond in step["conditions"]:
        c_name = cond["column_name"]
        val = row_cells[c_name]
        spec = COLUMN_SPECS[c_name]
        mcodes = spec["missing_codes"]
        eff = spec["effective_data_type"]

        if is_cell_missing(val, mcodes):
            has_missing = True
            continue

        if eff == "date":
            cat, norm_raw, _ = classify_clinical_date(val, mcodes)
            if cat == "INVALID_DATE":
                raise ValueError(f"INVALID_DATE_LITERAL on {{c_name}}: {{norm_raw!r}}")
            if cat == "PARTIAL_DATE" and c_name not in seen_partial_cols:
                seen_partial_cols.add(c_name)
                partials.append((c_name, norm_raw))
        elif eff == "numeric" or (eff == "ordinal" and cond["operator"] in RANGE_OPS):
            txt = format_cell_text(val).strip()
            if not txt or txt.lower() in NON_NUMERIC_TOKENS or isinstance(val, bool):
                raise ValueError(f"TYPE_MISMATCH on numeric column {{c_name}}: {{val!r}}")
            fv = float(txt)
            if not math.isfinite(fv):
                raise ValueError(f"TYPE_MISMATCH non-finite value on {{c_name}}")

    return partials, has_missing


def format_partial_target(partials):
    if len(partials) == 1:
        return partials[0][0], partials[0][1]
    return (
        ";".join(p[0] for p in partials),
        "; ".join(f"{{p[0]}}={{p[1]}}" for p in partials),
    )


def evaluate_complete_atomic_boolean(val, cond: dict) -> bool:
    col_name = cond["column_name"]
    spec = COLUMN_SPECS[col_name]
    mcodes = spec["missing_codes"]
    eff = spec["effective_data_type"]
    op = cond["operator"]
    threshold = cond["value"]

    if op == "is_null":
        return False
    if op == "not_null":
        return True

    if eff == "date":
        cat, norm_raw, iso_d = classify_clinical_date(val, mcodes)
        if cat != "VALID_DATE" or iso_d is None:
            raise ValueError(f"INVALID_DATE_LITERAL on {{col_name}}: {{norm_raw!r}}")
        return compare_closed_operator(iso_d, op, threshold)

    if eff == "numeric" or (eff == "ordinal" and op in RANGE_OPS):
        txt = format_cell_text(val).strip()
        fv = float(txt)
        if op == "between":
            return bool(float(threshold[0]) <= fv <= float(threshold[1]))
        if op == "in":
            return any(fv == float(item) for item in threshold)
        if op == "not_in":
            return all(fv != float(item) for item in threshold)
        return compare_closed_operator(fv, op, float(threshold))

    norm_txt = format_cell_text(val).strip()
    if op in ("in", "not_in"):
        targets = {{str(x).strip() for x in threshold}}
        in_targets = norm_txt in targets
        return in_targets if op == "in" else (not in_targets)
    t_str = str(threshold).strip()
    return (norm_txt == t_str) if op == "eq" else (norm_txt != t_str)


def evaluate_tier3_step_boolean(row_cells: dict, step: dict, adjudicated_pass_cols: set) -> bool:
    pass_bool = step["criterion_type"] == "inclusion"
    outcomes = []
    for cond in step["conditions"]:
        c_name = cond["column_name"]
        if c_name in adjudicated_pass_cols:
            outcomes.append(pass_bool)
        else:
            outcomes.append(evaluate_complete_atomic_boolean(row_cells[c_name], cond))
    if step["logic"] == "AND":
        return all(outcomes)
    return any(outcomes)


def verify_embedded_adjudications_up_front(subject_ids, col_lists) -> dict:
    subj_to_idx = {{sid: idx for idx, sid in enumerate(subject_ids)}}
    step_by_id = {{s["step_id"]: s for s in COHORT_STEPS}}
    adjudicated_cell_partials = {{}}

    for rec in MANUAL_DATE_ADJUDICATION_RECORDS:
        step_id = rec["step_id"]
        subj_id = rec["subject_id"]
        exp_col = rec["column_name"]
        exp_raw = rec["raw_date_value"]
        dec = rec["decision"]

        if dec not in ("pass_step", "exclude_at_step"):
            raise ValueError(f"INVALID_ADJUDICATION_DECISION: {{dec}}")
        if step_id not in step_by_id:
            raise ValueError(f"STALE_DATE_ADJUDICATION: unknown step_id={{step_id}}")
        if subj_id not in subj_to_idx:
            raise ValueError(
                f"STALE_DATE_ADJUDICATION: adjudicated subject '{{subj_id}}' missing from dataset"
            )

        row_idx = subj_to_idx[subj_id]
        row_cells = {{col: col_lists[col][row_idx] for col in COLUMN_SPECS}}
        partials, _ = inspect_step_tiers(row_cells, step_by_id[step_id])
        if not partials:
            actual_preview = (
                format_cell_text(col_lists[exp_col][row_idx]).strip()
                if exp_col in col_lists
                else "<unknown>"
            )
            raise ValueError(
                f"UNRESOLVED_PARTIAL_DATE_ADJUDICATION: source value changed for "
                f"step={{step_id}}, subject={{subj_id}}, column={{exp_col}} "
                f"(expected partial date {{exp_raw!r}}, got {{actual_preview!r}})"
            )
        live_col, live_raw = format_partial_target(partials)
        if (exp_col and live_col != exp_col) or live_raw != exp_raw:
            raise ValueError(
                f"UNRESOLVED_PARTIAL_DATE_ADJUDICATION: source value changed for "
                f"step={{step_id}}, subject={{subj_id}}, column={{live_col}} "
                f"(expected {{exp_raw!r}}, got {{live_raw!r}})"
            )
        for p_col, p_raw in partials:
            adjudicated_cell_partials[(p_col, subj_id)] = p_raw

    # Validate every confirm-time upstream-excluded partial-date record against live source cells
    for (u_col, u_subj), exp_u_raw in UPSTREAM_EXCLUDED_PARTIAL_DATES.items():
        if u_col not in col_lists or u_col not in COLUMN_SPECS:
            raise KeyError(f"UNKNOWN_COLUMN: {{u_col}}")
        if u_subj not in subj_to_idx:
            raise ValueError(
                f"UNADJUDICATED_PARTIAL_DATE_IN_SOURCE: upstream-excluded subject '{{u_subj}}' "
                f"missing from dataset"
            )
        u_idx = subj_to_idx[u_subj]
        u_mcodes = COLUMN_SPECS[u_col]["missing_codes"]
        u_cat, u_norm_raw, _ = classify_clinical_date(col_lists[u_col][u_idx], u_mcodes)
        if u_cat != "PARTIAL_DATE" or u_norm_raw != exp_u_raw:
            raise ValueError(
                f"UNADJUDICATED_PARTIAL_DATE_IN_SOURCE: source value changed on upstream-excluded "
                f"row for column={{u_col}}, subject={{u_subj}} "
                f"(expected {{exp_u_raw!r}}, got {{u_norm_raw!r}})"
            )

    # Full-source pre-filter scan across ALL N0 rows of ALL referenced date & numeric columns
    n_total = len(subject_ids)
    for col_name, spec in COLUMN_SPECS.items():
        if col_name == SUBJECT_KEY:
            continue
        eff = spec["effective_data_type"]
        mcodes = spec["missing_codes"]
        cells = col_lists[col_name]

        if eff == "date":
            for r_idx in range(n_total):
                cell_val = cells[r_idx]
                sid = subject_ids[r_idx]
                cat, norm_raw, _ = classify_clinical_date(cell_val, mcodes)
                if cat == "INVALID_DATE":
                    raise ValueError(
                        f"INVALID_DATE_LITERAL on {{col_name}} for subject={{sid}}: {{norm_raw!r}}"
                    )
                if cat == "PARTIAL_DATE":
                    adj_match = adjudicated_cell_partials.get((col_name, sid)) == norm_raw
                    upstream_match = UPSTREAM_EXCLUDED_PARTIAL_DATES.get((col_name, sid)) == norm_raw
                    if not (adj_match or upstream_match):
                        raise ValueError(
                            f"UNADJUDICATED_PARTIAL_DATE_IN_SOURCE: unadjudicated partial date "
                            f"{{norm_raw!r}} found in column={{col_name}} for subject={{sid}}"
                        )
        elif eff == "numeric" or (eff == "ordinal" and col_name in RANGE_CHECKED_ORDINAL_COLUMNS):
            for r_idx in range(n_total):
                cell_val = cells[r_idx]
                if is_cell_missing(cell_val, mcodes):
                    continue
                txt = format_cell_text(cell_val).strip()
                if not txt or txt.lower() in NON_NUMERIC_TOKENS or isinstance(cell_val, bool):
                    raise ValueError(f"TYPE_MISMATCH on numeric column {{col_name}}: {{cell_val!r}}")
                fv = float(txt)
                if not math.isfinite(fv):
                    raise ValueError(f"TYPE_MISMATCH non-finite value on {{col_name}}")

    return adjudicated_cell_partials


def transform(df: pd.DataFrame) -> pd.DataFrame:
    if SUBJECT_KEY not in df.columns:
        raise KeyError(f"MISSING_SUBJECT_KEY: {{SUBJECT_KEY}}")

    subj_mcodes = COLUMN_SPECS[SUBJECT_KEY]["missing_codes"]
    raw_subjects = df[SUBJECT_KEY].tolist()
    subject_ids = []
    seen_subjects = set()
    for raw_s in raw_subjects:
        if is_cell_missing(raw_s, subj_mcodes):
            raise ValueError(f"MISSING_SUBJECT_KEY_VALUES in {{SUBJECT_KEY}}")
        lex_s = format_cell_text(raw_s).strip()
        if not lex_s:
            raise ValueError(f"MISSING_SUBJECT_KEY_VALUES in {{SUBJECT_KEY}}")
        if lex_s in seen_subjects:
            raise ValueError(f"DUPLICATE_SUBJECT_KEY: {{lex_s}}")
        seen_subjects.add(lex_s)
        subject_ids.append(lex_s)

    col_lists = {{col: df[col].tolist() for col in COLUMN_SPECS if col in df.columns}}
    for req_col in COLUMN_SPECS:
        if req_col not in col_lists:
            raise KeyError(f"UNKNOWN_COLUMN: {{req_col}}")

    # P1-3: Validate every embedded manual date adjudication record against live source cells up-front!
    verify_embedded_adjudications_up_front(subject_ids, col_lists)

    n_rows = len(subject_ids)
    surviving = list(range(n_rows))

    for step in COHORT_STEPS:
        step_id = step["step_id"]
        is_inc = step["criterion_type"] == "inclusion"
        next_surviving = []

        for idx in surviving:
            row_cells = {{col: col_lists[col][idx] for col in COLUMN_SPECS}}
            partials, has_missing = inspect_step_tiers(row_cells, step)
            adjudicated_pass_cols = set()

            # Tier 1: PARTIAL_DATE precedence
            if partials:
                subj_id = subject_ids[idx]
                live_col, raw_dt = format_partial_target(partials)
                key = (step_id, subj_id, raw_dt)
                if key not in MANUAL_DATE_ADJUDICATIONS:
                    raise ValueError(
                        f"UNADJUDICATED_PARTIAL_DATE_IN_SOURCE / UNRESOLVED_PARTIAL_DATE_ADJUDICATION: "
                        f"step={{step_id}}, subject={{subj_id}}, column={{live_col}}, raw_date={{raw_dt!r}}"
                    )
                decision = MANUAL_DATE_ADJUDICATIONS[key]
                if decision == "exclude_at_step":
                    continue
                if decision != "pass_step":
                    raise ValueError(f"INVALID_ADJUDICATION_DECISION: {{decision}}")
                adjudicated_pass_cols = {{p[0] for p in partials}}

            # Tier 2: MISSING precedence
            if has_missing:
                continue

            # Tier 3: Deterministic BOOLEAN_RULE
            pred_true = evaluate_tier3_step_boolean(row_cells, step, adjudicated_pass_cols)
            if (is_inc and pred_true) or ((not is_inc) and (not pred_true)):
                next_surviving.append(idx)

        surviving = next_surviving

    keep_set = set(surviving)
    mask = [i in keep_set for i in range(n_rows)]
    return df.loc[mask].copy().reset_index(drop=True)
'''
        is_safe, safety_err = ScriptExecutor().validate_safety(script_code)
        if not is_safe:
            raise RuntimeError(f"Generated cohort script failed static safety check: {safety_err}")
        return script_code
