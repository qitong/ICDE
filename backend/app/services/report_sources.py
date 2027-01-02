"""Replay F06/F08 from the active files and build aggregate-only report bindings."""

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.models.cohort import CohortDateAdjudication, CohortDraft
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.project import Project
from app.schemas.table1_result import Table1Request
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import format_atomic_condition_label, is_column_missing_cell
from app.services.cohort_engine import CohortEngine
from app.services.report_format import format_report_number
from app.services.table1_statistics import _digest, _file_sha256, build_table1_result
from app.services.storage_guard import resolve_confined_dataset_file

METHOD_DISPLAY = {
    "welch_t": ("Welch 双侧 t 检验", "two-sided Welch t test"),
    "mann_whitney_u": ("Mann–Whitney U 双侧渐近检验", "two-sided asymptotic Mann–Whitney U test"),
    "fisher_2x2": ("Fisher 双侧精确检验", "two-sided Fisher exact test"),
    "pearson_chi2": ("Pearson 卡方检验（不作 Yates 校正）",
                     "Pearson chi-square test without Yates correction"),
}


class ReportSourceError(ValueError):
    def __init__(self, code: str, status_code: int = 422):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass
class SourceBundle:
    cohort: dict[str, Any]
    table1: dict[str, Any]
    catalog: dict[str, dict[str, Any]]
    table: dict[str, Any]
    cells: dict[str, list[dict[str, str]]]
    denominator_cells: dict[str, list[dict[str, str]]]
    source_digest: str
    default_body: str
    survival: dict[str, Any] | None = None
    chart_spec: dict[str, Any] | None = None


def replay_table1_source_read_only(db: Session, project_id: str, draft_id: str,
                                   request: Table1Request, locale: str) -> SourceBundle:
    """Scope both files, then pin their bytes around the F06/F08 recomputation."""
    draft = db.query(CohortDraft).filter_by(id=draft_id, project_id=project_id).first()
    if draft is None or request.project_id != project_id:
        raise ReportSourceError("ARS_SOURCE_NOT_FOUND", 404)
    project = db.query(Project).filter_by(id=project_id).first()

    def scoped_file(dataset_id: str, file_id: str) -> tuple[DatasetFile, str]:
        scoped = (db.query(DatasetFile, Dataset.name).join(Dataset, DatasetFile.dataset_id == Dataset.id)
                  .filter(Dataset.project_id == project_id, Dataset.id == dataset_id,
                          DatasetFile.id == file_id).first())
        if scoped is None:
            raise ReportSourceError("ARS_SOURCE_NOT_FOUND", 404)
        return scoped[0], scoped[1]

    files = (scoped_file(draft.dataset_id, draft.file_id), scoped_file(request.dataset_id, request.file_id))
    if (project is None or not project.name.upper().startswith("SYN")
            or not all(name.upper().startswith("SYN") for _, name in files)):
        raise ReportSourceError("SYN_ONLY_REPORT", 409)
    if not draft.confirmed_at or draft.status != "confirmed" or draft.confirmed_dataset_id != request.dataset_id:
        raise ReportSourceError("ARS_SOURCE_NOT_VERIFIED_OR_STALE", 409)

    def file_digest(file: DatasetFile) -> str:
        return _file_sha256(str(resolve_confined_dataset_file(file.file_path)))

    before = tuple(file_digest(file) for file, _ in files)
    bundle = build_report_sources(db, project_id, draft_id, request, locale)
    if (before != (bundle.cohort["source_sha256"], bundle.cohort["derived_sha256"])
            or before != tuple(file_digest(file) for file, _ in files)):
        raise ReportSourceError("ARS_SOURCE_NOT_VERIFIED_OR_STALE", 409)
    return bundle


