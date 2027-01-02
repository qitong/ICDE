from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional, List, Any, Dict, Literal, Union
from datetime import datetime


class DatasetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: Optional[str] = None
    parent_dataset_id: Optional[str] = None
    crf_version: Optional[str] = Field(default=None, max_length=50)
    patient_id_column: Optional[str] = Field(default=None, max_length=100)
    project_id: Optional[str] = None
    study_name: Optional[str] = Field(default=None, max_length=255)
    version_name: Optional[str] = Field(default=None, max_length=100)
    ephemeral_upload_shell: bool = Field(default=False, exclude=True)

    @field_validator("name")
    @classmethod
    def validate_non_blank_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("EMPTY_DATASET_NAME: Dataset name must not be empty or whitespace-only")
        return cleaned

    @field_validator("description", "crf_version", "study_name", "version_name")
    @classmethod
    def normalize_optional_catalog_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @field_validator("patient_id_column")
    @classmethod
    def validate_single_column_pk(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        for delim in (",", "+", ";"):
            if delim in cleaned:
                parts = [p.strip() for p in cleaned.split(delim) if p.strip()]
                if delim == "," or len(parts) >= 2:
                    raise ValueError(
                        "COMPOSITE_PRIMARY_KEY_UNSUPPORTED: patient_id_column must specify a single primary-key column"
                    )
        return cleaned


class DatasetUpdate(BaseModel):
    """Partial clinical catalog metadata update contract (`PATCH /api/datasets/{dataset_id}`)."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    description: Optional[str] = None
    study_name: Optional[str] = None
    version_name: Optional[str] = None
    crf_version: Optional[str] = None
    patient_id_column: Optional[str] = None
    project_id: Optional[str] = Field(default=None, exclude=True)


class ColumnInfo(BaseModel):
    name: str
    label: Optional[str] = None
    data_type: str  # numeric, categorical, date, text
    non_null_count: int
    unique_count: int
    sample_values: List[str]
    key_sequence: Optional[int] = None


class DatasetFileResponse(BaseModel):
    id: str
    file_name: str
    original_name: str
    file_type: str
    file_size: int
    row_count: Optional[int] = None
    column_count: Optional[int] = None
    column_labels: Dict[str, Optional[str]] = Field(default_factory=dict)
    parse_status: str
    parse_error: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class DatasetResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    type: Optional[str] = "RAW"
    file_count: int
    total_size: int
    row_count: Optional[int] = None
    column_count: Optional[int] = None
    column_labels: Dict[str, Optional[str]] = Field(default_factory=dict)
    parse_status: Optional[str] = None
    parse_error: Optional[str] = None
    files: List[DatasetFileResponse] = []
    parent_dataset_id: Optional[str] = None
    source_dataset_id: Optional[str] = None
    script_id: Optional[str] = None
    crf_version: Optional[str] = None
    patient_id_column: Optional[str] = None
    is_stale: bool = False
    stale_reason: Optional[str] = None
    is_manual: bool = False
    project_id: Optional[str] = None
    study_name: Optional[str] = None
    version_name: Optional[str] = None
    upload_cleanup_token: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

    @classmethod
    def from_orm_with_type(cls, obj):
        """Convert ORM model to response, handling enum type."""
        data = {
            "id": obj.id,
            "name": obj.name,
            "description": obj.description,
            "type": obj.type.value if obj.type else "RAW",
            "file_count": obj.file_count,
            "total_size": obj.total_size,
            "row_count": obj.row_count,
            "column_count": obj.column_count,
            "column_labels": getattr(obj, "column_labels", None) or {},
            "parse_status": getattr(obj, "parse_status", None),
            "parse_error": getattr(obj, "parse_error", None),
            "files": obj.files,
            "parent_dataset_id": obj.parent_dataset_id,
            "source_dataset_id": obj.source_dataset_id,
            "script_id": obj.script_id,
            "crf_version": obj.crf_version,
            "patient_id_column": obj.patient_id_column,
            "is_stale": obj.is_stale,
            "stale_reason": obj.stale_reason,
            "is_manual": obj.is_manual,
            "project_id": obj.project_id,
            "study_name": obj.study_name,
            "version_name": obj.version_name,
            "upload_cleanup_token": getattr(obj, "upload_cleanup_token", None),
            "created_at": obj.created_at,
            "updated_at": obj.updated_at,
        }
        return cls(**data)


class DatasetListResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    file_count: int
    total_size: int
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class DatasetJSONSourceSystem(BaseModel):
    name: str
    version: str


class DatasetJSONMetadata(BaseModel):
    datasetJSONVersion: str
    itemGroupOID: str
    records: int
    name: str
    label: str
    studyOID: Optional[str] = None
    sourceSystem: Optional[DatasetJSONSourceSystem] = None


class FilePreview(BaseModel):
    dataset_id: Optional[str] = None
    file_id: str
    file_name: str
    file_type: Optional[str] = None
    parse_status: str = "parsed"
    parse_error: Optional[str] = None
    row_count: int
    total_rows: int = 0
    column_count: int
    total_columns: int = 0
    offset: int = 0
    limit: int = 50
    has_more: bool = False
    columns: List[ColumnInfo]
    all_columns: List[ColumnInfo] = Field(default_factory=list)
    metadata_only: bool = False
    dataset_json_metadata: Optional[DatasetJSONMetadata] = None
    column_labels: Dict[str, Optional[str]] = Field(default_factory=dict)
    rows: List[dict[str, Any]] = Field(default_factory=list)
    sample_rows: List[dict[str, Any]] = Field(default_factory=list)


class SetRelationshipRequest(BaseModel):
    """Request schema for setting, rebinding, or unbinding dataset lineage relationships."""
    relationship_type: Literal["none", "version", "derived"]
    parent_dataset_id: Optional[str] = None      # Upstream dataset ID for version relationship (legacy/alias)
    source_dataset_id: Optional[str] = None      # Upstream dataset ID for derived or version relationship
    script_id: Optional[str] = None              # Optional same-project script ID for derived relationship
    version_name: Optional[str] = None           # Version label (e.g., v2.1)
    is_manual: bool = False                      # Whether manually created (自建)
    description: Optional[str] = None            # Additional description
    project_id: Optional[str] = None             # Explicit project scope guard


class AssignProjectRequest(BaseModel):
    """Explicit manual assignment of a legacy unassigned (`project_id IS NULL`) asset."""
    project_id: str = Field(..., min_length=1, max_length=36)
    explicit_linked_dataset_ids: Optional[List[str]] = None


class CellChangeItem(BaseModel):
    """Single modified cell between two single-column-PK dataset versions."""
    subject_id: str
    column: str
    column_label: Optional[str] = None
    old_value: Any = None
    new_value: Any = None


class DatasetDiffRequest(BaseModel):
    """Optional JSON body for `POST /api/datasets/{dataset_id}/diff`."""
    project_id: Optional[str] = None
    base_dataset_id: Optional[str] = None
    key_column: Optional[Union[str, List[str]]] = None
    key_columns: Optional[List[str]] = None
    limit: int = Field(500, ge=1, le=5000)
    offset: int = Field(0, ge=0)
    column: Optional[str] = None
    column_filter: Optional[str] = None
    search: Optional[str] = None


class DatasetDiffResponse(BaseModel):
    """Rich vectorized version diff payload (`PIS-F05` v1)."""
    project_id: str
    old_dataset_id: str
    old_dataset_name: str
    old_version_name: Optional[str] = None
    new_dataset_id: str
    new_dataset_name: str
    new_version_name: Optional[str] = None
    key_column: str
    key_column_label: Optional[str] = None
    key_columns: Optional[List[str]] = None
    old_row_count: int
    new_row_count: int
    old_column_count: int
    new_column_count: int
    added_subjects: int
    removed_subjects: int
    modified_subjects: int
    unchanged_subjects: int
    added_columns: List[str] = []
    removed_columns: List[str] = []
    common_columns: List[str] = []
    column_labels: Dict[str, Optional[str]] = {}
    per_column_change_counts: Dict[str, int] = {}
    added_subject_ids: List[str] = []
    removed_subject_ids: List[str] = []
    modified_subject_ids: List[str] = []
    subject_ids_truncated: bool = False
    cell_changes: List[CellChangeItem] = []
    total_cell_changes: int
    filtered_cell_changes: int
    returned_cell_changes: int
    truncated: bool
    offset: int
    limit: int
    elapsed_ms: float


class ReDeriveDatasetRequest(BaseModel):
    """Request schema for `POST /api/datasets/{dataset_id}/re-derive`."""
    project_id: Optional[str] = None
    source_dataset_id: Optional[str] = None
    cascade_upstream: bool = False
