"""
Deterministic single-pass clinical codebook profiling, atomic validation, CSV/JSON import-export,
and Q2 dual-end `sample_values` redaction service (`qitong/ICDE#17` S2).
"""

from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime
from decimal import Decimal
import io
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

from fastapi import HTTPException
from fastapi.responses import JSONResponse
import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from app.config import DATASET_JSON_EXTENSIONS, DATASET_JSON_TYPES, MAX_SAMPLE_VALUES
from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.dataset_variable import (
    CLINICAL_GOVERNANCE_NOTICE,
    CategoryFrequency,
    DatasetVariableProfileResponse,
    DatasetVariableUpdateItem,
    DatasetVariablesListResponse,
    NumericQuantiles,
    TabularFileOption,
    VALID_CLINICAL_ROLES,
    VALID_DATA_TYPES,
)
from app.services.file_parser import (
    FileParser,
    _detect_csv_file_encoding,
    _detect_csv_leading_zero_columns,
)
from app.services.governance_audit_service import append_event, digest_structured

LEGACY_LABEL_MAX_LENGTH = 255
DATASET_JSON_LABEL_MAX_LENGTH = 4096

STANDARD_NA_STRINGS = ["", "NaN", "nan", "NAN", "null", "NULL"]
NON_NUMERIC_STRING_LITERALS = {
    "true",
    "false",
    "nan",
    "inf",
    "-inf",
    "+inf",
    "infinity",
    "-infinity",
    "+infinity",
}

CSV_EXPORT_HEADERS = [
    "column_name",
    "column_order",
    "inferred_data_type",
    "effective_data_type",
    "is_type_overridden",
    "label",
    "unit",
    "clinical_role",
    "value_labels",
    "missing_codes",
    "description",
    "total_count",
    "non_null_count",
    "missing_count",
    "null_missing_count",
    "sentinel_missing_count",
    "missing_rate",
    "unique_count",
]

CSV_FORMULA_TRIGGERS = ("=", "+", "-", "@")
CSV_RAW_HAZARD_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def _is_csv_formula_hazard(value: str) -> bool:
    """Return True if `value` starts with a spreadsheet formula trigger (directly or after leading whitespace)."""
    if not value:
        return False
    return value[0] in CSV_RAW_HAZARD_PREFIXES or value.lstrip(" \t\r\n").startswith(
        CSV_FORMULA_TRIGGERS
    )


def _escape_csv_cell(value: str) -> str:
    """
    Bijective spreadsheet-safe CSV cell encoder (CWE-1236):
    Prefixes hazardous formula-trigger strings and leading-apostrophe strings with `'`.
    """
    if not value:
        return value
    if value.startswith("'") or _is_csv_formula_hazard(value):
        return "'" + value
    return value


def _unescape_csv_cell(value: str) -> str:
    """Exact inverse of `_escape_csv_cell` while leaving hand-authored non-escaped strings intact."""
    if value.startswith("'") and (
        value[1:].startswith("'") or _is_csv_formula_hazard(value[1:])
    ):
        return value[1:]
    return value


