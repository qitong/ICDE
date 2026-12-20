"""
Closed-set Structured Cohort Criterion Compiler, `#17` Codebook Type/Sentinel Resolver,
Clinical Date Literal Classifier, and Deterministic Natural-Language Parser (`PIS-F06` / `qitong/ICDE#6`).

Security invariant:
- ZERO `eval`, `exec`, `pd.DataFrame.query`, or dynamic AST execution.
- 100% closed-set operators (`eq, neq, gt, gte, lt, lte, between, in, not_in, is_null, not_null`)
  and explicit structured `AND` / `OR` boolean groups.
- Hard `HTTP 422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG` gate on `#17` `text` / `free_text` columns.
- Fixed canonical CONSORT trunk ordering: ALL `inclusion` criteria first, then ALL `exclusion` criteria.
"""

from __future__ import annotations

from dataclasses import dataclass
import calendar
import datetime
import hashlib
import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi.responses import JSONResponse
import numpy as np
import pandas as pd

from app.schemas.cohort import (
    CohortAtomicConditionSchema,
    CompiledCohortStepSchema,
    VALID_COMPOSITE_LOGICS,
    VALID_CRITERION_TYPES,
    VALID_OPERATORS,
)
from app.schemas.dataset_variable import DatasetVariableProfileResponse
from app.services.codebook_service import (
    CodebookService,
    NON_NUMERIC_STRING_LITERALS,
    STANDARD_NA_STRINGS,
)

STANDARD_NA_SET: frozenset[str] = frozenset(STANDARD_NA_STRINGS)

FREE_TEXT_DATA_TYPES: frozenset[str] = frozenset({"text", "free_text"})
STRUCTURED_ALLOWED_TYPES: frozenset[str] = frozenset(
    {"numeric", "categorical", "ordinal", "date", "boolean", "identifier"}
)
RANGE_OPERATORS: frozenset[str] = frozenset({"gt", "gte", "lt", "lte", "between"})

STEP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Clinical date regexes (strict 4-digit year 1900..2199)
_FULL_DATE_RE = re.compile(
    r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)
_YEAR_ONLY_RE = re.compile(r"^(\d{4})$")
_YEAR_MONTH_RE = re.compile(r"^(\d{4})[-/](\d{1,2})$")
_YEAR_DOUBLE_DASH_DAY_RE = re.compile(r"^(\d{4})--(\d{1,2})$")
_PARTIAL_UNKNOWN_TOKENS: frozenset[str] = frozenset(
    {"UNK", "UNKNOWN", "UK", "XX", "X", "??", "?", "NA", "MM", "DD"}
)
_YEAR_TWO_SEG_RE = re.compile(r"^(\d{4})[-/]([A-Za-z0-9?]+)$")
_YEAR_THREE_SEG_RE = re.compile(r"^(\d{4})[-/]([A-Za-z0-9?]+)[-/]([A-Za-z0-9?]+)$")

OPERATOR_DISPLAY_SYMBOLS: Dict[str, str] = {
    "eq": "=",
    "neq": "!=",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "between": "介于",
    "in": "∈",
    "not_in": "∉",
    "is_null": "为空",
    "not_null": "非空",
}

UNSTRUCTURED_NL_HINT_KEYWORDS: Tuple[str, ...] = (
    "自由文本",
    "病史备注",
    "病程记录",
    "出院小结",
    "影像描述",
    "病理描述",
    "正则表达式",
    "模糊匹配",
    "文本包含",
    "free text",
    "free_text",
    "unstructured",
    "clinical note",
    "regex",
)


