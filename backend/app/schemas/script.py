"""
Pydantic schemas for Script API and immutable content-addressed ScriptRevision endpoints (`qitong/ICDE#18`).
"""
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..models.script import compute_code_sha256


# ============ Parameter Schema Types ============

class ParameterProperty(BaseModel):
    """Schema for a single parameter property."""
    type: str  # DataFrame, string, int, float, list, dict, etc.
    description: str
    enum: Optional[List[str]] = None  # For categorical parameters
    default: Optional[Any] = None
    items: Optional[Dict[str, Any]] = None  # For array types


class ParametersSchema(BaseModel):
    """JSON Schema format for function parameters (OpenAI-compatible)."""
    type: str = "object"
    properties: Dict[str, ParameterProperty]
    required: List[str] = []


class ReturnsSchema(BaseModel):
    """Schema for function return value."""
    type: str  # DataFrame, dict, list, int, float, string, etc.
    description: str
    properties: Optional[Dict[str, Any]] = None  # For dict/object return types


class FunctionDefinition(BaseModel):
    """Definition of a function provided by the script."""
    name: str
    description: str
    is_main: bool = False  # Whether this is the main entry point


class ExampleCall(BaseModel):
    """Example of how to call the script."""
    input: str  # e.g., "count_patients(adsl_df, population='safety')"
    output: str  # e.g., "{'total': 95, 'by_arm': {'Treatment A': 38, ...}}"
    description: Optional[str] = None


# ============ Script CRUD Schemas ============

class ScriptCreate(BaseModel):
    """Schema for creating a new script."""
    name: str = Field(..., min_length=1, max_length=100)
    display_name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1)
    code: str = Field(..., min_length=1)
    project_id: Optional[str] = None
    keywords: Optional[List[str]] = None
    language: str = Field(default="python", max_length=20)
    input_requirements: Optional[str] = None
    output_description: Optional[str] = None
    created_by: str = Field(default="user", max_length=50)
    created_from_prompt: Optional[str] = None
    # New structured metadata
    parameters_schema: Optional[ParametersSchema] = None
    returns_schema: Optional[ReturnsSchema] = None
    functions: Optional[List[FunctionDefinition]] = None
    use_cases: Optional[List[str]] = None
    example_calls: Optional[List[ExampleCall]] = None


class ScriptUpdate(BaseModel):
    """Schema for updating a script."""
    display_name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = Field(None, min_length=1)
    code: Optional[str] = Field(None, min_length=1)
    keywords: Optional[List[str]] = None
    input_requirements: Optional[str] = None
    output_description: Optional[str] = None
    # New structured metadata
    parameters_schema: Optional[ParametersSchema] = None
    returns_schema: Optional[ReturnsSchema] = None
    functions: Optional[List[FunctionDefinition]] = None
    use_cases: Optional[List[str]] = None
    example_calls: Optional[List[ExampleCall]] = None


class ScriptResponse(BaseModel):
    """Schema for script response."""
    id: str
    project_id: Optional[str] = None
    name: str
    display_name: str
    description: str
    code: str
    keywords: Optional[List[str]] = None
    language: str
    input_requirements: Optional[str] = None
    output_description: Optional[str] = None
    # New structured metadata
    parameters_schema: Optional[ParametersSchema] = None
    returns_schema: Optional[ReturnsSchema] = None
    functions: Optional[List[FunctionDefinition]] = None
    use_cases: Optional[List[str]] = None
    example_calls: Optional[List[ExampleCall]] = None
    # Origin and stats
    created_by: str
    created_from_prompt: Optional[str] = None
    usage_count: int
    last_used_at: Optional[datetime] = None
    version: int
    current_revision_number: int = 1
    code_sha256: str = ""
    parent_script_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_orm(cls, script):
        """Convert ORM model to response schema."""
        import json

        def parse_json_field(field_value):
            if field_value:
                try:
                    return json.loads(field_value)
                except (json.JSONDecodeError, TypeError):
                    return None
            return None

        keywords = parse_json_field(script.keywords)
        parameters_schema = parse_json_field(script.parameters_schema)
        returns_schema = parse_json_field(script.returns_schema)
        functions = parse_json_field(script.functions)
        use_cases = parse_json_field(script.use_cases)
        example_calls = parse_json_field(script.example_calls)

        raw_rev = getattr(script, "current_revision_number", None)
        current_rev = int(raw_rev) if raw_rev is not None and int(raw_rev) >= 1 else 1
        raw_sha = (getattr(script, "code_sha256", None) or "").strip()
        effective_sha = raw_sha if len(raw_sha) == 64 else compute_code_sha256(script.code)

        return cls(
            id=script.id,
            project_id=getattr(script, "project_id", None),
            name=script.name,
            display_name=script.display_name,
            description=script.description,
            code=script.code,
            keywords=keywords,
            language=script.language,
            input_requirements=script.input_requirements,
            output_description=script.output_description,
            parameters_schema=parameters_schema,
            returns_schema=returns_schema,
            functions=functions,
            use_cases=use_cases,
            example_calls=example_calls,
            created_by=script.created_by,
            created_from_prompt=script.created_from_prompt,
            usage_count=script.usage_count,
            last_used_at=script.last_used_at,
            version=script.version,
            current_revision_number=current_rev,
            code_sha256=effective_sha,
            parent_script_id=script.parent_script_id,
            created_at=script.created_at,
            updated_at=script.updated_at,
        )