class CodebookValidationError(Exception):
    """Structured `HTTP 422` validation exception guaranteeing all-or-nothing atomic rollback."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra: Dict[str, Any] = dict(extra or {})

    def to_json_response(self) -> JSONResponse:
        detail_obj: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            **self.extra,
        }
        body: Dict[str, Any] = {
            "code": self.code,
            **self.extra,
            "detail": detail_obj,
        }
        return JSONResponse(status_code=422, content=body)


class CodebookService:
    """Service managing `DatasetVariable` clinical overlays, deterministic profiles, and Q2 redaction."""

    TABULAR_FILE_TYPES = {"csv", "xlsx", "xls", "sas7bdat", "xpt", "parquet"} | DATASET_JSON_TYPES

    @staticmethod
    def map_inferred_type(raw_type: Optional[str]) -> str:
        """Map `FileParser` inferred type cleanly into closed S2 `VALID_DATA_TYPES`."""
        norm = (raw_type or "").strip().lower()
        if norm == "numeric":
            return "numeric"
        if norm in ("categorical", "boolean"):
            return "categorical"
        if norm in ("date", "datetime"):
            return "date"
        if norm == "ordinal":
            return "ordinal"
        if norm == "identifier":
            return "identifier"
        return "text"

    @classmethod
    def list_tabular_files(cls, db: Session, dataset: Dataset) -> List[DatasetFile]:
        """Return tabular `DatasetFile` rows for `dataset` in deterministic order."""
        files = (
            db.query(DatasetFile)
            .filter(DatasetFile.dataset_id == dataset.id)
            .order_by(DatasetFile.created_at.asc(), DatasetFile.id.asc())
            .all()
        )
        return [
            f
            for f in files
            if (f.file_type or "").strip().lower().lstrip(".") in cls.TABULAR_FILE_TYPES
        ]

    @classmethod
    def canonical_tabular_files(cls, db: Session, dataset: Dataset) -> List[DatasetFile]:
        """
        Return tabular `DatasetFile` rows in canonical priority order:
        parsed tabular files first (ordered by `created_at.asc(), id.asc()`), followed by
        remaining tabular files in the same deterministic creation order.
        """
        tabular_files = cls.list_tabular_files(db, dataset)
        return sorted(
            tabular_files,
            key=lambda f: (0 if f.parse_status == "parsed" else 1),
        )

    @classmethod
    def resolve_target_file(
        cls,
        db: Session,
        dataset: Dataset,
        file_id: Optional[str] = None,
    ) -> Tuple[DatasetFile, List[DatasetFile]]:
        """Resolve requested `file_id` (verifying ownership) or primary parsed tabular file."""
        tabular_files = cls.list_tabular_files(db, dataset)

        if file_id and file_id.strip():
            requested_id = file_id.strip()
            ds_file = (
                db.query(DatasetFile)
                .filter(
                    DatasetFile.id == requested_id,
                    DatasetFile.dataset_id == dataset.id,
                )
                .first()
            )
            if not ds_file:
                raise HTTPException(status_code=404, detail="Dataset file not found")
            if (ds_file.file_type or "").strip().lower().lstrip(".") not in cls.TABULAR_FILE_TYPES:
                raise CodebookValidationError(
                    code="UNSUPPORTED_TABULAR_FILE",
                    message=f"UNSUPPORTED_TABULAR_FILE: File '{ds_file.original_name}' is not a supported tabular dataset file",
                )
            return ds_file, tabular_files

        canonical_files = cls.canonical_tabular_files(db, dataset)
        if not canonical_files:
            raise HTTPException(status_code=404, detail="No tabular file found in dataset")

        return canonical_files[0], tabular_files

    @staticmethod
    def read_tabular_for_profiling(file_path: Path) -> pd.DataFrame:
        """
        Read CSV / Excel read-only while treating ONLY `NaN / null / ""` as standard missing.
        Never heuristically converts `"NA"`, `"UNK"`, `"999"`, `"-99"`, or `"None"` to NaN!
        Fails closed with structured `CodebookValidationError` (`HTTP 422`) on non-UTF8 or malformed CSV/Excel.
        """
        if not file_path.exists():
            raise HTTPException(status_code=404, detail="Dataset file not found on disk")

        suffix = file_path.suffix.lower()
        if suffix == ".csv":
            try:
                enc = _detect_csv_file_encoding(file_path)
            except UnicodeDecodeError as exc:
                raise CodebookValidationError(
                    code="INVALID_CSV_ENCODING",
                    message="INVALID_CSV_ENCODING: Tabular CSV file encoding is invalid or unsupported.",
                ) from exc
            except (ValueError, OSError) as exc:
                raise CodebookValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Tabular CSV file is malformed or unreadable.",
                ) from exc

            try:
                dtype_map = _detect_csv_leading_zero_columns(
                    file_path,
                    encoding=enc,
                )
                return pd.read_csv(
                    file_path,
                    encoding=enc,
                    dtype=dtype_map,
                    keep_default_na=False,
                    na_values=STANDARD_NA_STRINGS,
                )
            except UnicodeDecodeError as exc:
                raise CodebookValidationError(
                    code="INVALID_CSV_ENCODING",
                    message="INVALID_CSV_ENCODING: Tabular CSV file encoding is invalid or unsupported.",
                ) from exc
            except (pd.errors.ParserError, pd.errors.EmptyDataError, csv.Error, ValueError, OSError) as exc:
                raise CodebookValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Tabular CSV file is malformed or unreadable.",
                ) from exc

        if suffix == ".xlsx":
            try:
                return pd.read_excel(
                    file_path,
                    sheet_name=0,
                    engine="openpyxl",
                    keep_default_na=False,
                    na_values=STANDARD_NA_STRINGS,
                )
            except Exception as exc:
                raise CodebookValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Tabular Excel file is malformed or unreadable.",
                ) from exc

        if suffix == ".xls":
            try:
                return pd.read_excel(
                    file_path,
                    sheet_name=0,
                    engine="xlrd",
                    keep_default_na=False,
                    na_values=STANDARD_NA_STRINGS,
                )
            except Exception as exc:
                raise CodebookValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message="MALFORMED_TABULAR_FILE: Tabular Excel file is malformed or unreadable.",
                ) from exc

        if suffix in {".sas7bdat", ".xpt", ".parquet"} | DATASET_JSON_EXTENSIONS:
            try:
                df, _ = FileParser.read_file_with_labels(file_path)
                return df
            except Exception as exc:
                raise CodebookValidationError(
                    code="MALFORMED_TABULAR_FILE",
                    message=f"MALFORMED_TABULAR_FILE: Tabular {suffix} file is malformed or unreadable.",
                ) from exc

        raise HTTPException(status_code=400, detail=f"Unsupported tabular file type: {suffix}")

    @staticmethod
    def _intrinsic_label(raw_label: Any, file_type: str) -> Optional[str]:
        if not isinstance(raw_label, str) or not raw_label.strip():
            return None
        if file_type in DATASET_JSON_TYPES:
            return raw_label
        return raw_label.strip()[:LEGACY_LABEL_MAX_LENGTH]

    @classmethod
    def extract_intrinsic_labels(cls, ds_file: DatasetFile) -> Dict[str, Optional[str]]:
        """Extract intrinsic CDISC variable labels stored in `ds_file.column_info` JSON."""
        labels: Dict[str, Optional[str]] = {}
        if ds_file.column_info:
            try:
                parsed = json.loads(ds_file.column_info)
                if isinstance(parsed, list):
                    for entry in parsed:
                        if isinstance(entry, dict) and entry.get("name"):
                            label = cls._intrinsic_label(entry.get("label"), ds_file.file_type)
                            if label is not None:
                                labels[str(entry["name"])] = label
            except json.JSONDecodeError:
                pass
        return labels

    @classmethod
    def seed_extracted_variable_labels(
        cls,
        db: Session,
        *,
        dataset: Dataset,
        ds_file: DatasetFile,
        columns: List[Any],
        column_labels: Optional[Dict[str, Optional[str]]] = None,
    ) -> None:
        """
        Idempotently persist non-empty CDISC variable labels extracted on upload/reparse into
        `#17` `DatasetVariable` rows without overwriting any researcher-authored manual labels.
        """
        labels_map = dict(column_labels or {})
        existing_rows = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )
        existing_by_col: Dict[str, DatasetVariable] = {r.column_name: r for r in existing_rows}

        for idx, col in enumerate(columns):
            col_name = str(getattr(col, "name", "") or "")
            if not col_name:
                continue
            raw_lbl = labels_map.get(col_name) or getattr(col, "label", None)
            clean_lbl = cls._intrinsic_label(raw_lbl, ds_file.file_type)
            if not clean_lbl:
                continue

            inf_type = cls.map_inferred_type(getattr(col, "data_type", None))
            existing = existing_by_col.get(col_name)
            if existing is None:
                db.add(
                    DatasetVariable(
                        dataset_id=dataset.id,
                        file_id=ds_file.id,
                        column_name=col_name,
                        column_order=idx,
                        inferred_data_type=inf_type,
                        effective_data_type=inf_type,
                        is_type_overridden=False,
                        label=clean_lbl,
                        clinical_role="general",
                    )
                )
            elif not (existing.label and existing.label.strip()):
                existing.label = clean_lbl
                existing.column_order = idx

    @classmethod
    def extract_inferred_types(
        cls,
        file_path: Path,
        ds_file: DatasetFile,
        df: pd.DataFrame,
    ) -> Dict[str, str]:
        """Resolve `inferred_data_type` per column consistently with `FileParser.parse_file`."""
        stored_map: Dict[str, str] = {}
        if ds_file.column_info:
            try:
                parsed_info = json.loads(ds_file.column_info)
                if isinstance(parsed_info, list):
                    for entry in parsed_info:
                        if isinstance(entry, dict) and "name" in entry:
                            stored_map[str(entry["name"])] = cls.map_inferred_type(
                                entry.get("data_type")
                            )
            except json.JSONDecodeError:
                stored_map = {}

        inferred: Dict[str, str] = {}
        default_df: Optional[pd.DataFrame] = None
        for raw_col in df.columns:
            col_name = str(raw_col)
            if col_name in stored_map:
                inferred[col_name] = stored_map[col_name]
            else:
                if default_df is None:
                    try:
                        default_df = FileParser.read_file(file_path)
                    except Exception:
                        default_df = df
                series = default_df[raw_col] if raw_col in default_df.columns else df[raw_col]
                inferred[col_name] = cls.map_inferred_type(FileParser.infer_data_type(series))
        return inferred

    @staticmethod
    def _compile_sentinels(missing_codes: Optional[List[str]]) -> Tuple[Set[str], Set[str], List[float]]:
        exact_strings: Set[str] = set()
        stripped_strings: Set[str] = set()
        finite_numbers: List[float] = []

        for raw_code in missing_codes or []:
            if not isinstance(raw_code, str) or not raw_code.strip():
                continue
            exact_strings.add(raw_code)
            stripped = raw_code.strip()
            stripped_strings.add(stripped)
            if stripped.lower() not in NON_NUMERIC_STRING_LITERALS:
                try:
                    num = float(stripped)
                    if math.isfinite(num):
                        finite_numbers.append(num)
                except ValueError:
                    pass

        return exact_strings, stripped_strings, finite_numbers

    @staticmethod
    def _is_standard_null(val: Any) -> bool:
        if val is None:
            return True
        if isinstance(val, str):
            return val == ""
        try:
            res = pd.isna(val)
            if isinstance(res, (bool, np.bool_)):
                return bool(res)
        except Exception:
            return False
        return False

    @staticmethod
    def _is_sentinel_missing(
        val: Any,
        exact_strings: Set[str],
        stripped_strings: Set[str],
        finite_numbers: List[float],
    ) -> bool:
        if not exact_strings and not finite_numbers:
            return False

        # Booleans must NEVER match numeric sentinel 0 or 1
        if isinstance(val, (bool, np.bool_)):
            b_str = "True" if bool(val) else "False"
            return b_str in exact_strings or b_str in stripped_strings

        if isinstance(val, (int, float, np.integer, np.floating)):
            fv = float(val)
            if math.isfinite(fv) and any(fv == target for target in finite_numbers):
                return True
            return False

        if isinstance(val, str):
            if val in exact_strings or val.strip() in stripped_strings:
                return True
            if finite_numbers:
                s = val.strip()
                if s and s.lower() not in NON_NUMERIC_STRING_LITERALS:
                    try:
                        fv = float(s)
                        if math.isfinite(fv) and any(fv == target for target in finite_numbers):
                            return True
                    except ValueError:
                        pass
            return False

        s_val = str(val)
        return s_val in exact_strings or s_val.strip() in stripped_strings

    @staticmethod
    def normalize_cell_key(val: Any) -> str:
        """
        Normalize non-missing scalar cell value to canonical string key.
        Ensures integer-like floats (`0.0`, `1.0`) read from CSV columns containing NaNs
        map cleanly to `"0"`, `"1"` when matching `value_labels`!
        """
        if isinstance(val, (bool, np.bool_)):
            return "True" if bool(val) else "False"
        if isinstance(val, (int, np.integer)):
            return str(int(val))
        if isinstance(val, (float, np.floating)):
            fv = float(val)
            if math.isfinite(fv) and fv.is_integer():
                return str(int(fv))
            return str(fv)
        if isinstance(val, str):
            return val
        return str(val)

    @classmethod
    def _profile_column(
        cls,
        *,
        dataset_id: str,
        file_id: str,
        column_name: str,
        column_order: int,
        inferred_data_type: str,
        overlay: Optional[DatasetVariable],
        series: pd.Series,
        intrinsic_label: Optional[str] = None,
    ) -> DatasetVariableProfileResponse:
        effective_data_type = (
            overlay.effective_data_type if overlay is not None else inferred_data_type
        )
        is_type_overridden = effective_data_type != inferred_data_type
        label = (
            overlay.label
            if (overlay is not None and overlay.label is not None)
            else intrinsic_label
        )
        unit = overlay.unit if overlay is not None else None
        clinical_role = overlay.clinical_role if overlay is not None else "general"
        raw_vlabels = overlay.value_labels if overlay is not None else None
        value_labels: Optional[Dict[str, str]] = (
            dict(raw_vlabels) if isinstance(raw_vlabels, dict) and len(raw_vlabels) > 0 else None
        )
        raw_mcodes = overlay.missing_codes if overlay is not None else None
        missing_codes: List[str] = (
            [str(c) for c in raw_mcodes if isinstance(c, str) and c.strip()]
            if isinstance(raw_mcodes, list)
            else []
        )
        description = overlay.description if overlay is not None else None
        var_id = (
            overlay.id
            if overlay is not None
            else str(
                uuid.uuid5(
                    uuid.NAMESPACE_OID,
                    f"icde-var:{dataset_id}:{file_id}:{column_name}",
                )
            )
        )

        exact_s, stripped_s, finite_nums = cls._compile_sentinels(missing_codes)

        total_count = int(len(series))
        null_missing_count = 0
        sentinel_missing_count = 0
        valid_values: List[Any] = []

        for val in series.tolist():
            if cls._is_standard_null(val):
                null_missing_count += 1
            elif cls._is_sentinel_missing(val, exact_s, stripped_s, finite_nums):
                sentinel_missing_count += 1
            else:
                valid_values.append(val)

        missing_count = null_missing_count + sentinel_missing_count
        non_null_count = total_count - missing_count
        missing_rate = round(missing_count / total_count, 6) if total_count > 0 else 0.0

        normalized_keys = [cls.normalize_cell_key(v) for v in valid_values]
        unique_count = len(set(normalized_keys))

        unparseable_count = 0
        quantiles: Optional[NumericQuantiles] = None
        frequencies: Optional[List[CategoryFrequency]] = None
        other_count = 0

        if effective_data_type == "numeric":
            numeric_vals: List[float] = []
            for v in valid_values:
                if isinstance(v, (int, Decimal)) and not isinstance(v, bool):
                    v = str(v)
                if isinstance(v, (bool, np.bool_)):
                    unparseable_count += 1
                    continue
                if isinstance(v, (int, float, np.integer, np.floating)):
                    fv = float(v)
                    if math.isfinite(fv):
                        numeric_vals.append(fv)
                    else:
                        unparseable_count += 1
                    continue
                if isinstance(v, str):
                    s = v.strip()
                    if not s or s.lower() in NON_NUMERIC_STRING_LITERALS:
                        unparseable_count += 1
                        continue
                    try:
                        fv = float(s)
                        if math.isfinite(fv):
                            numeric_vals.append(fv)
                        else:
                            unparseable_count += 1
                    except ValueError:
                        unparseable_count += 1
                    continue
                unparseable_count += 1

            if numeric_vals:
                s_num = pd.Series(numeric_vals, dtype="float64")
                q = s_num.quantile([0.0, 0.25, 0.5, 0.75, 1.0])
                quantiles = NumericQuantiles(
                    min=round(float(q.loc[0.0]), 6),
                    p25=round(float(q.loc[0.25]), 6),
                    median=round(float(q.loc[0.5]), 6),
                    p75=round(float(q.loc[0.75]), 6),
                    max=round(float(q.loc[1.0]), 6),
                )

        elif effective_data_type in ("categorical", "ordinal"):
            counts = Counter(normalized_keys)
            declared_keys = list(value_labels.keys()) if value_labels else []
            declared_set = set(declared_keys)

            ordered_pairs: List[Tuple[str, int]] = []
            for dk in declared_keys:
                if dk in counts:
                    ordered_pairs.append((dk, counts[dk]))

            remaining_pairs = [
                (k, cnt) for k, cnt in counts.items() if k not in declared_set
            ]
            remaining_pairs.sort(key=lambda pair: (-pair[1], pair[0]))
            ordered_pairs.extend(remaining_pairs)

            top_pairs = ordered_pairs[:20]
            if len(ordered_pairs) > 20:
                other_count = sum(cnt for _, cnt in ordered_pairs[20:])

            frequencies = [
                CategoryFrequency(
                    value=k,
                    label=value_labels.get(k) if value_labels else None,
                    count=cnt,
                    rate=round(cnt / non_null_count, 6) if non_null_count > 0 else 0.0,
                    total_rate=round(cnt / total_count, 6) if total_count > 0 else 0.0,
                )
                for k, cnt in top_pairs
            ]

        return DatasetVariableProfileResponse(
            id=var_id,
            dataset_id=dataset_id,
            file_id=file_id,
            column_name=column_name,
            column_order=column_order,
            inferred_data_type=inferred_data_type,
            effective_data_type=effective_data_type,
            is_type_overridden=is_type_overridden,
            label=label,
            unit=unit,
            clinical_role=clinical_role,
            value_labels=value_labels,
            missing_codes=missing_codes,
            description=description,
            total_count=total_count,
            non_null_count=non_null_count,
            missing_count=missing_count,
            null_missing_count=null_missing_count,
            sentinel_missing_count=sentinel_missing_count,
            missing_rate=missing_rate,
            unique_count=unique_count,
            unparseable_count=unparseable_count,
            quantiles=quantiles,
            frequencies=frequencies,
            other_count=other_count,
        )

    @classmethod
    def get_variables_profile(
        cls,
        db: Session,
        dataset: Dataset,
        file_id: Optional[str] = None,
    ) -> DatasetVariablesListResponse:
        """Load read-only tabular file, merge `DatasetVariable` overlays, and return deterministic profiles."""
        ds_file, tabular_files = cls.resolve_target_file(db, dataset, file_id=file_id)
        guard = WorkspaceGuard(db)
        raw_snapshot = (
            guard.snapshot_raw_files([dataset.id])
            if dataset.type == DatasetType.RAW
            else None
        )

        file_path = Path(ds_file.file_path)
        df = cls.read_tabular_for_profiling(file_path)
        inferred_map = cls.extract_inferred_types(file_path, ds_file, df)
        intrinsic_labels = cls.extract_intrinsic_labels(ds_file)

        overlays = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )
        overlay_by_col: Dict[str, DatasetVariable] = {ov.column_name: ov for ov in overlays}

        profiles: List[DatasetVariableProfileResponse] = []
        for idx, raw_col in enumerate(df.columns):
            col_name = str(raw_col)
            inferred_type = inferred_map.get(col_name, "text")
            profiles.append(
                cls._profile_column(
                    dataset_id=dataset.id,
                    file_id=ds_file.id,
                    column_name=col_name,
                    column_order=idx,
                    inferred_data_type=inferred_type,
                    overlay=overlay_by_col.get(col_name),
                    series=df[raw_col],
                    intrinsic_label=intrinsic_labels.get(col_name),
                )
            )

        if raw_snapshot is not None:
            guard.verify_raw_files_unchanged(raw_snapshot)

        available_options = [
            TabularFileOption(
                id=f.id,
                file_name=f.file_name,
                original_name=f.original_name or f.file_name,
                file_type=f.file_type,
                row_count=f.row_count,
                column_count=f.column_count,
            )
            for f in tabular_files
        ]

        return DatasetVariablesListResponse(
            dataset_id=dataset.id,
            dataset_name=dataset.name,
            project_id=dataset.project_id or "",
            file_id=ds_file.id,
            filename=ds_file.original_name or ds_file.file_name,
            row_count=int(len(df)),
            column_count=int(len(df.columns)),
            patient_id_column=dataset.patient_id_column,
            available_files=available_options,
            governance_notice=CLINICAL_GOVERNANCE_NOTICE,
            variables=profiles,
        )

    @staticmethod
    def _normalize_optional_string(
        raw_val: Any,
        *,
        field_name: str,
        column_name: str,
        max_len: Optional[int] = None,
    ) -> Optional[str]:
        if raw_val is None:
            return None
        if not isinstance(raw_val, str):
            raise CodebookValidationError(
                code="INVALID_CODEBOOK_VALUES",
                message=(
                    f"INVALID_CODEBOOK_VALUES: Field '{field_name}' on column '{column_name}' "
                    f"must be a string or null"
                ),
            )
        if not raw_val.strip():
            return None
        if max_len is not None and len(raw_val) > max_len:
            raise CodebookValidationError(
                code="INVALID_CODEBOOK_VALUES",
                message=(
                    f"INVALID_CODEBOOK_VALUES: Field '{field_name}' on column '{column_name}' "
                    f"exceeds maximum length {max_len}"
                ),
            )
        return raw_val

    @staticmethod
    def _validate_value_labels(raw_val: Any, *, column_name: str) -> Optional[Dict[str, str]]:
        if raw_val is None:
            return None
        if not isinstance(raw_val, dict):
            raise CodebookValidationError(
                code="INVALID_VALUE_LABELS",
                message=(
                    f"INVALID_VALUE_LABELS: value_labels on column '{column_name}' must be "
                    f"a JSON object mapping non-empty string codes to string labels"
                ),
            )
        normalized: Dict[str, str] = {}
        for k, v in raw_val.items():
            if not isinstance(k, str) or not k.strip():
                raise CodebookValidationError(
                    code="INVALID_VALUE_LABELS",
                    message=(
                        f"INVALID_VALUE_LABELS: value_labels on column '{column_name}' "
                        f"contains an empty or non-string code key"
                    ),
                )
            if not isinstance(v, str):
                raise CodebookValidationError(
                    code="INVALID_VALUE_LABELS",
                    message=(
                        f"INVALID_VALUE_LABELS: value_labels['{k}'] on column '{column_name}' "
                        f"must be a string"
                    ),
                )
            normalized[k.strip()] = v.strip()
        return normalized if normalized else None

    @staticmethod
    def _validate_missing_codes(raw_val: Any, *, column_name: str) -> List[str]:
        if raw_val is None:
            raise CodebookValidationError(
                code="INVALID_MISSING_CODES",
                message=(
                    f"INVALID_MISSING_CODES: missing_codes on column '{column_name}' must be "
                    f"a list of non-empty strings (use [] to clear)"
                ),
            )
        if not isinstance(raw_val, list):
            raise CodebookValidationError(
                code="INVALID_MISSING_CODES",
                message=(
                    f"INVALID_MISSING_CODES: missing_codes on column '{column_name}' must be a list of strings"
                ),
            )
        deduped: List[str] = []
        seen: Set[str] = set()
        for item in raw_val:
            if not isinstance(item, str) or not item.strip():
                raise CodebookValidationError(
                    code="INVALID_MISSING_CODES",
                    message=(
                        f"INVALID_MISSING_CODES: missing_codes on column '{column_name}' "
                        f"must contain non-empty, non-whitespace strings only"
                    ),
                )
            code_str = item.strip()
            if code_str not in seen:
                seen.add(code_str)
                deduped.append(code_str)
        return deduped

    @classmethod
    def _read_live_file_column_names(cls, ds_file: DatasetFile) -> Optional[Set[str]]:
        """
        Parse live column headers strictly from the physical tabular file on disk right now.
        NEVER falls back to cached `DatasetFile.column_info` metadata and NEVER returns an empty
        wildcard set — returns `None` if the physical file is missing, unreadable, malformed, or empty.
        """
        if not ds_file.file_path:
            return None
        fpath = Path(ds_file.file_path)
        if not fpath.exists() or not fpath.is_file():
            return None
        try:
            df = cls.read_tabular_for_profiling(fpath)
        except Exception:
            return None
        live_cols = {str(c) for c in df.columns if str(c)}
        return live_cols if live_cols else None

    @classmethod
    def _reconcile_dataset_patient_id_column(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        now: datetime,
    ) -> Optional[str]:
        """
        Deterministically reconcile `dataset.patient_id_column` across ALL live tabular files of `dataset`:
        - Scans tabular files in canonical `CodebookService` order (`canonical_tabular_files`).
        - Requires each candidate sibling file to exist and be readable on disk right now, with a non-empty
          live column list explicitly containing `pk_var.column_name` (stale/missing/unreadable files are skipped).
        - Sets `None` when zero live readable tabular files in `dataset` have a matching active `primary_key`.
        """
        ordered_files = cls.canonical_tabular_files(db, dataset)
        ordered_file_ids = [f.id for f in ordered_files]
        resolved_pk: Optional[str] = None

        if ordered_file_ids:
            pk_rows = (
                db.query(DatasetVariable)
                .filter(
                    DatasetVariable.dataset_id == dataset.id,
                    DatasetVariable.file_id.in_(ordered_file_ids),
                    DatasetVariable.clinical_role == "primary_key",
                )
                .order_by(
                    DatasetVariable.column_order.asc(),
                    DatasetVariable.column_name.asc(),
                )
                .all()
            )
            pk_by_file: Dict[str, List[DatasetVariable]] = {}
            for row in pk_rows:
                pk_by_file.setdefault(row.file_id, []).append(row)

            for ds_file in ordered_files:
                candidates = pk_by_file.get(ds_file.id)
                if not candidates:
                    continue
                live_cols = cls._read_live_file_column_names(ds_file)
                if not live_cols:
                    continue
                for cand in candidates:
                    if cand.column_name in live_cols:
                        resolved_pk = cand.column_name
                        break
                if resolved_pk is not None:
                    break

        if dataset.patient_id_column != resolved_pk:
            dataset.patient_id_column = resolved_pk
            dataset.updated_at = now
        return resolved_pk

    @classmethod
    def apply_batch_updates(
        cls,
        db: Session,
        dataset: Dataset,
        updates: List[DatasetVariableUpdateItem],
        *,
        file_id: Optional[str] = None,
    ) -> DatasetVariablesListResponse:
        """
        Validate EVERY update item all-or-nothing BEFORE mutating SQLite, enforce the
        single-column `primary_key` invariant, sync `dataset.patient_id_column`, and verify
        `RAW` file SHA-256 immutability.
        """
        ds_file, _ = cls.resolve_target_file(db, dataset, file_id=file_id)
        guard = WorkspaceGuard(db)
        raw_snapshot = (
            guard.snapshot_raw_files([dataset.id])
            if dataset.type == DatasetType.RAW
            else None
        )

        if not updates:
            raise CodebookValidationError(
                code="EMPTY_VARIABLE_UPDATES",
                message="EMPTY_VARIABLE_UPDATES: At least one variable update item is required",
            )

        file_path = Path(ds_file.file_path)
        df = cls.read_tabular_for_profiling(file_path)
        actual_columns = [str(c) for c in df.columns]
        actual_col_order = {col: idx for idx, col in enumerate(actual_columns)}
        inferred_map = cls.extract_inferred_types(file_path, ds_file, df)

        # 1. Check column_name types, duplicates, and unknown columns across the ENTIRE batch
        seen_req_cols: Set[str] = set()
        duplicate_cols: List[str] = []
        unknown_cols: List[str] = []

        for item in updates:
            if not isinstance(item.column_name, str) or not item.column_name.strip():
                raise CodebookValidationError(
                    code="INVALID_COLUMN_NAME",
                    message="INVALID_COLUMN_NAME: Every variable item must specify a non-empty string column_name",
                )
            col_name = item.column_name
            if col_name in seen_req_cols:
                if col_name not in duplicate_cols:
                    duplicate_cols.append(col_name)
            seen_req_cols.add(col_name)

            if col_name not in actual_col_order and col_name not in unknown_cols:
                unknown_cols.append(col_name)

        if duplicate_cols:
            raise CodebookValidationError(
                code="DUPLICATE_COLUMN_NAMES",
                message=f"DUPLICATE_COLUMN_NAMES: Duplicate column_name entries in batch: {', '.join(duplicate_cols)}",
                extra={"duplicate_columns": duplicate_cols},
            )

        if unknown_cols:
            raise CodebookValidationError(
                code="UNKNOWN_COLUMNS",
                message=(
                    f"UNKNOWN_COLUMNS: Columns do not exist in tabular file "
                    f"'{ds_file.original_name or ds_file.file_name}': {', '.join(unknown_cols)}"
                ),
                extra={"unknown_columns": unknown_cols},
            )

        existing_rows = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )
        existing_by_col: Dict[str, DatasetVariable] = {r.column_name: r for r in existing_rows}

        # 2. Validate enums, value_labels, and missing_codes in memory (ZERO DB mutations yet!)
        staged_changes: Dict[str, Dict[str, Any]] = {}
        is_dataset_json = ds_file.file_type in DATASET_JSON_TYPES
        label_max_length = DATASET_JSON_LABEL_MAX_LENGTH if is_dataset_json else LEGACY_LABEL_MAX_LENGTH
        for item in updates:
            col_name = item.column_name
            fields_set = item.model_fields_set
            prev = existing_by_col.get(col_name)
            inferred_type = inferred_map.get(col_name, "text")

            next_effective = prev.effective_data_type if prev is not None else inferred_type
            if "effective_data_type" in fields_set and item.effective_data_type is not None:
                if (
                    not isinstance(item.effective_data_type, str)
                    or item.effective_data_type not in VALID_DATA_TYPES
                ):
                    raise CodebookValidationError(
                        code="INVALID_DATA_TYPE",
                        message=(
                            f"INVALID_DATA_TYPE: Unsupported effective_data_type "
                            f"'{item.effective_data_type}' for column '{col_name}'. "
                            f"Allowed: {', '.join(VALID_DATA_TYPES)}"
                        ),
                    )
                next_effective = item.effective_data_type

            next_role = prev.clinical_role if prev is not None else "general"
            if "clinical_role" in fields_set and item.clinical_role is not None:
                if (
                    not isinstance(item.clinical_role, str)
                    or item.clinical_role not in VALID_CLINICAL_ROLES
                ):
                    raise CodebookValidationError(
                        code="INVALID_CLINICAL_ROLE",
                        message=(
                            f"INVALID_CLINICAL_ROLE: Unsupported clinical_role "
                            f"'{item.clinical_role}' for column '{col_name}'. "
                            f"Allowed: {', '.join(VALID_CLINICAL_ROLES)}"
                        ),
                    )
                next_role = item.clinical_role

            next_label = prev.label if prev is not None else None
            # Keep imported labels when an older client echoes them in a full-row update.
            if "label" in fields_set and (not is_dataset_json or item.label != next_label):
                next_label = cls._normalize_optional_string(
                    item.label,
                    field_name="label",
                    column_name=col_name,
                    max_len=label_max_length,
                )

            next_unit = prev.unit if prev is not None else None
            if "unit" in fields_set:
                next_unit = cls._normalize_optional_string(
                    item.unit,
                    field_name="unit",
                    column_name=col_name,
                    max_len=64,
                )

            next_description = prev.description if prev is not None else None
            if "description" in fields_set:
                next_description = cls._normalize_optional_string(
                    item.description,
                    field_name="description",
                    column_name=col_name,
                )

            next_value_labels = (
                dict(prev.value_labels)
                if (prev is not None and isinstance(prev.value_labels, dict) and prev.value_labels)
                else None
            )
            if "value_labels" in fields_set:
                next_value_labels = cls._validate_value_labels(
                    item.value_labels,
                    column_name=col_name,
                )

            next_missing_codes = (
                list(prev.missing_codes)
                if (prev is not None and isinstance(prev.missing_codes, list))
                else []
            )
            if "missing_codes" in fields_set:
                next_missing_codes = cls._validate_missing_codes(
                    item.missing_codes,
                    column_name=col_name,
                )

            staged_changes[col_name] = {
                "column_order": actual_col_order[col_name],
                "inferred_data_type": inferred_type,
                "effective_data_type": next_effective,
                "is_type_overridden": next_effective != inferred_type,
                "label": next_label,
                "unit": next_unit,
                "clinical_role": next_role,
                "value_labels": next_value_labels,
                "missing_codes": next_missing_codes,
                "description": next_description,
            }

        # 3. Validate Single-Column Primary Key Invariant across ALL columns in the target file
        resulting_pk_columns: List[str] = []
        for col_name in actual_columns:
            if col_name in staged_changes:
                final_role = staged_changes[col_name]["clinical_role"]
            else:
                prev_row = existing_by_col.get(col_name)
                final_role = prev_row.clinical_role if prev_row is not None else "general"

            if final_role == "primary_key":
                resulting_pk_columns.append(col_name)

        if len(resulting_pk_columns) > 1:
            raise CodebookValidationError(
                code="MULTIPLE_PRIMARY_KEYS_NOT_SUPPORTED",
                message=(
                    f"MULTIPLE_PRIMARY_KEYS_NOT_SUPPORTED: At most one column per file may have "
                    f"clinical_role='primary_key' (got: {', '.join(resulting_pk_columns)})"
                ),
                extra={"primary_key_columns": resulting_pk_columns},
            )

        # 4. All checks passed -> apply transaction atomically and reconcile dataset.patient_id_column
        now = datetime.utcnow()
        try:
            for col_name, attrs in staged_changes.items():
                row = existing_by_col.get(col_name)
                if row is None:
                    row = DatasetVariable(
                        dataset_id=dataset.id,
                        file_id=ds_file.id,
                        column_name=col_name,
                        **attrs,
                    )
                    db.add(row)
                else:
                    for k, v in attrs.items():
                        setattr(row, k, v)
                    row.updated_at = now

            db.flush()
            cls._reconcile_dataset_patient_id_column(db, dataset, now=now)

            if raw_snapshot is not None:
                guard.verify_raw_files_unchanged(raw_snapshot)

            if dataset.project_id:
                append_event(db, project_id=dataset.project_id, event_type="codebook_updated",
                             asset_id=dataset.id, asset_sha256=digest_structured(staged_changes))
            db.commit()
        except Exception:
            db.rollback()
            raise

        db.refresh(dataset)
        return cls.get_variables_profile(db, dataset, file_id=ds_file.id)

    @classmethod
    def reset_variables(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        column_names: Optional[List[str]] = None,
        reset_type_only: bool = False,
        file_id: Optional[str] = None,
    ) -> DatasetVariablesListResponse:
        """Reset specified `column_names` (or all columns) back to `inferred_data_type`."""
        ds_file, _ = cls.resolve_target_file(db, dataset, file_id=file_id)
        guard = WorkspaceGuard(db)
        raw_snapshot = (
            guard.snapshot_raw_files([dataset.id])
            if dataset.type == DatasetType.RAW
            else None
        )

        file_path = Path(ds_file.file_path)
        df = cls.read_tabular_for_profiling(file_path)
        actual_columns = [str(c) for c in df.columns]
        actual_col_set = set(actual_columns)
        inferred_map = cls.extract_inferred_types(file_path, ds_file, df)

        if column_names is not None:
            if len(column_names) == 0:
                raise CodebookValidationError(
                    code="EMPTY_VARIABLE_UPDATES",
                    message="EMPTY_VARIABLE_UPDATES: column_names cannot be an empty list when provided",
                )
            unknown_cols = [c for c in column_names if c not in actual_col_set]
            if unknown_cols:
                raise CodebookValidationError(
                    code="UNKNOWN_COLUMNS",
                    message=f"UNKNOWN_COLUMNS: Unknown columns in reset request: {', '.join(unknown_cols)}",
                    extra={"unknown_columns": unknown_cols},
                )
            target_cols = set(column_names)
        else:
            target_cols = set(actual_columns)

        existing_rows = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )

        now = datetime.utcnow()
        try:
            for row in existing_rows:
                if row.column_name not in target_cols:
                    continue
                inf_type = inferred_map.get(row.column_name, row.inferred_data_type)
                if reset_type_only:
                    row.inferred_data_type = inf_type
                    row.effective_data_type = inf_type
                    row.is_type_overridden = False
                    row.updated_at = now
                else:
                    db.delete(row)

            db.flush()
            cls._reconcile_dataset_patient_id_column(db, dataset, now=now)

            if raw_snapshot is not None:
                guard.verify_raw_files_unchanged(raw_snapshot)

            if dataset.project_id:
                append_event(db, project_id=dataset.project_id, event_type="codebook_updated",
                             asset_id=dataset.id, asset_sha256=digest_structured({
                                 "reset_columns": sorted(target_cols), "type_only": reset_type_only,
                             }))
            db.commit()
        except Exception:
            db.rollback()
            raise

        db.refresh(dataset)
        return cls.get_variables_profile(db, dataset, file_id=ds_file.id)

    @classmethod
    def parse_import_payload(
        cls,
        raw_text: str,
        *,
        fmt: str,
    ) -> List[DatasetVariableUpdateItem]:
        """Parse imported JSON or CSV codebook text into `DatasetVariableUpdateItem` objects."""
        norm_fmt = fmt.strip().lower()
        if norm_fmt == "json":
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise CodebookValidationError(
                    code="INVALID_IMPORT_FORMAT",
                    message="INVALID_IMPORT_FORMAT: Malformed JSON codebook syntax.",
                ) from exc

            if isinstance(parsed, dict):
                raw_vars = parsed.get("variables")
            elif isinstance(parsed, list):
                raw_vars = parsed
            else:
                raw_vars = None

            if not isinstance(raw_vars, list):
                raise CodebookValidationError(
                    code="INVALID_IMPORT_FORMAT",
                    message=(
                        "INVALID_IMPORT_FORMAT: JSON codebook must be an array of variables "
                        "or an object containing a 'variables' array"
                    ),
                )

            items: List[DatasetVariableUpdateItem] = []
            allowed_fields = {
                "column_name",
                "effective_data_type",
                "label",
                "unit",
                "clinical_role",
                "value_labels",
                "missing_codes",
                "description",
            }
            for idx, entry in enumerate(raw_vars):
                if not isinstance(entry, dict):
                    raise CodebookValidationError(
                        code="INVALID_IMPORT_FORMAT",
                        message=f"INVALID_IMPORT_FORMAT: Entry #{idx + 1} in JSON codebook is not an object",
                    )
                item_kwargs = {k: entry[k] for k in allowed_fields if k in entry}
                if "column_name" not in item_kwargs:
                    raise CodebookValidationError(
                        code="INVALID_COLUMN_NAME",
                        message=f"INVALID_COLUMN_NAME: Entry #{idx + 1} is missing 'column_name'",
                    )
                items.append(DatasetVariableUpdateItem(**item_kwargs))
            return items

        if norm_fmt == "csv":
            if "\x00" in raw_text:
                raise CodebookValidationError(
                    code="INVALID_IMPORT_FORMAT",
                    message="INVALID_IMPORT_FORMAT: Binary NUL bytes are not permitted in CSV codebook",
                )
            try:
                reader = csv.DictReader(io.StringIO(raw_text))
                header_names = [_unescape_csv_cell(h or "").strip() for h in (reader.fieldnames or [])]
                if not header_names or "column_name" not in header_names:
                    raise CodebookValidationError(
                        code="INVALID_IMPORT_FORMAT",
                        message="INVALID_IMPORT_FORMAT: CSV codebook must include a 'column_name' header column",
                    )

                items = []
                for row_idx, raw_row in enumerate(reader, start=2):
                    if None in raw_row and raw_row[None]:
                        raise CodebookValidationError(
                            code="INVALID_IMPORT_FORMAT",
                            message=(
                                f"INVALID_IMPORT_FORMAT: CSV row {row_idx} contains unexpected extra columns"
                            ),
                        )
                    row = {
                        _unescape_csv_cell(k or "").strip(): v
                        for k, v in raw_row.items()
                        if k is not None
                    }
                    col_name = _unescape_csv_cell(row.get("column_name") or "")
                    if not col_name or not col_name.strip():
                        raise CodebookValidationError(
                            code="INVALID_COLUMN_NAME",
                            message=f"INVALID_COLUMN_NAME: CSV row {row_idx} has an empty 'column_name'",
                        )

                    kwargs: Dict[str, Any] = {"column_name": col_name}

                    if "effective_data_type" in row:
                        eff_val = _unescape_csv_cell(row["effective_data_type"] or "").strip()
                        if eff_val:
                            kwargs["effective_data_type"] = eff_val

                    if "clinical_role" in row:
                        role_val = _unescape_csv_cell(row["clinical_role"] or "").strip()
                        if role_val:
                            kwargs["clinical_role"] = role_val

                    if "label" in row:
                        lbl_val = _unescape_csv_cell(row["label"] or "")
                        kwargs["label"] = lbl_val if lbl_val.strip() else None

                    if "unit" in row:
                        unit_val = _unescape_csv_cell(row["unit"] or "")
                        kwargs["unit"] = unit_val if unit_val.strip() else None

                    if "description" in row:
                        desc_val = _unescape_csv_cell(row["description"] or "")
                        kwargs["description"] = desc_val if desc_val.strip() else None

                    if "value_labels" in row:
                        raw_vl = _unescape_csv_cell(row["value_labels"] or "").strip()
                        if not raw_vl:
                            kwargs["value_labels"] = None
                        elif raw_vl.startswith("{"):
                            try:
                                kwargs["value_labels"] = json.loads(raw_vl)
                            except json.JSONDecodeError as exc:
                                raise CodebookValidationError(
                                    code="INVALID_VALUE_LABELS",
                                    message=(
                                        f"INVALID_VALUE_LABELS: Malformed JSON value_labels "
                                        f"(CSV row {row_idx})."
                                    ),
                                ) from exc
                        else:
                            parsed_vl: Dict[str, str] = {}
                            for segment in raw_vl.split("|"):
                                seg = segment.strip()
                                if not seg:
                                    continue
                                if "=" not in seg:
                                    raise CodebookValidationError(
                                        code="INVALID_VALUE_LABELS",
                                        message=(
                                            f"INVALID_VALUE_LABELS: Malformed key=label pair in value_labels "
                                            f"(CSV row {row_idx})."
                                        ),
                                    )
                                k_part, v_part = seg.split("=", 1)
                                parsed_vl[k_part.strip()] = v_part.strip()
                            kwargs["value_labels"] = parsed_vl or None

                    if "missing_codes" in row:
                        raw_mc = _unescape_csv_cell(row["missing_codes"] or "").strip()
                        if not raw_mc:
                            kwargs["missing_codes"] = []
                        elif raw_mc.startswith("["):
                            try:
                                kwargs["missing_codes"] = json.loads(raw_mc)
                            except json.JSONDecodeError as exc:
                                raise CodebookValidationError(
                                    code="INVALID_MISSING_CODES",
                                    message=(
                                        f"INVALID_MISSING_CODES: Malformed JSON missing_codes "
                                        f"(CSV row {row_idx})."
                                    ),
                                ) from exc
                        else:
                            parts = [p.strip() for p in raw_mc.split("|")]
                            kwargs["missing_codes"] = parts

                    items.append(DatasetVariableUpdateItem(**kwargs))

                return items
            except csv.Error as exc:
                raise CodebookValidationError(
                    code="INVALID_IMPORT_FORMAT",
                    message="INVALID_IMPORT_FORMAT: Malformed CSV codebook syntax.",
                ) from exc

        raise CodebookValidationError(
            code="INVALID_IMPORT_FORMAT",
            message=f"INVALID_IMPORT_FORMAT: Unsupported codebook format '{fmt}' (expected 'json' or 'csv')",
        )

    @classmethod
    def export_codebook(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        fmt: str,
        file_id: Optional[str] = None,
    ) -> Tuple[str, str, str]:
        """
        Export Q2-redacted codebook schema + objective completeness summary as `(content, media_type, filename)`.

        Q2 Contract:
        - NEVER exports `sample_values`
        - NEVER exports raw unlabelled `frequencies`
        - NEVER exports `quantiles` (`min/max` cell extrema)
        """
        norm_fmt = (fmt or "").strip().lower()
        if norm_fmt not in ("json", "csv"):
            raise CodebookValidationError(
                code="INVALID_EXPORT_FORMAT",
                message=f"INVALID_EXPORT_FORMAT: Unsupported format '{fmt}' (expected 'json' or 'csv')",
            )

        profile_resp = cls.get_variables_profile(db, dataset, file_id=file_id)
        safe_base = "".join(
            ch if (ch.isalnum() or ch in ("-", "_")) else "_"
            for ch in (dataset.name or "dataset")
        ).strip("_") or "dataset"

        exported_vars: List[Dict[str, Any]] = []
        for var in profile_resp.variables:
            exported_vars.append(
                {
                    "column_name": var.column_name,
                    "column_order": var.column_order,
                    "inferred_data_type": var.inferred_data_type,
                    "effective_data_type": var.effective_data_type,
                    "is_type_overridden": var.is_type_overridden,
                    "label": var.label,
                    "unit": var.unit,
                    "clinical_role": var.clinical_role,
                    "value_labels": var.value_labels or {},
                    "missing_codes": var.missing_codes or [],
                    "description": var.description,
                    "total_count": var.total_count,
                    "non_null_count": var.non_null_count,
                    "missing_count": var.missing_count,
                    "null_missing_count": var.null_missing_count,
                    "sentinel_missing_count": var.sentinel_missing_count,
                    "missing_rate": var.missing_rate,
                    "unique_count": var.unique_count,
                }
            )

        if norm_fmt == "json":
            payload = {
                "schema_version": "icde.codebook.v1",
                "dataset_id": profile_resp.dataset_id,
                "dataset_name": profile_resp.dataset_name,
                "file_id": profile_resp.file_id,
                "filename": profile_resp.filename,
                "row_count": profile_resp.row_count,
                "column_count": profile_resp.column_count,
                "patient_id_column": profile_resp.patient_id_column,
                "sample_values_redacted": True,
                "governance_notice": CLINICAL_GOVERNANCE_NOTICE,
                "variables": exported_vars,
            }
            return (
                json.dumps(payload, ensure_ascii=False, indent=2),
                "application/json; charset=utf-8",
                f"{safe_base}_codebook.json",
            )

        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=CSV_EXPORT_HEADERS, lineterminator="\n")
        writer.writeheader()
        for entry in exported_vars:
            vl_dict = entry["value_labels"]
            mc_list = entry["missing_codes"]
            writer.writerow(
                {
                    "column_name": _escape_csv_cell(str(entry["column_name"])),
                    "column_order": entry["column_order"],
                    "inferred_data_type": _escape_csv_cell(str(entry["inferred_data_type"])),
                    "effective_data_type": _escape_csv_cell(str(entry["effective_data_type"])),
                    "is_type_overridden": "true" if entry["is_type_overridden"] else "false",
                    "label": _escape_csv_cell(entry["label"] or ""),
                    "unit": _escape_csv_cell(entry["unit"] or ""),
                    "clinical_role": _escape_csv_cell(str(entry["clinical_role"])),
                    "value_labels": (
                        _escape_csv_cell(json.dumps(vl_dict, ensure_ascii=False))
                        if vl_dict
                        else ""
                    ),
                    "missing_codes": (
                        _escape_csv_cell(json.dumps(mc_list, ensure_ascii=False))
                        if mc_list
                        else ""
                    ),
                    "description": _escape_csv_cell(entry["description"] or ""),
                    "total_count": entry["total_count"],
                    "non_null_count": entry["non_null_count"],
                    "missing_count": entry["missing_count"],
                    "null_missing_count": entry["null_missing_count"],
                    "sentinel_missing_count": entry["sentinel_missing_count"],
                    "missing_rate": entry["missing_rate"],
                    "unique_count": entry["unique_count"],
                }
            )
        return (
            buf.getvalue(),
            "text/csv; charset=utf-8",
            f"{safe_base}_codebook.csv",
        )

    @classmethod
    def build_llm_safe_columns(
        cls,
        db: Session,
        dataset: Dataset,
        ds_file: DatasetFile,
    ) -> List[Dict[str, Any]]:
        """
        Merge `DatasetVariable` clinical codebook overlay into column metadata for
        `icde_inspect_dataset` and chat `@` mention context while strictly enforcing
        Locked Owner Decision **Q2**:

        - `sample_values` is stripped (`sample_values = []`, `sample_values_redacted = True`) for:
          1. `clinical_role == "primary_key"` or `column_name == dataset.patient_id_column`
          2. `effective_data_type in ("identifier", "text", "date")`
          3. Any column without explicitly declared non-empty `value_labels`!
        - Only when a non-primary-key `categorical`/`ordinal` column has explicitly declared
          `value_labels` may bounded coded keys from `value_labels` appear in `sample_values`.
        """
        overlays = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )
        overlay_by_col: Dict[str, DatasetVariable] = {ov.column_name: ov for ov in overlays}

        fpath = Path(ds_file.file_path) if ds_file.file_path else None
        is_tabular = (
            fpath is not None
            and fpath.exists()
            and fpath.suffix.lower().lstrip(".") in cls.TABULAR_FILE_TYPES
        )

        safe_columns: List[Dict[str, Any]] = []

        if is_tabular and fpath is not None:
            intrinsic_labels = cls.extract_intrinsic_labels(ds_file)
            try:
                df = cls.read_tabular_for_profiling(fpath)
                inferred_map = cls.extract_inferred_types(fpath, ds_file, df)
            except (CodebookValidationError, HTTPException):
                df = None
                inferred_map = {}

            if df is not None:
                for idx, raw_col in enumerate(df.columns):
                    col_name = str(raw_col)
                    prof = cls._profile_column(
                        dataset_id=dataset.id,
                        file_id=ds_file.id,
                        column_name=col_name,
                        column_order=idx,
                        inferred_data_type=inferred_map.get(col_name, "text"),
                        overlay=overlay_by_col.get(col_name),
                        series=df[raw_col],
                        intrinsic_label=intrinsic_labels.get(col_name),
                    )
                    safe_columns.append(cls._to_q2_redacted_column_dict(dataset, prof))
                return safe_columns

        # Fallback if physical tabular file is absent (e.g. metadata-only synthetic fixture):
        # still merge overlay AND still strictly strip `sample_values` per Q2!
        stored_cols: List[Dict[str, Any]] = []
        if ds_file.column_info:
            try:
                parsed = json.loads(ds_file.column_info)
                if isinstance(parsed, list):
                    stored_cols = [c for c in parsed if isinstance(c, dict)]
            except json.JSONDecodeError:
                stored_cols = []

        total_rows = int(ds_file.row_count or dataset.row_count or 0)
        for idx, raw_c in enumerate(stored_cols):
            col_name = str(raw_c.get("name") or f"col_{idx}")
            inf_type = cls.map_inferred_type(raw_c.get("data_type"))
            ov = overlay_by_col.get(col_name)
            eff_type = ov.effective_data_type if ov is not None else inf_type
            vlabels = (
                dict(ov.value_labels)
                if (ov is not None and isinstance(ov.value_labels, dict) and ov.value_labels)
                else None
            )
            mcodes = (
                [str(x) for x in ov.missing_codes if isinstance(x, str) and x.strip()]
                if (ov is not None and isinstance(ov.missing_codes, list))
                else []
            )
            role = ov.clinical_role if ov is not None else "general"
            non_null = int(raw_c.get("non_null_count") or 0)
            missing = max(0, total_rows - non_null) if total_rows > 0 else 0
            m_rate = round(missing / total_rows, 6) if total_rows > 0 else 0.0

            is_pk = role == "primary_key" or (
                bool(dataset.patient_id_column) and col_name == dataset.patient_id_column
            )
            allow_coded = (
                not is_pk
                and eff_type in ("categorical", "ordinal")
                and bool(vlabels)
            )
            safe_samples = (
                list(vlabels.keys())[:MAX_SAMPLE_VALUES]
                if (allow_coded and vlabels)
                else []
            )

            stored_lbl = cls._intrinsic_label(raw_c.get("label"), ds_file.file_type)
            safe_columns.append(
                {
                    "name": col_name,
                    "data_type": eff_type,
                    "label": ov.label if (ov is not None and ov.label is not None) else stored_lbl,
                    "inferred_data_type": inf_type,
                    "effective_data_type": eff_type,
                    "is_type_overridden": eff_type != inf_type,
                    "unit": ov.unit if ov is not None else None,
                    "clinical_role": role,
                    "value_labels": vlabels or {},
                    "missing_codes": mcodes,
                    "description": ov.description if ov is not None else None,
                    "total_count": total_rows,
                    "non_null_count": non_null,
                    "missing_count": missing,
                    "missing_rate": m_rate,
                    "unique_count": int(raw_c.get("unique_count") or 0),
                    "sample_values": safe_samples,
                    "sample_values_redacted": not allow_coded,
                }
            )
        return safe_columns

    @staticmethod
    def _to_q2_redacted_column_dict(
        dataset: Dataset,
        prof: DatasetVariableProfileResponse,
    ) -> Dict[str, Any]:
        is_pk = prof.clinical_role == "primary_key" or (
            bool(dataset.patient_id_column) and prof.column_name == dataset.patient_id_column
        )
        allow_coded = (
            not is_pk
            and prof.effective_data_type in ("categorical", "ordinal")
            and bool(prof.value_labels)
        )
        safe_samples = (
            list(prof.value_labels.keys())[:MAX_SAMPLE_VALUES]
            if (allow_coded and prof.value_labels)
            else []
        )
        return {
            "name": prof.column_name,
            "data_type": prof.effective_data_type,
            "label": prof.label,
            "inferred_data_type": prof.inferred_data_type,
            "effective_data_type": prof.effective_data_type,
            "is_type_overridden": prof.is_type_overridden,
            "unit": prof.unit,
            "clinical_role": prof.clinical_role,
            "value_labels": prof.value_labels or {},
            "missing_codes": prof.missing_codes or [],
            "description": prof.description,
            "total_count": prof.total_count,
            "non_null_count": prof.non_null_count,
            "missing_count": prof.missing_count,
            "missing_rate": prof.missing_rate,
            "unique_count": prof.unique_count,
            "sample_values": safe_samples,
            "sample_values_redacted": not allow_coded,
        }

    @staticmethod
    def format_column_for_prompt(col: Dict[str, Any]) -> str:
        """Render a single Q2-redacted column dictionary into concise clinical prompt metadata."""
        name = str(col.get("name") or "?")
        label = col.get("label")
        eff_type = col.get("effective_data_type") or col.get("data_type") or "text"
        role = col.get("clinical_role")
        unit = col.get("unit")
        vlabels = col.get("value_labels")
        mcodes = col.get("missing_codes")
        missing_count = col.get("missing_count")
        missing_rate = col.get("missing_rate")

        header = f"{name} ({label})" if label else name
        meta_parts = [f"type={eff_type}"]
        if role and role != "general":
            meta_parts.append(f"role={role}")
        if unit:
            meta_parts.append(f"unit={unit}")
        if missing_count is not None and missing_rate is not None:
            meta_parts.append(f"missing={missing_count} ({round(float(missing_rate) * 100, 1)}%)")
        if isinstance(vlabels, dict) and vlabels:
            meta_parts.append(f"value_labels={json.dumps(vlabels, ensure_ascii=False)}")
        if isinstance(mcodes, list) and mcodes:
            meta_parts.append(f"missing_codes={json.dumps(mcodes, ensure_ascii=False)}")
        return f"{header} [{', '.join(meta_parts)}]"