def _report_step_label(step: Any, column_specs: dict[str, Any], locale: str) -> str:
    """Translate only F06's generated step wording, retaining custom labels verbatim."""
    if locale != "en":
        return step.label
    condition_labels = [format_atomic_condition_label(condition, column_specs[condition.column_name])
                        for condition in step.conditions]
    generated_joiner = " 且 " if step.logic == "AND" else " 或 "
    generated_prefix = "纳入" if step.criterion_type == "inclusion" else "排除"
    generated = f"{generated_prefix}：{generated_joiner.join(condition_labels)}"
    if step.label != generated:
        return step.label
    english_joiner = " and " if step.logic == "AND" else " or "
    english_prefix = "Inclusion" if step.criterion_type == "inclusion" else "Exclusion"
    return f"{english_prefix}: {english_joiner.join(condition_labels)}"


def build_report_sources(db: Session, project_id: str, draft_id: str,
                         request: Table1Request, locale: str) -> SourceBundle:
    if request.project_id != project_id:
        raise ReportSourceError("COHORT_NOT_FOUND", 404)
    if request.dataset_id.strip() == "" or not request.file_id.strip():
        raise ReportSourceError("REPORT_SCOPE_REQUIRED")
    draft = db.query(CohortDraft).filter(CohortDraft.id == draft_id,
                                        CohortDraft.project_id == project_id).first()
    if draft is None:
        raise ReportSourceError("COHORT_NOT_FOUND", 404)
    if (draft.status != "confirmed" or not draft.confirmed_at or
            draft.confirmed_dataset_id != request.dataset_id):
        raise ReportSourceError("CONFIRMED_COHORT_REQUIRED")
    source_dataset = db.query(Dataset).filter(Dataset.id == draft.dataset_id,
                                               Dataset.project_id == project_id).first()
    derived = db.query(Dataset).filter(Dataset.id == request.dataset_id,
                                       Dataset.project_id == project_id).first()
    if source_dataset is None or derived is None:
        raise ReportSourceError("DATASET_NOT_FOUND", 404)
    project = db.query(Project).filter(Project.id == project_id).first()
    if (project is None or not project.name.upper().startswith("SYN")
            or not source_dataset.name.upper().startswith("SYN")
            or not derived.name.upper().startswith("SYN")):
        raise ReportSourceError("SYN_ONLY_REPORT")
    if (derived.type != DatasetType.DERIVED or
            derived.source_dataset_id != source_dataset.id or
            derived.script_id != draft.confirmed_script_id or
            derived.is_stale):
        raise ReportSourceError("COHORT_LINEAGE_MISMATCH")
    source_ctx = CohortEngine.load_context(db, source_dataset, file_id=draft.file_id,
                                           explicit_subject_key=draft.subject_key)
    if any(not str(subject).upper().startswith("SYN") for subject in source_ctx.subject_ids):
        raise ReportSourceError("SYN_ONLY_REPORT")
    adjs = db.query(CohortDateAdjudication).filter(
        CohortDateAdjudication.draft_id == draft.id,
        CohortDateAdjudication.project_id == project_id,
    ).order_by(CohortDateAdjudication.step_id, CohortDateAdjudication.subject_id).all()
    consort, _ = CohortEngine.evaluate_consort(source_ctx, draft.criteria_json or [], adjudications=adjs)
    if consort.total_pending_adjudication_count or not consort.conservation_holds:
        raise ReportSourceError("COHORT_NOT_READY")
    derived_ctx = CohortEngine.load_context(db, derived, file_id=request.file_id,
                                            explicit_subject_key=draft.subject_key)
    if any(not str(subject).upper().startswith("SYN") for subject in derived_ctx.subject_ids):
        raise ReportSourceError("SYN_ONLY_REPORT")
    if (len(derived_ctx.subject_ids) != consort.n_final or
            set(derived_ctx.subject_ids) != set(consort.final_subject_ids)):
        raise ReportSourceError("COHORT_MEMBERSHIP_MISMATCH")
    table1_model = build_table1_result(db, derived, request)
    if (table1_model.total_n != consort.n_final or
            table1_model.source.file_id != derived_ctx.ds_file.id or
            table1_model.source.analysis_set_digest != f"sha256:{_digest(sorted(consort.final_subject_ids))}"):
        raise ReportSourceError("TABLE1_COHORT_MISMATCH")
    table1 = table1_model.model_dump(mode="json")
    step_fields = (
        "step_id", "step_order", "label", "step_signature_sha256", "n_in", "n_out",
        "rule_excluded_count", "missing_excluded_count", "partial_date_pending_count",
        "partial_date_excluded_count", "marginal_hit_count", "n0", "conservation_holds",
    )
    cohort = {
        "draft_id": draft.id,
        "source_dataset_id": source_dataset.id,
        "source_file_id": source_ctx.ds_file.id,
        "source_sha256": _file_sha256(str(resolve_confined_dataset_file(source_ctx.ds_file.file_path))),
        "derived_dataset_id": derived.id,
        "derived_file_id": derived_ctx.ds_file.id,
        "derived_sha256": table1_model.source.raw_sha256,
        "confirmed_script_id": draft.confirmed_script_id,
        "n0": consort.n0,
        "n_final": consort.n_final,
        "steps": [{field: getattr(step, field) for field in step_fields} for step in consort.steps],
    }
    codebook_digest = _digest([
        {"column": name, "type": spec.effective_data_type, "role": spec.clinical_role,
         "label": spec.label, "unit": spec.unit,
         "value_labels": spec.value_labels, "missing_codes": spec.missing_codes}
        for name, spec in sorted(source_ctx.column_specs.items())
    ])
    cohort["codebook_revision"] = f"sha256:{codebook_digest}"
    adjudication_items = [{
        'step_id': adj.step_id, 'subject_id': adj.subject_id, 'signature': adj.step_signature_sha256,
        'raw_date_value': adj.raw_date_value, 'decision': adj.decision,
    } for adj in adjs]
    cohort["adjudication_revision"] = f"sha256:{_digest(adjudication_items)}"
    cohort["snapshot_id"] = f"sha256:{_digest({**cohort, 'criteria': draft.criteria_json})}"

    catalog: dict[str, dict[str, Any]] = {}
    cell_map: dict[str, list[dict[str, str]]] = {}
    denominator_cell_map: dict[str, list[dict[str, str]]] = {}
    next_token = 0

    def add(value: Any, kind: str, source: str, pairs: list[tuple[str, str]],
            *, status: str = "ok", method: str | None = None,
            denominator: int | None = None,
            denominator_pairs: list[tuple[str, str]] | None = None) -> str:
        nonlocal next_token
        token = f"n_{next_token}" if kind != "label" else f"l_{next_token}"
        next_token += 1
        cells = sorted({(str(subject), col) for subject, col in pairs})
        cell_map[token] = [{"subject_id": subject, "column_name": col} for subject, col in cells]
        if denominator_pairs is not None:
            denominator_cells = sorted({(str(subject), col) for subject, col in denominator_pairs})
            denominator_cell_map[token] = [{"subject_id": subject, "column_name": col}
                                           for subject, col in denominator_cells]
        catalog[token] = {
            "display": str(value) if kind == "label" else format_report_number(value, kind),
            "source": source,
            "kind": kind,
            "raw_value": value,
            "status": status,
            "method": method,
            "denominator": denominator,
            "source_cell_set_digest": f"sha256:{_digest(cells)}",
            "source_cell_count": len(cells),
            "denominator_cell_set_digest": (
                f"sha256:{_digest(sorted({(str(sid), col) for sid, col in denominator_pairs}))}"
                if denominator_pairs is not None else None),
        }
        return "{{" + token + "}}"

    source_ids = [str(sid) for sid in source_ctx.subject_ids]
    c_n0 = add(consort.n0, "count", "cohort/n0", [(sid, draft.subject_key) for sid in source_ids])
    c_final = add(consort.n_final, "count", "cohort/n_final",
                  [(sid, draft.subject_key) for sid in consort.final_subject_ids])
    remaining = set(source_ids)
    step_sentences = []
    for step in consort.steps:
        predicate_columns = sorted({condition.column_name for condition in step.conditions})
        def predicate_cells(subjects: list[str] | set[str]) -> list[tuple[str, str]]:
            return [(sid, column) for sid in subjects
                    for column in [draft.subject_key, *predicate_columns]]
        removed = set()
        for field in ("rule_excluded_subjects", "missing_subjects", "partial_date_pending_subjects",
                      "partial_date_excluded_subjects"):
            removed.update(str(item.subject_id) for item in getattr(step, field))
        remaining -= removed
        name = add(_report_step_label(step, source_ctx.column_specs, locale), "label",
                   f"cohort/{step.step_id}/label", [])
        n_out = add(step.n_out, "count", f"cohort/{step.step_id}/n_out",
                    predicate_cells(remaining))
        rule_ids = [str(item.subject_id) for item in step.rule_excluded_subjects]
        rule = add(step.rule_excluded_count, "count", f"cohort/{step.step_id}/rule_excluded_count",
                   predicate_cells(rule_ids))
        missing_ids = [str(item.subject_id) for item in step.missing_subjects]
        missing = add(step.missing_excluded_count, "count", f"cohort/{step.step_id}/missing_excluded_count",
                      predicate_cells(missing_ids))
        partial_ids = [str(item.subject_id) for item in step.partial_date_excluded_subjects]
        partial = add(step.partial_date_excluded_count, "count",
                      f"cohort/{step.step_id}/partial_date_excluded_count",
                      predicate_cells(partial_ids))
        step_sentences.append((f"{name} 后剩余 {n_out} 例，规则筛除 {rule} 例、缺失未评估 {missing} 例，部分日期裁定排除 {partial} 例。"
                               if locale == "zh" else
                               f"After {name}, {n_out} remained; {rule} were excluded by rule, {missing} by missingness, and {partial} by partial-date adjudication."))

    ids = [str(sid) for sid in derived_ctx.subject_ids]
    df = derived_ctx.df
    group_col = request.group_column.strip()
    group_spec = derived_ctx.column_specs[group_col]
    group_values = [CodebookService.normalize_cell_key(value) for value in df[group_col].tolist()]
    t_total = add(table1_model.total_n, "count", "table1/total_n",
                  [(sid, draft.subject_key) for sid in ids])
    headers = ["变量 / 统计量" if locale == "zh" else "Variable / statistic", f"Total (N={t_total})"]
    group_tokens: dict[str, str] = {}
    for group in table1_model.groups:
        group_ids = [sid for sid, value in zip(ids, group_values) if value == group.value]
        label = add(group.label or group.value, "label", f"table1/group/{group.value}/label", [])
        n_token = add(group.n, "count", f"table1/group/{group.value}/n",
                      [(sid, group_col) for sid in group_ids])
        group_tokens[group.value] = n_token
        headers.append(f"{label} (N={n_token})")
    show_smd = any(option.show_smd for option in table1_model.configuration.variable_options)
    show_p = any(option.p_enabled and option.method_confirmed
                 for option in table1_model.configuration.variable_options)
    if show_smd:
        headers.append("SMD")
    if show_p:
        headers.append("P")
    rows: list[dict[str, Any]] = []
    row_separator = "：" if locale == "zh" else ":"
    method_sentences = []
    result_sentences = []
    options = {option.column_name: option for option in table1_model.configuration.variable_options}

    for variable in table1_model.variables:
        col = variable.column_name
        spec = derived_ctx.column_specs[col]
        values = df[col].tolist()
        label = add(variable.label or col, "label", f"table1/{col}/label", [])
        p_option = options[col]
        if p_option.p_enabled and p_option.method_confirmed:
            method_id = variable.p.method or p_option.p_method
            if method_id not in METHOD_DISPLAY:
                raise ReportSourceError("UNSUPPORTED_F08_METHOD")
            method_name = METHOD_DISPLAY[method_id][0 if locale == "zh" else 1]
            method_token = add(method_name, "label", f"{variable.p.metric_id}/method", [],
                               status=variable.p.status, method=method_id)
            if variable.p.status == "ok":
                method_sentences.append((f"对 {label} 使用 {method_token}。" if locale == "zh" else
                                         f"For {label}, the confirmed method was the {method_token}."))
            else:
                reason = add(variable.p.reason or variable.p.status, "label",
                             f"{variable.p.metric_id}/reason", [], status=variable.p.status,
                             method=method_id)
                method_sentences.append((f"对 {label} 选定 {method_token}，但 P 不可估计（{reason}）。"
                                         if locale == "zh" else
                                         f"For {label}, the {method_token} was confirmed, but P was unavailable ({reason})."))
        elif p_option.p_enabled:
            method_sentences.append((f"{label} 的 P 方法尚未确认，未生成 P 数值。" if locale == "zh" else
                                     f"The P method for {label} was unconfirmed; no P value was generated."))
        else:
            method_sentences.append((f"{label} 未请求 P 检验。" if locale == "zh" else
                                     f"P testing was not requested for {label}."))
        selected: list[list[int]] = [list(range(len(ids)))] + [
            [i for i, group_value in enumerate(group_values) if group_value == group.value]
            for group in table1_model.groups
        ]
        cells_by_stat: list[list[tuple[str, str]]] = []
        valid_by_stat: list[list[tuple[str, str]]] = []
        for index_list in selected:
            cells_by_stat.append([(ids[i], col) for i in index_list])
            valid_by_stat.append([(ids[i], col) for i in index_list
                                  if not is_column_missing_cell(values[i], spec)])

        def stat_cell(field: str, kind: str, stat_index: int, pairs: list[tuple[str, str]]) -> str:
            stat = variable.statistics[stat_index]
            value = getattr(stat, field)
            return "N/A" if value is None else add(
                value, kind, f"table1/{col}/{stat.group_value or 'total'}/{field}", pairs,
                denominator=stat.n if field in ("missing_n", "missing_percent") else stat.valid_n,
            )

        missing_cells = [f"{stat_cell('missing_n', 'count', i, cells_by_stat[i])} "
                         f"({stat_cell('missing_percent', 'percent', i, cells_by_stat[i])}%)"
                         for i in range(len(selected))]
        rows.append({"label": f"{label}{row_separator} Missing n (%)", "cells": missing_cells +
                     ([""] if show_smd else []) + ([""] if show_p else [])})
        rows.append({"label": "有效分母 n" if locale == "zh" else "Valid denominator n",
                     "cells": [stat_cell("valid_n", "count", i, valid_by_stat[i]) for i in range(len(selected))] +
                     ([""] if show_smd else []) + ([""] if show_p else [])})
        smd_token = "N/A"
        if variable.smd.status == "ok" and options[col].show_smd:
            smd_token = add(variable.smd.value, "smd", variable.smd.metric_id,
                            valid_by_stat[1] + valid_by_stat[2], status=variable.smd.status,
                            method=variable.smd.method)
        elif show_smd:
            reason = add(variable.smd.reason or variable.smd.status, "label",
                         f"{variable.smd.metric_id}/reason", [])
            smd_token = f"N/A ({reason})"
        p_token = "N/A"
        if (variable.p.status == "ok" and options[col].p_enabled and options[col].method_confirmed):
            p_token = add(variable.p.value, "p", variable.p.metric_id,
                          valid_by_stat[1] + valid_by_stat[2], status=variable.p.status,
                          method=variable.p.method)
        elif show_p:
            reason = add(variable.p.reason or variable.p.status, "label",
                         f"{variable.p.metric_id}/reason", [])
            p_token = f"N/A ({reason})"
        if variable.data_type == "numeric":
            means = ["N/A" if stat.mean is None else
                     f"{stat_cell('mean', 'description', i, valid_by_stat[i])} "
                     f"({stat_cell('sd', 'description', i, valid_by_stat[i])})"
                     for i, stat in enumerate(variable.statistics)]
            rows.append({"label": f"{label}{row_separator} Mean (SD)", "cells": means +
                         ([smd_token] if show_smd else []) + ([p_token] if show_p else [])})
            medians = ["N/A" if stat.median is None else
                       f"{stat_cell('median', 'description', i, valid_by_stat[i])} "
                       f"[{stat_cell('q1', 'description', i, valid_by_stat[i])}, "
                       f"{stat_cell('q3', 'description', i, valid_by_stat[i])}]"
                       for i, stat in enumerate(variable.statistics)]
            rows.append({"label": "Median [lower quartile, upper quartile]", "cells": medians +
                         ([""] if show_smd else []) + ([""] if show_p else [])})
            if variable.statistics[0].mean is not None:
                mean_token = stat_cell("mean", "description", 0, valid_by_stat[0])
                result_sentences.append((f"{label} 总体均值为 {mean_token}。" if locale == "zh" else
                                         f"The overall mean of {label} was {mean_token}."))
        else:
            levels = sorted({category.value for stat in variable.statistics
                             for category in (stat.categories or [])})
            for row_index, level in enumerate(levels):
                category_label = next((category.label or category.value
                                       for stat in variable.statistics for category in (stat.categories or [])
                                       if category.value == level), level)
                level_token = add(category_label, "label", f"table1/{col}/level/{level}/label", [])
                level_cells = []
                for stat_index, stat in enumerate(variable.statistics):
                    category = next((entry for entry in (stat.categories or []) if entry.value == level), None)
                    count = category.n if category else 0
                    percent = category.percent if category else 0
                    matched = [(ids[i], col) for i in selected[stat_index]
                               if not is_column_missing_cell(values[i], spec) and
                               CodebookService.normalize_cell_key(values[i]) == level]
                    count_token = add(count, "count", f"table1/{col}/{stat.group_value or 'total'}/{level}/n",
                                      matched, denominator=stat.valid_n)
                    percent_token = (add(percent, "percent",
                                         f"table1/{col}/{stat.group_value or 'total'}/{level}/percent",
                                         matched, denominator=stat.valid_n,
                                         denominator_pairs=valid_by_stat[stat_index]) if stat.valid_n else "N/A")
                    level_cells.append(f"{count_token} ({percent_token}%)")
                rows.append({"label": f"{label}{row_separator} {level_token} n (%)", "cells": level_cells +
                             ([smd_token if row_index == 0 else ""] if show_smd else []) +
                             ([p_token if row_index == 0 else ""] if show_p else [])})
        if variable.smd.status == "ok" and options[col].show_smd:
            result_sentences.append((f"{label} 的标准化差异为 {smd_token}。" if locale == "zh" else
                                     f"The standardized difference for {label} was {smd_token}."))
        if variable.p.status == "ok" and options[col].p_enabled and options[col].method_confirmed:
            result_sentences.append((f"{label} 经确认方法计算的 P 为 {p_token}。" if locale == "zh" else
                                     f"The confirmed-method P for {label} was {p_token}."))

    body = "\n".join([
        (f"方法：源队列 {c_n0} 例，按已确认入排规则筛选后纳入 {c_final} 例。" if locale == "zh" else
         f"Methods: {c_n0} entered the source cohort and {c_final} remained after confirmed criteria."),
        *step_sentences,
        *method_sentences,
        (f"结果：基线表纳入 {t_total} 例。" if locale == "zh" else
         f"Results: the baseline table included {t_total} participants."),
        *result_sentences,
    ])
    source_digest = f"sha256:{_digest({'cohort': cohort, 'table1_result_id': table1_model.result_id, 'catalog': catalog})}"
    return SourceBundle(cohort=cohort, table1=table1, catalog=catalog,
                        table={"caption": "表 1. 基线特征" if locale == "zh" else "Table 1. Baseline characteristics",
                               "headers": headers, "rows": rows}, cells=cell_map,
                        denominator_cells=denominator_cell_map,
                        source_digest=source_digest, default_body=body)
