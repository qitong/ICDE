"""Count-only, one-lock-version subject key coverage preview contract (PIS-C27)."""

from pydantic import BaseModel, ConfigDict, Field


class CoverageTableSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str
    file_id: str
    key_column: str


class SubjectCoverageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    study_name: str
    version_name: str
    anchor: CoverageTableSelection
    tables: list[CoverageTableSelection] = Field(min_length=1, max_length=5)


class CoverageAnchorCounts(BaseModel):
    dataset_id: str
    dataset_name: str
    file_id: str
    file_name: str
    key_column: str
    is_stale: bool
    row_count: int
    unique_key_count: int
    empty_key_row_count: int
    duplicate_extra_row_count: int


class CoverageTableCounts(CoverageAnchorCounts):
    matched_count: int
    anchor_missing_count: int
    table_only_count: int
    coverage_numerator: int
    coverage_denominator: int


class SubjectCoverageResponse(BaseModel):
    project_id: str
    study_name: str
    version_name: str
    read_only: bool = True
    anchor: CoverageAnchorCounts
    tables: list[CoverageTableCounts]
    common_coverage_count: int
    common_coverage_denominator: int
