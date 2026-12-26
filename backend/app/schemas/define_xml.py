"""Pydantic schemas for CDISC Define-XML v2.1 / v2.0 read-only alignment and explicit #17 backfill (`PIS-C28` / `qitong/ICDE#56`)."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from .dataset_variable import DatasetVariableProfileResponse

DEFINE_XML_GOVERNANCE_NOTICE = (
    "Define-XML 核验默认只读，RAW 源文件保持 0o444 与 SHA-256 不可变；"
    "受控码表核对严格遵循 Q2 隐私边界（仅返回码表外未定义值计数与规范已声明码表键，绝不回显个体行原始值）；"
    "回填 #17 字典仅作用于研究者显式勾选列，且默认保护既有人工纠偏不被静默覆盖（仅限 SYN-* 合成数据验收）。"
)


class DefineXmlOriginInfo(BaseModel):
    """Normalized `def:Origin` provenance metadata from Define-XML v2.0 or v2.1."""

    type: str
    source: Optional[str] = None
    description: Optional[str] = None
    badge: str


class DefineXmlCodeListSummary(BaseModel):
    """Controlled terminology CodeList declared in Define-XML (spec-declared keys only; never raw data)."""

    oid: str
    name: str
    data_type: Optional[str] = None
    coded_values: Dict[str, str] = Field(default_factory=dict)
    declared_code_count: int = 0


class DefineXmlItemGroupOption(BaseModel):
    """Available `ItemGroupDef` domain declared inside the uploaded Define-XML."""

    oid: str
    name: str
    sas_dataset_name: Optional[str] = None
    description: Optional[str] = None
    variable_count: int = 0


class DefineXmlVariableAlignment(BaseModel):
    """Per-column alignment report between the current dataset tabular file, #17 codebook, and Define-XML."""

    column_name: str
    define_name: Optional[str] = None
    item_oid: Optional[str] = None
    alignment_status: Literal["matched", "dataset_only", "define_only"]

    dataset_label: Optional[str] = None
    define_label: Optional[str] = None
    label_differs: bool = False

    define_data_type: Optional[str] = None
    suggested_icde_data_type: Optional[str] = None

    origin: Optional[DefineXmlOriginInfo] = None
    codelist: Optional[DefineXmlCodeListSummary] = None
    current_value_labels: Optional[Dict[str, str]] = None
    codelist_differs: bool = False

    checked_non_missing_count: int = 0
    unmapped_code_count: int = 0

    has_manual_override: bool = False
    manual_override_fields: List[str] = Field(default_factory=list)
    can_apply: bool = False


class DefineXmlInspectResponse(BaseModel):
    """Read-only alignment audit response for `POST /api/datasets/{dataset_id}/define-xml/inspect`."""

    schema_version: Literal["icde.define-xml-inspect.v1"] = "icde.define-xml-inspect.v1"
    read_only: Literal[True] = True

    project_id: str
    dataset_id: str
    file_id: str
    filename: str

    define_filename: str
    define_sha256: str
    spec_version: Literal["v2.1", "v2.0"]
    define_version_attr: Optional[str] = None
    odm_namespace: str
    def_namespace: str

    matched_item_group_oid: str
    matched_item_group_name: str
    available_item_groups: List[DefineXmlItemGroupOption] = Field(default_factory=list)
    codebook_revision: str

    matched_count: int = 0
    dataset_only_count: int = 0
    dataset_only_columns: List[str] = Field(default_factory=list)
    define_only_count: int = 0
    define_only_columns: List[str] = Field(default_factory=list)
    label_diff_count: int = 0
    codelist_column_count: int = 0
    total_unmapped_code_count: int = 0
    manual_override_count: int = 0

    variables: List[DefineXmlVariableAlignment] = Field(default_factory=list)
    governance_notice: str = DEFINE_XML_GOVERNANCE_NOTICE


class DefineXmlAppliedColumnResult(BaseModel):
    """Audit detail for a single explicitly checked column during Define-XML backfill."""

    column_name: str
    updated_fields: List[str] = Field(default_factory=list)
    skipped_manual_override_fields: List[str] = Field(default_factory=list)


class DefineXmlApplyResponse(BaseModel):
    """Response for `POST /api/datasets/{dataset_id}/define-xml/apply`."""

    schema_version: Literal["icde.define-xml-apply.v1"] = "icde.define-xml-apply.v1"

    project_id: str
    dataset_id: str
    file_id: str
    filename: str

    define_filename: str
    define_sha256: str
    spec_version: Literal["v2.1", "v2.0"]
    matched_item_group_oid: str
    matched_item_group_name: str

    preserve_manual_overrides: bool
    applied_columns: List[DefineXmlAppliedColumnResult] = Field(default_factory=list)
    applied_count: int = 0
    preserved_manual_override_count: int = 0

    previous_codebook_revision: str
    codebook_revision: str
    codebook_revision_changed: bool

    variables: List[DatasetVariableProfileResponse] = Field(default_factory=list)
    governance_notice: str = DEFINE_XML_GOVERNANCE_NOTICE
