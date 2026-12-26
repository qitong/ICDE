"""
Hardened CDISC Define-XML v2.1 / v2.0 fail-closed parser, read-only codebook alignment
inspector, and explicit column-checked backfill service (`PIS-C28` / `qitong/ICDE#56`).

Security & governance invariants:
1. Pure Python stdlib `xml.etree.ElementTree` (zero heavy external XML dependencies).
2. Fail-closed pre-scan reusing `#15` (`reference_parser.py`) defense patterns: blocks
   `<!DOCTYPE`, `<!ENTITY`, `<!NOTATION`, `<!ELEMENT`, `<!ATTLIST`, custom XML entity
   references, DTD `SYSTEM`/`PUBLIC` external subsets, binary executable magics,
   UTF-16/UTF-8 BOM smuggling, oversized uploads (>10 MB), and XML node bombs.
3. Supports both CDISC Define-XML v2.1 (`http://www.cdisc.org/ns/def/v2.1`) and v2.0
   (`http://www.cdisc.org/ns/def/v2.0`) under ODM v1.3 (`http://www.cdisc.org/ns/odm/v1.3`).
4. Strictly enforces `#17` Q2 privacy boundary: `unmapped_code_count` returns ONLY integer
   counts and spec-declared `CodeList` keys — zero individual-row cell values are ever echoed.
5. Zero disk residue and zero RAW mutations (`WorkspaceGuard` verifies `0o444` & SHA-256).
6. Explicit backfill (`/apply`) updates ONLY researcher-checked matched columns, preserves
   existing `#17` manual overrides by default (`preserve_manual_overrides=True`), and keeps
   `codebook_revision` SHA-256 fingerprint consistent with downstream F08 Table 1 / F10 Reports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple
import xml.etree.ElementTree as ET

from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

import app.config as app_config
from app.harness.workspace_guard import (
    RAW_DIR_READONLY_MODE,
    RAW_FILE_READONLY_MODE,
    ReadOnlyDatasetViolationError,
    WorkspaceGuard,
)
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.define_xml import (
    DEFINE_XML_GOVERNANCE_NOTICE,
    DefineXmlAppliedColumnResult,
    DefineXmlApplyResponse,
    DefineXmlCodeListSummary,
    DefineXmlInspectResponse,
    DefineXmlItemGroupOption,
    DefineXmlOriginInfo,
    DefineXmlVariableAlignment,
)
from app.services.codebook_service import CodebookService
from app.services.reference_parser import (
    FORBIDDEN_EXECUTABLE_EXTENSIONS,
    _assert_no_script_shebang,
    _assert_not_binary_executable_magic,
    ReferenceValidationError,
)

ODM_NAMESPACE = "http://www.cdisc.org/ns/odm/v1.3"
DEF_V21_NAMESPACE = "http://www.cdisc.org/ns/def/v2.1"
DEF_V20_NAMESPACE = "http://www.cdisc.org/ns/def/v2.0"

MAX_DEFINE_XML_BYTES: int = 10 * 1024 * 1024  # 10 MB
MAX_DEFINE_XML_ELEMENTS: int = 100_000
MAX_ORDER_NUMBER_DIGITS: int = 18

_DEFINE_SYNC_MARKER_RE = re.compile(
    r"\s*\[define-sync:v1;l=([0-9a-f]{12}|-);v=([0-9a-f]{12}|-);d=([0-9a-f]{12}|-)\]\s*$"
)

_DTD_DECLARATION_RE = re.compile(
    r"<\s*!\s*(?:DOCTYPE|ENTITY|NOTATION|ELEMENT|ATTLIST)\b",
    re.IGNORECASE,
)
_EXTERNAL_DTD_KEYWORD_RE = re.compile(
    r"<\s*!\s*[A-Z_][A-Z0-9_:-]*\b[^>]*\b(?:SYSTEM|PUBLIC)\b",
    re.IGNORECASE | re.DOTALL,
)
_CUSTOM_ENTITY_REF_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)[A-Za-z_][A-Za-z0-9._-]*;")
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff ]+")

_DEFINE_TO_ICDE_TYPE: Dict[str, str] = {
    "integer": "numeric",
    "float": "numeric",
    "double": "numeric",
    "decimal": "numeric",
    "date": "date",
    "datetime": "date",
    "partialdate": "date",
    "partialdatetime": "date",
    "incompleteDate": "date",
    "incompletedate": "date",
    "incompletedatetime": "date",
    "boolean": "categorical",
    "text": "text",
    "string": "text",
}


class DefineXmlValidationError(ValueError):
    """Structured fail-closed error returned as HTTP 400 or 422 before any disk or DB write."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 422,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra: Dict[str, Any] = dict(extra or {})

    def to_json_response(self) -> JSONResponse:
        detail_obj: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            **self.extra,
        }
        body: Dict[str, Any] = {
            "code": self.code,
            **self.extra,
            "detail": detail_obj,
        }
        return JSONResponse(status_code=self.status_code, content=body)


@dataclass(frozen=True)
class ParsedDefineVariable:
    oid: str
    name: str
    sas_field_name: Optional[str]
    resolved_name: str
    label: Optional[str]
    data_type: Optional[str]
    origin: Optional[DefineXmlOriginInfo]
    codelist: Optional[DefineXmlCodeListSummary]


@dataclass(frozen=True)
class ParsedDefineItemGroup:
    oid: str
    name: str
    sas_dataset_name: Optional[str]
    description: Optional[str]
    variables: List[ParsedDefineVariable]


@dataclass(frozen=True)
class ParsedDefineXml:
    safe_filename: str
    sha256: str
    spec_version: Literal["v2.1", "v2.0"]
    define_version_attr: Optional[str]
    odm_namespace: str
    def_namespace: str
    item_groups: List[ParsedDefineItemGroup]


def sanitize_define_xml_filename(raw_filename: Optional[str]) -> str:
    """Validate and sanitize an uploaded Define-XML filename; enforce `.xml` extension."""
    if raw_filename is None:
        return "define.xml"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_filename):
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_FILENAME",
            message="INVALID_DEFINE_XML_FILENAME: Control characters in filename are forbidden.",
            status_code=400,
        )
    if "/" in raw_filename or "\\" in raw_filename:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_FILENAME",
            message="INVALID_DEFINE_XML_FILENAME: Path separators in filename are forbidden.",
            status_code=400,
        )
    basename = raw_filename.strip()
    if not basename or basename in (".", "..") or basename.startswith("..") or basename.endswith(".."):
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_FILENAME",
            message="INVALID_DEFINE_XML_FILENAME: Invalid or traversal filename.",
            status_code=400,
        )
    dot_idx = basename.rfind(".")
    if dot_idx <= 0:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_FILENAME",
            message="INVALID_DEFINE_XML_FILENAME: Define-XML upload must have an '.xml' extension.",
            status_code=400,
        )
    ext = basename[dot_idx:].lower()
    if ext != ".xml":
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_FILENAME",
            message=f"INVALID_DEFINE_XML_FILENAME: Unsupported extension '{ext}'; only '.xml' is allowed.",
            status_code=400,
        )
    for inner_seg in basename.split(".")[1:-1]:
        norm_seg = inner_seg.strip().lower()
        if norm_seg and f".{norm_seg}" in FORBIDDEN_EXECUTABLE_EXTENSIONS:
            raise DefineXmlValidationError(
                code="INVALID_DEFINE_XML_FILENAME",
                message=f"INVALID_DEFINE_XML_FILENAME: Executable double extension '{basename}' is forbidden.",
                status_code=400,
            )
    stem = _UNSAFE_FILENAME_RE.sub("_", basename[:dot_idx]).strip(" ._") or "define"
    stem = re.sub(r"\s+", "_", stem)[:160]
    return f"{stem}.xml"


