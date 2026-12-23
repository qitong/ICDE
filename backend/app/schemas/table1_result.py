"""Versioned, aggregate-only F08-R1 Table 1 request and result contract."""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


Table1Status = Literal[
    "ok", "suppressed", "not_estimable", "not_estimable_sparse_table",
    "not_estimable_single_arm", "deferred_multiarm", "deferred_multicategory_smd",
    "not_requested",
]
Table1Method = Literal["welch_t", "mann_whitney_u", "fisher_2x2", "pearson_chi2"]


class Table1VariableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column_name: str
    show_smd: Optional[bool] = None  # None resolves from the explicit study design.
    positive_level: Optional[str] = None
    p_enabled: bool = False
    p_method: Optional[Table1Method] = None
    method_confirmed: bool = False

    @model_validator(mode="after")
    def require_explicit_method(self):
        if self.method_confirmed and (not self.p_enabled or self.p_method is None):
            raise ValueError("METHOD_CONFIRMATION_REQUIRES_ENABLED_P_AND_METHOD")
        return self


class Table1Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    dataset_id: str
    file_id: str
    study_design: Literal["RCT", "RWS"]
    group_column: str
    variables: List[Table1VariableRequest] = Field(min_length=1, max_length=30)


class Table1Group(BaseModel):
    value: str
    label: Optional[str] = None
    n: int


class Table1Category(BaseModel):
    value: str
    label: Optional[str] = None
    n: int
    percent: float


class Table1Statistic(BaseModel):
    group_value: Optional[str] = None
    n: int
    valid_n: int
    missing_n: int
    missing_percent: float
    mean: Optional[float] = None
    sd: Optional[float] = None
    median: Optional[float] = None
    q1: Optional[float] = None
    q3: Optional[float] = None
    categories: Optional[List[Table1Category]] = None


class Table1Metric(BaseModel):
    metric_id: str
    value: Optional[float] = None
    status: Table1Status
    reason: Optional[str] = None
    method: Optional[str] = None
    valid_n: Dict[str, int]
    positive_level: Optional[str] = None


class Table1Variable(BaseModel):
    column_name: str
    label: Optional[str] = None
    unit: Optional[str] = None
    data_type: str
    statistics: List[Table1Statistic]
    available_p_methods: List[Table1Method]
    expected_counts: Optional[List[List[float]]] = None
    smd: Table1Metric
    p: Table1Metric


class Table1Source(BaseModel):
    project_id: str
    dataset_id: str
    file_id: str
    raw_sha256: str
    codebook_revision: str
    analysis_set_digest: str


class Table1Configuration(BaseModel):
    study_design: Literal["RCT", "RWS"]
    group_column: str
    group_order: List[str]
    missing_policy: str = "codebook-v1"
    display_policy: str
    confirmed_methods: Dict[str, str]
    variable_options: List[Table1VariableRequest]


class Table1ResultV1(BaseModel):
    schema_version: Literal["icde.analysis-result.v1"] = "icde.analysis-result.v1"
    kind: Literal["table1"] = "table1"
    method_spec_version: Literal["f08-r1-candidate"] = "f08-r1-candidate"
    result_id: str
    source: Table1Source
    configuration: Table1Configuration
    subject_key: str
    total_n: int
    groups: List[Table1Group]
    variables: List[Table1Variable]
    metrics: List[Table1Metric]
    engine: Dict[str, str]
    governance_notice: str
