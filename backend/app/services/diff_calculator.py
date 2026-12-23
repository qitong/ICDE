"""
Vectorized dataset version diff service (`PIS-F05` / `qitong/ICDE#5` v1 + R2).

Guarantees:
1. Single-Column Unique PK v1 Scope & Lexical PK Preservation:
   - Deterministically resolves a single primary-key column (`explicit key_column` -> `#17`
     `DatasetVariable` `primary_key` -> `dataset.patient_id_column` -> shared `"SUBJID"`).
   - Preserves exact lexical PK strings (`"001"` vs `"1"`, `"00101"`, `" A "` vs `"A"`) when
     loading CSV/Excel tabular files while still rejecting empty/null/whitespace-only PK cells
     (`NULL_OR_BLANK_PRIMARY_KEY`).
   - R2 accepts an explicit ordered 2–3 column `key_columns` list. Legacy `key_column`
     composite expressions and arrays remain rejected with structured HTTP 422.
   - Rejects missing PK columns (`MISSING_PRIMARY_KEY_COLUMN`) and duplicate PK values
     (`DUPLICATE_PRIMARY_KEY_VALUES`) with structured `HTTP 422` diagnostics respecting `#17` Q2
     no-leak discipline (never dumping free-text or individual cell values into error payloads).
2. Vectorized Index-Aligned DataFrame Mask Diff with Strict NaN-Equivalence, Exact `> 2^53`
   Integer Precision & `±Infinity` Distinction:
   - Replaces `O(N^2)` row-by-row `.iloc[0]` Python loops with `O(N)` `pd.Index` alignment and
     per-column dtype-safe NumPy/Cython mask operations (`< 1.0s` on `5,000 × 30` tables).
   - Dual-missing cells (`NaN` / `None` / `pd.NA` / `pd.NaT` in both old and new) produce `0`
     false-positive modifications, while `NaN -> value` and `value -> NaN` are 100% detected.
   - Eliminates `int64 > 2^53` vs `float64` precision false negatives (e.g. `9007199254740993` vs
     `9007199254740992.0` is strictly reported as modified via exact `int`/`Decimal` comparison).
   - Serializes `+inf` / `-inf` distinctly as `"+Infinity"` / `"-Infinity"` (never `null`).
3. Server-Side Search, Column Filtering & Bounded Memory Pagination:
   - Supports optional server-side `search`, `column` (`column_filter`), `offset`, and `limit`
     over sparse changed coordinates (`np.nonzero(diff_matrix)`), returning `total_cell_changes`,
     `filtered_cell_changes`, `returned_cell_changes`, `offset`, `limit`, and `truncated`.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import math
from pathlib import Path
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, Union

from fastapi.responses import JSONResponse
import numpy as np
import pandas as pd

from .file_parser import FileParser

DEFAULT_CELL_DIFF_LIMIT = 500
MAX_CELL_DIFF_LIMIT = 5000
MAX_SUBJECT_ID_LIST = 5000
MAX_EXACT_FLOAT64_INT = 1 << 53  # 9007199254740992


class DiffValidationError(Exception):
    """Structured defensive error (`HTTP 404/422`) for single-column unique PK version diff."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 422,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra: Dict[str, Any] = dict(extra or {})

    def to_payload(self) -> Dict[str, Any]:
        prefixed = (
            self.message
            if self.message.startswith(f"{self.code}:")
            else f"{self.code}: {self.message}"
        )
        detail_obj: Dict[str, Any] = {
            "code": self.code,
            "message": prefixed,
            **self.extra,
        }
        return {
            "code": self.code,
            "message": prefixed,
            **self.extra,
            "detail": detail_obj,
        }

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.to_payload())


def validate_composite_key_columns(raw_key_columns: Optional[Sequence[str]]) -> Optional[List[str]]:
    """Accept only an explicit ordered pair or triple, never a guessed or partial key."""
    if raw_key_columns is None:
        return None
    if not isinstance(raw_key_columns, (list, tuple)):
        raise DiffValidationError(
            code="INVALID_COMPOSITE_KEY_COLUMNS",
            message="key_columns must be an ordered list of 2 or 3 column names.",
        )
    columns = [str(value).strip() for value in raw_key_columns]
    if (
        len(columns) not in (2, 3)
        or any(not value for value in columns)
        or len(set(columns)) != len(columns)
    ):
        raise DiffValidationError(
            code="INVALID_COMPOSITE_KEY_COLUMNS",
            message="key_columns must contain 2 or 3 distinct nonblank column names in order.",
        )
    return columns


def validate_single_column_pk_input(
    raw_key_column: Optional[Union[str, Sequence[str]]] = None,
    raw_key_columns: Optional[Sequence[str]] = None,
    known_columns: Optional[Set[str]] = None,
) -> Optional[str]:
    """
    Validate and normalize an explicit primary-key input, rejecting any composite-key request in v1.

    Raises `DiffValidationError(code="COMPOSITE_PRIMARY_KEY_UNSUPPORTED")` if multiple columns or
    composite delimiter expressions (`SUBJID,AESEQ`, `SUBJID+AESEQ`, `SUBJID;VISIT`) are supplied.
    """
    collected: List[str] = []

    if raw_key_columns is not None:
        if isinstance(raw_key_columns, (str, bytes)):
            str_val = str(raw_key_columns).strip()
            if str_val:
                collected.append(str_val)
        else:
            items = [str(item).strip() for item in raw_key_columns if str(item).strip()]
            if len(items) > 1:
                raise DiffValidationError(
                    code="COMPOSITE_PRIMARY_KEY_UNSUPPORTED",
                    message=(
                        "PIS-F05 v1 supports single-column unique primary keys only; composite "
                        "primary keys are scheduled separately and are never silently truncated "
                        "to the first column."
                    ),
                    extra={"requested_columns": items},
                )
            collected.extend(items)

    if raw_key_column is not None:
        if isinstance(raw_key_column, (list, tuple, set)):
            items = [str(item).strip() for item in raw_key_column if str(item).strip()]
            if len(items) > 1:
                raise DiffValidationError(
                    code="COMPOSITE_PRIMARY_KEY_UNSUPPORTED",
                    message=(
                        "PIS-F05 v1 supports single-column unique primary keys only; composite "
                        "primary keys are scheduled separately and are never silently truncated "
                        "to the first column."
                    ),
                    extra={"requested_columns": items},
                )
            collected.extend(items)
        else:
            str_val = str(raw_key_column).strip()
            if str_val:
                collected.append(str_val)

    distinct_inputs: List[str] = []
    for item in collected:
        if item not in distinct_inputs:
            distinct_inputs.append(item)

    if len(distinct_inputs) > 1:
        raise DiffValidationError(
            code="COMPOSITE_PRIMARY_KEY_UNSUPPORTED",
            message=(
                "PIS-F05 v1 supports single-column unique primary keys only; conflicting/multiple "
                "key columns were supplied."
            ),
            extra={"requested_columns": distinct_inputs},
        )

    if not distinct_inputs:
        return None

    candidate = distinct_inputs[0]
    is_exact_known_column = known_columns is not None and candidate in known_columns

    if not is_exact_known_column:
        for delim in (",", "+", ";"):
            if delim in candidate:
                parts = [p.strip() for p in candidate.split(delim) if p.strip()]
                if delim == "," or len(parts) >= 2:
                    raise DiffValidationError(
                        code="COMPOSITE_PRIMARY_KEY_UNSUPPORTED",
                        message=(
                            f"PIS-F05 v1 supports single-column unique primary keys only; "
                            f"composite primary key expression '{candidate}' is out of scope for "
                            f"v1 and scheduled separately."
                        ),
                        extra={
                            "requested_key_expression": candidate,
                            "parsed_columns": parts,
                        },
                    )

    return candidate