def _decode_and_prescan_xml_bytes(raw_bytes: bytes) -> str:
    """
    Fail-closed byte & text pre-scan BEFORE `xml.etree.ElementTree` parsing.
    Blocks XXE (`<!DOCTYPE`, `<!ENTITY`, DTD `SYSTEM`/`PUBLIC`, custom entities),
    UTF-16/UTF-8 BOM smuggling, binary executables, and >10 MB payloads.
    """
    if not raw_bytes or not raw_bytes.strip():
        raise DefineXmlValidationError(
            code="EMPTY_DEFINE_XML",
            message="EMPTY_DEFINE_XML: Uploaded Define-XML file is empty.",
            status_code=400,
        )
    if len(raw_bytes) > MAX_DEFINE_XML_BYTES:
        raise DefineXmlValidationError(
            code="DEFINE_XML_TOO_LARGE",
            message=f"DEFINE_XML_TOO_LARGE: Define-XML exceeds maximum allowed size of {MAX_DEFINE_XML_BYTES // (1024 * 1024)} MB.",
            status_code=422,
        )
    if raw_bytes.startswith(b"PK\x03\x04"):
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_SYNTAX",
            message="INVALID_DEFINE_XML_SYNTAX: Archive/binary file is not a valid XML document.",
            status_code=400,
        )
    try:
        _assert_not_binary_executable_magic(raw_bytes)
        _assert_no_script_shebang(raw_bytes)
    except ReferenceValidationError as exc:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_SYNTAX",
            message=f"INVALID_DEFINE_XML_SYNTAX: {exc.detail}",
            status_code=400,
        ) from exc

    # Raw-byte pre-scan (ASCII/UTF-8 and UTF-16 interleaved patterns)
    compact_bytes = raw_bytes.replace(b"\x00", b"").upper()
    if b"<!DOCTYPE" in compact_bytes or b"<!ENTITY" in compact_bytes:
        raise DefineXmlValidationError(
            code="XML_ENTITY_FORBIDDEN",
            message="XML_ENTITY_FORBIDDEN: DTD / XML entity declarations (<!DOCTYPE / <!ENTITY) are forbidden.",
            status_code=400,
        )

    decoded: Optional[str] = None
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            decoded = raw_bytes.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise DefineXmlValidationError(
                code="INVALID_DEFINE_XML_ENCODING",
                message="INVALID_DEFINE_XML_ENCODING: Malformed UTF-16 XML byte stream.",
                status_code=400,
            ) from exc
    elif raw_bytes.startswith(b"\xef\xbb\xbf"):
        try:
            decoded = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DefineXmlValidationError(
                code="INVALID_DEFINE_XML_ENCODING",
                message="INVALID_DEFINE_XML_ENCODING: Malformed UTF-8 XML byte stream.",
                status_code=400,
            ) from exc
    else:
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            try:
                candidate = raw_bytes.decode(encoding)
                if "<" in candidate:
                    decoded = candidate
                    break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise DefineXmlValidationError(
                code="INVALID_DEFINE_XML_ENCODING",
                message="INVALID_DEFINE_XML_ENCODING: Define-XML must be valid UTF-8 or UTF-16 XML.",
                status_code=400,
            )

    if "\x00" in decoded:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_SYNTAX",
            message="INVALID_DEFINE_XML_SYNTAX: NUL bytes are not permitted in XML content.",
            status_code=400,
        )

    # Decoded text XXE / DTD / custom-entity pre-scan (immune to BOM & whitespace tricks)
    if _DTD_DECLARATION_RE.search(decoded) or _EXTERNAL_DTD_KEYWORD_RE.search(decoded):
        raise DefineXmlValidationError(
            code="XML_ENTITY_FORBIDDEN",
            message="XML_ENTITY_FORBIDDEN: DTD declarations, external SYSTEM/PUBLIC subsets, and XML entities are forbidden.",
            status_code=400,
        )
    if _CUSTOM_ENTITY_REF_RE.search(decoded):
        raise DefineXmlValidationError(
            code="XML_ENTITY_FORBIDDEN",
            message="XML_ENTITY_FORBIDDEN: Custom XML entity references are forbidden.",
            status_code=400,
        )

    return decoded


def _extract_translated_text(parent: Optional[ET.Element], odm_ns: str) -> Optional[str]:
    """Extract first non-empty `<odm:TranslatedText>` (preferring `en` or default if multiple)."""
    if parent is None:
        return None
    texts: List[Tuple[str, str]] = []
    for child in parent.findall(f"{{{odm_ns}}}TranslatedText"):
        txt = "".join(child.itertext()).strip()
        if txt:
            lang = (
                child.attrib.get("{http://www.w3.org/XML/1998/namespace}lang")
                or child.attrib.get("lang")
                or ""
            ).strip().lower()
            texts.append((lang, txt))
    if not texts:
        return None
    for lang, txt in texts:
        if lang.startswith("zh") or lang == "":
            return txt
    for lang, txt in texts:
        if lang.startswith("en"):
            return txt
    return texts[0][1]


def _extract_description_text(elem: ET.Element, odm_ns: str) -> Optional[str]:
    desc = elem.find(f"{{{odm_ns}}}Description")
    return _extract_translated_text(desc, odm_ns)


def _parse_origin(item_def: ET.Element, odm_ns: str, def_ns: str) -> Optional[DefineXmlOriginInfo]:
    origins = item_def.findall(f"{{{def_ns}}}Origin")
    if not origins:
        return None

    types: List[str] = []
    sources: List[str] = []
    descriptions: List[str] = []
    for orig in origins:
        otype = (orig.attrib.get("Type") or orig.attrib.get(f"{{{def_ns}}}Type") or "").strip()
        osource = (orig.attrib.get("Source") or orig.attrib.get(f"{{{def_ns}}}Source") or "").strip()
        desc = _extract_description_text(orig, odm_ns)
        if not desc:
            direct_txt = (orig.text or "").strip()
            if direct_txt:
                desc = direct_txt
        if otype and otype not in types:
            types.append(otype)
        if osource and osource not in sources:
            sources.append(osource)
        if desc and desc not in descriptions:
            descriptions.append(desc)

    if not types and not descriptions:
        return None

    primary_type = " / ".join(types) if types else "Specified"
    primary_source = " / ".join(sources) if sources else None
    combined_desc = "; ".join(descriptions) if descriptions else None
    badge = f"{primary_type} ({primary_source})" if primary_source else primary_type
    return DefineXmlOriginInfo(
        type=primary_type,
        source=primary_source,
        description=combined_desc,
        badge=badge,
    )


def _suggest_icde_type(define_data_type: Optional[str], has_codelist: bool) -> Optional[str]:
    if not define_data_type:
        return "categorical" if has_codelist else None
    norm = define_data_type.strip().lower()
    mapped = _DEFINE_TO_ICDE_TYPE.get(norm)
    if mapped == "text" and has_codelist:
        return "categorical"
    return mapped


