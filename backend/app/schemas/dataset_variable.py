"""Pydantic schemas and closed clinical enums for Dataset Variable Codebook (S2 / ICDE#17)."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field

VariableDataType = Literal[
    "numeric",
    "categorical",
    "ordinal",
    "date",
    "text",
    "identifier",
]

ClinicalRole = Literal[
    "primary_key",
    "treatment_arm",
    "baseline_covariate",
    "endpoint",
    "censoring",
    "visit_time",
    "general",
]

VALID_DATA_TYPES: Tuple[str, ...] = (
    "numeric",
    "categorical",
    "ordinal",
    "date",
    "text",
    "identifier",
)

VALID_CLINICAL_ROLES: Tuple[str, ...] = (
    "primary_key",
    "treatment_arm",
    "baseline_covariate",
    "endpoint",
    "censoring",
    "visit_time",
    "general",
)

CLINICAL_GOVERNANCE_NOTICE = (
    "仅展示客观非空/缺失计数、经验分位与频数分布（不做假设检验或缺失插补）；"
    "RAW 源文件保持 0o444 只读不变；汇总频数与极值不构成真实患者数据脱敏保证（当前仅限 SYN-* 合成数据）。"
)


class NumericQuantiles(BaseModel):
    min: float
    p25: float
    median: float
    p75: float
    max: float


class CategoryFrequency(BaseModel):
    value: str
    label: Optional[str] = None
    count: int
    rate: float
    total_rate: float


class DatasetVariableProfileResponse(BaseModel):
    id: str
    dataset_id: str
    file_id: str
    column_name: str
    column_order: int
    inferred_data_type: str
    effective_data_type: str
    is_type_overridden: bool
    label: Optional[str] = None
    unit: Optional[str] = None
    clinical_role: str = "general"
    value_labels: Optional[Dict[str, str]] = None
    missing_codes: List[str] = Field(default_factory=list)
    description: Optional[str] = None

    # Deterministic single-pass completeness & distribution profile
    total_count: int
    non_null_count: int
    missing_count: int
    null_missing_count: int
    sentinel_missing_count: int
    missing_rate: float
    unique_count: int
    unparseable_count: int = 0
    quantiles: Optional[NumericQuantiles] = None
    frequencies: Optional[List[CategoryFrequency]] = None
    other_count: int = 0


class TabularFileOption(BaseModel):
    id: str
    file_name: str
    original_name: str
    file_type: str
    row_count: Optional[int] = None
    column_count: Optional[int] = None


class DatasetVariablesListResponse(BaseModel):
    dataset_id: str
    dataset_name: str
    project_id: str
    file_id: str
    filename: str
    row_count: int
    column_count: int
    patient_id_column: Optional[str] = None
    available_files: List[TabularFileOption] = Field(default_factory=list)
    governance_notice: str = CLINICAL_GOVERNANCE_NOTICE
    variables: List[DatasetVariableProfileResponse]


class DatasetVariableUpdateItem(BaseModel):
    """
    Single column partial update entry.
    Uses `Any` on validated fields so `CodebookService` can run unified all-or-nothing
    atomic batch validation and return structured `HTTP 422` error codes (`UNKNOWN_COLUMNS`,
    `INVALID_DATA_TYPE`, `INVALID_CLINICAL_ROLE`, `INVALID_MISSING_CODES`, etc.).
    """

    column_name: Any
    effective_data_type: Optional[Any] = None
    label: Optional[Any] = None
    unit: Optional[Any] = None
    clinical_role: Optional[Any] = None
    value_labels: Optional[Any] = None
    missing_codes: Optional[Any] = None
    description: Optional[Any] = None


class DatasetVariableBatchUpdateRequest(BaseModel):
    variables: List[DatasetVariableUpdateItem] = Field(default_factory=list)


class DatasetVariableResetRequest(BaseModel):
    column_names: Optional[List[str]] = None
    reset_type_only: bool = False
