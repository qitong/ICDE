"""
Read-only structured join of one baseline table and one event table (`PIS-F07`).

Reuses the cohort clinical-date classifier and `#17` codebook reader. Partial dates stay
literal; only a strictly separated possible-date interval is automatic. This module does
not write SQLite rows, files, embeddings, or cohort adjudications.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.project import Project
from app.schemas.event_timeline import (
    EVENT_TIMELINE_GOVERNANCE_NOTICE,
    EventTimelinePreviewRequest,
    EventTimelinePreviewResponse,
    TimelineEmptyKeyEvent,
    TimelineEventMark,
    TimelineSubject,
    TimelineUnlinkedEvent,
    TimelineTextCandidate,
    TimelineTextRecallRequest,
    TimelineTextRecallResponse,
)
from app.services.codebook_service import CodebookService, CodebookValidationError
from app.services.cohort_compiler import (
    FREE_TEXT_DATA_TYPES,
    CohortValidationError,
    ResolvedColumnSpec,
    build_column_spec_from_profile,
    classify_clinical_date_cell,
    format_raw_cell_display,
    is_column_missing_cell,
    is_standard_null_cell,
    possible_clinical_date_span,
)
from app.services.cohort_engine import CohortEngine

DateClass = Tuple[str, str, Optional[str]]
_NEGATION = re.compile(r"无|未|不|否|排除|没有|阴性|\b(?:no|not|negative|denies|denied|without)\b", re.IGNORECASE)
_SENTENCE = re.compile(r"[。.!?！？;；\n]")
_MAX_TEXT_CANDIDATES = 200


@dataclass
class _LoadedTable:
    dataset: Dataset
    ds_file: DatasetFile
    column_specs: Dict[str, ResolvedColumnSpec]
    frame_columns: Dict[str, List[object]]
    row_count: int


def resolve_timeline_project_scope(
    query_project_id: Optional[str],
    body_project_id: Optional[str],
) -> str:
    query_norm = (query_project_id or "").strip() or None
    body_norm = (body_project_id or "").strip() or None
    if query_norm is not None and body_norm is not None and query_norm != body_norm:
        raise CohortValidationError(
            code="PROJECT_SCOPE_REQUIRED",
            message=(
                "PROJECT_SCOPE_REQUIRED: Query project_id 与请求体 project_id 不一致，拒绝跨课题歧义调用"
            ),
            extra={"query_project_id": query_norm, "body_project_id": body_norm},
        )
    effective = query_norm if query_norm is not None else body_norm
    if not effective:
        raise CohortValidationError(
            code="PROJECT_SCOPE_REQUIRED",
            message="PROJECT_SCOPE_REQUIRED: 跨表事件时序必须显式传入 project_id",
        )
    return effective


def judge_event_strictly_after(anchor: DateClass, event: DateClass) -> str:
    """
    Decide whether the event date is strictly after the baseline date.

    Exact dates compare directly. An incomplete date keeps its classified literal and
    contributes only its possible closed interval. A hit requires the anchor's latest
    possible day to fall before the event's earliest possible day. The opposite strict
    separation is a miss. Overlap, or equal endpoints when either side is incomplete,
    is manual. Missing and illegal dates never compare.
    """
    anchor_category, anchor_raw, anchor_iso = anchor
    event_category, event_raw, event_iso = event
    if anchor_category == "MISSING" or event_category == "MISSING":
        return "missing_date"
    if anchor_category == "INVALID_DATE" or event_category == "INVALID_DATE":
        return "invalid_date"

    anchor_span = possible_clinical_date_span(anchor_category, anchor_raw, anchor_iso)
    event_span = possible_clinical_date_span(event_category, event_raw, event_iso)
    if anchor_span is None or event_span is None:
        return "manual"

    anchor_earliest, anchor_latest = anchor_span
    event_earliest, event_latest = event_span
    both_exact = anchor_category == "VALID_DATE" and event_category == "VALID_DATE"
    if both_exact:
        if event_earliest > anchor_latest:
            return "hit"
        return "miss"
    if anchor_latest < event_earliest:
        return "hit"
    if event_latest < anchor_earliest:
        return "miss"
    return "manual"


def _scoped_dataset(db: Session, dataset_id: str, project_id: str) -> Dataset:
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.project_id is None or dataset.project_id != project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_DATASET_ACCESS_DENIED: Dataset does not belong to requested project_id",
        )
    return dataset


def _load_table(db: Session, dataset: Dataset, file_id: Optional[str]) -> _LoadedTable:
    try:
        ds_file, _ = CodebookService.resolve_target_file(db, dataset, file_id=file_id)
        from app.services.storage_guard import resolve_confined_dataset_file

        file_path = resolve_confined_dataset_file(ds_file.file_path)
        profile = CodebookService.get_variables_profile(db, dataset, file_id=ds_file.id)
    except CodebookValidationError as exc:
        raise CohortValidationError(code=exc.code, message=exc.message, extra=exc.extra) from exc

    guard = WorkspaceGuard(db)
    raw_snapshot = (
        guard.snapshot_raw_files([dataset.id]) if dataset.type == DatasetType.RAW else None
    )
    frame = CohortEngine.read_tabular_lexical(file_path)
    frame.columns = [str(column) for column in frame.columns]
    if raw_snapshot is not None:
        guard.verify_raw_files_unchanged(raw_snapshot)

    specs = {
        item.column_name: build_column_spec_from_profile(item) for item in profile.variables
    }
    columns = {str(name): frame[name].tolist() for name in frame.columns}
    return _LoadedTable(
        dataset=dataset,
        ds_file=ds_file,
        column_specs=specs,
        frame_columns=columns,
        row_count=len(frame.index),
    )


def _require_column(table: _LoadedTable, column_name: str) -> ResolvedColumnSpec:
    name = (column_name or "").strip()
    spec = table.column_specs.get(name)
    if spec is None or name not in table.frame_columns:
        raise CohortValidationError(
            code="UNKNOWN_COLUMN",
            message=f"UNKNOWN_COLUMN: 列 '{column_name}' 不在所选表格中",
            extra={
                "column_name": column_name,
                "dataset_id": table.dataset.id,
                "available_columns": sorted(table.column_specs.keys()),
            },
        )
    return spec


def _reject_free_text(spec: ResolvedColumnSpec, *, role: str) -> None:
    if spec.effective_data_type in FREE_TEXT_DATA_TYPES:
        raise CohortValidationError(
            code="FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG",
            message=(
                f"FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG: 列 '{spec.column_name}' 是自由文本，"
                "不能自动形成跨表命中。请在变量字典中补充或改标结构化列后再匹配。"
            ),
            extra={
                "column_name": spec.column_name,
                "role": role,
                "effective_data_type": spec.effective_data_type,
            },
        )


def _require_date_column(spec: ResolvedColumnSpec) -> None:
    _reject_free_text(spec, role="date")
    if spec.effective_data_type != "date":
        raise CohortValidationError(
            code="DATE_COLUMN_REQUIRES_STRUCTURED_FLAG",
            message=(
                f"DATE_COLUMN_REQUIRES_STRUCTURED_FLAG: 列 '{spec.column_name}' 的有效类型不是结构化日期。"
                "请在变量字典中将其标为 date，或另补一列结构化日期。"
            ),
            extra={
                "column_name": spec.column_name,
                "effective_data_type": spec.effective_data_type,
            },
        )


def _lexical_key(raw_value: object, spec: ResolvedColumnSpec) -> Optional[str]:
    if is_column_missing_cell(raw_value, spec):
        return None
    displayed = format_raw_cell_display(raw_value)
    lexical = (displayed or "").strip()
    if not lexical or is_standard_null_cell(lexical):
        return None
    return lexical


def _display_cell(raw_value: object) -> str:
    displayed = format_raw_cell_display(raw_value)
    if displayed is None:
        return ""
    return displayed


def _classify(raw_value: object, spec: ResolvedColumnSpec) -> DateClass:
    return classify_clinical_date_cell(raw_value, spec)


def build_event_timeline_preview(
    db: Session,
    payload: EventTimelinePreviewRequest,
    query_project_id: Optional[str] = None,
) -> EventTimelinePreviewResponse:
    project_id = resolve_timeline_project_scope(query_project_id, payload.project_id)
    if payload.relation != "strictly_after":
        raise CohortValidationError(
            code="UNSUPPORTED_TIMELINE_RELATION",
            message="UNSUPPORTED_TIMELINE_RELATION: 首版只支持事件日期严格晚于基线日期",
            extra={"relation": payload.relation},
        )

    baseline_ds = _scoped_dataset(db, payload.baseline_dataset_id.strip(), project_id)
    event_ds = _scoped_dataset(db, payload.event_dataset_id.strip(), project_id)
    baseline = _load_table(db, baseline_ds, payload.baseline_file_id)
    event = _load_table(db, event_ds, payload.event_file_id)

    baseline_key_spec = _require_column(baseline, payload.baseline_key_column)
    event_key_spec = _require_column(event, payload.event_key_column)
    baseline_date_spec = _require_column(baseline, payload.baseline_date_column)
    event_date_spec = _require_column(event, payload.event_date_column)
    event_label_spec = _require_column(event, payload.event_label_column)
    _reject_free_text(baseline_key_spec, role="baseline_key")
    _reject_free_text(event_key_spec, role="event_key")
    _reject_free_text(event_label_spec, role="event_label")
    _require_date_column(baseline_date_spec)
    _require_date_column(event_date_spec)

    baseline_keys = baseline.frame_columns[baseline_key_spec.column_name]
    baseline_dates = baseline.frame_columns[baseline_date_spec.column_name]
    empty_baseline_rows: List[int] = []
    duplicate_keys: List[str] = []
    seen_keys: Dict[str, int] = {}
    baseline_by_key: Dict[str, Tuple[int, DateClass]] = {}

    for offset, raw_key in enumerate(baseline_keys):
        row_number = offset + 1
        lexical = _lexical_key(raw_key, baseline_key_spec)
        if lexical is None:
            empty_baseline_rows.append(row_number)
            continue
        if lexical in seen_keys:
            if lexical not in duplicate_keys:
                duplicate_keys.append(lexical)
            continue
        seen_keys[lexical] = row_number
        baseline_by_key[lexical] = (
            row_number,
            _classify(baseline_dates[offset], baseline_date_spec),
        )

    if empty_baseline_rows:
        raise CohortValidationError(
            code="EMPTY_BASELINE_JOIN_KEY",
            message=(
                f"EMPTY_BASELINE_JOIN_KEY: 基线连接键 '{baseline_key_spec.column_name}' "
                f"存在空值（共 {len(empty_baseline_rows)} 行，示例行号 {empty_baseline_rows[:10]}）"
            ),
            extra={
                "column_name": baseline_key_spec.column_name,
                "empty_count": len(empty_baseline_rows),
                "sample_rows": empty_baseline_rows[:10],
            },
        )
    if duplicate_keys:
        raise CohortValidationError(
            code="DUPLICATE_BASELINE_KEY",
            message=(
                f"DUPLICATE_BASELINE_KEY: 基线连接键 '{baseline_key_spec.column_name}' "
                f"必须唯一，重复值 {duplicate_keys[:10]}"
            ),
            extra={
                "column_name": baseline_key_spec.column_name,
                "duplicate_keys": duplicate_keys[:10],
            },
        )

    subjects: Dict[str, TimelineSubject] = {}
    for lexical, (row_number, date_class) in baseline_by_key.items():
        category, raw_date, _iso = date_class
        subjects[lexical] = TimelineSubject(
            subject_id=lexical,
            baseline_date_raw=raw_date,
            baseline_date_category=category,
            baseline_row_number=row_number,
            baseline_file_name=baseline.ds_file.original_name,
            baseline_dataset_id=baseline.dataset.id,
            events=[],
        )

    hit_pairs: List[TimelineEventMark] = []
    manual_pairs: List[TimelineEventMark] = []
    miss_pairs: List[TimelineEventMark] = []
    missing_pairs: List[TimelineEventMark] = []
    invalid_pairs: List[TimelineEventMark] = []
    unlinked: List[TimelineUnlinkedEvent] = []
    empty_events: List[TimelineEmptyKeyEvent] = []
    buckets = {
        "hit": hit_pairs,
        "manual": manual_pairs,
        "miss": miss_pairs,
        "missing_date": missing_pairs,
        "invalid_date": invalid_pairs,
    }

    event_keys = event.frame_columns[event_key_spec.column_name]
    event_dates = event.frame_columns[event_date_spec.column_name]
    event_labels = event.frame_columns[event_label_spec.column_name]

    for offset, raw_key in enumerate(event_keys):
        row_number = offset + 1
        label_raw = _display_cell(event_labels[offset])
        date_raw_display = _display_cell(event_dates[offset])
        lexical = _lexical_key(raw_key, event_key_spec)
        if lexical is None:
            empty_events.append(
                TimelineEmptyKeyEvent(
                    row_number=row_number,
                    event_label_raw=label_raw,
                    event_date_raw=date_raw_display,
                    file_name=event.ds_file.original_name,
                    dataset_id=event.dataset.id,
                )
            )
            continue
        if lexical not in baseline_by_key:
            unlinked.append(
                TimelineUnlinkedEvent(
                    raw_key=lexical,
                    event_label_raw=label_raw,
                    event_date_raw=date_raw_display,
                    row_number=row_number,
                    file_name=event.ds_file.original_name,
                    dataset_id=event.dataset.id,
                    event_label_column=event_label_spec.column_name,
                    event_date_column=event_date_spec.column_name,
                )
            )
            continue

        baseline_row, baseline_date = baseline_by_key[lexical]
        event_date = _classify(event_dates[offset], event_date_spec)
        disposition = judge_event_strictly_after(baseline_date, event_date)
        mark = TimelineEventMark(
            subject_id=lexical,
            disposition=disposition,  # type: ignore[arg-type]
            event_label_raw=label_raw,
            event_label_column=event_label_spec.column_name,
            event_date_raw=event_date[1],
            event_date_category=event_date[0],
            event_date_column=event_date_spec.column_name,
            event_row_number=row_number,
            event_file_name=event.ds_file.original_name,
            event_dataset_id=event.dataset.id,
            baseline_date_raw=baseline_date[1],
            baseline_date_category=baseline_date[0],
            baseline_date_column=baseline_date_spec.column_name,
            baseline_row_number=baseline_row,
            baseline_file_name=baseline.ds_file.original_name,
            baseline_dataset_id=baseline.dataset.id,
        )
        buckets[disposition].append(mark)
        subjects[lexical].events.append(mark)

    ordered_subjects = list(subjects.values())
    return EventTimelinePreviewResponse(
        project_id=project_id,
        relation="strictly_after",
        read_only=True,
        governance_notice=EVENT_TIMELINE_GOVERNANCE_NOTICE,
        baseline_dataset_id=baseline.dataset.id,
        baseline_dataset_name=baseline.dataset.name,
        baseline_file_id=baseline.ds_file.id,
        baseline_file_name=baseline.ds_file.original_name,
        event_dataset_id=event.dataset.id,
        event_dataset_name=event.dataset.name,
        event_file_id=event.ds_file.id,
        event_file_name=event.ds_file.original_name,
        baseline_key_column=baseline_key_spec.column_name,
        event_key_column=event_key_spec.column_name,
        baseline_date_column=baseline_date_spec.column_name,
        event_date_column=event_date_spec.column_name,
        event_label_column=event_label_spec.column_name,
        hit_pairs=hit_pairs,
        subjects=ordered_subjects,
        manual_pairs=manual_pairs,
        miss_pairs=miss_pairs,
        missing_date_pairs=missing_pairs,
        invalid_date_pairs=invalid_pairs,
        unlinked_events=unlinked,
        empty_join_key_events=empty_events,
        hit_count=len(hit_pairs),
        miss_count=len(miss_pairs),
        manual_count=len(manual_pairs),
        missing_date_count=len(missing_pairs),
        invalid_date_count=len(invalid_pairs),
        unlinked_count=len(unlinked),
        empty_join_key_count=len(empty_events),
    )


def recall_timeline_text_candidates(
    db: Session,
    payload: TimelineTextRecallRequest,
    query_project_id: Optional[str] = None,
) -> TimelineTextRecallResponse:
    """Recall literal local text in SYN tables; never persist an adjudication or timeline."""
    project_id = resolve_timeline_project_scope(query_project_id, payload.project_id)
    project = db.query(Project).filter(Project.id == project_id).first()
    baseline_ds = _scoped_dataset(db, payload.baseline_dataset_id.strip(), project_id)
    event_ds = _scoped_dataset(db, payload.event_dataset_id.strip(), project_id)
    if (
        project is None
        or not project.name.upper().startswith("SYN")
        or not baseline_ds.name.upper().startswith("SYN")
        or not event_ds.name.upper().startswith("SYN")
    ):
        raise CohortValidationError(
            code="SYN_ONLY_RECALL",
            message="SYN_ONLY_RECALL: 本地文本召回仅开放给 SYN 项目与 SYN 数据表",
        )
    term = payload.search_term.strip()
    if not term:
        raise CohortValidationError(code="EMPTY_SEARCH_TERM", message="EMPTY_SEARCH_TERM: 请输入本地字面检索词")

    # The existing structured preview owns key uniqueness and clinical-date classification.
    # Reusing its structured key as a harmless label avoids any free-text auto-hit.
    structured = build_event_timeline_preview(
        db,
        EventTimelinePreviewRequest(
            project_id=project_id,
            baseline_dataset_id=baseline_ds.id,
            event_dataset_id=event_ds.id,
            baseline_file_id=payload.baseline_file_id,
            event_file_id=payload.event_file_id,
            baseline_key_column=payload.baseline_key_column,
            event_key_column=payload.event_key_column,
            baseline_date_column=payload.baseline_date_column,
            event_date_column=payload.event_date_column,
            event_label_column=payload.event_key_column,
            relation=payload.relation,
        ),
        query_project_id=project_id,
    )
    baseline = _load_table(db, baseline_ds, structured.baseline_file_id)
    baseline_date_spec = _require_column(baseline, payload.baseline_date_column)
    baseline_dates = baseline.frame_columns[baseline_date_spec.column_name]
    event = _load_table(db, event_ds, structured.event_file_id)
    text_spec = _require_column(event, payload.text_column)
    if text_spec.effective_data_type not in FREE_TEXT_DATA_TYPES:
        raise CohortValidationError(
            code="TEXT_COLUMN_REQUIRED",
            message="TEXT_COLUMN_REQUIRED: 请显式选择变量字典中标记为文本的列",
            extra={"column_name": text_spec.column_name},
        )
    key_spec = _require_column(event, payload.event_key_column)
    subjects = {item.subject_id: item for item in structured.subjects}
    for key in subjects:
        if not key.upper().startswith("SYN"):
            raise CohortValidationError(code="SYN_ONLY_RECALL", message="SYN_ONLY_RECALL: 基线包含非 SYN 标识")

    candidates: List[TimelineTextCandidate] = []
    truncated = False
    keys = event.frame_columns[key_spec.column_name]
    texts = event.frame_columns[text_spec.column_name]
    date_spec = _require_column(event, payload.event_date_column)
    dates = event.frame_columns[date_spec.column_name]
    if any(
        key is not None and not key.upper().startswith("SYN")
        for key in (_lexical_key(raw_key, key_spec) for raw_key in keys)
    ):
        raise CohortValidationError(code="SYN_ONLY_RECALL", message="SYN_ONLY_RECALL: 事件表包含非 SYN 标识")
    for offset, raw_key in enumerate(keys):
        key = _lexical_key(raw_key, key_spec)
        text_raw = _display_cell(texts[offset])
        subject = subjects.get(key or "")
        if subject is None or term.casefold() not in text_raw.casefold():
            continue
        if len(candidates) == _MAX_TEXT_CANDIDATES:
            truncated = True
            break
        matching_sentences = [
            sentence for sentence in _SENTENCE.split(text_raw)
            if term.casefold() in sentence.casefold()
        ]
        blocked = any(_NEGATION.search(sentence) for sentence in matching_sentences)
        event_date = _classify(dates[offset], date_spec)
        baseline_date = _classify(baseline_dates[subject.baseline_row_number - 1], baseline_date_spec)
        disposition = judge_event_strictly_after(baseline_date, event_date)
        # A response-local stable pointer; it is not an authorization or persisted ID.
        pointer = f"{event.ds_file.id}:{offset + 1}:{text_spec.column_name}:{text_raw}:{term}"
        candidate_id = hashlib.sha256(pointer.encode("utf-8")).hexdigest()[:24]
        candidates.append(TimelineTextCandidate(
            candidate_id=candidate_id,
            subject_id=subject.subject_id,
            search_term=term,
            text_raw=text_raw,
            text_column=text_spec.column_name,
            event_date_raw=event_date[1],
            event_date_category=event_date[0],
            event_date_column=date_spec.column_name,
            date_disposition=disposition,  # type: ignore[arg-type]
            event_row_number=offset + 1,
            event_file_id=event.ds_file.id,
            event_file_name=event.ds_file.original_name,
            event_dataset_id=event_ds.id,
            baseline_date_raw=subject.baseline_date_raw,
            baseline_date_category=subject.baseline_date_category,
            baseline_date_column=payload.baseline_date_column,
            baseline_row_number=subject.baseline_row_number,
            baseline_file_id=structured.baseline_file_id,
            baseline_file_name=subject.baseline_file_name,
            baseline_dataset_id=baseline_ds.id,
            blocked_reason="negation" if blocked else None,
        ))
    return TimelineTextRecallResponse(
        project_id=project_id,
        governance_notice="仅 SYN 本地字面召回；候选逐条人工确认后才在当前页面显示。否定表达不可确认；日期待复核规则沿用结构化时序。不写数据库或文件。",
        candidates=candidates,
        truncated=truncated,
    )