def parse_define_xml(raw_bytes: bytes, *, filename: Optional[str] = None) -> ParsedDefineXml:
    """
    Fail-closed parser for CDISC Define-XML v2.1 and v2.0.
    Validates XML safety, ODM v1.3 + Define v2.0/v2.1 namespaces, `def:DefineVersion`,
    and extracts `ItemGroupDef` -> `ItemRef` -> `ItemDef` -> `CodeList` & `def:Origin`.
    """
    safe_filename = sanitize_define_xml_filename(filename)
    decoded = _decode_and_prescan_xml_bytes(raw_bytes)
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    utf8_bytes = decoded.encode("utf-8")
    declared_ns: Set[str] = set()
    element_count = 0
    root: Optional[ET.Element] = None

    try:
        for event, obj in ET.iterparse(io.BytesIO(utf8_bytes), events=("start-ns", "start")):
            if event == "start-ns":
                _, uri = obj
                if uri:
                    declared_ns.add(uri.strip())
            else:
                element_count += 1
                if element_count > MAX_DEFINE_XML_ELEMENTS:
                    raise DefineXmlValidationError(
                        code="DEFINE_XML_COMPLEXITY_EXCEEDED",
                        message="DEFINE_XML_COMPLEXITY_EXCEEDED: XML element count exceeds safety budget.",
                        status_code=422,
                    )
                if root is None:
                    root = obj
    except ET.ParseError as exc:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_SYNTAX",
            message=f"INVALID_DEFINE_XML_SYNTAX: Malformed XML document ({exc}).",
            status_code=400,
        ) from exc

    if root is None:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_SYNTAX",
            message="INVALID_DEFINE_XML_SYNTAX: XML document has no root element.",
            status_code=400,
        )

    if root.tag != f"{{{ODM_NAMESPACE}}}ODM":
        raise DefineXmlValidationError(
            code="NOT_DEFINE_XML",
            message=(
                "NOT_DEFINE_XML: Root element must be CDISC ODM v1.3 "
                f"('{{{ODM_NAMESPACE}}}ODM'), got '{root.tag}'."
            ),
            status_code=422,
        )

    # Distinguish declared xmlns bindings from namespaces actually used on elements/attributes
    active_ns: Set[str] = set()
    for elem in root.iter():
        if elem.tag.startswith("{"):
            active_ns.add(elem.tag[1:].split("}", 1)[0])
        for attr_k in elem.attrib:
            if attr_k.startswith("{"):
                active_ns.add(attr_k[1:].split("}", 1)[0])

    all_ns: Set[str] = declared_ns | active_ns
    has_v21_any = DEF_V21_NAMESPACE in all_ns
    has_v20_any = DEF_V20_NAMESPACE in all_ns
    if has_v21_any and has_v20_any:
        raise DefineXmlValidationError(
            code="AMBIGUOUS_DEFINE_XML_NAMESPACE",
            message="AMBIGUOUS_DEFINE_XML_NAMESPACE: Document mixes Define-XML v2.0 and v2.1 namespaces.",
            status_code=422,
        )

    has_v21_active = DEF_V21_NAMESPACE in active_ns
    has_v20_active = DEF_V20_NAMESPACE in active_ns
    if not has_v21_active and not has_v20_active:
        raise DefineXmlValidationError(
            code="NOT_DEFINE_XML",
            message=(
                "NOT_DEFINE_XML: Document must actively use CDISC Define-XML v2.1 or v2.0 namespace "
                "metadata (such as def:DefineVersion or def:Origin); plain ODM with unused xmlns:def is rejected."
            ),
            status_code=422,
        )

    spec_version: Literal["v2.1", "v2.0"] = "v2.1" if has_v21_active else "v2.0"
    def_ns = DEF_V21_NAMESPACE if has_v21_active else DEF_V20_NAMESPACE

    study_el = root.find(f"{{{ODM_NAMESPACE}}}Study")
    if study_el is None:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_STRUCTURE",
            message="INVALID_DEFINE_XML_STRUCTURE: Missing <Study> element inside <ODM>.",
            status_code=422,
        )
    mdv_el = study_el.find(f"{{{ODM_NAMESPACE}}}MetaDataVersion")
    if mdv_el is None:
        raise DefineXmlValidationError(
            code="INVALID_DEFINE_XML_STRUCTURE",
            message="INVALID_DEFINE_XML_STRUCTURE: Missing <MetaDataVersion> element inside <Study>.",
            status_code=422,
        )

    define_version_attr = (mdv_el.attrib.get(f"{{{def_ns}}}DefineVersion") or "").strip() or None
    if spec_version == "v2.1":
        if define_version_attr is not None and not define_version_attr.startswith("2.1"):
            raise DefineXmlValidationError(
                code="UNSUPPORTED_DEFINE_XML_VERSION",
                message=(
                    f"UNSUPPORTED_DEFINE_XML_VERSION: def:DefineVersion='{define_version_attr}' "
                    "does not match Define-XML v2.1 namespace."
                ),
                status_code=422,
            )
    else:
        if define_version_attr is not None and not define_version_attr.startswith("2.0"):
            raise DefineXmlValidationError(
                code="UNSUPPORTED_DEFINE_XML_VERSION",
                message=(
                    f"UNSUPPORTED_DEFINE_XML_VERSION: def:DefineVersion='{define_version_attr}' "
                    "does not match Define-XML v2.0 namespace."
                ),
                status_code=422,
            )

    # 1. Parse all CodeLists indexed by OID
    codelists_by_oid: Dict[str, DefineXmlCodeListSummary] = {}
    for cl_el in mdv_el.findall(f"{{{ODM_NAMESPACE}}}CodeList"):
        cl_oid = (cl_el.attrib.get("OID") or "").strip()
        if not cl_oid:
            continue
        cl_name = (cl_el.attrib.get("Name") or cl_oid).strip()
        cl_dtype = (cl_el.attrib.get("DataType") or "").strip() or None
        coded_values: Dict[str, str] = {}

        for cli in cl_el.findall(f"{{{ODM_NAMESPACE}}}CodeListItem"):
            code_val = (cli.attrib.get("CodedValue") or "").strip()
            if not code_val:
                continue
            decode_el = cli.find(f"{{{ODM_NAMESPACE}}}Decode")
            decode_txt = _extract_translated_text(decode_el, ODM_NAMESPACE)
            coded_values[code_val] = decode_txt or code_val

        for enum_item in cl_el.findall(f"{{{ODM_NAMESPACE}}}EnumeratedItem"):
            code_val = (enum_item.attrib.get("CodedValue") or "").strip()
            if not code_val:
                continue
            coded_values.setdefault(code_val, code_val)

        if coded_values:
            codelists_by_oid[cl_oid] = DefineXmlCodeListSummary(
                oid=cl_oid,
                name=cl_name,
                data_type=cl_dtype,
                coded_values=coded_values,
                declared_code_count=len(coded_values),
            )

    # 2. Parse all ItemDefs indexed by OID
    item_defs_by_oid: Dict[str, ParsedDefineVariable] = {}
    for item_el in mdv_el.findall(f"{{{ODM_NAMESPACE}}}ItemDef"):
        item_oid = (item_el.attrib.get("OID") or "").strip()
        if not item_oid:
            continue
        item_name = (item_el.attrib.get("Name") or item_oid).strip()
        sas_field_name = (
            item_el.attrib.get("SASFieldName")
            or item_el.attrib.get(f"{{{def_ns}}}SASFieldName")
            or ""
        ).strip() or None
        resolved_name = sas_field_name or item_name
        label = _extract_description_text(item_el, ODM_NAMESPACE)
        if not label:
            raw_lbl = (item_el.attrib.get(f"{{{def_ns}}}Label") or "").strip()
            label = raw_lbl or None
        if label:
            label = label[:255]
        data_type = (item_el.attrib.get("DataType") or "").strip() or None
        origin = _parse_origin(item_el, ODM_NAMESPACE, def_ns)

        cl_ref = item_el.find(f"{{{ODM_NAMESPACE}}}CodeListRef")
        codelist: Optional[DefineXmlCodeListSummary] = None
        if cl_ref is not None:
            cl_oid = (cl_ref.attrib.get("CodeListOID") or "").strip()
            codelist = codelists_by_oid.get(cl_oid)

        item_defs_by_oid[item_oid] = ParsedDefineVariable(
            oid=item_oid,
            name=item_name,
            sas_field_name=sas_field_name,
            resolved_name=resolved_name,
            label=label,
            data_type=data_type,
            origin=origin,
            codelist=codelist,
        )

    # 3. Parse all ItemGroupDefs preserving ItemRef ordering
    item_groups: List[ParsedDefineItemGroup] = []
    for ig_el in mdv_el.findall(f"{{{ODM_NAMESPACE}}}ItemGroupDef"):
        ig_oid = (ig_el.attrib.get("OID") or "").strip()
        if not ig_oid:
            continue
        ig_name = (ig_el.attrib.get("Name") or ig_oid).strip()
        sas_ds_name = (
            ig_el.attrib.get("SASDatasetName")
            or ig_el.attrib.get(f"{{{def_ns}}}SASDatasetName")
            or ""
        ).strip() or None
        ig_desc = _extract_description_text(ig_el, ODM_NAMESPACE)

        refs: List[Tuple[int, int, str]] = []
        for doc_idx, ref_el in enumerate(ig_el.findall(f"{{{ODM_NAMESPACE}}}ItemRef")):
            item_oid = (ref_el.attrib.get("ItemOID") or "").strip()
            if not item_oid:
                continue
            raw_order = (ref_el.attrib.get("OrderNumber") or "").strip()
            if not raw_order:
                order_num = 10_000 + doc_idx
            else:
                if (
                    len(raw_order) > MAX_ORDER_NUMBER_DIGITS
                    or not (raw_order.isascii() and raw_order.isdigit())
                ):
                    raise DefineXmlValidationError(
                        code="INVALID_DEFINE_XML_ORDER_NUMBER",
                        message=(
                            "INVALID_DEFINE_XML_ORDER_NUMBER: ItemRef OrderNumber must be a "
                            f"non-negative integer with at most {MAX_ORDER_NUMBER_DIGITS} digits."
                        ),
                        status_code=422,
                    )
                try:
                    order_num = int(raw_order)
                except ValueError as exc:
                    raise DefineXmlValidationError(
                        code="INVALID_DEFINE_XML_ORDER_NUMBER",
                        message="INVALID_DEFINE_XML_ORDER_NUMBER: Invalid numeric OrderNumber attribute.",
                        status_code=422,
                    ) from exc
            refs.append((order_num, doc_idx, item_oid))
        refs.sort(key=lambda t: (t[0], t[1]))

        group_vars: List[ParsedDefineVariable] = []
        seen_oids: Set[str] = set()
        for _, _, item_oid in refs:
            if item_oid in seen_oids:
                continue
            var = item_defs_by_oid.get(item_oid)
            if var is not None:
                seen_oids.add(item_oid)
                group_vars.append(var)

        item_groups.append(
            ParsedDefineItemGroup(
                oid=ig_oid,
                name=ig_name,
                sas_dataset_name=sas_ds_name,
                description=ig_desc,
                variables=group_vars,
            )
        )

    if not item_groups:
        raise DefineXmlValidationError(
            code="NO_ITEM_GROUPS_IN_DEFINE_XML",
            message="NO_ITEM_GROUPS_IN_DEFINE_XML: Define-XML contains no <ItemGroupDef> domain definitions.",
            status_code=422,
        )

    populated_item_groups = [ig for ig in item_groups if len(ig.variables) > 0]
    if not populated_item_groups:
        raise DefineXmlValidationError(
            code="NO_DEFINED_VARIABLES_IN_DEFINE_XML",
            message=(
                "NO_DEFINED_VARIABLES_IN_DEFINE_XML: Define-XML contains no <ItemGroupDef> "
                "with resolved <ItemRef>/<ItemDef> variable definitions."
            ),
            status_code=422,
        )

    return ParsedDefineXml(
        safe_filename=safe_filename,
        sha256=sha256_hex,
        spec_version=spec_version,
        define_version_attr=define_version_attr,
        odm_namespace=ODM_NAMESPACE,
        def_namespace=def_ns,
        item_groups=populated_item_groups,
    )


