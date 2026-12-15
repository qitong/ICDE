"""
Pydantic schemas and closed clinical enums for Structured Cohort Inclusion/Exclusion,
Dual-Track CONSORT Waterfall, and Partial-Date Manual Adjudication (`PIS-F06` / `qitong/ICDE#6`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field

from .dataset import DatasetResponse
from .script import ScriptResponse

CriterionType = Literal["inclusion", "exclusion"]
CompositeLogic = Literal["AND", "OR"]
CohortOperator = Literal[
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "between",
    "in",
    "not_in",
    "is_null",
    "not_null",
]
AdjudicationDecision = Literal["pass_step", "exclude_at_step"]

VALID_CRITERION_TYPES: Tuple[str, ...] = ("inclusion", "exclusion")
VALID_COMPOSITE_LOGICS: Tuple[str, ...] = ("AND", "OR")
VALID_OPERATORS: Tuple[str, ...] = (
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "between",
    "in",
    "not_in",
    "is_null",
    "not_null",
)
VALID_ADJUDICATION_DECISIONS: Tuple[str, ...] = ("pass_step", "exclude_at_step")

COHORT_GOVERNANCE_NOTICE = (
    "主干严格按「先全纳入 → 后全排除」顺序排他扣减；空值与 #17 自定义缺失码归入「因缺失未评估」默认不入组；"
    "不完整临床日期进入「待评估组」须逐例人工裁定后方可固化（零自动补日/补月）；当前仅限 100% SYN-* 合成数据。"
)


class CohortAtomicConditionSchema(BaseModel):
    """Canonical compiled atomic condition."""

    column_name: str
    column_label: Optional[str] = None
    effective_data_type: str
    operator: CohortOperator
    value: Any = None


class CompiledCohortStepSchema(BaseModel):
    """Canonical compiled CONSORT step (normalized to Inclusion -> Exclusion order)."""

    step_id: str
    step_order: int
    criterion_type: CriterionType
    label: str
    logic: CompositeLogic = "AND"
    conditions: List[CohortAtomicConditionSchema]
    # Convenience top-level aliases when `len(conditions) == 1`
    column_name: Optional[str] = None
    operator: Optional[CohortOperator] = None
    value: Any = None
    step_signature_sha256: str


class CohortSubjectDetailItem(BaseModel):
    """Individual subject drill-down record within a CONSORT step branch."""

    subject_id: str
    column_name: Optional[str] = None
    raw_value: Optional[str] = None
    column_values: Dict[str, Optional[str]] = Field(default_factory=dict)
    adjudication_decision: Optional[AdjudicationDecision] = None
    adjudication_note: Optional[str] = None


class CohortStepConsortResult(BaseModel):
    """Per-step sequential trunk counts, full-N0 marginal counts, and subject drill-down lists."""

    step_id: str
    step_order: int
    criterion_type: CriterionType
    label: str
    logic: CompositeLogic = "AND"
    conditions: List[CohortAtomicConditionSchema]
    column_name: Optional[str] = None
    operator: Optional[CohortOperator] = None
    value: Any = None
    step_signature_sha256: str

    # Sequential mutually-exclusive CONSORT trunk counts
    n_in: int
    n_out: int
    rule_excluded_count: int
    missing_excluded_count: int
    partial_date_pending_count: int
    partial_date_excluded_count: int
    partial_date_passed_count: int = 0
    conservation_holds: bool = True

    # Independent single-criterion marginal counts over full source table N0
    n0: int
    marginal_hit_count: int
    marginal_pass_count: int
    marginal_rule_excluded_count: int
    marginal_missing_count: int
    marginal_partial_date_count: int

    # Per-branch subject drill-down lists
    rule_excluded_subjects: List[CohortSubjectDetailItem] = Field(default_factory=list)
    missing_subjects: List[CohortSubjectDetailItem] = Field(default_factory=list)
    partial_date_pending_subjects: List[CohortSubjectDetailItem] = Field(default_factory=list)
    partial_date_excluded_subjects: List[CohortSubjectDetailItem] = Field(default_factory=list)
    partial_date_passed_subjects: List[CohortSubjectDetailItem] = Field(default_factory=list)


class CohortConsortSummaryResponse(BaseModel):
    """Complete dual-track CONSORT waterfall evaluation result."""

    dataset_id: str
    dataset_name: str
    project_id: str
    file_id: str
    filename: str
    subject_key: str

    n0: int
    n_final: int
    total_rule_excluded_count: int
    total_missing_excluded_count: int
    total_pending_adjudication_count: int
    total_partial_date_excluded_count: int
    conservation_holds: bool
    confirm_ready: bool
    confirm_blocked_reason: Optional[str] = None

    final_subject_ids: List[str] = Field(default_factory=list)
    steps: List[CohortStepConsortResult] = Field(default_factory=list)
    normalized_criteria: List[CompiledCohortStepSchema] = Field(default_factory=list)
    governance_notice: str = COHORT_GOVERNANCE_NOTICE


class CohortNLParseRequest(BaseModel):
    """Request payload for `POST /api/datasets/{dataset_id}/cohorts/nl-parse`."""

    prompt: str
    project_id: Optional[str] = None
    file_id: Optional[str] = None
    subject_key: Optional[str] = None


class CohortNLParseResponse(BaseModel):
    """Structured criteria parsed deterministically from natural language."""

    dataset_id: str
    project_id: str
    file_id: str
    subject_key: str
    prompt: str
    criteria: List[CompiledCohortStepSchema]
    parser_mode: str = "deterministic_codebook_rule_parser"
    llm_used: bool = False
    degraded_notice: Optional[str] = None


class CohortPreviewRequest(BaseModel):
    """
    Read-only preview request (`POST /api/datasets/{dataset_id}/cohorts/preview`).
    Uses `Any` for `criteria` elements so `CohortCompiler` emits deterministic structured `HTTP 422` codes.
    """

    project_id: Optional[str] = None
    file_id: Optional[str] = None
    subject_key: Optional[str] = None
    criteria: Any = Field(default_factory=list)
    adjudications: Optional[List[Dict[str, Any]]] = None


class CohortDraftCreateRequest(BaseModel):
    """Create a persistent `CohortDraft`."""

    project_id: Optional[str] = None
    file_id: Optional[str] = None
    subject_key: Optional[str] = None
    name: str
    description: Optional[str] = None
    nl_prompt: Optional[str] = None
    criteria: Any = Field(default_factory=list)


class CohortDraftUpdateRequest(BaseModel):
    """Partial update of a `CohortDraft` (step edits auto-invalidate affected date adjudications)."""

    project_id: Optional[str] = None
    file_id: Optional[str] = None
    subject_key: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    nl_prompt: Optional[str] = None
    criteria: Optional[Any] = None


class CohortDateAdjudicationItemInput(BaseModel):
    """Single subject-step manual partial-date adjudication input."""

    step_id: Any
    subject_id: Any
    raw_date_value: Optional[Any] = None
    column_name: Optional[Any] = None
    decision: Any
    note: Optional[str] = None


class CohortDateAdjudicationUpdateRequest(BaseModel):
    """
    Upsert manual partial-date adjudications (`PUT /api/cohorts/drafts/{draft_id}/adjudications`).
    Supports either `items: [...]` batch form or single-item fields directly on the body.
    """

    project_id: Optional[str] = None
    items: Optional[List[CohortDateAdjudicationItemInput]] = None
    # Optional single-item convenience fields
    step_id: Optional[Any] = None
    subject_id: Optional[Any] = None
    raw_date_value: Optional[Any] = None
    column_name: Optional[Any] = None
    decision: Optional[Any] = None
    note: Optional[str] = None


class CohortDateAdjudicationResponse(BaseModel):
    """Persisted manual date adjudication record with live active/stale status."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    draft_id: str
    project_id: str
    step_id: str
    step_signature_sha256: str
    subject_id: str
    column_name: str
    raw_date_value: str
    decision: AdjudicationDecision
    note: Optional[str] = None
    is_active: bool = True
    adjudicated_at: datetime
    updated_at: datetime