class CohortValidationError(Exception):
    """Structured `HTTP 422` validation exception for Cohort compiler, engine, and adjudication guards."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra: Dict[str, Any] = dict(extra or {})
        self.status_code = status_code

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
        return JSONResponse(status_code=self.status_code, content=body)


@dataclass(frozen=True)
class ResolvedColumnSpec:
    """Resolved `#17` variable metadata and compiled missing-code sentinels for a dataset column."""

    column_name: str
    effective_data_type: str
    clinical_role: str
    label: Optional[str]
    unit: Optional[str]
    value_labels: Optional[Dict[str, str]]
    missing_codes: Tuple[str, ...]
    exact_sentinels: frozenset[str]
    stripped_sentinels: frozenset[str]
    finite_num_sentinels: Tuple[float, ...]


def build_column_spec_from_profile(profile: DatasetVariableProfileResponse) -> ResolvedColumnSpec:
    mcodes = tuple(str(c) for c in (profile.missing_codes or []) if isinstance(c, str) and c.strip())
    exact_s, stripped_s, finite_nums = CodebookService._compile_sentinels(list(mcodes))
    return ResolvedColumnSpec(
        column_name=profile.column_name,
        effective_data_type=(profile.effective_data_type or "text").strip().lower(),
        clinical_role=(profile.clinical_role or "general").strip().lower(),
        label=profile.label,
        unit=profile.unit,
        value_labels=dict(profile.value_labels) if profile.value_labels else None,
        missing_codes=mcodes,
        exact_sentinels=frozenset(exact_s),
        stripped_sentinels=frozenset(stripped_s),
        finite_num_sentinels=tuple(finite_nums),
    )


def is_standard_null_cell(val: Any) -> bool:
    """Return True iff `val` is empty string, None, NaN/NA, or standard null literal (`NaN/null`)."""
    if val is None or val is pd.NA or val is pd.NaT:
        return True
    if isinstance(val, str):
        return val in STANDARD_NA_SET
    if isinstance(val, (float, np.floating)):
        return math.isnan(float(val))
    try:
        na_flag = pd.isna(val)
        if isinstance(na_flag, (bool, np.bool_)):
            return bool(na_flag)
    except Exception:
        return False
    return False


def is_column_missing_cell(val: Any, col_spec: ResolvedColumnSpec) -> bool:
    """
    Rule 1 (`12/04 Q1`):
    Return True iff `val` is a standard empty/null cell OR matches an explicit whole-cell sentinel
    declared in `#17` `DatasetVariable.missing_codes` (zero heuristic guessing!).
    """
    if is_standard_null_cell(val):
        return True
    return CodebookService._is_sentinel_missing(
        val,
        set(col_spec.exact_sentinels),
        set(col_spec.stripped_sentinels),
        list(col_spec.finite_num_sentinels),
    )


def format_raw_cell_display(val: Any) -> Optional[str]:
    """Convert raw DataFrame cell to clean lexical string for UI inspection & adjudication audit."""
    if is_standard_null_cell(val):
        return None
    if isinstance(val, str):
        return val
    if isinstance(val, (bool, np.bool_)):
        return "True" if bool(val) else "False"
    if isinstance(val, (int, np.integer)):
        return str(int(val))
    if isinstance(val, (float, np.floating)):
        fv = float(val)
        if math.isfinite(fv) and fv.is_integer():
            return str(int(fv))
        return str(fv)
    if isinstance(val, (datetime.datetime, pd.Timestamp)):
        return val.date().isoformat()
    if isinstance(val, datetime.date):
        return val.isoformat()
    return str(val)


def parse_strict_iso_calendar_date(raw_literal: Any, *, column_name: str) -> str:
    """
    Validate a criterion threshold literal as a complete valid calendar date (`YYYY-MM-DD`).
    Rejects partial dates (e.g. `"2025-06"`), impossible dates (e.g. `"2025-02-30"`), and non-strings
    with structured `HTTP 422` (`TYPE_MISMATCH` or `INVALID_DATE_LITERAL`).
    """
    if isinstance(raw_literal, (bool, int, float, list, dict)) or raw_literal is None:
        raise CohortValidationError(
            code="TYPE_MISMATCH",
            message=(
                f"TYPE_MISMATCH: 日期列 '{column_name}' 的筛选阈值必须为完整合法的 YYYY-MM-DD 日期字符串"
            ),
            extra={"column_name": column_name, "invalid_value": raw_literal},
        )
    if isinstance(raw_literal, datetime.datetime):
        return raw_literal.date().isoformat()
    if isinstance(raw_literal, datetime.date):
        return raw_literal.isoformat()
    if not isinstance(raw_literal, str):
        raise CohortValidationError(
            code="TYPE_MISMATCH",
            message=f"TYPE_MISMATCH: 日期列 '{column_name}' 的筛选阈值类型不合法",
            extra={"column_name": column_name},
        )

    s = raw_literal.strip()
    m = _FULL_DATE_RE.match(s)
    if not m:
        raise CohortValidationError(
            code="INVALID_DATE_LITERAL",
            message=(
                f"INVALID_DATE_LITERAL: 日期列 '{column_name}' 的阈值 '{raw_literal}' "
                f"不是完整合法的 YYYY-MM-DD 日历日期（严禁在条件阈值中使用部分日期或非法格式）"
            ),
            extra={"column_name": column_name, "invalid_literal": raw_literal},
        )

    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 1900 or year > 2199:
        raise CohortValidationError(
            code="INVALID_DATE_LITERAL",
            message=(
                f"INVALID_DATE_LITERAL: 日期列 '{column_name}' 的年份 '{year}' 超出有效临床日历范围 (1900-2199)"
            ),
            extra={"column_name": column_name, "invalid_literal": raw_literal},
        )
    try:
        dt = datetime.date(year, month, day)
    except ValueError as exc:
        raise CohortValidationError(
            code="INVALID_DATE_LITERAL",
            message=(
                f"INVALID_DATE_LITERAL: 日期列 '{column_name}' 的阈值 '{raw_literal}' 不是真实存在的日历日期"
            ),
            extra={"column_name": column_name, "invalid_literal": raw_literal},
        ) from exc

    return dt.isoformat()


def classify_clinical_date_cell(
    raw_val: Any,
    col_spec: ResolvedColumnSpec,
) -> Tuple[str, str, Optional[str]]:
    """
    Rule 5 (`12/14 Q2`) 4-way deterministic clinical date classifier:
    Returns `(category, normalized_raw_str, canonical_iso_date_or_none)` where `category` is one of:
    - `"MISSING"`: empty cell (`NaN/null/""`) OR exact match against `#17` `col_spec.missing_codes`
    - `"VALID_DATE"`: complete valid calendar date -> `canonical_iso_date = "YYYY-MM-DD"`
    - `"PARTIAL_DATE"`: recognizable incomplete clinical date (`"2025"`, `"2025-06"`, `"2025/06"`,
      `"2025-UNK"`, `"2025-06-UNK"`, `"2025-UNK-15"`, `"2025-06-XX"`, `"2025--15"`, etc.) —
      NEVER imputed, NEVER auto-included, NEVER auto-excluded!
    - `"INVALID_DATE"`: impossible calendar date (`"2025-02-30"`, `"2025-13"`) or dirty non-date
      literal (`"abc_not_date"`, undeclared `"UNK"`).
    """
    if is_column_missing_cell(raw_val, col_spec):
        disp = format_raw_cell_display(raw_val) or ""
        return "MISSING", disp, None

    if isinstance(raw_val, (datetime.datetime, pd.Timestamp)):
        iso_d = raw_val.date().isoformat()
        return "VALID_DATE", iso_d, iso_d
    if isinstance(raw_val, datetime.date):
        iso_d = raw_val.isoformat()
        return "VALID_DATE", iso_d, iso_d

    if isinstance(raw_val, (bool, np.bool_)):
        return "INVALID_DATE", str(raw_val), None

    raw_str = (format_raw_cell_display(raw_val) or "").strip()
    if not raw_str:
        return "MISSING", "", None

    # 1. Complete numeric date (or ISO datetime): YYYY-MM-DD / YYYY/MM/DD
    m_full = _FULL_DATE_RE.match(raw_str)
    if m_full:
        year, month, day = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        if year < 1900 or year > 2199:
            return "INVALID_DATE", raw_str, None
        if m_full.group(4) is not None:
            hh = int(m_full.group(4))
            mm = int(m_full.group(5))
            ss = int(m_full.group(6) or "0")
            if not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59):
                return "INVALID_DATE", raw_str, None
        try:
            dt = datetime.date(year, month, day)
        except ValueError:
            return "INVALID_DATE", raw_str, None
        return "VALID_DATE", raw_str, dt.isoformat()

    # 2. Year only: "2025"
    m_year = _YEAR_ONLY_RE.match(raw_str)
    if m_year:
        year = int(m_year.group(1))
        if 1900 <= year <= 2199:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    # 3. Year + Month (day omitted): "2025-06" / "2025/06"
    m_ym = _YEAR_MONTH_RE.match(raw_str)
    if m_ym:
        year, month = int(m_ym.group(1)), int(m_ym.group(2))
        if 1900 <= year <= 2199 and 1 <= month <= 12:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    # 4. CDISC ISO 8601 missing month with known day: "2025--15"
    m_y_dd = _YEAR_DOUBLE_DASH_DAY_RE.match(raw_str)
    if m_y_dd:
        year, day = int(m_y_dd.group(1)), int(m_y_dd.group(2))
        if 1900 <= year <= 2199 and 1 <= day <= 31:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    # 5. Year + unknown month token: "2025-UNK", "2025/XX"
    m_two = _YEAR_TWO_SEG_RE.match(raw_str)
    if m_two:
        year = int(m_two.group(1))
        seg2 = m_two.group(2).upper()
        if 1900 <= year <= 2199 and seg2 in _PARTIAL_UNKNOWN_TOKENS:
            return "PARTIAL_DATE", raw_str, None
        return "INVALID_DATE", raw_str, None

    # 6. Year + Month/UNK + Day/UNK (where at least one of month/day is an unknown token)
    m_three = _YEAR_THREE_SEG_RE.match(raw_str)
    if m_three:
        year = int(m_three.group(1))
        if not (1900 <= year <= 2199):
            return "INVALID_DATE", raw_str, None
        seg_m = m_three.group(2).upper()
        seg_d = m_three.group(3).upper()

        m_is_unk = seg_m in _PARTIAL_UNKNOWN_TOKENS
        d_is_unk = seg_d in _PARTIAL_UNKNOWN_TOKENS
        if not (m_is_unk or d_is_unk):
            return "INVALID_DATE", raw_str, None

        month_num: Optional[int] = None
        if not m_is_unk:
            if not seg_m.isdigit():
                return "INVALID_DATE", raw_str, None
            month_num = int(seg_m)
            if not (1 <= month_num <= 12):
                return "INVALID_DATE", raw_str, None

        if not d_is_unk:
            if not seg_d.isdigit():
                return "INVALID_DATE", raw_str, None
            day_num = int(seg_d)
            if not (1 <= day_num <= 31):
                return "INVALID_DATE", raw_str, None
            if month_num is not None:
                # Verify day can exist in that month of that year (e.g., reject 2025-02-30 even if matched here)
                try:
                    datetime.date(year, month_num, day_num)
                except ValueError:
                    return "INVALID_DATE", raw_str, None

        return "PARTIAL_DATE", raw_str, None

    return "INVALID_DATE", raw_str, None


def _known_day_unknown_month_span(year: int, day: int) -> Optional[Tuple[datetime.date, datetime.date]]:
    """Inclusive convex hull of calendar days `day` across months that contain it."""
    if not (1900 <= year <= 2199) or not (1 <= day <= 31):
        return None
    earliest: Optional[datetime.date] = None
    latest: Optional[datetime.date] = None
    for month in range(1, 13):
        if day <= calendar.monthrange(year, month)[1]:
            found = datetime.date(year, month, day)
            if earliest is None:
                earliest = found
            latest = found
    if earliest is None or latest is None:
        return None
    return earliest, latest


def _partial_possible_span(raw_str: str) -> Optional[Tuple[datetime.date, datetime.date]]:
    """
    Possible closed interval for one incomplete clinical date.
    Year-month covers that month; year covers that year; unknown month/day tokens use the
    same bounds. The original literal is not rewritten.
    """
    raw = (raw_str or "").strip()
    m_year = _YEAR_ONLY_RE.match(raw)
    if m_year:
        year = int(m_year.group(1))
        if 1900 <= year <= 2199:
            return datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        return None

    m_ym = _YEAR_MONTH_RE.match(raw)
    if m_ym:
        year, month = int(m_ym.group(1)), int(m_ym.group(2))
        if 1900 <= year <= 2199 and 1 <= month <= 12:
            last = calendar.monthrange(year, month)[1]
            return datetime.date(year, month, 1), datetime.date(year, month, last)
        return None

    m_ydd = _YEAR_DOUBLE_DASH_DAY_RE.match(raw)
    if m_ydd:
        return _known_day_unknown_month_span(int(m_ydd.group(1)), int(m_ydd.group(2)))

    m_two = _YEAR_TWO_SEG_RE.match(raw)
    if m_two:
        year = int(m_two.group(1))
        seg2 = m_two.group(2).upper()
        if 1900 <= year <= 2199 and seg2 in _PARTIAL_UNKNOWN_TOKENS:
            return datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        return None

    m_three = _YEAR_THREE_SEG_RE.match(raw)
    if m_three:
        year = int(m_three.group(1))
        if not (1900 <= year <= 2199):
            return None
        seg_m = m_three.group(2).upper()
        seg_d = m_three.group(3).upper()
        month_unknown = seg_m in _PARTIAL_UNKNOWN_TOKENS
        day_unknown = seg_d in _PARTIAL_UNKNOWN_TOKENS
        if month_unknown and day_unknown:
            return datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        if day_unknown and not month_unknown and seg_m.isdigit():
            month = int(seg_m)
            if 1 <= month <= 12:
                last = calendar.monthrange(year, month)[1]
                return datetime.date(year, month, 1), datetime.date(year, month, last)
            return None
        if month_unknown and not day_unknown and seg_d.isdigit():
            return _known_day_unknown_month_span(year, int(seg_d))
        return None

    return None


def possible_clinical_date_span(
    category: str,
    raw_str: str,
    canonical_iso: Optional[str],
) -> Optional[Tuple[datetime.date, datetime.date]]:
    """
    Closed interval of dates a classified cell could still be.

    Single-table cohort evaluation must not call this to impute, include, or exclude a
    partial date. Cross-table strict order uses it only to decide whether two intervals
    are strictly separated. Exact dates collapse to a single day. Missing and illegal
    dates have no interval.
    """
    if category == "VALID_DATE":
        if not canonical_iso:
            return None
        try:
            day = datetime.date.fromisoformat(canonical_iso)
        except ValueError:
            return None
        return day, day
    if category != "PARTIAL_DATE":
        return None
    return _partial_possible_span(raw_str)


def _parse_finite_float_literal(raw_val: Any, *, column_name: str) -> float:
    if isinstance(raw_val, (bool, np.bool_)) or raw_val is None or isinstance(raw_val, (list, dict)):
        raise CohortValidationError(
            code="TYPE_MISMATCH",
            message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值必须为有限数值",
            extra={"column_name": column_name, "invalid_value": raw_val},
        )
    if isinstance(raw_val, (int, float, np.integer, np.floating)):
        fv = float(raw_val)
        if not math.isfinite(fv):
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值不能为 NaN 或无穷大",
                extra={"column_name": column_name},
            )
        return int(fv) if fv.is_integer() and isinstance(raw_val, (int, np.integer)) else fv
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s or s.lower() in NON_NUMERIC_STRING_LITERALS:
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值 '{raw_val}' 不是合法数值",
                extra={"column_name": column_name, "invalid_value": raw_val},
            )
        try:
            fv = float(s)
        except ValueError as exc:
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值 '{raw_val}' 不是合法数值",
                extra={"column_name": column_name, "invalid_value": raw_val},
            ) from exc
        if not math.isfinite(fv):
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值不能为 NaN 或无穷大",
                extra={"column_name": column_name},
            )
        return int(fv) if fv.is_integer() and "." not in s and "e" not in s.lower() else fv

    raise CohortValidationError(
        code="TYPE_MISMATCH",
        message=f"TYPE_MISMATCH: 数值列 '{column_name}' 的比较阈值类型不合法",
        extra={"column_name": column_name},
    )


def _normalize_categorical_scalar(raw_val: Any, *, column_name: str) -> str:
    if raw_val is None or isinstance(raw_val, (list, dict)):
        raise CohortValidationError(
            code="TYPE_MISMATCH",
            message=f"TYPE_MISMATCH: 列 '{column_name}' 的分类匹配值必须为标量字符串/编码",
            extra={"column_name": column_name, "invalid_value": raw_val},
        )
    if isinstance(raw_val, (bool, np.bool_)):
        return "True" if bool(raw_val) else "False"
    if isinstance(raw_val, (int, np.integer)):
        return str(int(raw_val))
    if isinstance(raw_val, (float, np.floating)):
        fv = float(raw_val)
        if not math.isfinite(fv):
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 列 '{column_name}' 的匹配值不能为 NaN/Inf",
                extra={"column_name": column_name},
            )
        if fv.is_integer():
            return str(int(fv))
        return str(fv)
    if isinstance(raw_val, str):
        return raw_val.strip()
    return str(raw_val).strip()


def compute_step_signature_sha256(
    criterion_type: str,
    logic: str,
    conditions: Sequence[CohortAtomicConditionSchema],
) -> str:
    """
    Compute canonical SHA-256 over `(criterion_type, logic, conditions)` so any edit to
    column, operator, or threshold automatically invalidates prior partial-date adjudications.
    """
    canonical_obj = {
        "criterion_type": criterion_type,
        "logic": logic,
        "conditions": [
            {
                "column_name": c.column_name,
                "operator": c.operator,
                "value": c.value,
            }
            for c in conditions
        ],
    }
    serialized = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def format_atomic_condition_label(
    cond: CohortAtomicConditionSchema,
    col_spec: ResolvedColumnSpec,
) -> str:
    col_title = f"{col_spec.label} ({cond.column_name})" if col_spec.label else cond.column_name
    op_sym = OPERATOR_DISPLAY_SYMBOLS.get(cond.operator, cond.operator)
    if cond.operator in ("is_null", "not_null"):
        return f"{col_title} {op_sym}"
    if cond.operator == "between" and isinstance(cond.value, list) and len(cond.value) == 2:
        unit_str = f" {col_spec.unit}" if col_spec.unit else ""
        return f"{col_title} {op_sym} [{cond.value[0]}, {cond.value[1]}]{unit_str}"
    if cond.operator in ("in", "not_in") and isinstance(cond.value, list):
        mapped = []
        for item in cond.value:
            key = str(item)
            meaning = col_spec.value_labels.get(key) if col_spec.value_labels else None
            mapped.append(f"{key}({meaning})" if meaning else key)
        return f"{col_title} {op_sym} [{', '.join(mapped)}]"

    val_str = str(cond.value)
    meaning = col_spec.value_labels.get(val_str) if col_spec.value_labels else None
    if meaning:
        val_str = f"{val_str} ({meaning})"
    elif col_spec.unit and col_spec.effective_data_type == "numeric":
        val_str = f"{val_str} {col_spec.unit}"
    return f"{col_title} {op_sym} {val_str}"


class CohortCompiler:
    """
    Validates and normalizes closed-set Cohort criteria against `#17` `DatasetVariable` profiles.
    Guarantees fixed `Inclusion -> Exclusion` execution order and zero dynamic code evaluation.
    """

    @classmethod
    def compile_atomic_condition(
        cls,
        raw_cond: Any,
        column_specs: Dict[str, ResolvedColumnSpec],
    ) -> CohortAtomicConditionSchema:
        if not isinstance(raw_cond, dict):
            raise CohortValidationError(
                code="INVALID_CRITERION_FORMAT",
                message="INVALID_CRITERION_FORMAT: 入排条件项必须为结构化 JSON 对象",
            )

        raw_col = raw_cond.get("column_name")
        if raw_col is None and "column" in raw_cond:
            raw_col = raw_cond.get("column")
        if not isinstance(raw_col, str) or not raw_col.strip():
            raise CohortValidationError(
                code="UNKNOWN_COLUMN",
                message="UNKNOWN_COLUMN: 入排条件缺少有效的目标列名 column_name",
            )
        col_name = raw_col.strip()
        if col_name not in column_specs:
            raise CohortValidationError(
                code="UNKNOWN_COLUMN",
                message=f"UNKNOWN_COLUMN: 数据集中不存在列 '{col_name}'（拒绝幻觉列名）",
                extra={"column_name": col_name, "available_columns": sorted(column_specs.keys())},
            )

        col_spec = column_specs[col_name]
        eff_type = col_spec.effective_data_type

        # Rule 4 (12/14 Q1): Explicit fail-closed rejection on free-text columns
        if eff_type in FREE_TEXT_DATA_TYPES:
            raise CohortValidationError(
                code="FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG",
                message=(
                    f"FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG: 列 '{col_name}' 的有效类型为自由文本 ({eff_type})。"
                    "首版入排仅支持已核对的结构化列，请先将自由文本人工整理或派生为结构化标志列后再筛选"
                ),
                extra={"column_name": col_name, "effective_data_type": eff_type},
            )

        if eff_type not in STRUCTURED_ALLOWED_TYPES:
            raise CohortValidationError(
                code="TYPE_MISMATCH",
                message=f"TYPE_MISMATCH: 列 '{col_name}' 的类型 '{eff_type}' 不支持直接入排筛选",
                extra={"column_name": col_name, "effective_data_type": eff_type},
            )

        raw_op = raw_cond.get("operator")
        if not isinstance(raw_op, str) or raw_op.strip() not in VALID_OPERATORS:
            raise CohortValidationError(
                code="INVALID_OPERATOR",
                message=(
                    f"INVALID_OPERATOR: 非法或未授权算子 '{raw_op}'；"
                    f"仅允许闭集算子 {list(VALID_OPERATORS)}（严禁任何代码注入或自由表达式）"
                ),
                extra={"column_name": col_name, "operator": raw_op},
            )
        op = raw_op.strip()
        raw_val = raw_cond.get("value")

        if op in ("is_null", "not_null"):
            norm_val: Any = None
        elif eff_type == "numeric":
            if op == "between":
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 数值列 '{col_name}' 的 between 算子必须提供长度为 2 的区间数组 [low, high]",
                        extra={"column_name": col_name, "operator": op},
                    )
                low = _parse_finite_float_literal(raw_val[0], column_name=col_name)
                high = _parse_finite_float_literal(raw_val[1], column_name=col_name)
                if float(low) > float(high):
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 数值列 '{col_name}' 的 between 区间下界 ({low}) 不能大于上界 ({high})",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [low, high]
            elif op in ("in", "not_in"):
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) == 0:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 数值列 '{col_name}' 的 {op} 算子必须提供非空数值列表",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [_parse_finite_float_literal(v, column_name=col_name) for v in raw_val]
            else:
                norm_val = _parse_finite_float_literal(raw_val, column_name=col_name)

        elif eff_type == "date":
            if op == "between":
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 日期列 '{col_name}' 的 between 算子必须提供 [start_date, end_date]",
                        extra={"column_name": col_name, "operator": op},
                    )
                d_low = parse_strict_iso_calendar_date(raw_val[0], column_name=col_name)
                d_high = parse_strict_iso_calendar_date(raw_val[1], column_name=col_name)
                if d_low > d_high:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 日期列 '{col_name}' 的起始日期 ({d_low}) 不能晚于结束日期 ({d_high})",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [d_low, d_high]
            elif op in ("in", "not_in"):
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) == 0:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 日期列 '{col_name}' 的 {op} 算子必须提供非空合法日期列表",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [parse_strict_iso_calendar_date(v, column_name=col_name) for v in raw_val]
            else:
                norm_val = parse_strict_iso_calendar_date(raw_val, column_name=col_name)

        elif eff_type == "ordinal":
            if op in RANGE_OPERATORS:
                if op == "between":
                    if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
                        raise CohortValidationError(
                            code="TYPE_MISMATCH",
                            message=f"TYPE_MISMATCH: 有序分类列 '{col_name}' 的 between 算子必须提供 [low, high]",
                            extra={"column_name": col_name, "operator": op},
                        )
                    low = _parse_finite_float_literal(raw_val[0], column_name=col_name)
                    high = _parse_finite_float_literal(raw_val[1], column_name=col_name)
                    if float(low) > float(high):
                        raise CohortValidationError(
                            code="TYPE_MISMATCH",
                            message=f"TYPE_MISMATCH: 有序分类列 '{col_name}' 的 between 下界不能大于上界",
                            extra={"column_name": col_name, "operator": op},
                        )
                    norm_val = [low, high]
                else:
                    norm_val = _parse_finite_float_literal(raw_val, column_name=col_name)
            elif op in ("in", "not_in"):
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) == 0:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 有序分类列 '{col_name}' 的 {op} 算子必须提供非空列表",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [_normalize_categorical_scalar(v, column_name=col_name) for v in raw_val]
            else:
                norm_val = _normalize_categorical_scalar(raw_val, column_name=col_name)

        else:
            # categorical, boolean, identifier: disallow range comparison operators
            if op in RANGE_OPERATORS:
                raise CohortValidationError(
                    code="TYPE_MISMATCH",
                    message=(
                        f"TYPE_MISMATCH: 列 '{col_name}' 的有效类型为 '{eff_type}'，"
                        f"不支持大小/区间比较算子 '{op}'"
                    ),
                    extra={
                        "column_name": col_name,
                        "effective_data_type": eff_type,
                        "operator": op,
                    },
                )
            if op in ("in", "not_in"):
                if not isinstance(raw_val, (list, tuple)) or len(raw_val) == 0:
                    raise CohortValidationError(
                        code="TYPE_MISMATCH",
                        message=f"TYPE_MISMATCH: 列 '{col_name}' 的 {op} 算子必须提供非空候选值列表",
                        extra={"column_name": col_name, "operator": op},
                    )
                norm_val = [_normalize_categorical_scalar(v, column_name=col_name) for v in raw_val]
            else:
                norm_val = _normalize_categorical_scalar(raw_val, column_name=col_name)

        return CohortAtomicConditionSchema(
            column_name=col_name,
            column_label=col_spec.label,
            effective_data_type=eff_type,
            operator=op,  # type: ignore[arg-type]
            value=norm_val,
        )

    @classmethod
    def compile_criteria(
        cls,
        raw_criteria: Any,
        column_specs: Dict[str, ResolvedColumnSpec],
        *,
        require_non_empty: bool = False,
    ) -> List[CompiledCohortStepSchema]:
        """
        Validate all criteria against closed-set operators and `#17` column types, then
        normalize into fixed **Inclusion (preserving intra-group order) -> Exclusion (preserving intra-group order)**.
        """
        if not isinstance(raw_criteria, list):
            raise CohortValidationError(
                code="EMPTY_CRITERIA",
                message="EMPTY_CRITERIA: criteria 必须为结构化条件数组",
            )
        if require_non_empty and len(raw_criteria) == 0:
            raise CohortValidationError(
                code="EMPTY_CRITERIA",
                message="EMPTY_CRITERIA: 至少需要配置 1 条结构化纳入或排除条件后才能固化人群",
            )

        parsed_inclusions: List[Tuple[Optional[str], Optional[str], str, List[CohortAtomicConditionSchema]]] = []
        parsed_exclusions: List[Tuple[Optional[str], Optional[str], str, List[CohortAtomicConditionSchema]]] = []
        seen_explicit_ids: Set[str] = set()

        for idx, raw_step in enumerate(raw_criteria):
            if not isinstance(raw_step, dict):
                raise CohortValidationError(
                    code="INVALID_CRITERION_FORMAT",
                    message=f"INVALID_CRITERION_FORMAT: 第 {idx + 1} 条入排条件必须为 JSON 对象",
                )

            raw_ctype = raw_step.get("criterion_type")
            if not isinstance(raw_ctype, str) or raw_ctype.strip().lower() not in VALID_CRITERION_TYPES:
                raise CohortValidationError(
                    code="INVALID_CRITERION_TYPE",
                    message=(
                        f"INVALID_CRITERION_TYPE: 第 {idx + 1} 条条件的 criterion_type='{raw_ctype}' 非法，"
                        "仅允许 'inclusion' 或 'exclusion'"
                    ),
                )
            ctype = raw_ctype.strip().lower()

            explicit_step_id: Optional[str] = None
            raw_sid = raw_step.get("step_id")
            if raw_sid is not None:
                if not isinstance(raw_sid, str) or not STEP_ID_PATTERN.match(raw_sid.strip()):
                    raise CohortValidationError(
                        code="INVALID_CRITERION_FORMAT",
                        message=(
                            f"INVALID_CRITERION_FORMAT: step_id='{raw_sid}' 格式非法"
                            "（仅允许字母、数字、下划线与连字符，长度 1-64）"
                        ),
                    )
                explicit_step_id = raw_sid.strip()
                if explicit_step_id in seen_explicit_ids:
                    raise CohortValidationError(
                        code="DUPLICATE_STEP_ID",
                        message=f"DUPLICATE_STEP_ID: 入排条件中存在重复的 step_id '{explicit_step_id}'",
                        extra={"step_id": explicit_step_id},
                    )
                seen_explicit_ids.add(explicit_step_id)

            raw_logic = raw_step.get("logic")
            if raw_logic is None:
                logic = "AND"
            elif isinstance(raw_logic, str) and raw_logic.strip().upper() in VALID_COMPOSITE_LOGICS:
                logic = raw_logic.strip().upper()
            else:
                raise CohortValidationError(
                    code="INVALID_OPERATOR",
                    message=f"INVALID_OPERATOR: 复合逻辑连接符 '{raw_logic}' 非法，仅允许 'AND' 或 'OR'",
                )

            if "conditions" in raw_step and raw_step["conditions"] is not None:
                raw_conds = raw_step["conditions"]
                if not isinstance(raw_conds, list) or len(raw_conds) == 0:
                    raise CohortValidationError(
                        code="EMPTY_CRITERIA",
                        message=f"EMPTY_CRITERIA: 第 {idx + 1} 条复合条件的 conditions 不能为空",
                    )
                compiled_conds = [cls.compile_atomic_condition(c, column_specs) for c in raw_conds]
            else:
                compiled_conds = [cls.compile_atomic_condition(raw_step, column_specs)]
                logic = "AND"

            raw_label = raw_step.get("label")
            custom_label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else None

            entry = (explicit_step_id, custom_label, logic, compiled_conds)
            if ctype == "inclusion":
                parsed_inclusions.append(entry)
            else:
                parsed_exclusions.append(entry)

        # Rule 7 (12/14 Q3): Fixed "All Inclusions First -> All Exclusions Second"
        ordered_entries = [
            ("inclusion", item) for item in parsed_inclusions
        ] + [
            ("exclusion", item) for item in parsed_exclusions
        ]

        compiled_steps: List[CompiledCohortStepSchema] = []
        used_ids: Set[str] = set(seen_explicit_ids)
        auto_counter = 1

        for order_idx, (ctype, (explicit_id, custom_label, logic, conds)) in enumerate(
            ordered_entries, start=1
        ):
            if explicit_id is not None:
                step_id = explicit_id
            else:
                while f"step_{auto_counter}" in used_ids:
                    auto_counter += 1
                step_id = f"step_{auto_counter}"
                used_ids.add(step_id)
                auto_counter += 1

            if custom_label:
                label = custom_label
            else:
                joiner = " 且 " if logic == "AND" else " 或 "
                cond_labels = [
                    format_atomic_condition_label(c, column_specs[c.column_name]) for c in conds
                ]
                prefix = "纳入" if ctype == "inclusion" else "排除"
                label = f"{prefix}：{joiner.join(cond_labels)}"

            sig = compute_step_signature_sha256(ctype, logic, conds)
            single = conds[0] if len(conds) == 1 else None

            compiled_steps.append(
                CompiledCohortStepSchema(
                    step_id=step_id,
                    step_order=order_idx,
                    criterion_type=ctype,  # type: ignore[arg-type]
                    label=label,
                    logic=logic,  # type: ignore[arg-type]
                    conditions=conds,
                    column_name=single.column_name if single else None,
                    operator=single.operator if single else None,
                    value=single.value if single else None,
                    step_signature_sha256=sig,
                )
            )

        return compiled_steps

    @classmethod
    def parse_natural_language_prompt(
        cls,
        prompt: str,
        column_specs: Dict[str, ResolvedColumnSpec],
        *,
        subject_key: str,
    ) -> List[CompiledCohortStepSchema]:
        """
        Deterministic `#17` codebook-grounded natural-language-to-structured-criteria parser.
        - Works 100% deterministically without requiring external LLM API keys.
        - Immediately rejects any reference to `#17` `text` / `free_text` columns with
          `HTTP 422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG`.
        - Immediately rejects unmapped unstructured free-text clinical concepts with
          `HTTP 422 UNMAPPED_UNSTRUCTURED_CRITERION`.
        """
        cleaned_prompt = (prompt or "").strip()
        if not cleaned_prompt:
            raise CohortValidationError(
                code="EMPTY_CRITERIA",
                message="EMPTY_CRITERIA: 自然语言入排描述不能为空",
            )

        prompt_lower = cleaned_prompt.lower()

        # 1. Fail-closed check for any `#17` free-text column name or Chinese label in the prompt
        hit_free_text_cols: List[str] = []
        for col_name, spec in column_specs.items():
            if spec.effective_data_type not in FREE_TEXT_DATA_TYPES:
                continue
            col_pattern = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(col_name.lower())}(?![A-Za-z0-9_])"
            )
            matched = bool(col_pattern.search(prompt_lower))
            if not matched and spec.label and len(spec.label.strip()) >= 2:
                if spec.label.strip().lower() in prompt_lower:
                    matched = True
            if matched:
                hit_free_text_cols.append(col_name)

        if hit_free_text_cols:
            raise CohortValidationError(
                code="FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG",
                message=(
                    f"FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG: 自然语言描述引用了自由文本列 {hit_free_text_cols}。"
                    "首版入排仅支持已核对的结构化列，请先将自由文本人工整理或派生为结构化标志列后再筛选"
                ),
                extra={"referenced_free_text_columns": hit_free_text_cols},
            )

        for kw in UNSTRUCTURED_NL_HINT_KEYWORDS:
            if kw in prompt_lower:
                raise CohortValidationError(
                    code="UNMAPPED_UNSTRUCTURED_CRITERION",
                    message=(
                        "UNMAPPED_UNSTRUCTURED_CRITERION: 首版入排仅支持已核对的结构化列，"
                        "请先将自由文本人工整理或派生为结构化标志列后再筛选"
                    ),
                    extra={"matched_keyword": kw},
                )

        candidate_specs = [
            spec
            for spec in column_specs.values()
            if spec.effective_data_type in STRUCTURED_ALLOWED_TYPES
            and spec.column_name != subject_key
        ]
        # Sort by longest column_name / label first to avoid prefix shadowing (e.g., PPROTFL before FL)
        candidate_specs.sort(
            key=lambda s: max(len(s.column_name), len((s.label or "").strip())),
            reverse=True,
        )

        raw_clauses = cls._split_nl_into_clauses(cleaned_prompt, candidate_specs)

        current_type = "inclusion"
        extracted_raw_steps: List[Dict[str, Any]] = []
        unmapped_clauses: List[str] = []

        for clause in raw_clauses:
            c_text = clause.strip()
            c_lower = c_text.lower()

            if re.match(
                r"^(?:排除标准|排除条件|排除|剔除|exclude|excluding|exclusion|except)\s*[:：]?\s*$",
                c_lower,
            ):
                current_type = "exclusion"
                continue
            if re.match(
                r"^(?:纳入标准|纳入条件|纳入|入选|入组|include|including|inclusion)\s*[:：]?\s*$",
                c_lower,
            ):
                current_type = "inclusion"
                continue

            if (
                re.search(
                    r"^(?:且|同时|并|但|但是)?\s*(?:排除标准|排除条件|排除|剔除|(?:exclude|excluding|exclusion|except)\b)",
                    c_lower,
                )
                or (
                    any(tok in c_text for tok in ("排除", "剔除"))
                    and not any(tok in c_text for tok in ("纳入", "入选", "入组"))
                )
            ):
                current_type = "exclusion"
            elif (
                re.search(
                    r"^(?:且|同时|并)?\s*(?:纳入标准|纳入条件|纳入|入选|入组|(?:include|including|inclusion)\b)",
                    c_lower,
                )
                or (
                    any(tok in c_text for tok in ("纳入", "入选", "入组"))
                    and not any(tok in c_text for tok in ("排除", "剔除"))
                )
            ):
                current_type = "inclusion"

            matched_spec = cls._match_structured_column_in_clause(c_text, candidate_specs)
            if matched_spec is None:
                unmapped_clauses.append(c_text)
                continue

            op, val, consumed_ok = cls._extract_operator_and_value_with_full_consumption(
                c_text,
                matched_spec,
                candidate_specs,
            )
            if not consumed_ok:
                unmapped_clauses.append(c_text)
                continue

            extracted_raw_steps.append(
                {
                    "criterion_type": current_type,
                    "column_name": matched_spec.column_name,
                    "operator": op,
                    "value": val,
                }
            )

        if unmapped_clauses or not extracted_raw_steps:
            raise CohortValidationError(
                code="UNMAPPED_UNSTRUCTURED_CRITERION",
                message=(
                    "UNMAPPED_UNSTRUCTURED_CRITERION: 无法将自然语言子句确定性映射至现有结构化列："
                    f"{unmapped_clauses or [cleaned_prompt]}。"
                    "首版入排仅支持已核对的结构化列，请先将自由文本人工整理或派生为结构化标志列后再筛选"
                ),
                extra={"unmapped_clauses": unmapped_clauses or [cleaned_prompt]},
            )

        return cls.compile_criteria(
            extracted_raw_steps,
            column_specs,
            require_non_empty=True,
        )

    @classmethod
    def _split_nl_into_clauses(
        cls,
        prompt: str,
        candidate_specs: Sequence[ResolvedColumnSpec],
    ) -> List[str]:
        """
        Segment a natural-language prompt into atomic clinical clauses across Chinese & English
        delimiters and conjunctions (`；`, `;`, `\n`, `。`, `，`, `,`, `且`, `并且`, `同时`, `以及`,
        `另外`, `并排除`, `且排除`, `但排除`, `但是排除`, `and`, `with`, `excluding`, `except`) while
        preserving:
        1. Bracketed / parenthesized / quoted expressions (`in (0, 1)`, `in ['Y', 'N']`);
        2. `between X and Y` / `介于 X 和/与/至/到 Y (之间)` / `在 X 到/至/与/和 Y 之间`;
        3. Unbracketed `in a, b` / `not in a, b` scalar value lists (`ECOG in 0, 1`).
        """
        protected_spans: List[str] = []

        def _stash_span(match_obj: re.Match[str]) -> str:
            idx = len(protected_spans)
            protected_spans.append(match_obj.group(0))
            return f"\ue002{idx}\ue003"

        # 1. Stash quoted strings and bracketed/parenthesized lists so inner commas/conjunctions stay intact
        working = re.sub(
            r"'[^']*'|\"[^\"]*\"|“[^”]*”|‘[^’]*’|\[[^\]]*\]|\([^\)]*\)|（[^）]*）",
            _stash_span,
            prompt,
        )

        # 2. Protect `between X and Y` and Chinese `介于/在 X 和/与 Y` range connectors
        working = re.sub(
            r"(?i)\bbetween\s+[^\s,;；，]+\s+and\s+[^\s,;；，]+",
            _stash_span,
            working,
        )
        working = re.sub(
            r"(?:介于|在)\s*[^\s,;；，]+?\s*(?:和|与)\s*[^\s,;；，]+",
            _stash_span,
            working,
        )

        # 3. Split on primary delimiters and conjunctions (keeping exclusion keywords attached to the right clause)
        conjunction_split_re = re.compile(
            r"[；;\n。]+"
            r"|(?:\s*(?:并且|同时|以及|另外|而且|但是|但|且|并)\s*(?=排除|剔除))"
            r"|(?i:\s*(?:\band\b\s*)?(?=\b(?:excluding|except)\b))"
            r"|(?:\s*(?:并且|同时|以及|另外|而且|且)\s*)"
            r"|(?i:\s+\b(?:and|with)\b\s+)"
        )
        coarse_chunks = [seg.strip() for seg in conjunction_split_re.split(working) if seg and seg.strip()]

        col_names_lower = {s.column_name.lower() for s in candidate_specs}
        col_labels_lower = [
            (s.label or "").strip().lower()
            for s in candidate_specs
            if s.label and len(s.label.strip()) >= 2
        ]

        def _restore_sentinels(text_piece: str) -> str:
            return re.sub(
                r"\ue002(\d+)\ue003",
                lambda m: protected_spans[int(m.group(1))],
                text_piece,
            ).strip()

        def _is_unbracketed_in_prefix(piece: str) -> bool:
            return bool(
                re.search(
                    r"(?i)(?:\bnot\s+in\b|\bin\b|不属于|属于)\s+[^;；=<>!]+$",
                    piece.strip(),
                )
            )

        def _is_bare_scalar_list_item(piece: str) -> bool:
            s = piece.strip()
            if not s:
                return False
            s_low = s.lower()
            if re.match(
                r"^(?:纳入|入选|入组|排除|剔除|include|including|inclusion|exclude|excluding|exclusion|except)\b",
                s_low,
            ) or any(s.startswith(p) for p in ("纳入", "入选", "入组", "排除", "剔除")):
                return False
            if any(op_sym in s for op_sym in ("=", "!=", ">", "<", "≥", "≤", "≠", "等于", "大于", "小于", "介于", "属于")):
                return False
            if s_low in col_names_lower:
                return False
            if any(lbl in s_low for lbl in col_labels_lower):
                return False
            if re.match(r"^(?:'[^']*'|\"[^\"]*\"|“[^”]*”|‘[^’]*’|[+-]?\d+(?:\.\d+)?|[A-Za-z0-9_+-]{1,16})$", s):
                return True
            return False

        final_clauses: List[str] = []
        for chunk in coarse_chunks:
            comma_parts = [p.strip() for p in re.split(r"[,，]+", chunk) if p and p.strip()]
            merged_parts: List[str] = []
            for part in comma_parts:
                restored_part = _restore_sentinels(part)
                if (
                    merged_parts
                    and _is_unbracketed_in_prefix(merged_parts[-1])
                    and _is_bare_scalar_list_item(restored_part)
                ):
                    merged_parts[-1] = f"{merged_parts[-1]}, {restored_part}"
                else:
                    merged_parts.append(restored_part)
            final_clauses.extend(merged_parts)

        return [c for c in final_clauses if c]

    @staticmethod
    def _match_structured_column_in_clause(
        clause: str,
        candidate_specs: Sequence[ResolvedColumnSpec],
    ) -> Optional[ResolvedColumnSpec]:
        clause_lower = clause.lower()

        # 1. Exact ASCII token match on `column_name`
        for spec in candidate_specs:
            pat = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(spec.column_name.lower())}(?![A-Za-z0-9_])"
            )
            if pat.search(clause_lower):
                return spec

        # 2. Match `#17` Chinese/clinical `label`
        for spec in candidate_specs:
            lbl = (spec.label or "").strip()
            if len(lbl) >= 2 and lbl.lower() in clause_lower:
                return spec

        # 3. Match unique `#17` `value_labels` meaning (e.g. "已随机" -> RANDFL="Y")
        meaning_hits: List[ResolvedColumnSpec] = []
        for spec in candidate_specs:
            if not spec.value_labels:
                continue
            for meaning in spec.value_labels.values():
                m_clean = (meaning or "").strip()
                if len(m_clean) >= 2 and m_clean.lower() in clause_lower:
                    meaning_hits.append(spec)
                    break
        if len(meaning_hits) == 1:
            return meaning_hits[0]

        return None

    @classmethod
    def _extract_operator_and_value_with_full_consumption(
        cls,
        clause: str,
        spec: ResolvedColumnSpec,
        candidate_specs: Sequence[ResolvedColumnSpec],
    ) -> Tuple[str, Any, bool]:
        """
        Extract `(operator, value)` for `spec` from `clause` AND verify 100% of `clause` is
        accounted for by `(polarity prefix + column name/label + operator + value + unit)`.
        Returns `(operator, value, fully_consumed)`.
        """
        # Reject if two DIFFERENT structured columns are jammed into one unseparated clause
        distinct_col_hits: Set[str] = set()
        c_lower_full = clause.lower()
        for cand in candidate_specs:
            pat = re.compile(
                rf"(?<![A-Za-z0-9_]){re.escape(cand.column_name.lower())}(?![A-Za-z0-9_])"
            )
            if pat.search(c_lower_full):
                distinct_col_hits.add(cand.column_name)
            elif cand.label and len(cand.label.strip()) >= 2 and cand.label.strip().lower() in c_lower_full:
                distinct_col_hits.add(cand.column_name)
        if len(distinct_col_hits) > 1:
            return "eq", None, False

        # Strip optional leading inclusion/exclusion polarity & framing prefix
        residual = clause.strip()
        residual = re.sub(
            r"(?i)^(?:且|同时|并|但|但是)?\s*"
            r"(?:纳入标准|纳入条件|纳入|入选|入组|排除标准|排除条件|排除|剔除|"
            r"(?:include|including|inclusion|exclude|excluding|exclusion|except)\b)"
            r"\s*[:：]?\s*(?:受试者|患者|人群|(?:subjects|patients)\b)?\s*",
            "",
            residual,
        ).strip()

        # Strip matched column name and/or `#17` Chinese label (including optional parentheses `(COL)`)
        col_pat = re.compile(
            rf"[\(（]?\s*(?<![A-Za-z0-9_]){re.escape(spec.column_name)}(?![A-Za-z0-9_])\s*[\)）]?",
            re.I,
        )
        residual = col_pat.sub(" ", residual, count=1).strip()
        if spec.label and len(spec.label.strip()) >= 2:
            lbl_pat = re.compile(re.escape(spec.label.strip()), re.I)
            residual = lbl_pat.sub(" ", residual, count=1).strip()

        op, val, op_val_residual = cls._consume_operator_and_value_span(residual, clause, spec)

        # Strip optional unit (e.g., 岁, 月, 天) and harmless grammatical particles
        cleaned_tail = op_val_residual.strip()
        if spec.unit and spec.unit.strip():
            cleaned_tail = re.sub(re.escape(spec.unit.strip()), " ", cleaned_tail, flags=re.I)
        cleaned_tail = re.sub(
            r"(?i)^(?:\s*(?:岁|月|天|年|者|的受试者|的患者|受试者|患者|的|之间|\b(?:years?\s*old|years?|months?|days?|subjects?|patients?)\b)\s*)+$",
            "",
            cleaned_tail.strip(),
        ).strip()

        return op, val, (cleaned_tail == "")

    @staticmethod
    def _consume_operator_and_value_span(
        residual: str,
        full_clause: str,
        spec: ResolvedColumnSpec,
    ) -> Tuple[str, Any, str]:
        """Match and remove the exact `(operator + value)` span from `residual`, returning `(op, val, leftover)`."""
        # 1. Nullity operators
        m_not_null = re.search(
            r"(?i)(?:不为空|非空|\bis\s+not\s+null\b|\bnot\s+null\b|\bnot_null\b)",
            residual,
        )
        if m_not_null:
            left = (residual[: m_not_null.start()] + " " + residual[m_not_null.end() :]).strip()
            return "not_null", None, left

        m_is_null = re.search(
            r"(?i)(?:为空|缺失|\bis\s+null\b|\bis_null\b)",
            residual,
        )
        if m_is_null:
            left = (residual[: m_is_null.start()] + " " + residual[m_is_null.end() :]).strip()
            return "is_null", None, left

        eff = spec.effective_data_type

        # 2. Numeric columns
        if eff == "numeric":
            # Bracketed or unbracketed `in` / `not in` on numeric column (e.g., `AGE in (18, 20)` or `in 0, 1`)
            m_num_in = re.search(
                r"(?i)(\bnot\s+in\b|\bin\b|不属于|属于)\s*(?:[\[\(（]([^\]\)）]+)[\]\)）]|([+-]?\d+(?:\.\d+)?(?:\s*[,，、]\s*[+-]?\d+(?:\.\d+)?)*))",
                residual,
            )
            if m_num_in:
                op_kw = m_num_in.group(1).lower()
                raw_list_str = m_num_in.group(2) if m_num_in.group(2) is not None else m_num_in.group(3)
                tokens = [t.strip() for t in re.split(r"[,，、]+", raw_list_str) if t.strip()]
                nums_parsed: List[Any] = []
                for tok in tokens:
                    try:
                        nums_parsed.append(int(tok) if "." not in tok else float(tok))
                    except ValueError as exc:
                        raise CohortValidationError(
                            code="TYPE_MISMATCH",
                            message=f"TYPE_MISMATCH: 数值列 '{spec.column_name}' 的集合元素 '{tok}' 不是合法数值",
                            extra={"column_name": spec.column_name, "invalid_value": tok},
                        ) from exc
                op_name = "not_in" if ("not" in op_kw or "不属于" in op_kw) else "in"
                left = (residual[: m_num_in.start()] + " " + residual[m_num_in.end() :]).strip()
                return op_name, nums_parsed, left

            m_between = re.search(
                r"(?i)(?:在|介于|\bbetween\b|\bfrom\b)?\s*(-?\d+(?:\.\d+)?)\s*(?:岁|月|天|kg|mg)?\s*(?:至|到|~|～|和|与|\band\b|\bto\b|-)\s*(-?\d+(?:\.\d+)?)\s*(?:岁|月|天|kg|mg)?(?:\s*之间)?",
                residual,
            )
            if m_between and (
                any(
                    k in residual.lower()
                    for k in ("介于", "between", "至", "到", "~", "～", "之间", " and ", " to ")
                )
                or re.search(r"\d+\s*-\s*\d+\s*(?:岁|月|天)", residual.lower())
            ):
                low = float(m_between.group(1))
                high = float(m_between.group(2))
                left = (residual[: m_between.start()] + " " + residual[m_between.end() :]).strip()
                return "between", [low, high], left

            m_cmp = re.search(
                r"(?i)(>=|<=|!=|==|=|>|<|≥|≤|≠|<>|大于等于|不少于|不低于|至少|满|小于等于|不超过|不高于|至多|不等于|大于|高于|超过|小于|低于|未满|等于|为|是)?\s*(-?\d+(?:\.\d+)?)",
                residual,
            )
            if not m_cmp:
                raise CohortValidationError(
                    code="TYPE_MISMATCH",
                    message=f"TYPE_MISMATCH: 未能在子句 '{full_clause}' 中提取数值列 '{spec.column_name}' 的数值阈值",
                    extra={"column_name": spec.column_name, "clause": full_clause},
                )
            op_tok = (m_cmp.group(1) or "=").strip().lower()
            num_txt = m_cmp.group(2)
            num_val: Any = int(num_txt) if "." not in num_txt else float(num_txt)

            if op_tok in (">=", "≥", "大于等于", "不少于", "不低于", "至少", "满"):
                op_res = "gte"
            elif op_tok in ("<=", "≤", "小于等于", "不超过", "不高于", "至多"):
                op_res = "lte"
            elif op_tok in ("!=", "≠", "<>", "不等于"):
                op_res = "neq"
            elif op_tok in (">", "大于", "高于", "超过"):
                op_res = "gt"
            elif op_tok in ("<", "小于", "低于", "未满"):
                op_res = "lt"
            else:
                op_res = "eq"

            left = (residual[: m_cmp.start()] + " " + residual[m_cmp.end() :]).strip()
            return op_res, num_val, left

        # 3. Date columns
        if eff == "date":
            m_dt_between = re.search(
                r"(?i)(?:在|介于|\bbetween\b|\bfrom\b)?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s*(?:至|到|~|～|和|与|\band\b|\bto\b)\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})(?:\s*之间)?",
                residual,
            )
            if m_dt_between:
                left = (residual[: m_dt_between.start()] + " " + residual[m_dt_between.end() :]).strip()
                return "between", [m_dt_between.group(1), m_dt_between.group(2)], left

            m_dt_cmp = re.search(
                r"(?i)(>=|<=|!=|==|=|>|<|≥|≤|≠|不早于|自|之后（含）|不晚于|截止|之前（含）|晚于|之后|早于|之前|不等于|等于|为|是)?\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s*(?:起)?",
                residual,
            )
            if m_dt_cmp:
                op_tok = (m_dt_cmp.group(1) or "=").strip().lower()
                dt_tok = m_dt_cmp.group(2)
                if op_tok in (">=", "≥", "不早于", "自", "之后（含）") or "起" in m_dt_cmp.group(0):
                    op_res = "gte"
                elif op_tok in ("<=", "≤", "不晚于", "截止", "之前（含）"):
                    op_res = "lte"
                elif op_tok in (">", "晚于", "之后"):
                    op_res = "gt"
                elif op_tok in ("<", "早于", "之前"):
                    op_res = "lt"
                elif op_tok in ("!=", "≠", "不等于"):
                    op_res = "neq"
                else:
                    op_res = "eq"
                left = (residual[: m_dt_cmp.start()] + " " + residual[m_dt_cmp.end() :]).strip()
                return op_res, dt_tok, left

            partial_or_bad = re.findall(r"\d{4}(?:[-/][A-Za-z0-9?]+){0,2}", residual)
            if partial_or_bad:
                bad_tok = partial_or_bad[-1]
                raise CohortValidationError(
                    code="INVALID_DATE_LITERAL",
                    message=(
                        f"INVALID_DATE_LITERAL: 日期列 '{spec.column_name}' 在子句 '{full_clause}' "
                        f"中的日期阈值 '{bad_tok}' 不是完整合法的 YYYY-MM-DD 日期"
                    ),
                    extra={"column_name": spec.column_name, "invalid_literal": bad_tok},
                )
            raise CohortValidationError(
                code="UNMAPPED_UNSTRUCTURED_CRITERION",
                message=f"UNMAPPED_UNSTRUCTURED_CRITERION: 未能在子句 '{full_clause}' 中提取日期列 '{spec.column_name}' 的合法日期阈值",
                extra={"column_name": spec.column_name, "clause": full_clause},
            )

        # 4. Ordinal range comparisons (when numeric thresholds are given with >, >=, <, <=, between)
        if eff == "ordinal":
            m_ord_cmp = re.search(
                r"(?i)(>=|<=|>|<|≥|≤|大于等于|不少于|不低于|小于等于|不超过|不高于|大于|高于|小于|低于)\s*(-?\d+(?:\.\d+)?)",
                residual,
            )
            if m_ord_cmp:
                op_tok = m_ord_cmp.group(1).strip().lower()
                num_txt = m_ord_cmp.group(2)
                num_val = int(num_txt) if "." not in num_txt else float(num_txt)
                if op_tok in (">=", "≥", "大于等于", "不少于", "不低于"):
                    op_res = "gte"
                elif op_tok in ("<=", "≤", "小于等于", "不超过", "不高于"):
                    op_res = "lte"
                elif op_tok in (">", "大于", "高于"):
                    op_res = "gt"
                else:
                    op_res = "lt"
                left = (residual[: m_ord_cmp.start()] + " " + residual[m_ord_cmp.end() :]).strip()
                return op_res, num_val, left

        # 5. Categorical / ordinal / boolean / identifier
        # 5a. Bracketed OR unbracketed `in` / `not_in` (e.g., `ECOG in (0, 1)`, `ECOG in [0, 1]`, `ECOG in 0, 1`)
        m_list = re.search(
            r"(?i)(\bnot\s+in\b|\bin\b|不属于|属于)\s*(?:[\[\(（]([^\]\)）]+)[\]\)）]|([A-Za-z0-9_+'\"“”‘’+-]+(?:\s*[,，、/]\s*[A-Za-z0-9_+'\"“”‘’+-]+)*))",
            residual,
        )
        if m_list:
            op_kw = m_list.group(1).lower()
            body = m_list.group(2) if m_list.group(2) is not None else m_list.group(3)
            items = [
                tok.strip().strip("'\"“”‘’")
                for tok in re.split(r"[,，、/或]+", body)
                if tok.strip().strip("'\"“”‘’")
            ]
            if items:
                op_res = "not_in" if ("not" in op_kw or "不属于" in op_kw) else "in"
                left = (residual[: m_list.start()] + " " + residual[m_list.end() :]).strip()
                return op_res, items, left

        # 5b. Explicit quoted scalar or multi-quoted list
        m_quoted_op = re.search(
            r"(?i)(!=|==|=|≠|<>|不等于|等于|为|是|非)?\s*(['\"“”‘’][^'\"“”‘’]+['\"“”‘’](?:\s*(?:,|，|、|/|或|\bor\b)\s*['\"“”‘’][^'\"“”‘’]+['\"“”‘’])*)",
            residual,
        )
        if m_quoted_op:
            op_tok = (m_quoted_op.group(1) or "=").strip().lower()
            is_neg = op_tok in ("!=", "≠", "<>", "不等于", "非")
            q_vals = [
                v.strip()
                for v in re.findall(r"['\"“”‘’]([^'\"“”‘’]+)['\"“”‘’]", m_quoted_op.group(2))
                if v.strip()
            ]
            if q_vals:
                left = (residual[: m_quoted_op.start()] + " " + residual[m_quoted_op.end() :]).strip()
                if len(q_vals) > 1:
                    return ("not_in" if is_neg else "in"), q_vals, left
                return ("neq" if is_neg else "eq"), q_vals[0], left

        # 5c. Explicit `= VALUE` / `!= VALUE` / `为 VALUE`
        m_assign = re.search(
            r"(?i)(!=|==|=|≠|<>|不等于|等于|为|是)\s*([A-Za-z0-9_+-]+)",
            residual,
        )
        if m_assign:
            op_tok = m_assign.group(1).strip().lower()
            is_neg = op_tok in ("!=", "≠", "<>", "不等于")
            val_tok = m_assign.group(2).strip()
            if val_tok.lower() != spec.column_name.lower():
                left = (residual[: m_assign.start()] + " " + residual[m_assign.end() :]).strip()
                return ("neq" if is_neg else "eq"), val_tok, left

        # 5d. Reverse lookup against `#17` `value_labels` (`code -> meaning`)
        if spec.value_labels:
            for code_key, meaning in sorted(
                spec.value_labels.items(),
                key=lambda kv: len((kv[1] or "").strip()),
                reverse=True,
            ):
                m_clean = (meaning or "").strip()
                if not m_clean:
                    continue
                m_lbl = re.search(
                    rf"(?i)(!=|≠|<>|不等于|非|==|=|等于|为|是)?\s*{re.escape(m_clean)}",
                    residual,
                )
                if m_lbl:
                    op_tok = (m_lbl.group(1) or "=").strip().lower()
                    is_neg = op_tok in ("!=", "≠", "<>", "不等于", "非")
                    left = (residual[: m_lbl.start()] + " " + residual[m_lbl.end() :]).strip()
                    return ("neq" if is_neg else "eq"), code_key, left

            for code_key in sorted(spec.value_labels.keys(), key=len, reverse=True):
                if code_key.lower() == spec.column_name.lower():
                    continue
                m_code = re.search(
                    rf"(?i)(!=|≠|<>|不等于|非|==|=|等于|为|是)?\s*(?<![A-Za-z0-9_]){re.escape(code_key)}(?![A-Za-z0-9_])",
                    residual,
                )
                if m_code:
                    op_tok = (m_code.group(1) or "=").strip().lower()
                    is_neg = op_tok in ("!=", "≠", "<>", "不等于", "非")
                    left = (residual[: m_code.start()] + " " + residual[m_code.end() :]).strip()
                    return ("neq" if is_neg else "eq"), code_key, left

        raise CohortValidationError(
            code="UNMAPPED_UNSTRUCTURED_CRITERION",
            message=(
                f"UNMAPPED_UNSTRUCTURED_CRITERION: 未能在子句 '{full_clause}' 中提取列 '{spec.column_name}' 的明确取值"
            ),
            extra={"column_name": spec.column_name, "clause": full_clause},
        )