def _serialize_diff_cell_value(value: Any) -> Any:
    """
    Convert a DataFrame cell value into a JSON-safe scalar for diff payloads:
    - `NaN` / `None` / `pd.NA` / `pd.NaT` -> `None` (`null`)
    - `+inf` / `-inf` -> `"+Infinity"` / `"-Infinity"` (strictly distinct from `null`/`NaN`)
    - Exact `int` preserved for arbitrary precision integers (including `> 2^53`).
    """
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if type(value) is bool or isinstance(value, np.bool_):
        return bool(value)
    if type(value) is int or isinstance(value, np.integer):
        return int(value)
    if type(value) is float or isinstance(value, np.floating):
        f = float(value)
        if math.isnan(f):
            return None
        if math.isinf(f):
            return "+Infinity" if f > 0 else "-Infinity"
        return f
    if isinstance(value, Decimal):
        if value.is_nan():
            return None
        if value.is_infinite():
            return "+Infinity" if value > 0 else "-Infinity"
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    return FileParser.convert_to_serializable(value)


def _format_cell_for_search(serialized_val: Any) -> str:
    """Return lowercase searchable text representation of a serialized diff cell."""
    if serialized_val is None:
        return "null (nan)"
    if serialized_val == "":
        return '"" (empty)'
    return str(serialized_val).lower()


def _to_exact_decimal(val: Any) -> Optional[Decimal]:
    """
    Convert a non-boolean numeric scalar or numeric string into an exact `Decimal`
    (preserving full `int64 > 2^53` precision and exact IEEE-754 float values, including `±Infinity`).
    Returns `None` if `val` is boolean, `NaN`, or non-numeric.
    """
    if type(val) is bool or isinstance(val, np.bool_):
        return None
    if isinstance(val, Decimal):
        return None if val.is_nan() else val
    if type(val) is int or isinstance(val, np.integer):
        return Decimal(int(val))
    if type(val) is float or isinstance(val, np.floating):
        f = float(val)
        if math.isnan(f):
            return None
        return Decimal(f)
    if isinstance(val, str):
        s = val.strip()
        if not s or s.lower() in {"nan", "+nan", "-nan", "true", "false"}:
            return None
        try:
            d = Decimal(s)
            return None if d.is_nan() else d
        except InvalidOperation:
            return None
    return None


def _mixed_scalars_differ(a: Any, b: Any) -> bool:
    """
    Type-safe scalar inequality helper for heterogeneous `object` columns (neither side is NA).
    - Prevents Python's `True == 1` / `False == 0` trap.
    - Preserves `10 == 10.0` numeric equality AND exact `int > 2^53` vs `float` inequality
      (`9007199254740993 != 9007199254740992.0`).
    """
    is_bool_a = type(a) is bool or isinstance(a, np.bool_)
    is_bool_b = type(b) is bool or isinstance(b, np.bool_)
    if is_bool_a != is_bool_b:
        return True
    if is_bool_a and is_bool_b:
        return bool(a) != bool(b)

    is_num_a = isinstance(a, (int, float, np.number, Decimal))
    is_num_b = isinstance(b, (int, float, np.number, Decimal))
    if is_num_a and is_num_b:
        da = _to_exact_decimal(a)
        db = _to_exact_decimal(b)
        if da is None or db is None:
            return (da is None) != (db is None)
        return da != db

    # Numeric vs string representation inside heterogeneous object columns
    if (is_num_a and isinstance(b, str)) or (isinstance(a, str) and is_num_b):
        da = _to_exact_decimal(a)
        db = _to_exact_decimal(b)
        if da is not None and db is not None:
            return da != db
        return True

    if type(a) is type(b):
        try:
            return bool(a != b)
        except Exception:
            return str(a) != str(b)

    return str(a) != str(b)


def _compare_int_and_float_arrays(int_arr: np.ndarray, flt_arr: np.ndarray) -> np.ndarray:
    """
    Compare a 1D integer NumPy array against a 1D float64 NumPy array (neither contains NaN).
    Uses fast vectorized float64 comparison for `|int_val| <= 2^53` and exact CPython
    `int != float` comparison for any row exceeding `2^53`.
    """
    if len(int_arr) == 0:
        return np.zeros(0, dtype=bool)

    if np.issubdtype(int_arr.dtype, np.unsignedinteger):
        large_mask = int_arr > MAX_EXACT_FLOAT64_INT
    else:
        large_mask = (int_arr > MAX_EXACT_FLOAT64_INT) | (int_arr < -MAX_EXACT_FLOAT64_INT)

    if not large_mask.any():
        return int_arr.astype(np.float64) != flt_arr

    result = np.empty(len(int_arr), dtype=bool)
    small_mask = ~large_mask
    if small_mask.any():
        result[small_mask] = int_arr[small_mask].astype(np.float64) != flt_arr[small_mask]

    for idx in np.nonzero(large_mask)[0].tolist():
        result[idx] = int(int_arr[idx]) != float(flt_arr[idx])

    return result


