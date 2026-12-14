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

        # Split into clauses while tracking current criterion_type context ("inclusion" -> "exclusion")
        raw_clauses = [
            seg.strip()
            for seg in re.split(r"[；;\n。]+|(?<!\d),(?!\d)|，", cleaned_prompt)
            if seg and seg.strip()
        ]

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

        current_type = "inclusion"
        extracted_raw_steps: List[Dict[str, Any]] = []
        unmapped_clauses: List[str] = []

        for clause in raw_clauses:
            c_text = clause.strip()
            c_lower = c_text.lower()

            if re.match(r"^(排除标准|排除条件|排除|剔除|exclude|exclusion)\s*[:：]?\s*$", c_lower):
                current_type = "exclusion"
                continue
            if re.match(r"^(纳入标准|纳入条件|纳入|入选|入组|include|inclusion)\s*[:：]?\s*$", c_lower):
                current_type = "inclusion"
                continue

            if (
                re.search(
                    r"^(?:且|同时|并)?\s*(?:排除标准|排除条件|排除|剔除|(?:exclude|excluding)\b)",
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
                    r"^(?:且|同时|并)?\s*(?:纳入标准|纳入条件|纳入|入选|入组|(?:include|including)\b)",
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

            op, val = cls._extract_operator_and_value_from_clause(c_text, matched_spec)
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

    @staticmethod
    def _extract_operator_and_value_from_clause(
        clause: str,
        spec: ResolvedColumnSpec,
    ) -> Tuple[str, Any]:
        c_lower = clause.lower()

        # Nullity operators
        if any(tok in c_lower for tok in ("不为空", "非空", "not null", "is not null", "not_null")):
            return "not_null", None
        if any(tok in c_lower for tok in ("为空", "缺失", "is null", "is_null")):
            return "is_null", None

        eff = spec.effective_data_type

        if eff == "numeric":
            m_between = re.search(
                r"(?:介于|between|\bfrom\b)?\s*(-?\d+(?:\.\d+)?)\s*(?:岁|月|天|kg|mg)?\s*(?:至|到|~|～|和|and|-)\s*(-?\d+(?:\.\d+)?)",
                c_lower,
            )
            if m_between and (
                any(k in c_lower for k in ("介于", "between", "至", "到", "~", "～"))
                or re.search(r"\d+\s*-\s*\d+\s*(?:岁|月|天)", c_lower)
            ):
                return "between", [float(m_between.group(1)), float(m_between.group(2))]

            nums = re.findall(r"-?\d+(?:\.\d+)?", clause)
            if not nums:
                raise CohortValidationError(
                    code="TYPE_MISMATCH",
                    message=f"TYPE_MISMATCH: 未能在子句 '{clause}' 中提取数值列 '{spec.column_name}' 的数值阈值",
                    extra={"column_name": spec.column_name, "clause": clause},
                )
            num_val: Any = int(nums[-1]) if "." not in nums[-1] else float(nums[-1])

            if any(k in c_lower for k in (">=", "≥", "大于等于", "不少于", "不低于", "至少", "满")):
                return "gte", num_val
            if any(k in c_lower for k in ("<=", "≤", "小于等于", "不超过", "不高于", "至多")):
                return "lte", num_val
            if any(k in c_lower for k in ("!=", "≠", "<>", "不等于")):
                return "neq", num_val
            if any(k in c_lower for k in (">", "大于", "高于", "超过")):
                return "gt", num_val
            if any(k in c_lower for k in ("<", "小于", "低于", "未满")):
                return "lt", num_val
            return "eq", num_val

        if eff == "date":
            date_tokens = re.findall(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", clause)
            if len(date_tokens) >= 2 and any(
                k in c_lower for k in ("介于", "between", "至", "到", "~", "～", "and")
            ):
                return "between", [date_tokens[0], date_tokens[1]]
            if len(date_tokens) >= 1:
                dt_tok = date_tokens[-1]
                if any(k in c_lower for k in (">=", "≥", "不早于", "自", "起", "之后（含）")):
                    return "gte", dt_tok
                if any(k in c_lower for k in ("<=", "≤", "不晚于", "截止", "之前（含）")):
                    return "lte", dt_tok
                if any(k in c_lower for k in (">", "晚于", "之后")):
                    return "gt", dt_tok
                if any(k in c_lower for k in ("<", "早于", "之前")):
                    return "lt", dt_tok
                if any(k in c_lower for k in ("!=", "≠", "不等于")):
                    return "neq", dt_tok
                return "eq", dt_tok

            # Partial or invalid date literal typed in NL clause -> trigger INVALID_DATE_LITERAL
            partial_or_bad = re.findall(r"\d{4}(?:[-/][A-Za-z0-9?]+){0,2}", clause)
            bad_tok = partial_or_bad[-1] if partial_or_bad else clause
            raise CohortValidationError(
                code="INVALID_DATE_LITERAL",
                message=(
                    f"INVALID_DATE_LITERAL: 日期列 '{spec.column_name}' 在子句 '{clause}' "
                    f"中的日期阈值 '{bad_tok}' 不是完整合法的 YYYY-MM-DD 日期"
                ),
                extra={"column_name": spec.column_name, "invalid_literal": bad_tok},
            )

        # Categorical / ordinal / boolean / identifier
        is_negated = any(k in c_lower for k in ("!=", "≠", "<>", "不等于", "不属于", "not in", "非"))

        # Bracketed/parenthesized list for `in` / `not_in`
        m_list = re.search(r"(?:\bin\b|\bnot\s+in\b|属于|不属于)\s*[\[\(（]([^\]\)）]+)[\]\)）]", clause, re.I)
        if m_list:
            items = [
                tok.strip().strip("'\"“”‘’")
                for tok in re.split(r"[,，、/或]+", m_list.group(1))
                if tok.strip().strip("'\"“”‘’")
            ]
            if items:
                return ("not_in" if ("not" in c_lower or "不属于" in c_lower) else "in"), items

        # Explicit quoted literal e.g. 'Y' or "M"
        quoted = re.findall(r"['\"“”‘’]([^'\"“”‘’]+)['\"“”‘’]", clause)
        if quoted:
            if len(quoted) > 1:
                return ("not_in" if is_negated else "in"), quoted
            return ("neq" if is_negated else "eq"), quoted[0].strip()

        # Explicit `= VALUE` or `== VALUE` or `!= VALUE`
        m_assign = re.search(
            r"(?:!=|==|=|≠|<>|等于|不等于|为|是)\s*([A-Za-z0-9_+-]+)",
            clause,
        )
        if m_assign:
            val_tok = m_assign.group(1).strip()
            if val_tok.lower() != spec.column_name.lower():
                return ("neq" if is_negated else "eq"), val_tok

        # Reverse lookup against `#17` `value_labels` (`code -> meaning`)
        if spec.value_labels:
            for code_key, meaning in spec.value_labels.items():
                m_clean = (meaning or "").strip()
                if m_clean and m_clean.lower() in c_lower:
                    return ("neq" if is_negated else "eq"), code_key
            for code_key in spec.value_labels.keys():
                pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(code_key)}(?![A-Za-z0-9_])", re.I)
                if pat.search(clause) and code_key.lower() != spec.column_name.lower():
                    return ("neq" if is_negated else "eq"), code_key

        raise CohortValidationError(
            code="UNMAPPED_UNSTRUCTURED_CRITERION",
            message=(
                f"UNMAPPED_UNSTRUCTURED_CRITERION: 未能在子句 '{clause}' 中提取列 '{spec.column_name}' 的明确取值"
            ),
            extra={"column_name": spec.column_name, "clause": clause},
        )
