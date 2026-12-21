"""Read-only, descriptive single-table baseline preview contract (PIS-C26)."""

from typing import List, Optional

from pydantic import BaseModel, Field


class BaselinePreviewRequest(BaseModel):
    group_column: str
    analysis_columns: List[str] = Field(min_length=1, max_length=30)
    file_id: Optional[str] = None


class BaselineGroup(BaseModel):
    value: str
    label: Optional[str] = None
    n: int


class BaselineCategory(BaseModel):
    value: str
    label: Optional[str] = None
    n: int
    percent: float


class BaselineStatistic(BaseModel):
    group_value: Optional[str] = None  # None means Total
    n: int
    valid_n: int
    missing_n: int
    missing_percent: float
    mean: Optional[float] = None
    sd: Optional[float] = None
    median: Optional[float] = None
    q1: Optional[float] = None
    q3: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None
    categories: Optional[List[BaselineCategory]] = None


class BaselineVariable(BaseModel):
    column_name: str
    label: Optional[str] = None
    unit: Optional[str] = None
    data_type: str
    statistics: List[BaselineStatistic]


class BaselinePreviewResponse(BaseModel):
    dataset_id: str
    project_id: str
    file_id: str
    subject_key: str
    group_column: str
    total_n: int
    groups: List[BaselineGroup]
    variables: List[BaselineVariable]
    governance_notice: str