def _compute_column_diff_mask(s_old: pd.Series, s_new: pd.Series) -> np.ndarray:
    """
    Compute a 1D boolean NumPy mask (`shape=(N,)`) where `True` indicates the cell changed
    between `s_old` and `s_new`, strictly enforcing `NaN == NaN` equivalence (`False`),
    `±Infinity` distinction, and exact `int64 > 2^53` precision.
    """
    n_rows = len(s_old)
    if n_rows == 0:
        return np.zeros(0, dtype=bool)

    na_old = s_old.isna().to_numpy(dtype=bool)
    na_new = s_new.isna().to_numpy(dtype=bool)

    # One side NA and other side non-NA -> changed; both NA -> unchanged (False)
    changed = na_old ^ na_new
    both_valid = ~(na_old | na_new)
    if not both_valid.any():
        return changed

    v_old = s_old[both_valid]
    v_new = s_new[both_valid]

    dt_old = s_old.dtype
    dt_new = s_new.dtype

    is_bool_old = pd.api.types.is_bool_dtype(dt_old)
    is_bool_new = pd.api.types.is_bool_dtype(dt_new)
    is_num_old = pd.api.types.is_numeric_dtype(dt_old) and not is_bool_old
    is_num_new = pd.api.types.is_numeric_dtype(dt_new) and not is_bool_new

    if is_bool_old and is_bool_new:
        changed[both_valid] = v_old.to_numpy(dtype=bool) != v_new.to_numpy(dtype=bool)
        return changed

    if is_num_old and is_num_new:
        is_int_old = pd.api.types.is_integer_dtype(dt_old)
        is_int_new = pd.api.types.is_integer_dtype(dt_new)
        if is_int_old and is_int_new:
            changed[both_valid] = v_old.to_numpy() != v_new.to_numpy()
        elif is_int_old and not is_int_new:
            changed[both_valid] = _compare_int_and_float_arrays(
                v_old.to_numpy(),
                v_new.to_numpy(dtype=np.float64),
            )
        elif not is_int_old and is_int_new:
            changed[both_valid] = _compare_int_and_float_arrays(
                v_new.to_numpy(),
                v_old.to_numpy(dtype=np.float64),
            )
        else:
            changed[both_valid] = v_old.to_numpy(dtype=np.float64) != v_new.to_numpy(
                dtype=np.float64
            )
        return changed

    is_text_or_obj_old = (
        dt_old == object or pd.api.types.is_string_dtype(dt_old)
    ) and not is_num_old and not is_bool_old
    is_text_or_obj_new = (
        dt_new == object or pd.api.types.is_string_dtype(dt_new)
    ) and not is_num_new and not is_bool_new

    if (is_num_old and is_text_or_obj_new) or (is_text_or_obj_old and is_num_new):
        num_s = v_old if is_num_old else v_new
        obj_s = v_new if is_num_old else v_old
        num_arr = num_s.to_numpy()
        obj_arr = obj_s.to_numpy()

        is_int_num = pd.api.types.is_integer_dtype(num_s.dtype)
        has_large_int = False
        if is_int_num and len(num_arr) > 0:
            if np.issubdtype(num_arr.dtype, np.unsignedinteger):
                has_large_int = bool((num_arr > MAX_EXACT_FLOAT64_INT).any())
            else:
                has_large_int = bool(
                    ((num_arr > MAX_EXACT_FLOAT64_INT) | (num_arr < -MAX_EXACT_FLOAT64_INT)).any()
                )

        # Also check if object array has long digit strings (> 15 chars) needing exact Decimal precision
        has_precision_sensitive_obj = any(
            (type(x) is int and abs(x) > MAX_EXACT_FLOAT64_INT)
            or (isinstance(x, str) and len(x.strip()) >= 16)
            for x in obj_arr
        )

        if has_large_int or has_precision_sensitive_obj:
            changed[both_valid] = np.fromiter(
                (_mixed_scalars_differ(a, b) for a, b in zip(num_arr, obj_arr)),
                dtype=bool,
                count=len(num_arr),
            )
            return changed

        is_obj_bool = obj_s.map(lambda x: type(x) is bool or isinstance(x, np.bool_)).to_numpy(
            dtype=bool
        )
        coerced = pd.to_numeric(obj_s, errors="coerce")
        unparseable = coerced.isna().to_numpy(dtype=bool) | is_obj_bool
        sub_changed = np.ones(len(num_s), dtype=bool)
        parseable = ~unparseable
        if parseable.any():
            sub_changed[parseable] = (
                num_s.to_numpy(dtype=np.float64)[parseable]
                != coerced.to_numpy(dtype=np.float64)[parseable]
            )
        changed[both_valid] = sub_changed
        return changed

    if pd.api.types.is_datetime64_any_dtype(dt_old) and pd.api.types.is_datetime64_any_dtype(
        dt_new
    ):
        changed[both_valid] = pd.to_datetime(v_old).to_numpy() != pd.to_datetime(v_new).to_numpy()
        return changed

    # Fast Cython path when both valid slices are homogeneous strings (standard CDISC text/code columns)
    if (
        pd.api.types.is_string_dtype(dt_old)
        and dt_old != object
        and pd.api.types.is_string_dtype(dt_new)
        and dt_new != object
    ):
        changed[both_valid] = v_old.to_numpy() != v_new.to_numpy()
        return changed
    inferred_old = pd.api.types.infer_dtype(v_old, skipna=False)
    inferred_new = pd.api.types.infer_dtype(v_new, skipna=False)
    if inferred_old == "string" and inferred_new == "string":
        changed[both_valid] = v_old.to_numpy() != v_new.to_numpy()
        return changed

    arr_old = v_old.to_numpy()
    arr_new = v_new.to_numpy()
    changed[both_valid] = np.fromiter(
        (_mixed_scalars_differ(a, b) for a, b in zip(arr_old, arr_new)),
        dtype=bool,
        count=len(arr_old),
    )
    return changed


