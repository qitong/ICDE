"""Pydantic schemas for CDISC USDM v4.0 read-only digital protocol parsing and structural diff (`PIS-C30` / `qitong/ICDE#58`)."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

UsdmDiffStatus = Literal["added", "removed", "modified", "unchanged"]
UsdmSectionName = Literal[
    "arms",
    "epochs",
    "encounters",
    "eligibility_criteria",
    "endpoints",
    "estimands",
]
UsdmEligibilityCategory = Literal["inclusion", "exclusion", "other"]


class UsdmStudyMetadata(BaseModel):
    """Top-level USDM v4.0 study and version metadata."""

    model_config = ConfigDict(extra="forbid")

    usdm_version: str
    study_id: Optional[str] = None
    study_name: str
    study_label: Optional[str] = None
    study_description: Optional[str] = None
    version_identifier: Optional[str] = None
    rationale: Optional[str] = None
    system_name: Optional[str] = None
    system_version: Optional[str] = None
    study_design_count: int = Field(..., ge=1)


class UsdmArmItem(BaseModel):
    """Normalized Study Arm extracted from `studyDesigns[].arms[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    arm_type: Optional[str] = None
    data_origin_type: Optional[str] = None
    design_name: Optional[str] = None


class UsdmEpochItem(BaseModel):
    """Normalized Study Epoch extracted from `studyDesigns[].epochs[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    epoch_type: Optional[str] = None
    sequence_order: Optional[int] = None
    design_name: Optional[str] = None


class UsdmEncounterItem(BaseModel):
    """Normalized Study Encounter / Visit & SoA entry extracted from `encounters[]`, `scheduleTimelines[]`, `timings[]`, and `activities[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    encounter_type: Optional[str] = None
    epoch_name: Optional[str] = None
    timing_value: Optional[str] = None
    window_before: Optional[str] = None
    window_after: Optional[str] = None
    window_label: Optional[str] = None
    activities: List[str] = Field(default_factory=list)
    design_name: Optional[str] = None


class UsdmEligibilityCriterionItem(BaseModel):
    """Normalized Inclusion/Exclusion Criterion extracted from `eligibilityCriteria[]` and/or `eligibilityCriterionItems[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    category: UsdmEligibilityCategory = "other"
    category_label: Optional[str] = None
    text: str
    design_name: Optional[str] = None


class UsdmEndpointItem(BaseModel):
    """Normalized Study Endpoint extracted from `objectives[].endpoints[]` or `endpoints[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    purpose: Optional[str] = None
    level: Optional[str] = None
    objective_name: Optional[str] = None
    design_name: Optional[str] = None


class UsdmIntercurrentEventItem(BaseModel):
    """Normalized ICH E9(R1) Intercurrent Event entry inside a USDM Estimand."""

    model_config = ConfigDict(extra="forbid")

    id: Optional[str] = None
    name: str
    text: Optional[str] = None
    strategy: Optional[str] = None


class UsdmEstimandItem(BaseModel):
    """Normalized ICH E9(R1) Estimand extracted from `studyDesigns[].estimands[]`."""

    model_config = ConfigDict(extra="forbid")

    key: str
    id: Optional[str] = None
    identifier: Optional[str] = None
    name: str
    label: Optional[str] = None
    description: Optional[str] = None
    population_summary: Optional[str] = None
    treatment: Optional[str] = None
    variable_of_interest: Optional[str] = None
    summary_measure: Optional[str] = None
    intercurrent_events: List[UsdmIntercurrentEventItem] = Field(default_factory=list)
    design_name: Optional[str] = None


class UsdmProtocolStructureResponse(BaseModel):
    """Read-only structured CDISC USDM v4.0 protocol representation for `UsdmProtocolView`."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["icde.usdm.v1"] = "icde.usdm.v1"
    reference_id: str
    project_id: str
    filename: str
    sha256: str
    file_size: int = Field(..., ge=0)
    usdm_version: str
    study: UsdmStudyMetadata
    arms: List[UsdmArmItem] = Field(default_factory=list)
    epochs: List[UsdmEpochItem] = Field(default_factory=list)
    encounters: List[UsdmEncounterItem] = Field(default_factory=list)
    eligibility_criteria: List[UsdmEligibilityCriterionItem] = Field(default_factory=list)
    endpoints: List[UsdmEndpointItem] = Field(default_factory=list)
    estimands: List[UsdmEstimandItem] = Field(default_factory=list)
    missing_optional_sections: List[UsdmSectionName] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    read_only_notice: str


class UsdmFieldChange(BaseModel):
    """Single field-level delta between base and target USDM entities."""

    model_config = ConfigDict(extra="forbid")

    field: str
    path: str
    base_value: Optional[Any] = None
    target_value: Optional[Any] = None


class UsdmDiffItem(BaseModel):
    """Entity-level structural comparison outcome within a USDM section."""

    model_config = ConfigDict(extra="forbid")

    section: UsdmSectionName
    key: str
    display_name: str
    status: UsdmDiffStatus
    base_item: Optional[Dict[str, Any]] = None
    target_item: Optional[Dict[str, Any]] = None
    field_changes: List[UsdmFieldChange] = Field(default_factory=list)


class UsdmSectionDiffSummary(BaseModel):
    """Per-section structural diff counts and ordered entity diffs."""

    model_config = ConfigDict(extra="forbid")

    section: UsdmSectionName
    added: int = Field(..., ge=0)
    removed: int = Field(..., ge=0)
    modified: int = Field(..., ge=0)
    unchanged: int = Field(..., ge=0)
    total: int = Field(..., ge=0)
    items: List[UsdmDiffItem] = Field(default_factory=list)


class UsdmDiffCounts(BaseModel):
    """Aggregate entity diff counts across all six structured USDM sections."""

    model_config = ConfigDict(extra="forbid")

    added: int = Field(..., ge=0)
    removed: int = Field(..., ge=0)
    modified: int = Field(..., ge=0)
    unchanged: int = Field(..., ge=0)


class UsdmProtocolDiffResponse(BaseModel):
    """Read-only dual-version CDISC USDM v4.0 field-level structural diff response."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["icde.usdm_diff.v1"] = "icde.usdm_diff.v1"
    project_id: str
    base_reference_id: str
    base_filename: str
    base_sha256: str
    base_usdm_version: str
    target_reference_id: str
    target_filename: str
    target_sha256: str
    target_usdm_version: str
    counts: UsdmDiffCounts
    sections: Dict[UsdmSectionName, UsdmSectionDiffSummary]
    warnings: List[str] = Field(default_factory=list)
    read_only_notice: str
