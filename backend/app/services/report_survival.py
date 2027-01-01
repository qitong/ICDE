"""F09 replay, typed R1b bindings, and source-cell reconstruction for SYN reports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.models.dataset import Dataset
from app.schemas.survival_result import SurvivalRequestV1, SurvivalResultV1
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import is_column_missing_cell
from app.services.cohort_engine import CohortEngine
from app.services.report_format import ReportNumberError, format_survival_number, render_bound_text
from app.services.report_sources import ReportSourceError, SourceBundle
from app.services.report_survival_charts import PALETTES
from app.services.survival_statistics import (
    _canonicalize_sap_code, _column_numeric_mode, _digest,
    _parse_finite_float, _resolve_disjoint_sap_codes, build_survival_result,
)


SURVIVAL_TEMPLATE_VERSIONS = {"zh": "zh-survival-v1", "en": "en-survival-v1"}
SURVIVAL_FORMAT_VERSION = "f10-survival-display-v1"
SURVIVAL_CHART_VERSION = "f10-survival-chart-v1"
CHART_STYLES = {"standard", "accessible", "monochrome"}
DEFAULT_CHART_TITLES = {
    "km_risk": "Kaplan–Meier / N(t-), N(t+)",
    "cox_coefficients": "Adjusted Cox coefficients",
}
CHART_TITLES_ZH = {
    "km_risk": "Kaplan–Meier 曲线与在险表",
    "cox_coefficients": "调整 Cox 系数森林图",
}


def default_chart_titles(locale: str) -> dict[str, str]:
    return dict(CHART_TITLES_ZH if locale == "zh" else DEFAULT_CHART_TITLES)


@dataclass
class SurvivalBundle:
    base: SourceBundle
    result: dict[str, Any]
    chart_spec: dict[str, Any]


def _source_rows(db: Session, dataset: Dataset, request: SurvivalRequestV1,
                 result: SurvivalResultV1) -> list[dict[str, Any]]:
    """Rebuild cell participation using the same F09 code and missingness rules."""
    ctx = CohortEngine.load_context(db, dataset, file_id=request.file_id,
                                    explicit_subject_key=request.subject_id_column)
    arm_spec = ctx.column_specs[request.arm_column]
    status_spec = ctx.column_specs[request.status_column]
    time_spec = ctx.column_specs[request.time_column]
    path = Path(ctx.ds_file.file_path)
    arm_mode = _column_numeric_mode(path, request.arm_column, arm_spec.effective_data_type,
                                    series_dtype=ctx.df[request.arm_column].dtype)
    status_mode = _column_numeric_mode(path, request.status_column, status_spec.effective_data_type,
                                       series_dtype=ctx.df[request.status_column].dtype)
    ref, comp = _resolve_disjoint_sap_codes(request.reference_arm, request.comparison_arm,
                                             numeric_mode=arm_mode, collision_code="AMBIGUOUS_ARM",
                                             collision_message="Ambiguous arm")
    event, censor = _resolve_disjoint_sap_codes(request.event_code, request.censor_code,
                                                 numeric_mode=status_mode,
                                                 collision_code="AMBIGUOUS_STATUS",
                                                 collision_message="Ambiguous status")
    rows = []
    for index, sid in enumerate(ctx.subject_ids):
        raw_arm = ctx.df[request.arm_column].iloc[index]
        raw_status = ctx.df[request.status_column].iloc[index]
        raw_time = ctx.df[request.time_column].iloc[index]
        if (is_column_missing_cell(raw_arm, arm_spec) or
                is_column_missing_cell(raw_status, status_spec) or
                is_column_missing_cell(raw_time, time_spec)):
            raise ReportSourceError("SURVIVAL_CELL_REBUILD_MISMATCH")
        arm_code = _canonicalize_sap_code(CodebookService.normalize_cell_key(raw_arm).strip(),
                                           numeric_mode=arm_mode)
        status_code = _canonicalize_sap_code(CodebookService.normalize_cell_key(raw_status).strip(),
                                              numeric_mode=status_mode)
        if arm_code not in (ref, comp) or status_code not in (event, censor):
            raise ReportSourceError("SURVIVAL_CELL_REBUILD_MISMATCH")
        time = _parse_finite_float(raw_time, "INVALID_TIME_VALUE", "Invalid time")
        missing_cov = any(is_column_missing_cell(ctx.df[cov.column_name].iloc[index],
                                                 ctx.column_specs[cov.column_name])
                          for cov in request.covariates)
        rows.append({"sid": str(sid), "role": "reference" if arm_code == ref else "comparison",
                     "time": time, "event": status_code == event, "missing_cov": missing_cov})
    if len(rows) != result.total_n or sum(row["event"] for row in rows) != result.total_events:
        raise ReportSourceError("SURVIVAL_CELL_REBUILD_MISMATCH")
    if (sum(not row["event"] for row in rows) != result.total_censored or
            result.total_n != result.cox.analysis_set_n or
            sum(row["missing_cov"] for row in rows) != result.cox.missing_covariate_count or
            sum(not row["missing_cov"] for row in rows) != result.cox.model_set_n):
        raise ReportSourceError("SURVIVAL_CELL_REBUILD_MISMATCH")
    for arm in result.arms:
        selected = [row for row in rows if row["role"] == arm.role]
        if (len(selected), sum(row["event"] for row in selected),
                sum(not row["event"] for row in selected)) != (arm.n, arm.events, arm.censored):
            raise ReportSourceError("SURVIVAL_CELL_REBUILD_MISMATCH")
    for arm in result.risk_table.arms:
        selected = [row for row in rows if row["role"] == arm.role]
        previous_time = None
        for entry in arm.entries:
            at = [row for row in selected if row["time"] >= entry.time]
            after = [row for row in selected if row["time"] > entry.time]
            exact = [row for row in selected if row["time"] == entry.time]
            if (len(at), len(after), sum(row["event"] for row in exact),
                    sum(not row["event"] for row in exact)) != (
                    entry.n_at_risk, entry.n_at_risk_after,
                    entry.n_events_at_time, entry.n_censored_at_time):
                raise ReportSourceError("SURVIVAL_RISK_REBUILD_MISMATCH")
            interval = [row for row in selected if row["time"] <= entry.time and
                        (previous_time is None or row["time"] > previous_time)]
            if (sum(row["event"] for row in selected if row["time"] <= entry.time) !=
                    entry.cumulative_events or
                    sum(not row["event"] for row in selected if row["time"] <= entry.time) !=
                    entry.cumulative_censored or
                    sum(row["event"] for row in interval) != entry.interval_events or
                    sum(not row["event"] for row in interval) != entry.interval_censored):
                raise ReportSourceError("SURVIVAL_RISK_REBUILD_MISMATCH")
            previous_time = entry.time
    for arm in result.arms:
        selected = [row for row in rows if row["role"] == arm.role]
        for point in arm.curve:
            exact = [row for row in selected if row["time"] == point.time]
            if (sum(row["time"] >= point.time for row in selected) != point.n_at_risk or
                    sum(row["time"] > point.time for row in selected) != point.n_at_risk_after or
                    sum(row["event"] for row in exact) != point.n_events or
                    sum(not row["event"] for row in exact) != point.n_censored):
                raise ReportSourceError("SURVIVAL_CURVE_REBUILD_MISMATCH")
    return rows


def build_survival_bundle(db: Session, base: SourceBundle, request: SurvivalRequestV1,
                          draft_id: str, locale: str, style: str = "standard",
                          titles: dict[str, str] | None = None) -> SurvivalBundle:
    if style not in CHART_STYLES:
        raise ReportSourceError("INVALID_CHART_STYLE")
    titles = titles or default_chart_titles(locale)
    if set(titles) != set(DEFAULT_CHART_TITLES):
        raise ReportSourceError("INVALID_CHART_TITLES")
    for title in titles.values():
        if not isinstance(title, str) or not title.strip() or len(title) > 120 or "\n" in title:
            raise ReportSourceError("INVALID_CHART_TITLES")
        try:
            render_bound_text(title, {})
        except ReportNumberError as exc:
            raise ReportSourceError("UNBOUND_CHART_TITLE_NUMBER") from exc
    if (request.project_id != base.table1["source"]["project_id"] or
            request.dataset_id != base.table1["source"]["dataset_id"] or
            request.file_id != base.table1["source"]["file_id"] or
            request.cohort_draft_id != draft_id):
        raise ReportSourceError("SURVIVAL_SCOPE_MISMATCH")
    dataset = db.query(Dataset).filter(Dataset.id == request.dataset_id,
                                       Dataset.project_id == request.project_id).first()
    if dataset is None:
        raise ReportSourceError("DATASET_NOT_FOUND", 404)
    model = build_survival_result(db, dataset, request)
    s, t = model.source, base.table1["source"]
    for field in ("project_id", "dataset_id", "file_id", "raw_sha256",
                  "codebook_revision", "analysis_set_digest"):
        if getattr(s, field) != t[field]:
            raise ReportSourceError(f"SURVIVAL_{field.upper()}_MISMATCH")
    if (s.cohort_id != draft_id or model.subject_key != base.table1["subject_key"] or
            model.total_n != base.cohort["n_final"] or
            model.total_n != base.table1["total_n"] or
            sum(arm.n for arm in model.arms) != model.total_n or
            model.total_events + model.total_censored != model.total_n):
        raise ReportSourceError("SURVIVAL_COHORT_MISMATCH")
    rows = _source_rows(db, dataset, request, model)
    result = model.model_dump(mode="json")
    columns = [request.subject_id_column, request.arm_column, request.time_column,
               request.status_column, *[cov.column_name for cov in request.covariates]]
    cell_map = base.cells
    token_by_path: dict[str, str] = {}
    next_token = 0

    def pairs(selected: list[dict], use_model: bool = False) -> list[tuple[str, str]]:
        cols = columns if use_model else columns[:4]
        return [(row["sid"], col) for row in selected for col in cols]

    def add(path: str, value: Any, kind: str, selected: list[dict], *,
            status: str = "ok", metric_id: str | None = None,
            role: str | None = None, scope: str | None = None,
            use_model: bool = False, display: str | None = None) -> str:
        nonlocal next_token
        if path in token_by_path:
            return "{{" + token_by_path[path] + "}}"
        token = f"s_{next_token}"
        next_token += 1
        cells = sorted(set(pairs(selected, use_model)))
        cell_map[token] = [{"subject_id": sid, "column_name": col} for sid, col in cells]
        if display is None:
            display = ("NR" if value is None and status == "not_reached" else
                       "N/A" if value is None else
                       str(value) if kind in {"label", "status"} else
                       format_survival_number(value, kind))
        base.catalog[token] = {
            "display": display, "source": f"survival/{path}", "path": path,
            "result_id": model.result_id, "metric_id": metric_id or f"survival/{path}",
            "role": role, "scope": scope, "kind": kind, "raw_value": value,
            "status": status, "method": model.method_spec_version,
            "denominator": len(selected) if kind not in {"label", "status"} else None,
            "source_cell_set_digest": f"sha256:{_digest(cells)}",
            "source_cell_count": len(cells), "denominator_cell_set_digest": None,
            "display_policy": SURVIVAL_FORMAT_VERSION,
        }
        token_by_path[path] = token
        return "{{" + token + "}}"

    def label(field: str) -> str:
        return add(f"configuration/{field}", getattr(request, field), "label", [],
                   status="specified")

    n_token = add("total_n", model.total_n, "count", rows)
    add("total_events", model.total_events, "count", [r for r in rows if r["event"]])
    add("total_censored", model.total_censored, "count", [r for r in rows if not r["event"]])
    arm_tokens: dict[str, dict[str, str]] = {}
    for index, arm in enumerate(model.arms):
        selected = [r for r in rows if r["role"] == arm.role]
        prefix = f"arms/{index}"
        add(f"{prefix}/arm", arm.arm, "label", selected, role=arm.role,
            status="coded_arm")
        name = add(f"{prefix}/label", arm.label, "label", selected, role=arm.role,
                   status="codebook_label" if arm.label is not None else "coded_arm",
                   display=arm.label or arm.arm)
        arm_tokens[arm.role] = {
            "name": name,
            "n": add(f"{prefix}/n", arm.n, "count", selected, role=arm.role),
            "events": add(f"{prefix}/events", arm.events, "count", [r for r in selected if r["event"]], role=arm.role),
            "censored": add(f"{prefix}/censored", arm.censored, "count", [r for r in selected if not r["event"]], role=arm.role),
        }
        median = arm.median
        for field, state in (("value", median.status), ("ci_lower", median.ci_lower_status),
                             ("ci_upper", median.ci_upper_status)):
            arm_tokens[arm.role][field] = add(f"{prefix}/median/{field}", getattr(median, field),
                                               "time", selected, status=state,
                                               metric_id=median.metric_id, role=arm.role)
        for point_index, point in enumerate(arm.curve):
            at_risk = [r for r in selected if r["time"] >= point.time]
            after = [r for r in selected if r["time"] > point.time]
            exact = [r for r in selected if r["time"] == point.time]
            for field in ("time", "n_at_risk", "n_events", "n_censored", "n_at_risk_after",
                          "survival", "se", "ci_lower", "ci_upper"):
                kind = ("count" if field.startswith("n_") else "time" if field == "time" else
                        "statistic" if field == "se" else "probability")
                point_cells = {
                    "time": exact or at_risk, "n_at_risk": at_risk,
                    "n_events": [r for r in exact if r["event"]],
                    "n_censored": [r for r in exact if not r["event"]],
                    "n_at_risk_after": after,
                }.get(field, selected)
                add(f"{prefix}/curve/{point_index}/{field}", getattr(point, field), kind,
                    point_cells, role=arm.role)
    for arm_index, arm in enumerate(model.risk_table.arms):
        selected = [r for r in rows if r["role"] == arm.role]
        previous_time = None
        for index, entry in enumerate(arm.entries):
            add(f"risk_table/times/{index}", model.risk_table.times[index], "time", rows)
            path = f"risk_table/arms/{arm_index}/entries/{index}"
            at = [r for r in selected if r["time"] >= entry.time]
            after = [r for r in selected if r["time"] > entry.time]
            exact = [r for r in selected if r["time"] == entry.time]
            fields = {
                "n_at_risk": at, "n_at_risk_after": after,
                "n_events_at_time": [r for r in exact if r["event"]],
                "n_censored_at_time": [r for r in exact if not r["event"]],
                "cumulative_events": [r for r in selected if r["time"] <= entry.time and r["event"]],
                "cumulative_censored": [r for r in selected if r["time"] <= entry.time and not r["event"]],
                "interval_events": [r for r in selected if r["event"] and r["time"] <= entry.time
                                    and (previous_time is None or r["time"] > previous_time)],
                "interval_censored": [r for r in selected if not r["event"] and r["time"] <= entry.time
                                      and (previous_time is None or r["time"] > previous_time)],
            }
            for field, included in fields.items():
                add(f"{path}/{field}", getattr(entry, field), "count", included,
                    role=arm.role)
            previous_time = entry.time
    all_model = rows
    logrank = model.logrank
    log_tokens = {}
    for field in ("chi2", "df", "p_value", "variance", "o_minus_e_comparison"):
        value = getattr(logrank, field)
        kind = "count" if field == "df" else "p" if field == "p_value" else "statistic"
        log_tokens[field] = add(f"logrank/{field}", value, kind, rows,
                                status=logrank.status, metric_id=logrank.metric_id)
    log_tokens["reason"] = add("logrank/reason", logrank.reason or "ok", "status", [],
                               status=logrank.status)
    for arm_code, value in logrank.observed_events.items():
        selected = [r for r in rows if r["event"] and
                    ((r["role"] == "reference") == (arm_code == request.reference_arm))]
        add(f"logrank/observed_events/{arm_code}", value, "count", selected,
            status=logrank.status, metric_id=logrank.metric_id)
    for arm_code, value in logrank.expected_events.items():
        add(f"logrank/expected_events/{arm_code}", value, "statistic", rows,
            status=logrank.status, metric_id=logrank.metric_id)
    cox = model.cox
    cox_cell_sets = {
        "analysis_set_n": all_model,
        "model_set_n": [r for r in rows if not r["missing_cov"]],
        "missing_covariate_count": [r for r in rows if r["missing_cov"]],
        "events_in_model": [r for r in rows if not r["missing_cov"] and r["event"]],
    }
    cox_tokens = {field: add(f"cox/{field}", getattr(cox, field), "count", included,
                             status=cox.status, use_model=True)
                  for field, included in cox_cell_sets.items()}
    cox_tokens["reason"] = add("cox/reason", cox.reason or "ok", "status", [], status=cox.status)
    coefficient_tokens: list[dict[str, str]] = []
    for index, coef in enumerate(cox.coefficients):
        prefix = f"cox/coefficients/{index}"
        item = {"term": add(f"{prefix}/label", coef.label, "label", [],
                             status=coef.status, metric_id=coef.metric_id)}
        for field in ("beta", "se", "hr", "ci_lower", "ci_upper", "z_value", "p_value"):
            value = getattr(coef, field)
            kind = "hr" if field in {"hr", "ci_lower", "ci_upper"} else "p" if field == "p_value" else "statistic"
            item[field] = add(f"{prefix}/{field}", value, kind, all_model,
                              status=coef.status, metric_id=coef.metric_id,
                              scope=coef.term, use_model=True)
        item["reason"] = add(f"{prefix}/reason", coef.reason or "ok", "status", [],
                             status=coef.status, metric_id=coef.metric_id)
        coefficient_tokens.append(item)
    ph = model.ph_test
    ph_tokens = {"reason": add("ph_test/reason", ph.reason or "ok", "status", [], status=ph.status)}
    for collection in ("coefficients", "terms"):
        for index, item in enumerate(getattr(ph, collection)):
            for field in ("df", "chi2", "p_value"):
                kind = "count" if field == "df" else "p" if field == "p_value" else "statistic"
                add(f"ph_test/{collection}/{index}/{field}", getattr(item, field), kind,
                    all_model, status=item.status, metric_id=item.metric_id,
                    scope=item.scope, use_model=True)
    global_ph = ph.global_test
    for field in ("df", "chi2", "p_value"):
        kind = "count" if field == "df" else "p" if field == "p_value" else "statistic"
        ph_tokens[field] = add(f"ph_test/global_test/{field}", getattr(global_ph, field), kind,
                               all_model, status=global_ph.status,
                               metric_id=global_ph.metric_id, scope="global", use_model=True)
    ph_tokens["warning"] = add("ph_test/warning", ph.warning, "status", [],
                               status=ph.status, display="true" if ph.warning else "false")
    ph_lines: list[str] = []
    singleton_terms = {item.term for item in ph.terms if item.df == 1}
    for collection in ("coefficients", "terms"):
        for index, item in enumerate(getattr(ph, collection)):
            if collection == "coefficients" and item.term in singleton_terms:
                continue
            prefix = f"ph_test/{collection}/{index}"
            item_label = add(f"{prefix}/label", item.label, "label", [],
                             status=item.status, metric_id=item.metric_id,
                             scope=item.scope)
            if item.status == "ok":
                p_token = add(f"{prefix}/p_value", item.p_value, "p", all_model,
                              status=item.status, metric_id=item.metric_id,
                              scope=item.scope, use_model=True)
                ph_lines.append((f"{item_label} P＝{p_token}" if locale == "zh" else
                                 f"{item_label} P={p_token}"))
            else:
                reason = add(f"{prefix}/reason", item.reason or "not_estimable", "status", [],
                             status=item.status, metric_id=item.metric_id, scope=item.scope)
                ph_lines.append((f"{item_label} 不可估计（{reason}）" if locale == "zh" else
                                 f"{item_label} not estimable ({reason})"))
    warning_item = next(((collection, index, item) for collection in ("coefficients", "terms")
                         for index, item in enumerate(getattr(ph, collection)) if item.warning), None)
    if warning_item is None and global_ph.warning:
        warning_item = ("global_test", None, global_ph)
    if warning_item is not None:
        collection, index, item = warning_item
        prefix = f"ph_test/{collection}" + (f"/{index}" if index is not None else "")
        ph_tokens["warning_scope"] = add(f"{prefix}/label", item.label, "label", [],
                                         status=item.status, metric_id=item.metric_id,
                                         scope=item.scope)
        ph_tokens["warning_p"] = add(f"{prefix}/p_value", item.p_value, "p", all_model,
                                     status=item.status, metric_id=item.metric_id,
                                     scope=item.scope, use_model=True)
    method_95 = add("method/ci_level", 0.95, "label", [], status="constant", display="95%")
    # Every SAP field with potential digits is a typed token, including cutoff and status codes.
    sap = {field: label(field) for field in (
        "analysis_population", "endpoint_name", "time_origin", "time_unit", "observation_cutoff",
        "status_column", "event_code", "censor_code", "subject_id_column", "arm_column",
    )}
    covariates = [add(f"configuration/covariates/{i}/column_name", cov.column_name,
                      "label", [], status="specified") for i, cov in enumerate(request.covariates)]
    cov_text = ("、".join(covariates) if locale == "zh" else ", ".join(covariates)) or (
        "无" if locale == "zh" else "none")
    ref = arm_tokens["reference"]
    comp = arm_tokens["comparison"]
    if locale == "zh":
        methods = (f"生存方法：生存终点为 {sap['endpoint_name']}，分析人群为 {sap['analysis_population']}；"
                   f"从 {sap['time_origin']} 至 {sap['observation_cutoff']}，时间单位为 {sap['time_unit']}。"
                   f"按 SAP 明确规定 {sap['status_column']} 中 {sap['event_code']} 为事件、{sap['censor_code']} 为删失；"
                   f"受试者键为 {sap['subject_id_column']}，组别列为 {sap['arm_column']}，参照臂为 {ref['name']}、"
                   f"比较臂为 {comp['name']}；零时长有效：{'是' if request.zero_time_valid else '否'}；预指定协变量：{cov_text}。"
                   f"采用 Kaplan–Meier 法及 Greenwood log-log {method_95} 置信区间、双侧普通 Log-rank 检验；"
                   "按 Efron 结处理拟合 Cox 模型，并以 rank 变换检验比例风险假设。")
        results = (f"生存结果：{ref['name']} 与 {comp['name']} 分别纳入 {ref['n']} 与 {comp['n']} 例，"
                   f"观察到 {ref['events']} 与 {comp['events']} 次事件、{ref['censored']} 与 {comp['censored']} 次删失；"
                   f"中位生存期分别为 {ref['value']} [{ref['ci_lower']}, {ref['ci_upper']}] 与 "
                   f"{comp['value']} [{comp['ci_lower']}, {comp['ci_upper']}] {sap['time_unit']}。")
        if logrank.status == "ok":
            results += f"Log-rank P 为 {log_tokens['p_value']}。"
        else:
            results += f"Log-rank 不可估计（{log_tokens['reason']}；分析集 {n_token} 例）。"
        if cox.status == "ok":
            arm_index = next(i for i, c in enumerate(cox.coefficients) if c.is_arm_effect)
            arm_coef = coefficient_tokens[arm_index]
            results += (f"调整 Cox 模型中，{comp['name']} 相对 {ref['name']} 的 HR 为 {arm_coef['hr']} "
                        f"（{method_95} CI {arm_coef['ci_lower']}–{arm_coef['ci_upper']}；P＝{arm_coef['p_value']}）。")
            for i, c in enumerate(cox.coefficients):
                if not c.is_arm_effect and c.status == "ok":
                    v = coefficient_tokens[i]
                    results += (f"协变量 {v['term']} 的系数 HR 为 {v['hr']} "
                                f"（{method_95} CI {v['ci_lower']}–{v['ci_upper']}；P＝{v['p_value']}）。")
        else:
            results += (f"Cox/PH 不可估计（{cox_tokens['reason']}；分析集 {cox_tokens['analysis_set_n']} 例、"
                        f"模型完整数据 {cox_tokens['model_set_n']} 例、协变量缺失 {cox_tokens['missing_covariate_count']} 例）。")
        if ph.warning:
            results += (f"比例风险假设检验提示违背（{ph_tokens['warning_scope']} P＝{ph_tokens['warning_p']}）；"
                        "HR 按原模型报告，解释需谨慎，未自动计算 RMST。")
        if ph_lines:
            results += f"PH 逐项检验：{'；'.join(ph_lines)}。"
        if global_ph.status == "ok":
            results += (f"联合 PH χ²＝{ph_tokens['chi2']}、df＝{ph_tokens['df']}、"
                        f"P＝{ph_tokens['p_value']}。")
        else:
            global_reason = add("ph_test/global_test/reason", global_ph.reason or "not_estimable",
                                "status", [], status=global_ph.status, scope="global")
            results += f"联合 PH 不可估计（{global_reason}）。"
    else:
        methods = (f"Survival methods: The survival endpoint was {sap['endpoint_name']} in {sap['analysis_population']}, "
                   f"measured from {sap['time_origin']} to {sap['observation_cutoff']} in {sap['time_unit']}. "
                   f"The SAP defined {sap['event_code']} in {sap['status_column']} as an event and "
                   f"{sap['censor_code']} as censoring. The subject key was {sap['subject_id_column']}; "
                   f"{sap['arm_column']} identified {ref['name']} as reference and {comp['name']} as comparison. "
                   f"Zero time was {'allowed' if request.zero_time_valid else 'disallowed'}; prespecified covariates: {cov_text}. "
                   f"Kaplan–Meier estimates used Greenwood log-log {method_95} confidence intervals; groups were "
                   "compared by a two-sided unweighted log-rank test. A prespecified Efron-ties Cox model and "
                   "rank-transformed proportional-hazards diagnostics were used.")
        results = (f"Survival results: {ref['name']} and {comp['name']} included {ref['n']} and {comp['n']} "
                   f"participants, with {ref['events']} and {comp['events']} events and {ref['censored']} and "
                   f"{comp['censored']} censored observations, respectively. Median survival was {ref['value']} "
                   f"[{ref['ci_lower']}, {ref['ci_upper']}] and {comp['value']} "
                   f"[{comp['ci_lower']}, {comp['ci_upper']}] {sap['time_unit']}. ")
        if logrank.status == "ok":
            results += f"The log-rank P value was {log_tokens['p_value']}. "
        else:
            results += f"Log-rank was not estimable ({log_tokens['reason']}; analysis set n={n_token}). "
        if cox.status == "ok":
            arm_index = next(i for i, c in enumerate(cox.coefficients) if c.is_arm_effect)
            arm_coef = coefficient_tokens[arm_index]
            results += (f"In the adjusted Cox model, the HR for {comp['name']} versus {ref['name']} was "
                        f"{arm_coef['hr']} ({method_95} CI {arm_coef['ci_lower']}–{arm_coef['ci_upper']}; "
                        f"P={arm_coef['p_value']}). ")
            for i, c in enumerate(cox.coefficients):
                if not c.is_arm_effect and c.status == "ok":
                    v = coefficient_tokens[i]
                    results += (f"Covariate coefficient {v['term']} had HR {v['hr']} "
                                f"({method_95} CI {v['ci_lower']}–{v['ci_upper']}; P={v['p_value']}). ")
        else:
            results += (f"Cox/PH were not estimable ({cox_tokens['reason']}; analysis set "
                        f"n={cox_tokens['analysis_set_n']}, complete model set n={cox_tokens['model_set_n']}, "
                        f"missing covariates n={cox_tokens['missing_covariate_count']}). ")
        if ph.warning:
            results += (f"The proportional-hazards diagnostic indicated a possible violation "
                        f"({ph_tokens['warning_scope']} P={ph_tokens['warning_p']}); interpret the reported model HR cautiously. "
                        "RMST was not calculated automatically.")
        if ph_lines:
            results += f" PH diagnostics: {'; '.join(ph_lines)}."
        if global_ph.status == "ok":
            results += (f" Global PH chi-square={ph_tokens['chi2']}, df={ph_tokens['df']}, "
                        f"P={ph_tokens['p_value']}.")
        else:
            global_reason = add("ph_test/global_test/reason", global_ph.reason or "not_estimable",
                                "status", [], status=global_ph.status, scope="global")
            results += f" Global PH was not estimable ({global_reason})."
    base.default_body += "\n" + methods + "\n" + results
    chart_spec = {
        "version": SURVIVAL_CHART_VERSION, "result_id": model.result_id,
        "style": style, "locale": locale,
        "palette": {"reference": PALETTES[style][0], "comparison": PALETTES[style][1]},
        "axes": {"km_y_limits": [0, 1.05], "km_x_ticks": "automatic-time-v1",
                 "forest_x_scale": "log", "forest_reference_hr": 1,
                 "forest_x_ticks": "automatic-hr-v1"},
        "risk_table_times": model.risk_table.times,
        "legend": [{"role": arm.role, "path": f"arms/{index}/label"}
                   for index, arm in enumerate(model.arms)],
        "charts": [
            {"type": "km-risk", "title": titles["km_risk"],
             "width_inches": 6.0, "height_inches": 4.2},
            {"type": "cox-coefficients", "title": titles["cox_coefficients"],
             "width_inches": 6.0, "height_inches": 3.2},
        ],
        "bindings": {path: token for path, token in sorted(token_by_path.items())},
    }
    chart_spec["digest"] = f"sha256:{_digest(chart_spec)}"
    base.survival = result
    base.chart_spec = chart_spec
    source_payload = {
        "base": base.source_digest,
        "survival_result_id": model.result_id,
        "survival_source": s.model_dump(),
        "survival_engine": model.engine,
        "request": request.model_dump(mode="json"),
        "catalog": base.catalog,
        "chart_spec": chart_spec,
        "template_version": SURVIVAL_TEMPLATE_VERSIONS[locale],
        "format_version": SURVIVAL_FORMAT_VERSION,
    }
    base.source_digest = f"sha256:{_digest(source_payload)}"
    return SurvivalBundle(base=base, result=result, chart_spec=chart_spec)
