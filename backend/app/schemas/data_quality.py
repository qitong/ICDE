"""Read-only, count-only data quality gate contract (PIS-C29)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DateOrderRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_col: str = Field(min_length=1)
    end_col: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_distinct_columns(self):
        if self.start_col.strip() == self.end_col.strip():
            raise ValueError("Date-order columns must be different")
        return self


class NumericRangeRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    column: str = Field(min_length=1)
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        import math

        if self.min is None and self.max is None:
            raise ValueError("At least one numeric bound is required")
        if any(not math.isfinite(value) for value in (self.min, self.max) if value is not None):
            raise ValueError("Numeric bounds must be finite")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min must be less than or equal to max")
        return self


class DataQualityGateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str | None = None
    key_columns: list[str] = Field(default_factory=list)
    date_order_rules: list[DateOrderRule] = Field(default_factory=list)
    numeric_range_rules: list[NumericRangeRule] = Field(default_factory=list)


class QualityColumn(BaseModel):
    name: str
    data_type: str
    clinical_role: str


class QualityCheck(BaseModel):
    rule_id: str
    dimension: Literal["conformance", "completeness", "plausibility"]
    status: Literal["passed", "warning", "failed", "not_configured"]
    column: str | None = None
    related_column: str | None = None
    checked_count: int = 0
    violation_count: int = 0
    missing_count: int = 0
    missing_rate: float | None = None
    null_count: int = 0
    declared_missing_count: int = 0
    valid_date_count: int = 0
    partial_date_count: int = 0
    invalid_date_count: int = 0
    skipped_count: int = 0


class DataQualityGateResponse(BaseModel):
    dataset_id: str
    project_id: str
    file_id: str
    row_count: int
    columns: list[QualityColumn]
    checks: list[QualityCheck]
    governance_notice: str = (
        "只读计数；仅显式规则执行合理性检查。结果不包含个体行或单元格值，"
        "不等于临床适用性或监管递交认证。"
    )