class DeriveDatasetRequest(BaseModel):
    """Schema for deriving a dataset with a script."""
    script_id: str
    output_name: str = Field(..., min_length=1, max_length=255)
    project_id: Optional[str] = None


class RunScriptRequest(BaseModel):
    """Schema for executing a script directly via `/api/scripts/{id}/run` or `/execute`."""
    source_dataset_id: str
    output_name: str = Field(..., min_length=1, max_length=255)
    project_id: Optional[str] = None


class AssignScriptProjectRequest(BaseModel):
    """Explicit manual assignment of a legacy unassigned (`project_id IS NULL`) script."""
    project_id: str = Field(..., min_length=1, max_length=36)


# ============ Immutable Script Revision, Diff & Rollback Schemas (PIS-F18) ============

ScriptRevisionChangeKind = Literal["initial", "edit", "rollback"]
ScriptDiffLineTag = Literal["equal", "insert", "delete"]
ScriptDiffLineEnding = Literal["lf", "crlf", "cr", "none"]


class LockedDerivedDatasetRef(BaseModel):
    """Same-project derived dataset pinned to a specific historical script revision."""
    dataset_id: str
    dataset_name: str
    lineage_id: str
    locked_at: datetime


class ScriptRevisionSummaryResponse(BaseModel):
    """Metadata summary for a single immutable script revision (excludes raw `code`)."""
    id: str
    script_id: str
    project_id: Optional[str] = None
    revision_number: int = Field(..., ge=1)
    code_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    line_count: int = Field(..., ge=0)
    byte_length: int = Field(..., ge=0)
    change_kind: ScriptRevisionChangeKind
    source_revision_number: Optional[int] = Field(default=None, ge=1)
    is_current: bool = False
    locked_datasets: List[LockedDerivedDatasetRef] = Field(default_factory=list)
    created_at: datetime


class ScriptRevisionDetailResponse(ScriptRevisionSummaryResponse):
    """Local same-project revision snapshot including source `code` for editor preview."""
    code: str


class ScriptDiffLineItem(BaseModel):
    """Single line entry in a deterministic Myers line-level diff."""
    tag: ScriptDiffLineTag
    old_line_no: Optional[int] = Field(default=None, ge=1)
    new_line_no: Optional[int] = Field(default=None, ge=1)
    content: str
    line_ending: ScriptDiffLineEnding = "lf"


class ScriptRevisionDiffResponse(BaseModel):
    """Structured line-by-line diff between two immutable revisions of the same script."""
    script_id: str
    project_id: str
    from_revision: int = Field(..., ge=1)
    to_revision: int = Field(..., ge=1)
    from_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    to_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    added_lines: int = Field(..., ge=0)
    removed_lines: int = Field(..., ge=0)
    unchanged_lines: int = Field(..., ge=0)
    eof_newline_changed: bool = False
    lines: List[ScriptDiffLineItem]


class ScriptRollbackResponse(BaseModel):
    """Result of append-only rollback creating `v_{max+1}` from `target_revision`."""
    script: ScriptResponse
    revision: ScriptRevisionDetailResponse
    revision_number: int = Field(..., ge=1)
    code_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    change_kind: Literal["rollback"] = "rollback"
    source_revision_number: int = Field(..., ge=1)
