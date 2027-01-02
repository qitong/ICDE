"""Request and aggregate response contract for the read-only Safety AE summary."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

NonBlank = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Mode = Literal["A", "B"]
Subset = Literal["All", "Grade>=3", "SAE"]
Level = Literal["Overall", "SOC", "PT"]
Status = Literal["estimable", "not_estimable"]


class SafetyAeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adsl_file_id: NonBlank
    adae_dataset_id: NonBlank
    adae_file_id: NonBlank
    adsl_subject: NonBlank
    adae_subject: NonBlank
    arm: NonBlank
    soc: NonBlank
    pt: NonBlank
    grade: NonBlank
    teae_flag: NonBlank
    teae_true_values: list[NonBlank] = Field(min_length=1)
    sae_flag: NonBlank
    sae_true_values: list[NonBlank] = Field(min_length=1)
    eair_mode: Mode
    exposure: NonBlank | None = None
    start: NonBlank | None = None
    censor: NonBlank | None = None
    onset: NonBlank | None = None

    @model_validator(mode="after")
    def validate_mappings(self):
        adsl = [self.adsl_subject, self.arm]
        adae = [self.adae_subject, self.soc, self.pt, self.grade, self.teae_flag, self.sae_flag]
        if self.eair_mode == "A":
            if self.exposure is None or any((self.start, self.censor, self.onset)):
                raise ValueError("模式 A 须明确映射总暴露人年列")
            adsl.append(self.exposure)
        else:
            if self.exposure is not None or not all((self.start, self.censor, self.onset)):
                raise ValueError("模式 B 须明确映射风险起点、观察截止和事件起病日期列")
            adsl.extend([self.start, self.censor])
            adae.append(self.onset)
        if len(set(adsl)) != len(adsl) or len(set(adae)) != len(adae):
            raise ValueError("同一表内各分析角色须映射到不同列")
        if any(col.strip().upper() == "AETERM" for col in (self.soc, self.pt, self.arm)):
            raise ValueError("汇总术语和治疗组须使用受控分类列")
        return self


class SafetyAeRate(BaseModel):
    status: Status
    reason: Literal["non_positive_exposure"] | None = None
    rate_per_100_py: float | None = None
    lower: float | None = None
    upper: float | None = None


class SafetyAeArm(BaseModel):
    N: int
    n: int
    E: int
    percent: float
    subject_max_grade_counts: dict[str, int]
    risk_days_B: int | None
    denominator_py: float
    eair: SafetyAeRate


class RiskDifference(BaseModel):
    risk_difference: float
    lower: float
    upper: float
    method: str = "Newcombe 1998 hybrid Wilson score, independent proportions, uncorrected"


class SafetyAeComparison(BaseModel):
    status: Status
    reason: Literal["requires_two_arms"] | None = None
    direction: str | None = None
    risk_difference: RiskDifference | None = None
    fisher_two_sided_p: float | None = None


class SafetyAeRow(BaseModel):
    subset: Subset
    level: Level
    SOC: str
    PT: str
    arms: dict[str, SafetyAeArm]
    comparison: SafetyAeComparison


class SafetyAeSource(BaseModel):
    dataset_id: str
    file_id: str
    raw_sha256: str
    mapped_codebook_digest: str


class SafetyAeSummary(BaseModel):
    schema_version: Literal["icde.safety-ae-summary.v1"] = "icde.safety-ae-summary.v1"
    result_id: str
    project_id: str
    sources: dict[Literal["adsl", "adae"], SafetyAeSource]
    configuration: SafetyAeRequest
    arm_order: list[str]
    mode: Mode
    denominator_label: str
    method: dict[str, str | float]
    rows: list[SafetyAeRow]