class CohortDraftSummaryResponse(BaseModel):
    """Compact summary item for `GET /api/datasets/{dataset_id}/cohorts/drafts`."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    dataset_id: str
    file_id: str
    name: str
    description: Optional[str] = None
    subject_key: str
    step_count: int
    status: str
    confirmed_dataset_id: Optional[str] = None
    confirmed_script_id: Optional[str] = None
    confirmed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CohortDraftDetailResponse(BaseModel):
    """Full `CohortDraft` detail with live dual-track CONSORT waterfall and adjudications."""

    id: str
    project_id: str
    dataset_id: str
    file_id: str
    name: str
    description: Optional[str] = None
    subject_key: str
    nl_prompt: Optional[str] = None
    criteria: List[CompiledCohortStepSchema]
    status: str
    confirmed_dataset_id: Optional[str] = None
    confirmed_script_id: Optional[str] = None
    confirmed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    adjudications: List[CohortDateAdjudicationResponse] = Field(default_factory=list)
    consort: CohortConsortSummaryResponse


class CohortDraftStepDiffItem(BaseModel):
    """Step-level alignment entry in `Draft v1 ↔ Draft v2` comparison."""

    step_index: int
    v1_step: Optional[CohortStepConsortResult] = None
    v2_step: Optional[CohortStepConsortResult] = None
    delta_n_out: Optional[int] = None
    delta_rule_excluded: Optional[int] = None
    delta_missing_excluded: Optional[int] = None
    delta_partial_pending: Optional[int] = None
    delta_partial_excluded: Optional[int] = None
    signature_changed: bool = False


class CohortDraftCompareResponse(BaseModel):
    """Side-by-side comparison between two same-dataset cohort drafts (`v1` -> `v2`)."""

    project_id: str
    dataset_id: str
    file_id: str
    subject_key: str
    n0: int

    v1_draft: CohortDraftSummaryResponse
    v2_draft: CohortDraftSummaryResponse
    v1_consort: CohortConsortSummaryResponse
    v2_consort: CohortConsortSummaryResponse

    delta_final_count: int
    delta_pending_count: int
    delta_rule_excluded_count: int
    delta_missing_excluded_count: int
    delta_partial_date_excluded_count: int

    added_subject_ids: List[str] = Field(default_factory=list)
    removed_subject_ids: List[str] = Field(default_factory=list)
    common_subject_ids: List[str] = Field(default_factory=list)
    step_diffs: List[CohortDraftStepDiffItem] = Field(default_factory=list)


class CohortConfirmRequest(BaseModel):
    """Request payload for `POST /api/cohorts/drafts/{draft_id}/confirm`."""

    project_id: Optional[str] = None
    output_dataset_name: Optional[str] = None
    script_name: Optional[str] = None
    script_display_name: Optional[str] = None
    description: Optional[str] = None


class CohortConfirmResponse(BaseModel):
    """Materialized `DERIVED` dataset, reproducible `.py` script, and updated draft."""

    draft: CohortDraftDetailResponse
    derived_dataset: DatasetResponse
    script: ScriptResponse
    lineage_relationship: str = "DERIVED_FROM"
    reproducible_python_code: str
