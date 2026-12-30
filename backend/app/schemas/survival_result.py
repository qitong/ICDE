"""Versioned, aggregate-only F09-R1 Survival Analysis request and result contract."""

from __future__ import annotations

import math
import sys
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictBool, StrictStr, model_validator


SurvivalStatus = Literal["ok", "not_estimable"]
MedianStatus = Literal["reached", "not_reached"]
CovariateKind = Literal["numeric", "categorical"]

MAX_FINITE_FLOAT64 = sys.float_info.max
MAX_FINITE_FLOAT64_INT = int(sys.float_info.max)


def _validate_strict_nonneg_finite_number(value: Any) -> float:
    """Reject booleans, non-numeric types, non-finite values, and integers > int(sys.float_info.max) before float coercion."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("INVALID_RISK_TABLE_TIME")
    if isinstance(value, int):
        if value < 0 or value > MAX_FINITE_FLOAT64_INT:
            raise ValueError("INVALID_RISK_TABLE_TIME")
        return float(value)
    if not math.isfinite(value) or value < 0.0 or value > MAX_FINITE_FLOAT64:
        raise ValueError("INVALID_RISK_TABLE_TIME")
    return value


NonBlankStr = Annotated[str, Field(strict=True, min_length=1, pattern=r".*\S.*")]
StrictNonNegNumber = Annotated[
    float,
    Field(strict=True, ge=0.0, le=MAX_FINITE_FLOAT64, allow_inf_nan=False),
    BeforeValidator(_validate_strict_nonneg_finite_number),
]


class SurvivalCovariateSpec(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "properties": {"kind": {"const": "categorical"}},
                        "required": ["kind"],
                    },
                    "then": {
                        "properties": {
                            "reference_level": {
                                "type": "string",
                                "minLength": 1,
                                "pattern": r".*\S.*",
                            }
                        },
                        "required": ["reference_level"],
                    },
                },
                {
                    "if": {
                        "properties": {"kind": {"const": "numeric"}},
                        "required": ["kind"],
                    },
                    "then": {
                        "properties": {"reference_level": {"type": "null"}},
                    },
                },
            ]
        },
    )

    column_name: NonBlankStr
    kind: CovariateKind
    reference_level: Optional[NonBlankStr] = None

    @model_validator(mode="after")
    def validate_covariate_spec(self) -> "SurvivalCovariateSpec":
        col = self.column_name.strip()
        if not col:
            raise ValueError("COVARIATE_COLUMN_REQUIRED")
        self.column_name = col
        if self.kind == "categorical":
            if self.reference_level is None or not self.reference_level.strip():
                raise ValueError("COVARIATE_REFERENCE_LEVEL_REQUIRED")
            self.reference_level = self.reference_level.strip()
        elif self.reference_level is not None:
            raise ValueError("NUMERIC_COVARIATE_FORBIDS_REFERENCE_LEVEL")
        return self


class SurvivalRequestV1(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "x-runtime-invariants": [
                "reference_arm != comparison_arm (after trimming; and not numerically equivalent on numeric/Parquet/XPT columns)",
                "event_code != censor_code (after trimming; and not numerically equivalent on numeric/Parquet/XPT columns)",
                "subject_id_column, arm_column, time_column, status_column, and all covariates[].column_name must be pairwise distinct",
            ]
        },
    )

    project_id: NonBlankStr
    dataset_id: NonBlankStr
    file_id: NonBlankStr
    cohort_draft_id: Optional[StrictStr] = None

    analysis_population: NonBlankStr
    endpoint_name: NonBlankStr
    time_origin: NonBlankStr
    time_unit: NonBlankStr
    observation_cutoff: NonBlankStr

    subject_id_column: NonBlankStr
    arm_column: NonBlankStr
    reference_arm: NonBlankStr
    comparison_arm: NonBlankStr
    time_column: NonBlankStr
    status_column: NonBlankStr
    event_code: NonBlankStr
    censor_code: NonBlankStr
    zero_time_valid: StrictBool = False

    covariates: List[SurvivalCovariateSpec] = Field(default_factory=list, max_length=20)
    risk_table_times: Optional[List[StrictNonNegNumber]] = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_sap_contract(self) -> "SurvivalRequestV1":
        required_text_fields = (
            "project_id",
            "dataset_id",
            "file_id",
            "analysis_population",
            "endpoint_name",
            "time_origin",
            "time_unit",
            "observation_cutoff",
            "subject_id_column",
            "arm_column",
            "reference_arm",
            "comparison_arm",
            "time_column",
            "status_column",
            "event_code",
            "censor_code",
        )
        for field_name in required_text_fields:
            raw = getattr(self, field_name)
            cleaned = raw.strip()
            if not cleaned:
                raise ValueError(f"SAP_FIELD_REQUIRED:{field_name}")
            setattr(self, field_name, cleaned)

        if self.cohort_draft_id is not None:
            cleaned_cohort = self.cohort_draft_id.strip()
            self.cohort_draft_id = cleaned_cohort if cleaned_cohort else None

        if self.reference_arm == self.comparison_arm:
            raise ValueError("IDENTICAL_ARMS")
        if self.event_code == self.censor_code:
            raise ValueError("IDENTICAL_STATUS_CODES")

        core_cols = [
            self.subject_id_column,
            self.arm_column,
            self.time_column,
            self.status_column,
        ]
        if len(set(core_cols)) != len(core_cols):
            raise ValueError("OVERLAPPING_CORE_COLUMNS")

        cov_cols = [cov.column_name for cov in self.covariates]
        if len(set(cov_cols)) != len(cov_cols):
            raise ValueError("DUPLICATE_COVARIATE_COLUMN")
        if any(col in core_cols for col in cov_cols):
            raise ValueError("COVARIATE_OVERLAPS_CORE_COLUMN")

        if self.risk_table_times is not None:
            if len(self.risk_table_times) == 0:
                raise ValueError("EMPTY_RISK_TABLE_TIMES")
            for t_val in self.risk_table_times:
                if not isinstance(t_val, (int, float)) or isinstance(t_val, bool):
                    raise ValueError("INVALID_RISK_TABLE_TIME")
                fv = float(t_val)
                if not math.isfinite(fv) or fv < 0.0:
                    raise ValueError("INVALID_RISK_TABLE_TIME")

        return self


class SurvivalSource(BaseModel):
    project_id: str
    dataset_id: str
    file_id: str
    raw_sha256: str
    codebook_revision: str
    cohort_id: Optional[str] = None
    analysis_set_digest: str
    endpoint_config_digest: str
    model_set_digest: Optional[str] = None


class SurvivalConfiguration(BaseModel):
    analysis_population: str
    endpoint_name: str
    time_origin: str
    time_unit: str
    observation_cutoff: str
    subject_id_column: str
    arm_column: str
    reference_arm: str
    comparison_arm: str
    time_column: str
    status_column: str
    event_code: str
    censor_code: str
    zero_time_valid: bool
    covariates: List[SurvivalCovariateSpec]
    risk_table_times: List[float]
    missing_policy: str = "codebook-v1"
    km_ci_method: Literal["greenwood_log_log_95"] = "greenwood_log_log_95"
    median_plateau_rule: Literal["midpoint"] = "midpoint"
    logrank_method: Literal["two_sided_unweighted_rho0"] = "two_sided_unweighted_rho0"
    cox_ties_method: Literal["efron"] = "efron"
    cox_ci_method: Literal["wald_95"] = "wald_95"
    ph_method: Literal["cox_zph_rank_efron_score"] = "cox_zph_rank_efron_score"
    ph_alpha: float = 0.05


class SurvivalCurvePoint(BaseModel):
    time: float
    n_at_risk: int
    n_events: int
    n_censored: int
    n_at_risk_after: int
    survival: float
    se: float
    ci_lower: float
    ci_upper: float


class SurvivalMedianEstimate(BaseModel):
    metric_id: str
    value: Optional[float] = None
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    status: MedianStatus
    ci_lower_status: MedianStatus
    ci_upper_status: MedianStatus


class SurvivalArmSummary(BaseModel):
    arm: str
    label: Optional[str] = None
    role: Literal["reference", "comparison"]
    n: int
    events: int
    censored: int
    median: SurvivalMedianEstimate
    curve: List[SurvivalCurvePoint]


class SurvivalRiskEntry(BaseModel):
    time: float
    n_at_risk: int
    n_at_risk_after: int
    n_events_at_time: int
    n_censored_at_time: int
    cumulative_events: int
    cumulative_censored: int
    interval_events: int
    interval_censored: int


class SurvivalArmRiskRow(BaseModel):
    arm: str
    label: Optional[str] = None
    role: Literal["reference", "comparison"]
    entries: List[SurvivalRiskEntry]


class SurvivalRiskTable(BaseModel):
    times: List[float]
    arms: List[SurvivalArmRiskRow]


class SurvivalLogRankResult(BaseModel):
    metric_id: str
    status: SurvivalStatus
    reason: Optional[str] = None
    method: Literal["two_sided_unweighted_rho0"] = "two_sided_unweighted_rho0"
    df: int = 1
    chi2: Optional[float] = None
    p_value: Optional[float] = None
    o_minus_e_comparison: Optional[float] = None
    variance: Optional[float] = None
    observed_events: Dict[str, int]
    expected_events: Dict[str, float]


class SurvivalCoxCoefficient(BaseModel):
    metric_id: str
    term: str
    coefficient: str
    label: str
    is_arm_effect: bool
    reference_level: Optional[str] = None
    comparison_level: Optional[str] = None
    beta: Optional[float] = None
    se: Optional[float] = None
    hr: Optional[float] = None
    ci_lower: Optional[float] = None
    ci_upper: Optional[float] = None
    z_value: Optional[float] = None
    p_value: Optional[float] = None
    status: SurvivalStatus
    reason: Optional[str] = None


class SurvivalCoxResult(BaseModel):
    status: SurvivalStatus
    reason: Optional[str] = None
    ties_method: Literal["efron"] = "efron"
    ci_method: Literal["wald_95"] = "wald_95"
    analysis_set_n: int
    model_set_n: int
    missing_covariate_count: int
    missing_covariate_columns: List[str]
    events_in_model: int
    max_abs_gradient: Optional[float] = None
    iterations: Optional[int] = None
    coefficients: List[SurvivalCoxCoefficient]


class SurvivalPhTestRow(BaseModel):
    metric_id: str
    scope: Literal["coefficient", "term", "global"]
    term: str
    coefficient: Optional[str] = None
    label: str
    df: int
    chi2: Optional[float] = None
    p_value: Optional[float] = None
    warning: bool = False
    status: SurvivalStatus
    reason: Optional[str] = None


class SurvivalPhTestResult(BaseModel):
    status: SurvivalStatus
    reason: Optional[str] = None
    transform: Literal["rank"] = "rank"
    method: Literal["cox_zph_rank_efron_score"] = "cox_zph_rank_efron_score"
    alpha: float = 0.05
    warning: bool = False
    warning_message: Optional[str] = None
    rmst_auto_switch: Literal[False] = False
    coefficients: List[SurvivalPhTestRow]
    terms: List[SurvivalPhTestRow]
    global_test: SurvivalPhTestRow


class SurvivalMetricSummary(BaseModel):
    metric_id: str
    category: Literal["km_median", "logrank", "cox", "ph_test"]
    value: Optional[float] = None
    status: Literal["ok", "not_estimable", "reached", "not_reached"]
    reason: Optional[str] = None
    method: Optional[str] = None


class SurvivalResultV1(BaseModel):
    schema_version: Literal["icde.analysis-result.v1"] = "icde.analysis-result.v1"
    kind: Literal["survival"] = "survival"
    method_spec_version: Literal["f09-r1-frozen"] = "f09-r1-frozen"
    result_id: str
    source: SurvivalSource
    configuration: SurvivalConfiguration
    subject_key: str
    total_n: int
    total_events: int
    total_censored: int
    arms: List[SurvivalArmSummary]
    risk_table: SurvivalRiskTable
    logrank: SurvivalLogRankResult
    cox: SurvivalCoxResult
    ph_test: SurvivalPhTestResult
    metrics: List[SurvivalMetricSummary]
    engine: Dict[str, str]
    governance_notice: str