def _compute_codebook_revision(
    *,
    actual_columns: Sequence[str],
    inferred_map: Dict[str, str],
    intrinsic_labels: Dict[str, Optional[str]],
    overlay_by_col: Dict[str, DatasetVariable],
) -> str:
    """
    Compute canonical `sha256:<hex>` codebook revision matching `table1_statistics.py` and
    `report_sources.py` so Define-XML backfill invalidates downstream Table 1 / Report fingerprints.
    """
    import json

    specs = []
    for col_name in sorted(actual_columns):
        ov = overlay_by_col.get(col_name)
        inferred_type = inferred_map.get(col_name, "text")
        eff_type = ov.effective_data_type if ov is not None else inferred_type
        role = ov.clinical_role if ov is not None else "general"
        label = (
            ov.label
            if (ov is not None and ov.label is not None)
            else intrinsic_labels.get(col_name)
        )
        unit = ov.unit if ov is not None else None
        raw_vlabels = ov.value_labels if ov is not None else None
        vlabels = dict(raw_vlabels) if isinstance(raw_vlabels, dict) and raw_vlabels else None
        raw_mcodes = ov.missing_codes if ov is not None else None
        mcodes = (
            [str(c) for c in raw_mcodes if isinstance(c, str) and c.strip()]
            if isinstance(raw_mcodes, list)
            else []
        )
        specs.append(
            {
                "column": col_name,
                "type": eff_type,
                "role": role,
                "label": label,
                "unit": unit,
                "value_labels": vlabels,
                "missing_codes": mcodes,
            }
        )
    encoded = json.dumps(
        specs,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return f"sha256:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"


def _select_item_group(
    parsed: ParsedDefineXml,
    *,
    dataset_name: str,
    file_name: str,
    dataset_columns: Sequence[str],
    item_group_oid: Optional[str] = None,
) -> ParsedDefineItemGroup:
    if item_group_oid and item_group_oid.strip():
        target_oid = item_group_oid.strip()
        for ig in parsed.item_groups:
            if ig.oid == target_oid:
                return ig
        raise DefineXmlValidationError(
            code="INVALID_ITEM_GROUP_OID",
            message=f"INVALID_ITEM_GROUP_OID: ItemGroupDef OID '{target_oid}' not found in Define-XML.",
            status_code=422,
        )

    if len(parsed.item_groups) == 1:
        return parsed.item_groups[0]

    file_stem = Path(file_name).stem.strip().upper()
    ds_upper = dataset_name.strip().upper()
    candidate_names: Set[str] = {n for n in (file_stem, ds_upper) if n}
    for n in list(candidate_names):
        if n.startswith("SYN_"):
            candidate_names.add(n[4:])

    # 1. Exact match on SASDatasetName
    for ig in parsed.item_groups:
        if ig.sas_dataset_name and ig.sas_dataset_name.strip().upper() in candidate_names:
            return ig
    # 2. Exact match on ItemGroupDef/@Name
    for ig in parsed.item_groups:
        if ig.name.strip().upper() in candidate_names:
            return ig
    # 3. Exact match on ItemGroupDef/@OID (with or without IG. prefix)
    for ig in parsed.item_groups:
        oid_up = ig.oid.strip().upper()
        oid_tail = oid_up.split(".", 1)[-1] if "." in oid_up else oid_up
        if oid_up in candidate_names or oid_tail in candidate_names:
            return ig

    # 4. Fallback: highest column overlap with actual dataset columns (tie-break by document order)
    ds_cols_upper = {c.upper() for c in dataset_columns}
    best_ig = parsed.item_groups[0]
    best_overlap = -1
    for ig in parsed.item_groups:
        ig_cols_upper = {v.resolved_name.upper() for v in ig.variables}
        overlap = len(ds_cols_upper & ig_cols_upper)
        if overlap > best_overlap:
            best_overlap = overlap
            best_ig = ig
    return best_ig


def _hash_text_short(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:12]


def _hash_value_labels_short(value_labels: Dict[str, str]) -> str:
    canonical = json.dumps(
        dict(value_labels),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _parse_define_sync_marker(
    description: Optional[str],
) -> Tuple[str, Optional[Dict[str, Optional[str]]]]:
    """
    Split a `DatasetVariable.description` into `(clean_body, sync_hashes)` where `sync_hashes`
    is present only when the description ends with a Define-XML provenance marker.
    """
    raw = (description or "").strip()
    if not raw:
        return "", None
    match = _DEFINE_SYNC_MARKER_RE.search(raw)
    if not match:
        return raw, None
    body = raw[: match.start()].strip()
    lbl_h, vl_h, desc_h = match.groups()
    return body, {
        "label": None if lbl_h == "-" else lbl_h,
        "value_labels": None if vl_h == "-" else vl_h,
        "description": None if desc_h == "-" else desc_h,
    }


def _build_define_sync_description(
    *,
    origin_body: Optional[str],
    define_owned_label: Optional[str],
    define_owned_vlabels: Optional[Dict[str, str]],
) -> str:
    lbl_h = _hash_text_short(define_owned_label) if (define_owned_label and define_owned_label.strip()) else "-"
    vl_h = (
        _hash_value_labels_short(define_owned_vlabels)
        if (isinstance(define_owned_vlabels, dict) and len(define_owned_vlabels) > 0)
        else "-"
    )
    clean_body = (origin_body or "").strip()
    desc_h = _hash_text_short(clean_body) if clean_body else "-"
    marker = f"[define-sync:v1;l={lbl_h};v={vl_h};d={desc_h}]"
    return f"{clean_body} {marker}" if clean_body else marker


def _detect_manual_override_fields(
    overlay: Optional[DatasetVariable],
    intrinsic_label: Optional[str],
) -> List[str]:
    """
    Identify which #17 codebook fields carry researcher-authored manual overrides.
    Fields whose current values still match a prior Define-XML provenance hash are recognized
    as Define-XML managed (updatable by newer Define-XML specs) rather than manual edits;
    any subsequent researcher modification breaks the hash and is strictly protected.
    """
    if overlay is None:
        return []

    desc_body, sync_hashes = _parse_define_sync_marker(overlay.description)
    fields: List[str] = []
    intrinsic_clean = (intrinsic_label or "").strip()

    if overlay.label and overlay.label.strip() and overlay.label.strip() != intrinsic_clean:
        label_matches_sync = bool(
            sync_hashes
            and sync_hashes.get("label")
            and _hash_text_short(overlay.label) == sync_hashes["label"]
        )
        if not label_matches_sync:
            fields.append("label")

    if isinstance(overlay.value_labels, dict) and len(overlay.value_labels) > 0:
        vl_matches_sync = bool(
            sync_hashes
            and sync_hashes.get("value_labels")
            and _hash_value_labels_short(overlay.value_labels) == sync_hashes["value_labels"]
        )
        if not vl_matches_sync:
            fields.append("value_labels")

    if overlay.description and overlay.description.strip():
        if sync_hashes is None:
            fields.append("description")
        else:
            expected_desc_h = sync_hashes.get("description")
            if expected_desc_h is None:
                # Marker-only description: manual only if researcher added text before marker
                if desc_body:
                    fields.append("description")
            else:
                if not desc_body or _hash_text_short(desc_body) != expected_desc_h:
                    fields.append("description")

    if overlay.is_type_overridden:
        fields.append("effective_data_type")
    if overlay.clinical_role and overlay.clinical_role != "general":
        fields.append("clinical_role")
    if overlay.unit and overlay.unit.strip():
        fields.append("unit")
    if isinstance(overlay.missing_codes, list) and len(overlay.missing_codes) > 0:
        fields.append("missing_codes")
    return fields


def _resolve_verified_dataset_file_path(
    dataset: Dataset,
    ds_file: DatasetFile,
) -> Tuple[Path, Path]:
    """
    Fail-closed path confinement & permission verifier executed BEFORE reading any dataset file.
    1. Resolves active `app.config.UPLOAD_DIR` (rejecting missing or symlinked upload roots).
    2. Rejects `..`, symlinks at every path component via `os.lstat`, and `.deleting`/`.staging`.
    3. Confines `ds_file.file_path` inside `UPLOAD_DIR` (and inside `dataset.folder_path` when set).
    4. For `DatasetType.RAW`, strictly verifies regular file mode `0o444` and folder mode `0o555`.
    """
    raw_root = Path(app_config.UPLOAD_DIR).expanduser()
    try:
        root_st = os.lstat(raw_root)
    except OSError as exc:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Configured UPLOAD_DIR is unavailable.",
            status_code=422,
        ) from exc
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Configured UPLOAD_DIR must be a real non-symlink directory.",
            status_code=422,
        )
    try:
        resolved_root = raw_root.resolve(strict=True)
    except OSError as exc:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Failed to resolve UPLOAD_DIR.",
            status_code=422,
        ) from exc

    raw_file_str = (ds_file.file_path or "").strip()
    if not raw_file_str:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file path is missing.",
            status_code=422,
        )

    candidate_file = Path(raw_file_str).expanduser()
    if ".." in candidate_file.parts:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Path traversal ('..') in dataset file path is forbidden.",
            status_code=422,
        )

    resolved_file = WorkspaceGuard._verify_confined_nonsymlink_path(candidate_file, resolved_root)
    if resolved_file is None:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message=(
                "DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file path is missing, contains a "
                "symlink, or escapes UPLOAD_DIR."
            ),
            status_code=422,
        )

    rel_parts = resolved_file.relative_to(resolved_root).parts
    if not rel_parts or rel_parts[0] in (".deleting", ".staging"):
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file resides in staging/deletion space.",
            status_code=422,
        )

    try:
        file_st = os.lstat(resolved_file)
    except OSError as exc:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file is not accessible on disk.",
            status_code=422,
        ) from exc
    if stat.S_ISLNK(file_st.st_mode) or not stat.S_ISREG(file_st.st_mode):
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file must be a regular non-symlink file.",
            status_code=422,
        )

    folder_raw = (dataset.folder_path or "").strip()
    if folder_raw:
        candidate_folder = Path(folder_raw).expanduser()
        if ".." in candidate_folder.parts:
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message="DATASET_PATH_OR_PERMISSION_VIOLATION: Path traversal ('..') in dataset folder_path is forbidden.",
                status_code=422,
            )
        resolved_folder = WorkspaceGuard._verify_confined_nonsymlink_path(candidate_folder, resolved_root)
        if resolved_folder is None:
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message=(
                    "DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset folder_path is missing, "
                    "symlinked, or escapes UPLOAD_DIR."
                ),
                status_code=422,
            )
        folder_rel = resolved_folder.relative_to(resolved_root).parts
        if not folder_rel or folder_rel[0] in (".deleting", ".staging"):
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset folder resides in staging/deletion space.",
                status_code=422,
            )
        if not resolved_file.is_relative_to(resolved_folder):
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message="DATASET_PATH_OR_PERMISSION_VIOLATION: Dataset file escapes its registered dataset folder.",
                status_code=422,
            )
        if dataset.type == DatasetType.RAW:
            try:
                dir_st = os.lstat(resolved_folder)
            except OSError as exc:
                raise DefineXmlValidationError(
                    code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                    message="DATASET_PATH_OR_PERMISSION_VIOLATION: RAW dataset folder is inaccessible.",
                    status_code=422,
                ) from exc
            if (
                stat.S_ISLNK(dir_st.st_mode)
                or not stat.S_ISDIR(dir_st.st_mode)
                or stat.S_IMODE(dir_st.st_mode) != RAW_DIR_READONLY_MODE
            ):
                raise DefineXmlValidationError(
                    code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                    message=(
                        "DATASET_PATH_OR_PERMISSION_VIOLATION: RAW dataset directory must hold "
                        f"read-only mode 0o555 (actual {oct(stat.S_IMODE(dir_st.st_mode))})."
                    ),
                    status_code=422,
                )
    elif dataset.type == DatasetType.RAW:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message="DATASET_PATH_OR_PERMISSION_VIOLATION: RAW dataset is missing folder_path.",
            status_code=422,
        )

    if dataset.type == DatasetType.RAW and stat.S_IMODE(file_st.st_mode) != RAW_FILE_READONLY_MODE:
        raise DefineXmlValidationError(
            code="DATASET_PATH_OR_PERMISSION_VIOLATION",
            message=(
                "DATASET_PATH_OR_PERMISSION_VIOLATION: RAW dataset file must hold read-only mode "
                f"0o444 (actual {oct(stat.S_IMODE(file_st.st_mode))})."
            ),
            status_code=422,
        )

    return resolved_root, resolved_file


