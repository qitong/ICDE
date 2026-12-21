"""Pure descriptive aggregation on the existing read-only cohort loading path."""

from collections import Counter
import math
from typing import List

import pandas as pd
from sqlalchemy.orm import Session

from app.models.dataset import Dataset
from app.schemas.baseline_preview import (
    BaselineCategory, BaselineGroup, BaselinePreviewRequest, BaselinePreviewResponse,
    BaselineStatistic, BaselineVariable,
)
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import CohortValidationError, is_column_missing_cell
from app.services.cohort_engine import CohortEngine


def _reject(code: str, message: str) -> None:
    raise CohortValidationError(code=code, message=f"{code}: {message}")


def _numeric(value: object, column: str) -> float:
    if isinstance(value, bool):
        _reject("INVALID_NUMERIC_VALUE", f"数值列 {column} 含无法解析的值")
    try:
        number = float(value)
    except (TypeError, ValueError):
        _reject("INVALID_NUMERIC_VALUE", f"数值列 {column} 含无法解析的值")
    if not math.isfinite(number):
        _reject("INVALID_NUMERIC_VALUE", f"数值列 {column} 含非有限值")
    return number


def build_baseline_preview(
    db: Session, dataset: Dataset, request: BaselinePreviewRequest
) -> BaselinePreviewResponse:
    # CohortEngine enforces file ownership, RAW digest invariance and unique, nonempty
    # subject keys before this function sees any values. It never persists a draft.
    ctx = CohortEngine.load_context(db, dataset, file_id=request.file_id)
    specs = ctx.column_specs
    group_col = request.group_column.strip()
    if group_col not in specs:
        _reject("UNKNOWN_GROUP_COLUMN", "分组列不存在")
    group_spec = specs[group_col]
    if group_col == ctx.subject_key or group_spec.clinical_role == "primary_key" or group_spec.effective_data_type not in ("categorical", "ordinal"):
        _reject("INVALID_GROUP_COLUMN", "分组列须为非主键分类/有序分类列")

    selected = [c.strip() for c in request.analysis_columns]
    if len(set(selected)) != len(selected) or any(not c for c in selected):
        _reject("INVALID_ANALYSIS_COLUMNS", "分析列不可为空或重复")
    for col in selected:
        if col not in specs:
            _reject("UNKNOWN_ANALYSIS_COLUMN", f"分析列 {col} 不存在")
        spec = specs[col]
        if col in (ctx.subject_key, group_col) or spec.clinical_role == "primary_key" or spec.effective_data_type not in ("numeric", "categorical", "ordinal"):
            _reject("INVALID_ANALYSIS_COLUMN", f"分析列 {col} 须为非主键数值或分类列")

    group_values: List[str] = []
    for value in ctx.df[group_col].tolist():
        if is_column_missing_cell(value, group_spec):
            _reject("MISSING_GROUP_VALUES", "分组列有缺失值，请补齐后重新预览")
        group_values.append(CodebookService.normalize_cell_key(value))
    counts = Counter(group_values)
    if not 2 <= len(counts) <= 10:
        _reject("GROUP_CARDINALITY_OUT_OF_RANGE", "分组列须含 2 至 10 个非缺失组别")
    ordered_groups = sorted(counts)
    groups = [BaselineGroup(value=g, label=(group_spec.value_labels or {}).get(g), n=counts[g]) for g in ordered_groups]

    variables: List[BaselineVariable] = []
    for col in selected:
        spec = specs[col]
        values = ctx.df[col].tolist()
        valid: List[object | None] = [None if is_column_missing_cell(v, spec) else v for v in values]
        if spec.effective_data_type != "numeric":
            category_keys = {CodebookService.normalize_cell_key(v) for v in valid if v is not None}
            if len(category_keys) > 20:
                _reject("HIGH_CARDINALITY_ANALYSIS_COLUMN", f"分类列 {col} 超过 20 个类别")
        statistics: List[BaselineStatistic] = []
        for group in [None, *ordered_groups]:
            cells = [v for i, v in enumerate(valid) if group is None or group_values[i] == group]
            n = len(cells)
            present = [v for v in cells if v is not None]
            valid_n = len(present)
            stat = BaselineStatistic(
                group_value=group, n=n, valid_n=valid_n,
                missing_n=n - valid_n,
                missing_percent=round(100 * (n - valid_n) / n, 2) if n else 0,
            )
            if spec.effective_data_type == "numeric":
                numeric = [_numeric(v, col) for v in present]
                if len(numeric) >= 2:
                    series = pd.Series(numeric, dtype="float64")
                    stat.mean = round(float(series.mean()), 6)
                    stat.sd = round(float(series.std(ddof=1)), 6)
                    stat.median = round(float(series.median()), 6)
                    stat.q1 = round(float(series.quantile(0.25)), 6)
                    stat.q3 = round(float(series.quantile(0.75)), 6)
                    stat.min = round(float(series.min()), 6)
                    stat.max = round(float(series.max()), 6)
            else:
                category_counts = Counter(CodebookService.normalize_cell_key(v) for v in present)
                stat.categories = [
                    BaselineCategory(
                        value=key, label=(spec.value_labels or {}).get(key), n=count,
                        percent=round(100 * count / valid_n, 2),
                    )
                    for key, count in sorted(category_counts.items())
                ]
            statistics.append(stat)
        if spec.effective_data_type == "numeric" and any(s.valid_n == 1 for s in statistics[1:]):
            # Suppress the Total cell as well: otherwise subtracting the other
            # group's summary can reconstruct the one person's numeric value.
            total = statistics[0]
            total.mean = total.sd = total.median = total.q1 = total.q3 = total.min = total.max = None
        variables.append(BaselineVariable(
            column_name=col, label=spec.label, unit=spec.unit,
            data_type=spec.effective_data_type, statistics=statistics,
        ))

    return BaselinePreviewResponse(
        dataset_id=dataset.id, project_id=dataset.project_id or "",
        file_id=ctx.ds_file.id, subject_key=ctx.subject_key,
        group_column=group_col, total_n=len(ctx.subject_ids), groups=groups,
        variables=variables,
        governance_notice="仅 SYN-* 合成数据的纯描述性只读预览；无假设检验、P 值、SMD 或个体样本值。",
    )
