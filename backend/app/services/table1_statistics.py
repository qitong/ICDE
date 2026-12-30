"""Read-only F08-R1 Table 1 aggregation and explicitly confirmed two-arm inference."""

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import platform
from typing import Any

import pandas as pd
import scipy
from scipy import stats
from sqlalchemy.orm import Session

from app.models.dataset import Dataset
from app.schemas.table1_result import (
    Table1Category, Table1Configuration, Table1Group, Table1Metric, Table1Request,
    Table1ResultV1, Table1Source, Table1Statistic, Table1Variable,
)
from app.services.baseline_preview import _numeric
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import CohortValidationError, is_column_missing_cell
from app.services.cohort_engine import CohortEngine
from app.services.storage_guard import resolve_confined_dataset_file


def _reject(code: str, message: str) -> None:
    raise CohortValidationError(code=code, message=f"{code}: {message}")


def _digest(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _metric(col: str, kind: str, groups: list[str], valid_n: dict[str, int],
            status: str, reason: str | None = None, value: float | None = None,
            method: str | None = None, positive_level: str | None = None) -> Table1Metric:
    suffix = f"/{groups[0]}_vs_{groups[1]}" if len(groups) == 2 else ""
    return Table1Metric(
        metric_id=f"table1/{col}/{kind}{suffix}", value=value, status=status,
        reason=reason, method=method, valid_n=valid_n, positive_level=positive_level,
    )


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _summary(cells: list[object | None], group: str | None, numeric: bool,
             spec: Any) -> Table1Statistic:
    present = [v for v in cells if v is not None]
    n = len(cells)
    result = Table1Statistic(
        group_value=group, n=n, valid_n=len(present), missing_n=n - len(present),
        missing_percent=100 * (n - len(present)) / n if n else 0,
    )
    if numeric:
        numbers = [_numeric(v, spec.column_name) for v in present]
        if len(numbers) >= 2:
            series = pd.Series(numbers, dtype="float64")
            vals = {
                "mean": series.mean(), "sd": series.std(ddof=1),
                "median": series.median(), "q1": series.quantile(.25), "q3": series.quantile(.75),
            }
            if any(_finite(v) is None for v in vals.values()):
                _reject("INVALID_NUMERIC_VALUE", "数值统计产生非有限值")
            for key, value in vals.items():
                setattr(result, key, float(value))
    else:
        counts = Counter(CodebookService.normalize_cell_key(v) for v in present)
        result.categories = [
            Table1Category(
                value=key, label=(spec.value_labels or {}).get(key), n=count,
                percent=100 * count / len(present),
            ) for key, count in sorted(counts.items())
        ]
    return result


def _categorical_table(values: list[object | None], group_values: list[str],
                       groups: list[str]) -> tuple[list[str], list[list[int]], list[list[float]] | None]:
    levels = sorted({CodebookService.normalize_cell_key(v) for v in values if v is not None})
    counts = [
        [sum(1 for i, v in enumerate(values) if group_values[i] == group and v is not None
             and CodebookService.normalize_cell_key(v) == level) for level in levels]
        for group in groups
    ]
    if len(groups) != 2 or len(levels) < 2:
        return levels, counts, None
    row_sums = [sum(row) for row in counts]
    total = sum(row_sums)
    if total == 0 or any(n == 0 for n in row_sums):
        return levels, counts, None
    col_sums = [sum(row[j] for row in counts) for j in range(len(levels))]
    return levels, counts, [[r * c / total for c in col_sums] for r in row_sums]


def _numeric_smd(col: str, groups: list[str], samples: list[list[float]], valid_n: dict[str, int]) -> Table1Metric:
    method = "mean_diff_avg_sample_variance_v1"
    if min(map(len, samples)) < 2:
        return _metric(col, "smd", groups, valid_n, "not_estimable", "low_n", method=method)
    means = [float(pd.Series(s).mean()) for s in samples]
    variances = [float(pd.Series(s).var(ddof=1)) for s in samples]
    denominator = _finite(math.sqrt((variances[0] + variances[1]) / 2))
    if denominator is None:
        return _metric(col, "smd", groups, valid_n, "not_estimable", "nonfinite", method=method)
    if denominator == 0:
        return _metric(col, "smd", groups, valid_n, "not_estimable", "zero_variance", method=method)
    value = _finite((means[0] - means[1]) / denominator)
    return _metric(col, "smd", groups, valid_n,
                   "ok" if value is not None else "not_estimable",
                   None if value is not None else "nonfinite", value, method)


def _binary_smd(col: str, groups: list[str], table: list[list[int]],
                valid_n: dict[str, int], positive_level: str, level_index: int) -> Table1Metric:
    method = "positive_level_avg_bernoulli_variance_v1"
    if min(valid_n.values()) < 2:
        return _metric(col, "smd", groups, valid_n, "not_estimable", "low_n", method=method,
                       positive_level=positive_level)
    probabilities = [table[i][level_index] / valid_n[groups[i]] for i in range(2)]
    denominator = math.sqrt(sum(p * (1 - p) for p in probabilities) / 2)
    if denominator == 0:
        return _metric(col, "smd", groups, valid_n, "not_estimable", "zero_variance",
                       method=method, positive_level=positive_level)
    value = _finite((probabilities[0] - probabilities[1]) / denominator)
    return _metric(col, "smd", groups, valid_n,
                   "ok" if value is not None else "not_estimable",
                   None if value is not None else "nonfinite", value, method, positive_level)


def _numeric_p(col: str, groups: list[str], samples: list[list[float]],
               valid_n: dict[str, int], method: str) -> Table1Metric:
    if min(map(len, samples)) < 2:
        return _metric(col, "p", groups, valid_n, "not_estimable", "low_n", method=method)
    variances = [float(pd.Series(s).var(ddof=1)) for s in samples]
    if any(not math.isfinite(v) for v in variances):
        return _metric(col, "p", groups, valid_n, "not_estimable", "nonfinite", method=method)
    if variances[0] == 0 and variances[1] == 0:
        return _metric(col, "p", groups, valid_n, "not_estimable", "zero_variance", method=method)
    if method == "welch_t":
        se = math.sqrt(variances[0] / len(samples[0]) + variances[1] / len(samples[1]))
        if not math.isfinite(se) or se == 0:
            return _metric(col, "p", groups, valid_n, "not_estimable", "zero_variance", method=method)
        outcome = stats.ttest_ind(samples[0], samples[1], equal_var=False, alternative="two-sided")
    else:
        outcome = stats.mannwhitneyu(samples[0], samples[1], alternative="two-sided",
                                     method="asymptotic", use_continuity=True)
    value = _finite(outcome.pvalue)
    return _metric(col, "p", groups, valid_n,
                   "ok" if value is not None else "not_estimable",
                   None if value is not None else "nonfinite", value, method)


def _categorical_p(col: str, groups: list[str], table: list[list[int]],
                   expected: list[list[float]] | None, valid_n: dict[str, int], method: str) -> Table1Metric:
    if expected is None:
        return _metric(col, "p", groups, valid_n, "not_estimable", "constant_or_empty", method=method)
    if method == "fisher_2x2":
        if len(table[0]) != 2:
            return _metric(col, "p", groups, valid_n, "not_estimable", "not_2x2", method=method)
        outcome = stats.fisher_exact(table, alternative="two-sided")
        value = _finite(outcome.pvalue)
    else:
        if any(e < 5 for row in expected for e in row):
            return _metric(col, "p", groups, valid_n, "not_estimable_sparse_table", "expected_below_5", method=method)
        outcome = stats.chi2_contingency(table, correction=False)
        value = _finite(outcome.pvalue)
    return _metric(col, "p", groups, valid_n,
                   "ok" if value is not None else "not_estimable",
                   None if value is not None else "nonfinite", value, method)


def build_table1_result(db: Session, dataset: Dataset, request: Table1Request) -> Table1ResultV1:
    ctx = CohortEngine.load_context(db, dataset, file_id=request.file_id)
    specs = ctx.column_specs
    group_col = request.group_column.strip()
    if group_col not in specs:
        _reject("UNKNOWN_GROUP_COLUMN", "分组列不存在")
    group_spec = specs[group_col]
    if (group_col == ctx.subject_key or group_spec.clinical_role == "primary_key"
            or group_spec.effective_data_type not in ("categorical", "ordinal")):
        _reject("INVALID_GROUP_COLUMN", "分组列须为非主键分类/有序分类列")
    names = [var.column_name.strip() for var in request.variables]
    if any(not name for name in names) or len(set(names)) != len(names):
        _reject("INVALID_ANALYSIS_COLUMNS", "分析列不可为空或重复")
    for name in names:
        if name not in specs:
            _reject("UNKNOWN_ANALYSIS_COLUMN", "分析列不存在")
        spec = specs[name]
        if (name in (ctx.subject_key, group_col) or spec.clinical_role == "primary_key"
                or spec.effective_data_type not in ("numeric", "categorical", "ordinal")):
            _reject("INVALID_ANALYSIS_COLUMN", "分析列须为非主键数值或分类列")
    group_values = []
    for value in ctx.df[group_col].tolist():
        if is_column_missing_cell(value, group_spec):
            _reject("MISSING_GROUP_VALUES", "分组列有缺失值")
        group_values.append(CodebookService.normalize_cell_key(value))
    counts = Counter(group_values)
    if not 1 <= len(counts) <= 10:
        _reject("GROUP_CARDINALITY_OUT_OF_RANGE", "分组列须含 1 至 10 个非缺失组别")
    group_order = sorted(counts)
    groups = [Table1Group(value=g, label=(group_spec.value_labels or {}).get(g), n=counts[g]) for g in group_order]
    output_vars: list[Table1Variable] = []
    confirmed_methods: dict[str, str] = {}
    normalized_options = []
    for option, col in zip(request.variables, names):
        spec = specs[col]
        is_numeric = spec.effective_data_type == "numeric"
        if option.method_confirmed:
            if is_numeric and option.p_method not in ("welch_t", "mann_whitney_u"):
                _reject("INCOMPATIBLE_P_METHOD", "数值列检验方法不匹配")
            if not is_numeric and option.p_method not in ("fisher_2x2", "pearson_chi2"):
                _reject("INCOMPATIBLE_P_METHOD", "分类列检验方法不匹配")
            confirmed_methods[col] = option.p_method
        values = [None if is_column_missing_cell(v, spec) else v for v in ctx.df[col].tolist()]
        if not is_numeric and len({CodebookService.normalize_cell_key(v) for v in values if v is not None}) > 20:
            _reject("HIGH_CARDINALITY_ANALYSIS_COLUMN", "分类分析列超过 20 个类别")
        statistics = [_summary(values, None, is_numeric, spec)]
        for group in group_order:
            subset = [v for i, v in enumerate(values) if group_values[i] == group]
            statistics.append(_summary(subset, group, is_numeric, spec))
        one_valid = is_numeric and any(stat.valid_n == 1 for stat in statistics[1:])
        if one_valid:
            for stat in [statistics[0], *[s for s in statistics[1:] if s.valid_n == 1]]:
                stat.mean = stat.sd = stat.median = stat.q1 = stat.q3 = None
        valid_n = {group: stat.valid_n for group, stat in zip(group_order, statistics[1:])}
        enabled_smd = option.show_smd if option.show_smd is not None else request.study_design == "RWS"
        positive = None
        expected = None
        available: list[str] = []
        if is_numeric:
            samples = [[_numeric(v, col) for i, v in enumerate(values) if group_values[i] == g and v is not None]
                       for g in group_order]
            if len(group_order) == 2 and min(map(len, samples)) >= 2 and not one_valid:
                variances = [float(pd.Series(s).var(ddof=1)) for s in samples]
                if not (variances[0] == 0 and variances[1] == 0):
                    available = ["welch_t", "mann_whitney_u"]
        else:
            levels, table, expected = _categorical_table(values, group_values, group_order)
            if option.positive_level is not None and option.positive_level not in levels:
                _reject("INVALID_POSITIVE_LEVEL", "阳性等级不在该分析列有效等级中")
            if len(levels) == 2:
                positive = option.positive_level
            if len(group_order) == 2 and expected is not None:
                if len(levels) == 2:
                    available.append("fisher_2x2")
                if all(e >= 5 for row in expected for e in row):
                    available.append("pearson_chi2")
        if one_valid:
            smd = _metric(col, "smd", group_order, valid_n, "suppressed", "single_valid_numeric")
            p = _metric(col, "p", group_order, valid_n, "suppressed", "single_valid_numeric")
        elif len(group_order) == 1:
            smd = _metric(col, "smd", group_order, valid_n, "not_estimable_single_arm", "single_arm")
            p = _metric(col, "p", group_order, valid_n, "not_estimable_single_arm", "single_arm")
        elif is_numeric and min(map(len, samples)) < 2:
            smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "low_n",
                          method="mean_diff_avg_sample_variance_v1")
            p = _metric(col, "p", group_order, valid_n, "not_estimable", "low_n",
                        method=option.p_method if option.method_confirmed else None)
        elif is_numeric and all(float(pd.Series(s).var(ddof=1)) == 0 for s in samples):
            smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "zero_variance",
                          method="mean_diff_avg_sample_variance_v1")
            p = _metric(col, "p", group_order, valid_n, "not_estimable", "zero_variance",
                        method=option.p_method if option.method_confirmed else None)
        elif not is_numeric and (sum(valid_n.values()) == 0 or len(levels) < 2):
            smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "constant_or_empty")
            p = _metric(col, "p", group_order, valid_n, "not_estimable", "constant_or_empty")
        elif len(group_order) > 2:
            smd = _metric(col, "smd", group_order, valid_n, "deferred_multiarm", "multiarm")
            p = _metric(col, "p", group_order, valid_n, "deferred_multiarm", "multiarm")
        else:
            if not is_numeric and len(levels) == 2 and min(valid_n.values()) < 2:
                smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "low_n",
                              method="positive_level_avg_bernoulli_variance_v1", positive_level=positive)
            elif not is_numeric and len(levels) == 2 and all(
                table[i][0] in (0, valid_n[group])
                for i, group in enumerate(group_order)
            ):
                smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "zero_variance",
                              method="positive_level_avg_bernoulli_variance_v1", positive_level=positive)
            elif not is_numeric and len(levels) > 2:
                smd = _metric(col, "smd", group_order, valid_n, "deferred_multicategory_smd", "multicategory")
            elif not enabled_smd:
                smd = _metric(col, "smd", group_order, valid_n, "not_requested", "display_off")
            elif is_numeric:
                smd = _numeric_smd(col, group_order, samples, valid_n)
            elif positive is None:
                smd = _metric(col, "smd", group_order, valid_n, "not_estimable", "positive_level_required",
                              method="positive_level_avg_bernoulli_variance_v1")
            else:
                smd = _binary_smd(col, group_order, table, valid_n, positive, levels.index(positive))
            if not (option.p_enabled and option.method_confirmed):
                p = _metric(col, "p", group_order, valid_n, "not_requested", "method_unconfirmed")
            elif is_numeric:
                p = _numeric_p(col, group_order, samples, valid_n, option.p_method)
            else:
                p = _categorical_p(col, group_order, table, expected, valid_n, option.p_method)
        normalized_options.append(option.model_copy(update={
            "column_name": col, "show_smd": enabled_smd,
            "positive_level": positive if not is_numeric and len(levels) == 2 else option.positive_level,
        }))
        output_vars.append(Table1Variable(
            column_name=col, label=spec.label, unit=spec.unit, data_type=spec.effective_data_type,
            statistics=statistics, available_p_methods=available, expected_counts=expected,
            smd=smd, p=p,
        ))
    codebook_digest = _digest([
        {"column": name, "type": specs[name].effective_data_type, "role": specs[name].clinical_role,
         "label": specs[name].label, "unit": specs[name].unit,
         "value_labels": specs[name].value_labels, "missing_codes": specs[name].missing_codes}
        for name in sorted(specs)
    ])
    source = Table1Source(
        project_id=request.project_id, dataset_id=dataset.id, file_id=ctx.ds_file.id,
        raw_sha256=_file_sha256(str(resolve_confined_dataset_file(ctx.ds_file.file_path))), codebook_revision=f"sha256:{codebook_digest}",
        analysis_set_digest=f"sha256:{_digest(sorted(ctx.subject_ids))}",
    )
    configuration = Table1Configuration(
        study_design=request.study_design, group_column=group_col, group_order=group_order,
        display_policy="rws-smd-p-off" if request.study_design == "RWS" else "rct-descriptive-p-off",
        confirmed_methods=confirmed_methods, variable_options=normalized_options,
    )
    metrics = [m for var in output_vars for m in (var.smd, var.p)]
    engine = {"python": platform.python_version(), "scipy": scipy.__version__, "pandas": pd.__version__}
    canonical = {
        "schema_version": "icde.analysis-result.v1", "kind": "table1",
        "method_spec_version": "f08-r1-candidate", "source": source.model_dump(),
        "configuration": configuration.model_dump(), "subject_key": ctx.subject_key,
        "total_n": len(ctx.subject_ids), "groups": [g.model_dump() for g in groups],
        "variables": [v.model_dump() for v in output_vars], "engine": engine,
    }
    return Table1ResultV1(
        result_id=f"sha256:{_digest(canonical)}", source=source, configuration=configuration,
        subject_key=ctx.subject_key, total_n=len(ctx.subject_ids), groups=groups,
        variables=output_vars, metrics=metrics, engine=engine,
        governance_notice="仅 SYN-* 合成数据候选；双侧 P 为未经多重校正的探索性结果，不构成临床结论。",
    )