def _format_origin_description(spec_version: str, origin: Optional[DefineXmlOriginInfo]) -> Optional[str]:
    if origin is None:
        return None
    parts = [f"[Define-XML {spec_version} Origin: {origin.badge}]"]
    if origin.description:
        parts.append(origin.description.strip())
    return " ".join(parts)


class DefineXmlService:
    """Read-only alignment inspector and explicit column-checked #17 backfill service."""

    @classmethod
    def _build_alignment(
        cls,
        *,
        db: Session,
        dataset: Dataset,
        ds_file: DatasetFile,
        verified_file_path: Path,
        parsed: ParsedDefineXml,
        item_group_oid: Optional[str] = None,
    ) -> Tuple[
        ParsedDefineItemGroup,
        Dict[str, ParsedDefineVariable],
        List[DefineXmlVariableAlignment],
        str,
        List[str],
        Dict[str, str],
        Dict[str, Optional[str]],
        Dict[str, DatasetVariable],
    ]:
        file_path = verified_file_path
        df = CodebookService.read_tabular_for_profiling(file_path)
        actual_columns = [str(c) for c in df.columns]
        inferred_map = CodebookService.extract_inferred_types(file_path, ds_file, df)
        intrinsic_labels = CodebookService.extract_intrinsic_labels(ds_file)

        overlays = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == dataset.id,
                DatasetVariable.file_id == ds_file.id,
            )
            .all()
        )
        overlay_by_col: Dict[str, DatasetVariable] = {ov.column_name: ov for ov in overlays}

        matched_group = _select_item_group(
            parsed,
            dataset_name=dataset.name,
            file_name=ds_file.original_name or ds_file.file_name,
            dataset_columns=actual_columns,
            item_group_oid=item_group_oid,
        )

        # Match Define-XML variables to dataset columns (exact first, then case-insensitive fallback)
        actual_exact: Set[str] = set(actual_columns)
        actual_upper_to_exact: Dict[str, str] = {}
        for col in actual_columns:
            actual_upper_to_exact.setdefault(col.upper(), col)

        matched_define_by_actual: Dict[str, ParsedDefineVariable] = {}
        define_only_vars: List[ParsedDefineVariable] = []

        for dvar in matched_group.variables:
            target_col: Optional[str] = None
            if dvar.resolved_name in actual_exact:
                target_col = dvar.resolved_name
            elif dvar.name in actual_exact:
                target_col = dvar.name
            elif dvar.resolved_name.upper() in actual_upper_to_exact:
                target_col = actual_upper_to_exact[dvar.resolved_name.upper()]
            elif dvar.name.upper() in actual_upper_to_exact:
                target_col = actual_upper_to_exact[dvar.name.upper()]

            if target_col is not None and target_col not in matched_define_by_actual:
                matched_define_by_actual[target_col] = dvar
            elif target_col is None:
                define_only_vars.append(dvar)

        alignments: List[DefineXmlVariableAlignment] = []

        for col_name in actual_columns:
            ov = overlay_by_col.get(col_name)
            intrinsic_lbl = intrinsic_labels.get(col_name)
            current_label = (
                ov.label if (ov is not None and ov.label is not None) else intrinsic_lbl
            )
            raw_current_vlabels = (
                dict(ov.value_labels)
                if (ov is not None and isinstance(ov.value_labels, dict) and ov.value_labels)
                else None
            )
            manual_fields = _detect_manual_override_fields(ov, intrinsic_lbl)
            has_manual = len(manual_fields) > 0

            dvar = matched_define_by_actual.get(col_name)
            if dvar is None:
                alignments.append(
                    DefineXmlVariableAlignment(
                        column_name=col_name,
                        alignment_status="dataset_only",
                        dataset_label=current_label,
                        # Q2-strict: no spec-declared CodeList -> never echo arbitrary overlay keys
                        current_value_labels=None,
                        has_manual_override=has_manual,
                        manual_override_fields=manual_fields,
                        can_apply=False,
                    )
                )
                continue

            define_lbl = dvar.label
            label_differs = bool(
                define_lbl and (current_label or "").strip() != define_lbl.strip()
            )
            cl = dvar.codelist
            codelist_differs = bool(
                cl is not None
                and cl.coded_values
                and (raw_current_vlabels or {}) != cl.coded_values
            )
            # Q2-strict: retain ONLY keys already declared in Define-XML CodeList (zero raw/unmapped keys)
            safe_current_vlabels: Optional[Dict[str, str]] = None
            if cl is not None and cl.coded_values and raw_current_vlabels:
                filtered_vl = {
                    k: v for k, v in raw_current_vlabels.items() if k in cl.coded_values
                }
                safe_current_vlabels = filtered_vl or None

            # Q2-strict unmapped code counting (integer counts ONLY; zero raw value echo!)
            checked_non_missing = 0
            unmapped_count = 0
            if cl is not None and cl.coded_values:
                raw_mcodes = ov.missing_codes if ov is not None else []
                exact_s, stripped_s, finite_nums = CodebookService._compile_sentinels(raw_mcodes)
                declared_keys = set(cl.coded_values.keys())
                declared_keys_stripped = {k.strip() for k in declared_keys}

                for cell in df[col_name].tolist():
                    if CodebookService._is_standard_null(cell):
                        continue
                    if CodebookService._is_sentinel_missing(cell, exact_s, stripped_s, finite_nums):
                        continue
                    checked_non_missing += 1
                    norm_key = CodebookService.normalize_cell_key(cell)
                    if norm_key not in declared_keys and norm_key.strip() not in declared_keys_stripped:
                        unmapped_count += 1

            can_apply = bool(
                define_lbl or dvar.origin is not None or (cl is not None and cl.coded_values)
            )
            alignments.append(
                DefineXmlVariableAlignment(
                    column_name=col_name,
                    define_name=dvar.resolved_name,
                    item_oid=dvar.oid,
                    alignment_status="matched",
                    dataset_label=current_label,
                    define_label=define_lbl,
                    label_differs=label_differs,
                    define_data_type=dvar.data_type,
                    suggested_icde_data_type=_suggest_icde_type(
                        dvar.data_type, bool(cl and cl.coded_values)
                    ),
                    origin=dvar.origin,
                    codelist=cl,
                    current_value_labels=safe_current_vlabels,
                    codelist_differs=codelist_differs,
                    checked_non_missing_count=checked_non_missing,
                    unmapped_code_count=unmapped_count,
                    has_manual_override=has_manual,
                    manual_override_fields=manual_fields,
                    can_apply=can_apply,
                )
            )

        for dvar in define_only_vars:
            alignments.append(
                DefineXmlVariableAlignment(
                    column_name=dvar.resolved_name,
                    define_name=dvar.resolved_name,
                    item_oid=dvar.oid,
                    alignment_status="define_only",
                    define_label=dvar.label,
                    define_data_type=dvar.data_type,
                    suggested_icde_data_type=_suggest_icde_type(
                        dvar.data_type, bool(dvar.codelist and dvar.codelist.coded_values)
                    ),
                    origin=dvar.origin,
                    codelist=dvar.codelist,
                    can_apply=False,
                )
            )

        codebook_rev = _compute_codebook_revision(
            actual_columns=actual_columns,
            inferred_map=inferred_map,
            intrinsic_labels=intrinsic_labels,
            overlay_by_col=overlay_by_col,
        )

        return (
            matched_group,
            matched_define_by_actual,
            alignments,
            codebook_rev,
            actual_columns,
            inferred_map,
            intrinsic_labels,
            overlay_by_col,
        )

    @classmethod
    def inspect_define_xml(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        xml_bytes: bytes,
        define_filename: Optional[str] = None,
        file_id: Optional[str] = None,
        item_group_oid: Optional[str] = None,
    ) -> DefineXmlInspectResponse:
        """Strictly read-only alignment inspection between uploaded Define-XML and dataset."""
        parsed = parse_define_xml(xml_bytes, filename=define_filename)
        ds_file, _ = CodebookService.resolve_target_file(db, dataset, file_id=file_id)
        resolved_root, verified_file_path = _resolve_verified_dataset_file_path(dataset, ds_file)

        guard = WorkspaceGuard(db, workspace_root=resolved_root)
        try:
            raw_snapshot = (
                guard.snapshot_raw_files([dataset.id], enforce_readonly_modes=True)
                if dataset.type == DatasetType.RAW
                else None
            )
        except ReadOnlyDatasetViolationError as exc:
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message=f"DATASET_PATH_OR_PERMISSION_VIOLATION: {exc}",
                status_code=422,
            ) from exc

        (
            matched_group,
            _,
            alignments,
            codebook_rev,
            _,
            _,
            _,
            _,
        ) = cls._build_alignment(
            db=db,
            dataset=dataset,
            ds_file=ds_file,
            verified_file_path=verified_file_path,
            parsed=parsed,
            item_group_oid=item_group_oid,
        )

        if raw_snapshot is not None:
            try:
                guard.verify_raw_files_unchanged(raw_snapshot)
            except ReadOnlyDatasetViolationError as exc:
                raise DefineXmlValidationError(
                    code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                    message=f"DATASET_PATH_OR_PERMISSION_VIOLATION: {exc}",
                    status_code=422,
                ) from exc

        matched_items = [a for a in alignments if a.alignment_status == "matched"]
        ds_only_cols = [a.column_name for a in alignments if a.alignment_status == "dataset_only"]
        def_only_cols = [a.column_name for a in alignments if a.alignment_status == "define_only"]

        group_options = [
            DefineXmlItemGroupOption(
                oid=ig.oid,
                name=ig.name,
                sas_dataset_name=ig.sas_dataset_name,
                description=ig.description,
                variable_count=len(ig.variables),
            )
            for ig in parsed.item_groups
        ]

        return DefineXmlInspectResponse(
            project_id=dataset.project_id or "",
            dataset_id=dataset.id,
            file_id=ds_file.id,
            filename=ds_file.original_name or ds_file.file_name,
            define_filename=parsed.safe_filename,
            define_sha256=parsed.sha256,
            spec_version=parsed.spec_version,
            define_version_attr=parsed.define_version_attr,
            odm_namespace=parsed.odm_namespace,
            def_namespace=parsed.def_namespace,
            matched_item_group_oid=matched_group.oid,
            matched_item_group_name=matched_group.name,
            available_item_groups=group_options,
            codebook_revision=codebook_rev,
            matched_count=len(matched_items),
            dataset_only_count=len(ds_only_cols),
            dataset_only_columns=ds_only_cols,
            define_only_count=len(def_only_cols),
            define_only_columns=def_only_cols,
            label_diff_count=sum(1 for a in matched_items if a.label_differs),
            codelist_column_count=sum(1 for a in matched_items if a.codelist is not None),
            total_unmapped_code_count=sum(a.unmapped_code_count for a in matched_items),
            manual_override_count=sum(1 for a in matched_items if a.has_manual_override),
            variables=alignments,
            governance_notice=DEFINE_XML_GOVERNANCE_NOTICE,
        )

    @classmethod
    def apply_define_xml(
        cls,
        db: Session,
        dataset: Dataset,
        *,
        xml_bytes: bytes,
        selected_columns: List[str],
        preserve_manual_overrides: bool = True,
        define_filename: Optional[str] = None,
        file_id: Optional[str] = None,
        item_group_oid: Optional[str] = None,
    ) -> DefineXmlApplyResponse:
        """
        Atomically backfill Define-XML metadata (label, def:Origin note, CodeList value_labels)
        into `#17` DatasetVariable rows strictly for explicitly checked `selected_columns`.
        """
        if not isinstance(selected_columns, list) or len(selected_columns) == 0:
            raise DefineXmlValidationError(
                code="EMPTY_SELECTED_COLUMNS",
                message="EMPTY_SELECTED_COLUMNS: At least one matched column must be explicitly checked.",
                status_code=422,
            )

        deduped_selected: List[str] = []
        seen_sel: Set[str] = set()
        for raw_col in selected_columns:
            if not isinstance(raw_col, str) or not raw_col.strip():
                raise DefineXmlValidationError(
                    code="INVALID_SELECTED_COLUMNS",
                    message="INVALID_SELECTED_COLUMNS: Selected column names must be non-empty strings.",
                    status_code=422,
                )
            col_key = raw_col.strip()
            if col_key not in seen_sel:
                seen_sel.add(col_key)
                deduped_selected.append(col_key)

        parsed = parse_define_xml(xml_bytes, filename=define_filename)
        ds_file, _ = CodebookService.resolve_target_file(db, dataset, file_id=file_id)
        resolved_root, verified_file_path = _resolve_verified_dataset_file_path(dataset, ds_file)

        guard = WorkspaceGuard(db, workspace_root=resolved_root)
        try:
            raw_snapshot = (
                guard.snapshot_raw_files([dataset.id], enforce_readonly_modes=True)
                if dataset.type == DatasetType.RAW
                else None
            )
        except ReadOnlyDatasetViolationError as exc:
            raise DefineXmlValidationError(
                code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                message=f"DATASET_PATH_OR_PERMISSION_VIOLATION: {exc}",
                status_code=422,
            ) from exc

        (
            matched_group,
            matched_define_by_actual,
            _,
            prev_revision,
            actual_columns,
            inferred_map,
            intrinsic_labels,
            overlay_by_col,
        ) = cls._build_alignment(
            db=db,
            dataset=dataset,
            ds_file=ds_file,
            verified_file_path=verified_file_path,
            parsed=parsed,
            item_group_oid=item_group_oid,
        )

        actual_col_order = {c: idx for idx, c in enumerate(actual_columns)}
        invalid_cols = [c for c in deduped_selected if c not in matched_define_by_actual]
        if invalid_cols:
            raise DefineXmlValidationError(
                code="INVALID_SELECTED_COLUMNS",
                message=(
                    "INVALID_SELECTED_COLUMNS: Selected columns must exist in both the dataset "
                    f"and matched Define-XML ItemGroupDef: {', '.join(invalid_cols)}"
                ),
                status_code=422,
                extra={"invalid_columns": invalid_cols},
            )

        now = datetime.utcnow()
        applied_results: List[DefineXmlAppliedColumnResult] = []
        preserved_count = 0

        try:
            for col_name in deduped_selected:
                dvar = matched_define_by_actual[col_name]
                row = overlay_by_col.get(col_name)
                intrinsic_lbl = intrinsic_labels.get(col_name)
                manual_fields = set(_detect_manual_override_fields(row, intrinsic_lbl))

                updated_fields: List[str] = []
                skipped_manual: List[str] = []

                next_label = row.label if row is not None else None
                define_owned_label: Optional[str] = None
                if row is not None and row.label and "label" not in manual_fields:
                    _, existing_sync = _parse_define_sync_marker(row.description)
                    if existing_sync and existing_sync.get("label"):
                        define_owned_label = row.label
                if dvar.label and dvar.label.strip():
                    candidate_label = dvar.label.strip()[:255]
                    if preserve_manual_overrides and "label" in manual_fields:
                        skipped_manual.append("label")
                    elif (next_label or "").strip() != candidate_label:
                        next_label = candidate_label
                        define_owned_label = candidate_label
                        updated_fields.append("label")

                next_vlabels = (
                    dict(row.value_labels)
                    if (row is not None and isinstance(row.value_labels, dict) and row.value_labels)
                    else None
                )
                define_owned_vlabels: Optional[Dict[str, str]] = None
                if next_vlabels and "value_labels" not in manual_fields:
                    _, existing_sync = _parse_define_sync_marker(row.description if row is not None else None)
                    if existing_sync and existing_sync.get("value_labels"):
                        define_owned_vlabels = next_vlabels
                if dvar.codelist is not None and dvar.codelist.coded_values:
                    candidate_vl = dict(dvar.codelist.coded_values)
                    if preserve_manual_overrides and "value_labels" in manual_fields:
                        skipped_manual.append("value_labels")
                    elif (next_vlabels or {}) != candidate_vl:
                        next_vlabels = candidate_vl
                        define_owned_vlabels = candidate_vl
                        updated_fields.append("value_labels")

                current_desc_body, _ = _parse_define_sync_marker(row.description if row is not None else None)
                next_desc = row.description if row is not None else None
                origin_note = _format_origin_description(parsed.spec_version, dvar.origin)
                desc_is_protected_manual = preserve_manual_overrides and "description" in manual_fields
                if origin_note:
                    if desc_is_protected_manual:
                        skipped_manual.append("description")
                    elif current_desc_body != origin_note:
                        updated_fields.append("description")
                        next_desc = _build_define_sync_description(
                            origin_body=origin_note,
                            define_owned_label=define_owned_label,
                            define_owned_vlabels=define_owned_vlabels,
                        )
                if updated_fields and not desc_is_protected_manual:
                    # Keep provenance hashes synchronized with Define-managed label/value_labels/origin
                    effective_body = (
                        origin_note
                        if (origin_note and ("description" in updated_fields or current_desc_body == origin_note))
                        else current_desc_body
                    )
                    next_desc = _build_define_sync_description(
                        origin_body=effective_body or None,
                        define_owned_label=define_owned_label,
                        define_owned_vlabels=define_owned_vlabels,
                    )

                if skipped_manual:
                    preserved_count += 1

                if updated_fields:
                    if row is None:
                        inferred_type = inferred_map.get(col_name, "text")
                        row = DatasetVariable(
                            dataset_id=dataset.id,
                            file_id=ds_file.id,
                            column_name=col_name,
                            column_order=actual_col_order[col_name],
                            inferred_data_type=inferred_type,
                            effective_data_type=inferred_type,
                            is_type_overridden=False,
                            label=next_label,
                            clinical_role="general",
                            value_labels=next_vlabels,
                            missing_codes=[],
                            description=next_desc,
                            created_at=now,
                            updated_at=now,
                        )
                        db.add(row)
                        overlay_by_col[col_name] = row
                    else:
                        row.column_order = actual_col_order[col_name]
                        row.label = next_label
                        row.value_labels = next_vlabels
                        row.description = next_desc
                        row.updated_at = now
                    dataset.updated_at = now

                applied_results.append(
                    DefineXmlAppliedColumnResult(
                        column_name=col_name,
                        updated_fields=updated_fields,
                        skipped_manual_override_fields=skipped_manual,
                    )
                )

            db.flush()
            if raw_snapshot is not None:
                try:
                    guard.verify_raw_files_unchanged(raw_snapshot)
                except ReadOnlyDatasetViolationError as exc:
                    raise DefineXmlValidationError(
                        code="DATASET_PATH_OR_PERMISSION_VIOLATION",
                        message=f"DATASET_PATH_OR_PERMISSION_VIOLATION: {exc}",
                        status_code=422,
                    ) from exc
            db.commit()
        except Exception:
            db.rollback()
            raise

        db.refresh(dataset)
        next_revision = _compute_codebook_revision(
            actual_columns=actual_columns,
            inferred_map=inferred_map,
            intrinsic_labels=intrinsic_labels,
            overlay_by_col=overlay_by_col,
        )

        # Q2-strict: NEVER embed DatasetVariableProfileResponse (frequencies[].value would echo raw cells)
        return DefineXmlApplyResponse(
            project_id=dataset.project_id or "",
            dataset_id=dataset.id,
            file_id=ds_file.id,
            filename=ds_file.original_name or ds_file.file_name,
            define_filename=parsed.safe_filename,
            define_sha256=parsed.sha256,
            spec_version=parsed.spec_version,
            matched_item_group_oid=matched_group.oid,
            matched_item_group_name=matched_group.name,
            preserve_manual_overrides=preserve_manual_overrides,
            applied_columns=applied_results,
            applied_count=sum(1 for r in applied_results if len(r.updated_fields) > 0),
            preserved_manual_override_count=preserved_count,
            previous_codebook_revision=prev_revision,
            codebook_revision=next_revision,
            codebook_revision_changed=next_revision != prev_revision,
            governance_notice=DEFINE_XML_GOVERNANCE_NOTICE,
        )