def _normalize_pk_series(series: pd.Series) -> Tuple[pd.Index, int]:
    """
    Validate non-null / non-blank PK values and normalize to canonical lexical string `pd.Index`.
    - Preserves exact lexical identity for non-blank strings (`"001"` != `"1"`, `" A "` != `"A"`).
    - Counts `NaN`, `None`, non-finite floats, `""`, and whitespace-only strings (`"   "`) as
      invalid null/blank primary keys (`null_or_blank_count`).
    """
    if len(series) == 0:
        return pd.Index([], dtype="object"), 0

    na_mask = series.isna().to_numpy(dtype=bool)
    non_na = series[~na_mask]

    if pd.api.types.is_bool_dtype(series.dtype):
        str_non_na = non_na.astype(str)
        blank_non_na_count = 0
    elif pd.api.types.is_integer_dtype(series.dtype):
        str_non_na = non_na.astype(str)
        blank_non_na_count = 0
    elif pd.api.types.is_float_dtype(series.dtype):
        vals = non_na.to_numpy(dtype=np.float64)
        finite_mask = np.isfinite(vals)
        if not finite_mask.all():
            inf_count = int((~finite_mask).sum())
            return pd.Index([], dtype="object"), int(na_mask.sum()) + inf_count
        if len(vals) > 0 and np.all(vals == np.floor(vals)):
            str_non_na = pd.Series(
                [str(int(v)) for v in vals.tolist()],
                index=non_na.index,
                dtype="object",
            )
        else:
            str_non_na = non_na.astype(str)
        blank_non_na_count = 0
    else:
        def _lexical_pk_cell(v: Any) -> str:
            if isinstance(v, str):
                # Reject empty or whitespace-only strings, but preserve exact lexical string otherwise!
                return "" if v.strip() == "" else v
            if isinstance(v, (float, np.floating)):
                f = float(v)
                if not math.isfinite(f):
                    return ""
                if f.is_integer():
                    return str(int(f))
                return str(f)
            s = str(v)
            return "" if s.strip() == "" else s

        str_non_na = non_na.map(_lexical_pk_cell)
        blank_non_na_count = int((str_non_na == "").sum())

    total_null_or_blank = int(na_mask.sum()) + blank_non_na_count
    if total_null_or_blank > 0:
        return pd.Index([], dtype="object"), total_null_or_blank

    return pd.Index(str_non_na.to_numpy(), dtype="object"), 0


def _count_invalid_composite_rows(frame: pd.DataFrame, key_parts: Sequence[str]) -> int:
    """Count rows with any invalid component once, even if several components are blank."""
    invalid_rows = np.zeros(len(frame), dtype=bool)
    for column in key_parts:
        series = frame[column]
        # pandas may expose a read-only view here (notably on CI's Python 3.11 stack).
        invalid = series.isna().to_numpy(dtype=bool, copy=True)
        for position, value in enumerate(series.to_numpy(dtype="object")):
            if invalid[position]:
                continue
            if isinstance(value, str) and not value.strip():
                invalid[position] = True
            elif isinstance(value, (float, np.floating)) and not math.isfinite(float(value)):
                invalid[position] = True
        invalid_rows |= invalid
    return int(invalid_rows.sum())


