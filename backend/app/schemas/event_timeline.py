"""
Read-only cross-table structured event timeline contracts (`PIS-F07` / `qitong/ICDE#7`).

The structured preview matches one user-chosen join column and structured event/date columns.
A separate SYN-only local text-candidate endpoint requires per-row confirmation in the UI.
Neither endpoint embeds text, writes back, or calls an external retrieval service.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

TimelineRelation = Literal["strictly_after"]
TimelineDisposition = Literal["hit", "miss", "manual", "missing_date", "invalid_date"]

EVENT_TIMELINE_GOVERNANCE_NOTICE = (
    "结构化事件时序入口只读本地匹配：事件日期必须严格晚于基线日期。精确日期直接比较；"
    "不完整年月或年份保留原值，仅在可能区间严格分离时自动判定，重叠或端点相接转人工。"
    "本结构化入口不做自由文本召回；SYN 本地文本候选走独立入口，需逐条人工确认后展示。"
    "不写回、不向量化、不外传，也不做 Table 1、生存分析或报告扩展。"
)


class EventTimelinePreviewRequest(BaseModel):
    """Closed request. Unknown fields, including free-text queries, are rejected."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    baseline_dataset_id: str
    event_dataset_id: str
    baseline_file_id: Optional[str] = None
    event_file_id: Optional[str] = None
    baseline_key_column: str
    event_key_column: str
    baseline_date_column: str
    event_date_column: str
    event_label_column: str
    relation: TimelineRelation = "strictly_after"


class TimelineEventMark(BaseModel):
    """One linked baseline/event pair with source pointers back to the project files."""

    subject_id: str
    disposition: TimelineDisposition
    event_label_raw: str
    event_label_column: str
    event_date_raw: str
    event_date_category: str
    event_date_column: str
    event_row_number: int
    event_file_name: str
    event_dataset_id: str
    baseline_date_raw: str
    baseline_date_category: str
    baseline_date_column: str
    baseline_row_number: int
    baseline_file_name: str
    baseline_dataset_id: str


class TimelineSubject(BaseModel):
    subject_id: str
    baseline_date_raw: str
    baseline_date_category: str
    baseline_row_number: int
    baseline_file_name: str
    baseline_dataset_id: str
    events: List[TimelineEventMark] = Field(default_factory=list)


class TimelineUnlinkedEvent(BaseModel):
    raw_key: str
    event_label_raw: str
    event_date_raw: str
    row_number: int
    file_name: str
    dataset_id: str
    event_label_column: str
    event_date_column: str


class TimelineEmptyKeyEvent(BaseModel):
    row_number: int
    event_label_raw: str
    event_date_raw: str
    file_name: str
    dataset_id: str


class EventTimelinePreviewResponse(BaseModel):
    project_id: str
    relation: TimelineRelation
    read_only: bool = True
    governance_notice: str
    baseline_dataset_id: str
    baseline_dataset_name: str
    baseline_file_id: str
    baseline_file_name: str
    event_dataset_id: str
    event_dataset_name: str
    event_file_id: str
    event_file_name: str
    baseline_key_column: str
    event_key_column: str
    baseline_date_column: str
    event_date_column: str
    event_label_column: str
    hit_pairs: List[TimelineEventMark]
    subjects: List[TimelineSubject]
    manual_pairs: List[TimelineEventMark]
    miss_pairs: List[TimelineEventMark]
    missing_date_pairs: List[TimelineEventMark]
    invalid_date_pairs: List[TimelineEventMark]
    unlinked_events: List[TimelineUnlinkedEvent]
    empty_join_key_events: List[TimelineEmptyKeyEvent]
    hit_count: int
    miss_count: int
    manual_count: int
    missing_date_count: int
    invalid_date_count: int
    unlinked_count: int
    empty_join_key_count: int


class TimelineTextRecallRequest(BaseModel):
    """Explicit, local-only recall over one selected text column and literal term."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    baseline_dataset_id: str
    event_dataset_id: str
    baseline_file_id: Optional[str] = None
    event_file_id: Optional[str] = None
    baseline_key_column: str
    event_key_column: str
    baseline_date_column: str
    event_date_column: str
    relation: TimelineRelation = "strictly_after"
    text_column: str
    search_term: str = Field(min_length=1, max_length=64)


class TimelineTextCandidate(BaseModel):
    candidate_id: str
    subject_id: str
    search_term: str
    text_raw: str
    text_column: str
    event_date_raw: str
    event_date_category: str
    event_date_column: str
    date_disposition: TimelineDisposition
    event_row_number: int
    event_file_id: str
    event_file_name: str
    event_dataset_id: str
    baseline_date_raw: str
    baseline_date_category: str
    baseline_date_column: str
    baseline_row_number: int
    baseline_file_id: str
    baseline_file_name: str
    baseline_dataset_id: str
    blocked_reason: Optional[Literal["negation"]] = None


class TimelineTextRecallResponse(BaseModel):
    project_id: str
    read_only: bool = True
    synthetic_only: bool = True
    governance_notice: str
    candidates: List[TimelineTextCandidate]
    truncated: bool = False
