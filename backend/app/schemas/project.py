from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .dataset import DatasetResponse
from .script import ScriptResponse


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    # Ignored read-only response field accepted as no-op input for F22 spoof-resistance contract
    is_verified_synthetic_lineage_demo: Optional[bool] = Field(default=None, exclude=True)

    @field_validator("name")
    @classmethod
    def validate_non_blank_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project name must not be empty or whitespace-only")
        return cleaned


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    is_verified_synthetic_lineage_demo: Optional[bool] = Field(default=None, exclude=True)

    @field_validator("name")
    @classmethod
    def validate_optional_non_blank_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Project name must not be empty or whitespace-only")
        return cleaned


class ProjectResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    is_verified_synthetic_lineage_demo: bool = False
    dataset_count: int = 0
    script_count: int = 0
    conversation_count: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SeedSyntheticDemoRequest(BaseModel):
    """Empty request contract for `POST /api/projects/seed-synthetic-demo`; rejects `reset` or unknown fields."""

    model_config = ConfigDict(extra="forbid")


class SeedSyntheticDemoResponse(BaseModel):
    """Idempotent `POST /api/projects/seed-synthetic-demo` response payload."""

    status: Literal["seeded", "already_seeded"]
    synthetic_badge: str = "[SYNTHETIC DEMO]"
    project: ProjectResponse
    raw_datasets: List[str] = Field(default_factory=list)
    derived_datasets: List[str] = Field(default_factory=list)
    scripts: List[str] = Field(default_factory=list)
    locked_paths_count: int = 0


class SeedSyntheticDemoV2Response(BaseModel):
    """Idempotent `POST /api/projects/seed-synthetic-demo-v2` extended fixture + legal F06 response."""

    status: Literal["seeded", "already_seeded"]
    synthetic_badge: str = "[SYNTHETIC DEMO]"
    seed_key: str = "SYN-ONCO-2026-v2"
    project: ProjectResponse
    raw_datasets: List[str] = Field(default_factory=list)
    derived_datasets: List[str] = Field(default_factory=list)
    scripts: List[str] = Field(default_factory=list)
    baseline_dataset_id: str
    baseline_file_id: str
    events_dataset_id: str
    events_file_id: str
    notes_dataset_id: str
    notes_file_id: str
    confirmed_cohort_draft_id: str
    confirmed_cohort_script_id: str
    confirmed_dataset_id: str
    confirmed_file_id: str
    locked_paths_count: int = 0
    v1_adsl_v2_sha256: str


class UnassignedAssetsResponse(BaseModel):
    """Legacy `project_id IS NULL` assets isolated from active project workspaces."""

    dataset_count: int = 0
    script_count: int = 0
    datasets: List[DatasetResponse] = Field(default_factory=list)
    scripts: List[ScriptResponse] = Field(default_factory=list)


class DatasetSummary(BaseModel):
    """Summary of a dataset for the Study > Lock Version > Dataset tree view."""
    id: str
    name: str
    type: str
    file_count: int
    created_at: datetime
    study_name: Optional[str] = None
    version_name: Optional[str] = None
    crf_version: Optional[str] = None
    patient_id_column: Optional[str] = None
    is_stale: bool = False
    stale_reason: Optional[str] = None
    is_manual: bool = False

    model_config = ConfigDict(from_attributes=True)


class StudyVersion(BaseModel):
    """A version within a study."""
    name: str
    datasets: List[DatasetSummary]


class Study(BaseModel):
    """A study containing multiple versions."""
    name: str
    versions: List[StudyVersion]


class ProjectTree(BaseModel):
    """Hierarchical tree structure of a project."""
    project_id: str
    project_name: str
    studies: List[Study]