class DiffCalculator:
    """Vectorized unique-key dataset version diff calculator."""

    def __init__(self, patient_id_column: str = "SUBJID"):
        self.patient_id_column = patient_id_column

    @staticmethod
    def validate_and_extract_indexes(
        df_old: pd.DataFrame,
        df_new: pd.DataFrame,
        key_column: Optional[Union[str, Sequence[str]]],
    ) -> Tuple[str, pd.Index, pd.Index]:
        """
        Enforce unique-key invariants on `df_old` and `df_new`:
        1. `key_column` exists in both DataFrames (`MISSING_PRIMARY_KEY_COLUMN`).
        2. Zero null/NaN/blank values in `key_column` (`NULL_OR_BLANK_PRIMARY_KEY`).
        3. Strictly unique values in `key_column` (`DUPLICATE_PRIMARY_KEY_VALUES`, Q2-safe payload).
        """
        cols_old = [str(c) for c in df_old.columns]
        cols_new = [str(c) for c in df_new.columns]
        cols_old_set = set(cols_old)
        cols_new_set = set(cols_new)
        shared_columns = [c for c in cols_new if c in cols_old_set]

        key_parts = (
            validate_composite_key_columns(key_column)
            if isinstance(key_column, (list, tuple))
            else [(key_column or "").strip()]
        )
        resolved_key = " + ".join(key_parts) if len(key_parts) > 1 else key_parts[0]
        if not resolved_key:
            raise DiffValidationError(
                code="MISSING_PRIMARY_KEY_COLUMN",
                message=(
                    "No primary key column could be resolved for dataset comparison. Specify an "
                    "explicit single-column 'key_column' or assign 'primary_key' in the Variables "
                    "Codebook."
                ),
                extra={
                    "key_column": None,
                    "missing_in_old": True,
                    "missing_in_new": True,
                    "available_shared_columns": shared_columns,
                },
            )

        missing_old_columns = [c for c in key_parts if c not in cols_old_set]
        missing_new_columns = [c for c in key_parts if c not in cols_new_set]
        missing_in_old = bool(missing_old_columns)
        missing_in_new = bool(missing_new_columns)
        if missing_in_old or missing_in_new:
            missing_sides: List[str] = []
            if missing_in_old:
                missing_sides.append("base/older dataset")
            if missing_in_new:
                missing_sides.append("target/newer dataset")
            raise DiffValidationError(
                code="MISSING_PRIMARY_KEY_COLUMN",
                message=(
                    f"Primary key column '{resolved_key}' is missing in "
                    f"{' and '.join(missing_sides)}. Available shared columns: "
                    f"{shared_columns if shared_columns else 'none'}."
                ),
                extra={
                    "key_column": resolved_key,
                    "missing_in_old": missing_in_old,
                    "missing_in_new": missing_in_new,
                    "missing_old_columns": missing_old_columns,
                    "missing_new_columns": missing_new_columns,
                    "available_shared_columns": shared_columns,
                },
            )

        old_parts = [_normalize_pk_series(df_old[col]) for col in key_parts]
        new_parts = [_normalize_pk_series(df_new[col]) for col in key_parts]
        if len(key_parts) == 1:
            old_null_count = old_parts[0][1]
            new_null_count = new_parts[0][1]
        else:
            old_null_count = _count_invalid_composite_rows(df_old, key_parts)
            new_null_count = _count_invalid_composite_rows(df_new, key_parts)
        if old_null_count > 0 or new_null_count > 0:
            raise DiffValidationError(
                code="NULL_OR_BLANK_PRIMARY_KEY",
                message=(
                    f"Primary key column '{resolved_key}' contains null or blank values "
                    f"(base_null_or_blank={old_null_count}, target_null_or_blank={new_null_count}). "
                    f"Every key component must be non-empty on every row."
                ),
                extra={
                    "key_column": resolved_key,
                    "old_null_or_blank_count": old_null_count,
                    "new_null_or_blank_count": new_null_count,
                    "old_row_count": int(len(df_old)),
                    "new_row_count": int(len(df_new)),
                },
            )

        if len(key_parts) == 1:
            idx_old, idx_new = old_parts[0][0], new_parts[0][0]
        else:
            # JSON arrays preserve component boundaries, order and lexical values without collisions.
            idx_old = pd.Index(
                [json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
                 for parts in zip(*(part[0] for part in old_parts))],
                dtype="object",
            )
            idx_new = pd.Index(
                [json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
                 for parts in zip(*(part[0] for part in new_parts))],
                dtype="object",
            )

        if idx_old.has_duplicates or idx_new.has_duplicates:
            vc_old = idx_old.value_counts(sort=False)
            dup_old = vc_old[vc_old > 1]
            vc_new = idx_new.value_counts(sort=False)
            dup_new = vc_new[vc_new > 1]

            old_dup_keys = int(len(dup_old))
            old_dup_rows = int((dup_old - 1).sum()) if old_dup_keys > 0 else 0
            new_dup_keys = int(len(dup_new))
            new_dup_rows = int((dup_new - 1).sum()) if new_dup_keys > 0 else 0
            distinct_dup_key_count = int(len(set(dup_old.index) | set(dup_new.index)))
            max_occurrences = int(
                max(
                    int(vc_old.max()) if len(vc_old) > 0 else 0,
                    int(vc_new.max()) if len(vc_new) > 0 else 0,
                )
            )
            # Q2 No-Leak Discipline: expose ONLY shared non-key column header names, NEVER cell values
            candidate_extra_columns = [c for c in shared_columns if c not in key_parts][:10]

            raise DiffValidationError(
                code="DUPLICATE_PRIMARY_KEY_VALUES",
                message=(
                    f"Primary key column '{resolved_key}' is not unique "
                    f"(duplicate_key_count={distinct_dup_key_count}, "
                    f"base_duplicate_keys={old_dup_keys}, target_duplicate_keys={new_dup_keys}, "
                    f"max_occurrences={max_occurrences}). Select a unique ordered key; "
                    f"ambiguous rows cannot be paired."
                ),
                extra={
                    "key_column": resolved_key,
                    "duplicate_key_count": distinct_dup_key_count,
                    "old_duplicate_key_count": old_dup_keys,
                    "old_duplicate_row_count": old_dup_rows,
                    "new_duplicate_key_count": new_dup_keys,
                    "new_duplicate_row_count": new_dup_rows,
                    "max_occurrences": max_occurrences,
                    "old_row_count": int(len(df_old)),
                    "new_row_count": int(len(df_new)),
                    "candidate_extra_columns": candidate_extra_columns,
                },
            )

        return resolved_key, idx_old, idx_new

    def calculate_dataframe_diff(
        self,
        df_old: pd.DataFrame,
        df_new: pd.DataFrame,
        *,
        key_column: Optional[Union[str, Sequence[str]]] = None,
        column_labels: Optional[Mapping[str, Optional[str]]] = None,
        limit: int = DEFAULT_CELL_DIFF_LIMIT,
        offset: int = 0,
        column: Optional[str] = None,
        column_filter: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute vectorized index-aligned DataFrame mask diff between `df_old` and `df_new`.
        """
        started_at = time.perf_counter()

        effective_key = key_column if key_column is not None else self.patient_id_column
        resolved_key, idx_old, idx_new = self.validate_and_extract_indexes(
            df_old,
            df_new,
            effective_key,
        )

        # Ensure string column names consistently
        df_old_norm = df_old.copy(deep=False)
        df_new_norm = df_new.copy(deep=False)
        cols_old = [str(c) for c in df_old_norm.columns]
        cols_new = [str(c) for c in df_new_norm.columns]
        df_old_norm.columns = cols_old
        df_new_norm.columns = cols_new

        cols_old_set = set(cols_old)
        cols_new_set = set(cols_new)

        added_columns = [c for c in cols_new if c not in cols_old_set]
        removed_columns = [c for c in cols_old if c not in cols_new_set]
        common_columns = [c for c in cols_new if c in cols_old_set]
        key_parts = (
            list(effective_key) if isinstance(effective_key, (list, tuple)) else [resolved_key]
        )
        compare_columns = [c for c in common_columns if c not in key_parts]

        # Vectorized subject index set diff preserving deterministic row appearance order
        added_mask = ~idx_new.isin(idx_old)
        removed_mask = ~idx_old.isin(idx_new)
        common_in_new_mask = ~added_mask

        added_subject_ids_all: List[str] = idx_new[added_mask].tolist()
        removed_subject_ids_all: List[str] = idx_old[removed_mask].tolist()
        common_ids = idx_new[common_in_new_mask]

        n_common = len(common_ids)
        n_compare_cols = len(compare_columns)

        labels_map: Dict[str, Optional[str]] = dict(column_labels or {})

        if n_common > 0 and n_compare_cols > 0:
            aligned_old = df_old_norm.set_index(idx_old)[compare_columns].reindex(common_ids)
            aligned_new = df_new_norm.set_index(idx_new)[compare_columns].reindex(common_ids)

            diff_matrix = np.empty((n_common, n_compare_cols), dtype=bool)
            for col_idx, col_name in enumerate(compare_columns):
                diff_matrix[:, col_idx] = _compute_column_diff_mask(
                    aligned_old[col_name],
                    aligned_new[col_name],
                )

            row_modified_mask = diff_matrix.any(axis=1)
            modified_subject_ids_all: List[str] = common_ids[row_modified_mask].tolist()
            unchanged_count = int((~row_modified_mask).sum())

            col_change_totals = diff_matrix.sum(axis=0)
            per_column_change_counts: Dict[str, int] = {
                compare_columns[i]: int(col_change_totals[i])
                for i in range(n_compare_cols)
                if int(col_change_totals[i]) > 0
            }

            row_coords, col_coords = np.nonzero(diff_matrix)
            total_cell_changes = int(len(row_coords))
        else:
            aligned_old = None
            aligned_new = None
            modified_subject_ids_all = []
            unchanged_count = int(n_common)
            per_column_change_counts = {}
            row_coords = np.empty(0, dtype=np.intp)
            col_coords = np.empty(0, dtype=np.intp)
            total_cell_changes = 0

        # Optional server-side column (`column` or `column_filter`) & keyword `search` over sparse changed cells
        filtered_row_coords = row_coords
        filtered_col_coords = col_coords

        norm_col_filter = ((column or "").strip() or (column_filter or "").strip())
        if norm_col_filter and len(filtered_col_coords) > 0:
            if norm_col_filter in compare_columns:
                target_cidx = compare_columns.index(norm_col_filter)
                keep = filtered_col_coords == target_cidx
                filtered_row_coords = filtered_row_coords[keep]
                filtered_col_coords = filtered_col_coords[keep]
            else:
                filtered_row_coords = np.empty(0, dtype=np.intp)
                filtered_col_coords = np.empty(0, dtype=np.intp)

        old_col_arrays: Optional[List[np.ndarray]] = None
        new_col_arrays: Optional[List[np.ndarray]] = None

        norm_search = (search or "").strip().lower()
        if norm_search and len(filtered_row_coords) > 0 and aligned_old is not None and aligned_new is not None:
            common_id_arr = common_ids.to_numpy()
            old_col_arrays = [aligned_old[col_name].to_numpy() for col_name in compare_columns]
            new_col_arrays = [aligned_new[col_name].to_numpy() for col_name in compare_columns]
            col_search_tokens = [
                f"{col_name} {labels_map.get(col_name) or ''}".lower()
                for col_name in compare_columns
            ]
            keep_indices: List[int] = []
            for idx_pos in range(len(filtered_row_coords)):
                r_i = int(filtered_row_coords[idx_pos])
                c_i = int(filtered_col_coords[idx_pos])
                subj_str = str(common_id_arr[r_i]).lower()
                if norm_search in subj_str or norm_search in col_search_tokens[c_i]:
                    keep_indices.append(idx_pos)
                    continue
                old_ser = _serialize_diff_cell_value(old_col_arrays[c_i][r_i])
                new_ser = _serialize_diff_cell_value(new_col_arrays[c_i][r_i])
                if norm_search in _format_cell_for_search(old_ser) or norm_search in _format_cell_for_search(new_ser):
                    keep_indices.append(idx_pos)

            if keep_indices:
                keep_arr = np.asarray(keep_indices, dtype=np.intp)
                filtered_row_coords = filtered_row_coords[keep_arr]
                filtered_col_coords = filtered_col_coords[keep_arr]
            else:
                filtered_row_coords = np.empty(0, dtype=np.intp)
                filtered_col_coords = np.empty(0, dtype=np.intp)

        filtered_cell_changes = int(len(filtered_row_coords))
        safe_offset = max(0, int(offset))
        safe_limit = max(1, min(int(limit), MAX_CELL_DIFF_LIMIT))

        sliced_rows = filtered_row_coords[safe_offset : safe_offset + safe_limit]
        sliced_cols = filtered_col_coords[safe_offset : safe_offset + safe_limit]

        cell_changes: List[Dict[str, Any]] = []
        if len(sliced_rows) > 0 and aligned_old is not None and aligned_new is not None:
            common_id_list = common_ids.tolist()
            if old_col_arrays is None:
                old_col_arrays = [aligned_old[col_name].to_numpy() for col_name in compare_columns]
            if new_col_arrays is None:
                new_col_arrays = [aligned_new[col_name].to_numpy() for col_name in compare_columns]

            for r_idx, c_idx in zip(sliced_rows.tolist(), sliced_cols.tolist()):
                col_name = compare_columns[c_idx]
                cell_changes.append(
                    {
                        "subject_id": str(common_id_list[r_idx]),
                        "column": col_name,
                        "column_label": labels_map.get(col_name),
                        "old_value": _serialize_diff_cell_value(old_col_arrays[c_idx][r_idx]),
                        "new_value": _serialize_diff_cell_value(new_col_arrays[c_idx][r_idx]),
                    }
                )

        returned_cell_changes = len(cell_changes)
        truncated = (safe_offset + returned_cell_changes) < filtered_cell_changes

        elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 3)

        all_schema_cols = list(dict.fromkeys([*cols_new, *cols_old]))
        resolved_labels: Dict[str, Optional[str]] = {
            c: labels_map.get(c) for c in all_schema_cols if labels_map.get(c)
        }

        return {
            "key_column": resolved_key,
            "key_column_label": labels_map.get(resolved_key),
            "key_columns": key_parts if len(key_parts) > 1 else None,
            "old_row_count": int(len(df_old_norm)),
            "new_row_count": int(len(df_new_norm)),
            "old_column_count": int(len(cols_old)),
            "new_column_count": int(len(cols_new)),
            "added_subjects": len(added_subject_ids_all),
            "removed_subjects": len(removed_subject_ids_all),
            "modified_subjects": len(modified_subject_ids_all),
            "unchanged_subjects": unchanged_count,
            "added_columns": added_columns,
            "removed_columns": removed_columns,
            "common_columns": common_columns,
            "column_labels": resolved_labels,
            "per_column_change_counts": per_column_change_counts,
            "added_subject_ids": added_subject_ids_all[:MAX_SUBJECT_ID_LIST],
            "removed_subject_ids": removed_subject_ids_all[:MAX_SUBJECT_ID_LIST],
            "modified_subject_ids": modified_subject_ids_all[:MAX_SUBJECT_ID_LIST],
            "subject_ids_truncated": (
                len(added_subject_ids_all) > MAX_SUBJECT_ID_LIST
                or len(removed_subject_ids_all) > MAX_SUBJECT_ID_LIST
                or len(modified_subject_ids_all) > MAX_SUBJECT_ID_LIST
            ),
            "cell_changes": cell_changes,
            "total_cell_changes": total_cell_changes,
            "filtered_cell_changes": filtered_cell_changes,
            "returned_cell_changes": returned_cell_changes,
            "truncated": truncated,
            "offset": safe_offset,
            "limit": safe_limit,
            "elapsed_ms": elapsed_ms,
        }

    def calculate(
        self,
        v1_path: Path,
        v2_path: Path,
        *,
        key_column: Optional[Union[str, Sequence[str]]] = None,
        column_labels: Optional[Mapping[str, Optional[str]]] = None,
        limit: int = DEFAULT_CELL_DIFF_LIMIT,
        offset: int = 0,
        column: Optional[str] = None,
        column_filter: Optional[str] = None,
        search: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Calculate vectorized differences between two dataset files (`v1_path` -> `v2_path`),
        preserving exact lexical PK identity on `key_column` / `self.patient_id_column`.
        """
        effective_key = key_column if key_column is not None else self.patient_id_column
        pk_cols = (
            list(effective_key) if isinstance(effective_key, (list, tuple))
            else ([effective_key] if effective_key else None)
        )
        df1 = FileParser.read_file_for_diff(Path(v1_path), string_columns=pk_cols)
        df2 = FileParser.read_file_for_diff(Path(v2_path), string_columns=pk_cols)

        rich = self.calculate_dataframe_diff(
            df1,
            df2,
            key_column=effective_key,
            column_labels=column_labels,
            limit=limit,
            offset=offset,
            column=column,
            column_filter=column_filter,
            search=search,
        )

        return {
            **rich,
            "patients_added": rich["added_subject_ids"],
            "patients_removed": rich["removed_subject_ids"],
            "patients_modified": rich["modified_subject_ids"],
            "columns_added": rich["added_columns"],
            "columns_removed": rich["removed_columns"],
            "total_cells_changed": rich["total_cell_changes"],
            "total_rows_v1": rich["old_row_count"],
            "total_rows_v2": rich["new_row_count"],
            "total_columns_v1": rich["old_column_count"],
            "total_columns_v2": rich["new_column_count"],
        }

    def generate_summary_text(self, diff: Dict[str, Any]) -> str:
        """Generate a human-readable summary of the diff."""
        lines: List[str] = []

        added_count = diff.get("added_subjects", len(diff.get("patients_added", [])))
        removed_count = diff.get("removed_subjects", len(diff.get("patients_removed", [])))
        modified_count = diff.get("modified_subjects", len(diff.get("patients_modified", [])))
        cols_added = diff.get("added_columns") or diff.get("columns_added") or []
        cols_removed = diff.get("removed_columns") or diff.get("columns_removed") or []
        total_cells = diff.get("total_cell_changes", diff.get("total_cells_changed", 0))

        if added_count:
            lines.append(f"+ {added_count} patients added")
        if removed_count:
            lines.append(f"- {removed_count} patients removed")
        if modified_count:
            lines.append(f"~ {modified_count} patients modified")

        if cols_added:
            lines.append(f"+ {len(cols_added)} columns added: {', '.join(cols_added)}")
        if cols_removed:
            lines.append(f"- {len(cols_removed)} columns removed: {', '.join(cols_removed)}")

        if total_cells:
            lines.append(f"Total cells changed: {total_cells}")

        if not lines:
            return "No changes detected"

        return "\n".join(lines)


def _extract_codebook_labels_and_pk(
    db: Any,
    dataset_id: str,
    file_id: str,
) -> Tuple[Dict[str, str], Optional[str]]:
    """Return `({column_name: label}, declared_primary_key_column)` from `#17` `DatasetVariable`."""
    from ..models.dataset_variable import DatasetVariable

    rows = (
        db.query(DatasetVariable)
        .filter(
            DatasetVariable.dataset_id == dataset_id,
            DatasetVariable.file_id == file_id,
        )
        .order_by(DatasetVariable.column_order.asc(), DatasetVariable.id.asc())
        .all()
    )
    labels: Dict[str, str] = {}
    pk_col: Optional[str] = None
    for row in rows:
        if row.label and row.label.strip():
            labels[row.column_name] = row.label.strip()
        if row.clinical_role == "primary_key" and pk_col is None:
            pk_col = row.column_name
    return labels, pk_col


def resolve_version_diff_primary_key(
    *,
    explicit_key: Optional[str],
    new_codebook_pk: Optional[str],
    old_codebook_pk: Optional[str],
    new_patient_id_col: Optional[str],
    old_patient_id_col: Optional[str],
    cols_old_set: Set[str],
    cols_new_set: Set[str],
) -> Optional[str]:
    """
    Deterministically resolve single-column primary key for comparing `old` -> `new`:
    1. Explicit single-column `key_column` if supplied.
    2. `#17` `DatasetVariable(clinical_role='primary_key')` (new dataset first, then old dataset).
    3. Dataset `patient_id_column` metadata (preferring non-default / present columns before
       untouched ORM default `"SUBJID"`).
    4. Default `"SUBJID"` strictly when `"SUBJID"` is present in BOTH datasets.
    """
    if explicit_key:
        return explicit_key

    if new_codebook_pk:
        return new_codebook_pk
    if old_codebook_pk:
        return old_codebook_pk

    norm_new_pid = (new_patient_id_col or "").strip() or None
    norm_old_pid = (old_patient_id_col or "").strip() or None

    for candidate in (norm_new_pid, norm_old_pid):
        if candidate and candidate != "SUBJID":
            return candidate

    if norm_new_pid == "SUBJID" or norm_old_pid == "SUBJID":
        return "SUBJID"

    if "SUBJID" in cols_old_set and "SUBJID" in cols_new_set:
        return "SUBJID"

    return None


def compare_project_datasets(
    db: Any,
    *,
    target_dataset: Any,
    bound_project_id: str,
    upload_dir: Path,
    base_dataset_id: Optional[str] = None,
    raw_key_column: Optional[Union[str, Sequence[str]]] = None,
    raw_key_columns: Optional[Sequence[str]] = None,
    limit: int = DEFAULT_CELL_DIFF_LIMIT,
    offset: int = 0,
    column: Optional[str] = None,
    column_filter: Optional[str] = None,
    search: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compare `base_dataset` (older) -> `target_dataset` (newer) strictly within `bound_project_id`,
    preserving lexical PK identity, `RAW 0o444` immutability, and `#17` variable labels.
    """
    from fastapi import HTTPException

    from ..harness.workspace_guard import WorkspaceGuard
    from ..models.dataset import Dataset, DatasetLineage, DatasetType
    from .codebook_service import CodebookService, CodebookValidationError

    # v1 also accepted a one-element key_columns array as a single-key alias.
    legacy_single_columns = (
        raw_key_columns
        if isinstance(raw_key_columns, (list, tuple)) and len(raw_key_columns) == 1
        else None
    )
    composite_key = (
        None if legacy_single_columns is not None
        else validate_composite_key_columns(raw_key_columns)
    )
    if composite_key is not None and raw_key_column is not None:
        raise DiffValidationError(
            code="INVALID_COMPOSITE_KEY_COLUMNS",
            message="Use either key_column or key_columns, not both.",
        )
    # Preserve the legacy single-column input contract, including rejection of expressions.
    early_explicit_key = validate_single_column_pk_input(
        raw_key_column=raw_key_column,
        raw_key_columns=legacy_single_columns,
        known_columns=None,
    )

    resolved_base_id = (base_dataset_id or "").strip() or None
    if resolved_base_id is None:
        if target_dataset.parent_dataset_id:
            resolved_base_id = target_dataset.parent_dataset_id
        else:
            ver_edge = (
                db.query(DatasetLineage)
                .filter(
                    DatasetLineage.child_id == target_dataset.id,
                    DatasetLineage.relationship == "VERSION_OF",
                )
                .order_by(DatasetLineage.created_at.desc(), DatasetLineage.id.desc())
                .first()
            )
            if ver_edge and ver_edge.parent_id:
                resolved_base_id = ver_edge.parent_id

    if not resolved_base_id:
        raise DiffValidationError(
            code="MISSING_COMPARE_TARGET",
            message=(
                f"Dataset '{target_dataset.name}' has no linked parent version; provide an "
                f"explicit 'base_dataset_id' within the same project to compare versions."
            ),
            extra={"dataset_id": target_dataset.id},
        )

    if resolved_base_id == target_dataset.id:
        raise DiffValidationError(
            code="IDENTICAL_DATASET_DIFF_INVALID",
            message="Cannot compare a dataset version against itself; select two distinct dataset versions.",
            extra={"dataset_id": target_dataset.id},
        )

    base_dataset = db.query(Dataset).filter(Dataset.id == resolved_base_id).first()
    if not base_dataset:
        raise DiffValidationError(
            code="DATASET_NOT_FOUND",
            message="Base comparison dataset not found.",
            status_code=404,
            extra={"base_dataset_id": resolved_base_id},
        )

    if base_dataset.project_id != bound_project_id:
        raise DiffValidationError(
            code="CROSS_PROJECT_DIFF_FORBIDDEN",
            message=(
                "CROSS_PROJECT_DIFF_FORBIDDEN: Both compared datasets must belong to the exact "
                "same project_id."
            ),
            status_code=422,
        )

    try:
        old_file, _ = CodebookService.resolve_target_file(db, base_dataset)
        new_file, _ = CodebookService.resolve_target_file(db, target_dataset)
    except CodebookValidationError as exc:
        raise DiffValidationError(
            code=exc.code,
            message=exc.message,
            extra=exc.extra,
        ) from exc
    except HTTPException as exc:
        raise DiffValidationError(
            code="TABULAR_FILE_NOT_FOUND",
            message=str(exc.detail),
            status_code=exc.status_code,
        ) from exc

    old_path = Path(old_file.file_path)
    new_path = Path(new_file.file_path)
    if not old_path.is_file():
        raise DiffValidationError(
            code="TABULAR_FILE_NOT_FOUND",
            message="Base dataset tabular file not found on disk.",
            status_code=404,
        )
    if not new_path.is_file():
        raise DiffValidationError(
            code="TABULAR_FILE_NOT_FOUND",
            message="Target dataset tabular file not found on disk.",
            status_code=404,
        )

    raw_ids_to_guard = [
        ds.id
        for ds in (base_dataset, target_dataset)
        if ds.type == DatasetType.RAW
    ]
    guard = WorkspaceGuard(db, workspace_root=upload_dir)
    raw_snapshot = guard.snapshot_raw_files(dataset_ids=raw_ids_to_guard) if raw_ids_to_guard else None

    try:
        cols_old_set = set(FileParser.read_header_columns(old_path))
        cols_new_set = set(FileParser.read_header_columns(new_path))
    except UnicodeDecodeError as exc:
        raise DiffValidationError(
            code="INVALID_CSV_ENCODING",
            message=f"Failed to decode tabular dataset file as UTF-8: {exc}",
        ) from exc
    except Exception as exc:
        raise DiffValidationError(
            code="MALFORMED_TABULAR_FILE",
            message=f"Failed to parse tabular dataset header for version diff: {exc}",
        ) from exc

    known_cols = cols_old_set | cols_new_set
    explicit_key = validate_single_column_pk_input(
        raw_key_column=raw_key_column,
        raw_key_columns=legacy_single_columns,
        known_columns=known_cols,
    ) or early_explicit_key

    old_labels, old_codebook_pk = _extract_codebook_labels_and_pk(db, base_dataset.id, old_file.id)
    new_labels, new_codebook_pk = _extract_codebook_labels_and_pk(
        db, target_dataset.id, new_file.id
    )
    merged_labels: Dict[str, Optional[str]] = {**old_labels, **new_labels}

    resolved_pk_candidate = resolve_version_diff_primary_key(
        explicit_key=explicit_key,
        new_codebook_pk=new_codebook_pk,
        old_codebook_pk=old_codebook_pk,
        new_patient_id_col=target_dataset.patient_id_column,
        old_patient_id_col=base_dataset.patient_id_column,
        cols_old_set=cols_old_set,
        cols_new_set=cols_new_set,
    )

    effective_key: Union[str, List[str]] = (
        composite_key if composite_key is not None else (resolved_pk_candidate or "")
    )
    pk_string_cols = (
        composite_key if composite_key is not None
        else ([resolved_pk_candidate] if resolved_pk_candidate else None)
    )
    try:
        df_old = FileParser.read_file_for_diff(old_path, string_columns=pk_string_cols)
        df_new = FileParser.read_file_for_diff(new_path, string_columns=pk_string_cols)
    except UnicodeDecodeError as exc:
        raise DiffValidationError(
            code="INVALID_CSV_ENCODING",
            message=f"Failed to decode tabular dataset file as UTF-8: {exc}",
        ) from exc
    except Exception as exc:
        raise DiffValidationError(
            code="MALFORMED_TABULAR_FILE",
            message=f"Failed to parse tabular dataset file for version diff: {exc}",
        ) from exc

    calculator = DiffCalculator(patient_id_column=resolved_pk_candidate or "")
    diff_result = calculator.calculate_dataframe_diff(
        df_old,
        df_new,
        key_column=effective_key,
        column_labels=merged_labels,
        limit=limit,
        offset=offset,
        column=column,
        column_filter=column_filter,
        search=search,
    )

    if raw_snapshot is not None:
        guard.verify_raw_files_unchanged(raw_snapshot)

    return {
        "project_id": bound_project_id,
        "old_dataset_id": base_dataset.id,
        "old_dataset_name": base_dataset.name,
        "old_version_name": base_dataset.version_name or base_dataset.crf_version,
        "new_dataset_id": target_dataset.id,
        "new_dataset_name": target_dataset.name,
        "new_version_name": target_dataset.version_name or target_dataset.crf_version,
        **diff_result,
    }
