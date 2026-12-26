"""
Hardened CDISC USDM v4.0 (DDF-RA v4.0.0) JSON read-only parser, security validator,
and dual-version field-level structural diff engine (`PIS-C30` / `qitong/ICDE#58`).

Security & Governance Guarantees:
- Zero external dependencies (pure Python stdlib `json`, `re`, `hashlib`).
- Iterative pre-flight nesting depth (`MAX_USDM_JSON_DEPTH = 32`) & container/node count
  (`MAX_USDM_JSON_NODES = 150_000`) scanner BEFORE `json.loads` (never relies on `RecursionError`).
- Strict `parse_constant` rejection of `NaN`, `Infinity`, `-Infinity` and duplicate-key rejection.
- Option A schema validation: enforces required USDM v4.0 root keys (`usdmVersion` matching `4.*`,
  `study`, `versions`/`studyVersions`, `studyDesigns`), while degrading gracefully with explicit
  `missing_optional_sections` and `warnings` when optional blocks (e.g. `estimands`) are absent.
- Strict read-only inspection: never mutates `0o444` files on disk and NEVER compiles or solidifies
  F06 cohort rules.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from app.schemas.usdm import (
    UsdmArmItem,
    UsdmDiffCounts,
    UsdmDiffItem,
    UsdmDiffStatus,
    UsdmEligibilityCategory,
    UsdmEligibilityCriterionItem,
    UsdmEncounterItem,
    UsdmEndpointItem,
    UsdmEpochItem,
    UsdmEstimandItem,
    UsdmFieldChange,
    UsdmIntercurrentEventItem,
    UsdmProtocolDiffResponse,
    UsdmProtocolStructureResponse,
    UsdmSectionDiffSummary,
    UsdmSectionName,
    UsdmStudyMetadata,
)

MAX_USDM_JSON_BYTES: int = 20 * 1024 * 1024  # 20 MB
MAX_USDM_JSON_DEPTH: int = 32
MAX_USDM_JSON_NODES: int = 150_000

USDM_READ_ONLY_NOTICE = (
    "Read-only CDISC USDM v4.0 digital protocol view (0o444 immutable source). "
    "Eligibility criteria and endpoints are displayed for inspection and revision diffing only "
    "and are NOT automatically compiled or solidified into F06 cohort rules."
)

_USDM_V4_VERSION_RE = re.compile(r"^4\.\d+(?:\.\d+)*$")
_WHITESPACE_RE = re.compile(r"\s+")

_OPTIONAL_SECTION_ORDER: Tuple[UsdmSectionName, ...] = (
    "arms",
    "epochs",
    "encounters",
    "eligibility_criteria",
    "endpoints",
    "estimands",
)

_SECTION_DIFF_FIELDS: Dict[UsdmSectionName, Tuple[str, ...]] = {
    "arms": ("identifier", "name", "label", "description", "arm_type", "data_origin_type", "design_name"),
    "epochs": ("identifier", "name", "label", "description", "epoch_type", "sequence_order", "design_name"),
    "encounters": (
        "identifier",
        "name",
        "label",
        "description",
        "encounter_type",
        "epoch_name",
        "timing_value",
        "window_before",
        "window_after",
        "window_label",
        "activities",
        "design_name",
    ),
    "eligibility_criteria": (
        "identifier",
        "name",
        "label",
        "category",
        "category_label",
        "text",
        "design_name",
    ),
    "endpoints": (
        "identifier",
        "name",
        "label",
        "description",
        "purpose",
        "level",
        "objective_name",
        "design_name",
    ),
    "estimands": (
        "identifier",
        "name",
        "label",
        "description",
        "population_summary",
        "treatment",
        "variable_of_interest",
        "summary_measure",
        "intercurrent_events",
        "design_name",
    ),
}

_SECTION_DISCRIMINATOR_FIELD: Dict[UsdmSectionName, Optional[str]] = {
    "arms": "arm_type",
    "epochs": "epoch_type",
    "encounters": "encounter_type",
    "eligibility_criteria": "category",
    "endpoints": "level",
    "estimands": None,
}


class UsdmValidationError(ValueError):
    """Structured fail-closed error raised BEFORE persisting invalid or hostile USDM JSON uploads."""

    def __init__(
        self,
        detail: str,
        *,
        code: str = "INVALID_USDM_SCHEMA",
        status_code: int = 422,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class ParsedUsdmDocument:
    """Validated USDM v4.0 structure plus pre-rendered bounded clause sections for `#15` TOC & BM25."""

    title: str
    usdm_version: str
    study: UsdmStudyMetadata
    arms: List[UsdmArmItem]
    epochs: List[UsdmEpochItem]
    encounters: List[UsdmEncounterItem]
    eligibility_criteria: List[UsdmEligibilityCriterionItem]
    endpoints: List[UsdmEndpointItem]
    estimands: List[UsdmEstimandItem]
    missing_optional_sections: List[UsdmSectionName]
    warnings: List[str]
    parse_warning: Optional[str]


def _scan_json_limits(text: str) -> None:
    """
    Iterative O(n) pre-flight structural scanner enforced strictly BEFORE `json.loads`.
    Prevents deep nesting bombs without ever risking Python `RecursionError`, and enforces
    an upper bound on structural nodes/containers.
    """
    depth = 0
    node_count = 0
    in_string = False
    escape = False

    for ch in text:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
            continue

        if ch == "{" or ch == "[":
            depth += 1
            node_count += 1
            if depth > MAX_USDM_JSON_DEPTH:
                raise UsdmValidationError(
                    f"USDM_JSON_DEPTH_EXCEEDED: JSON nesting depth exceeds maximum allowed limit ({MAX_USDM_JSON_DEPTH}).",
                    code="USDM_JSON_DEPTH_EXCEEDED",
                    status_code=400,
                )
            if node_count > MAX_USDM_JSON_NODES:
                raise UsdmValidationError(
                    f"USDM_JSON_NODE_LIMIT_EXCEEDED: JSON structural node count exceeds maximum limit ({MAX_USDM_JSON_NODES}).",
                    code="USDM_JSON_NODE_LIMIT_EXCEEDED",
                    status_code=400,
                )
        elif ch == "}" or ch == "]":
            if depth > 0:
                depth -= 1
        elif ch == ",":
            node_count += 1
            if node_count > MAX_USDM_JSON_NODES:
                raise UsdmValidationError(
                    f"USDM_JSON_NODE_LIMIT_EXCEEDED: JSON structural node count exceeds maximum limit ({MAX_USDM_JSON_NODES}).",
                    code="USDM_JSON_NODE_LIMIT_EXCEEDED",
                    status_code=400,
                )


def _reject_json_constant(constant_token: str) -> Any:
    raise UsdmValidationError(
        f"MALFORMED_USDM_JSON: Non-standard JSON constant '{constant_token}' is forbidden.",
        code="MALFORMED_USDM_JSON",
        status_code=400,
    )


def _parse_finite_float(token: str) -> float:
    val = float(token)
    if not math.isfinite(val):
        raise UsdmValidationError(
            f"MALFORMED_USDM_JSON: Non-finite numeric literal '{token}' is forbidden.",
            code="MALFORMED_USDM_JSON",
            status_code=400,
        )
    return val


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    obj: Dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise UsdmValidationError(
                f"MALFORMED_USDM_JSON: Duplicate JSON object key '{key}' is forbidden.",
                code="MALFORMED_USDM_JSON",
                status_code=400,
            )
        obj[key] = value
    return obj


def _parse_safe_json_object(raw_bytes: bytes) -> Dict[str, Any]:
    """Decode UTF-8 bytes, scan nesting/node limits iteratively, and parse JSON strictly."""
    if not raw_bytes:
        raise UsdmValidationError(
            "MALFORMED_USDM_JSON: Uploaded JSON file is empty (0 bytes).",
            code="MALFORMED_USDM_JSON",
            status_code=400,
        )
    if len(raw_bytes) > MAX_USDM_JSON_BYTES:
        raise UsdmValidationError(
            f"REFERENCE_FILE_TOO_LARGE: USDM JSON upload ({len(raw_bytes)} bytes) exceeds 20 MB limit.",
            code="REFERENCE_FILE_TOO_LARGE",
            status_code=400,
        )
    if b"\x00" in raw_bytes:
        raise UsdmValidationError(
            "BINARY_DISGUISE_FORBIDDEN: Binary NUL byte detected in JSON upload.",
            code="BINARY_DISGUISE_FORBIDDEN",
            status_code=400,
        )

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UsdmValidationError(
            "INVALID_REFERENCE_ENCODING: USDM JSON must be valid UTF-8 encoded text.",
            code="INVALID_REFERENCE_ENCODING",
            status_code=400,
        ) from exc

    stripped = text.strip()
    if not stripped:
        raise UsdmValidationError(
            "MALFORMED_USDM_JSON: Uploaded JSON file contains only whitespace.",
            code="MALFORMED_USDM_JSON",
            status_code=400,
        )

    # Pre-flight depth & node guard BEFORE json.loads
    _scan_json_limits(stripped)

    try:
        parsed = json.loads(
            stripped,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_float,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except UsdmValidationError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise UsdmValidationError(
            f"MALFORMED_USDM_JSON: Invalid JSON syntax: {exc}",
            code="MALFORMED_USDM_JSON",
            status_code=400,
        ) from exc

    if not isinstance(parsed, dict):
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: USDM v4.0 root payload must be a JSON object.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    return parsed


def _clean_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return str(value)
    return None


def _extract_code_label(value: Any) -> Optional[str]:
    """Normalize USDM Code objects `{code, decode, codeSystem}` or plain strings to a readable label."""
    if value is None:
        return None
    if isinstance(value, str):
        return _clean_str(value)
    if isinstance(value, dict):
        decode = _clean_str(value.get("decode"))
        code = _clean_str(value.get("code"))
        if decode and code and decode.lower() != code.lower():
            return f"{decode} ({code})"
        return decode or code or _clean_str(value.get("name")) or _clean_str(value.get("label"))
    return _clean_str(value)


def _normalize_key_token(value: Optional[str]) -> str:
    if not value:
        return ""
    return _WHITESPACE_RE.sub(" ", value.strip()).lower()


def _make_stable_key(
    *,
    item_id: Optional[str],
    identifier: Optional[str] = None,
    name: Optional[str] = None,
    discriminator: Optional[str] = None,
    fallback_prefix: str,
    seen_counts: Dict[str, int],
) -> str:
    """
    Build a deterministic, collision-free entity key for cross-version structural diffing.
    Priority: `id` -> `identifier` -> normalized `name` (+ discriminator) -> positional fallback.
    """
    if item_id:
        base_key = f"id:{item_id.strip()}"
    elif identifier:
        base_key = f"ident:{_normalize_key_token(identifier)}"
    elif name:
        norm_name = _normalize_key_token(name)
        norm_disc = _normalize_key_token(discriminator)
        base_key = f"name:{norm_name}|{norm_disc}" if norm_disc else f"name:{norm_name}"
    else:
        base_key = f"{fallback_prefix}:unnamed"

    count = seen_counts.get(base_key, 0) + 1
    seen_counts[base_key] = count
    if count == 1:
        return base_key
    return f"{base_key}#{count}"


def _require_optional_list_of_dicts(
    container: Dict[str, Any],
    field_name: str,
    *,
    context: str,
) -> List[Dict[str, Any]]:
    raw = container.get(field_name)
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise UsdmValidationError(
            f"INVALID_USDM_SCHEMA: Expected '{field_name}' in {context} to be a JSON array.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    items: List[Dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise UsdmValidationError(
                f"INVALID_USDM_SCHEMA: Expected '{field_name}[{idx}]' in {context} to be a JSON object.",
                code="INVALID_USDM_SCHEMA",
                status_code=422,
            )
        items.append(entry)
    return items


def _normalize_eligibility_category(raw_category: Any) -> Tuple[UsdmEligibilityCategory, Optional[str]]:
    label = _extract_code_label(raw_category)
    lowered = (label or "").lower()
    if "incl" in lowered or "纳入" in lowered:
        return "inclusion", label or "Inclusion"
    if "excl" in lowered or "排除" in lowered:
        return "exclusion", label or "Exclusion"
    return "other", label


def _format_window_label(
    *,
    explicit_label: Optional[str],
    window_before: Optional[str],
    window_after: Optional[str],
) -> Optional[str]:
    if explicit_label:
        return explicit_label
    parts: List[str] = []
    if window_before:
        parts.append(f"-{window_before.lstrip('-+')}")
    if window_after:
        parts.append(f"+{window_after.lstrip('-+')}")
    return " / ".join(parts) if parts else None


def _resolve_active_study_version(
    root: Dict[str, Any],
) -> Tuple[str, Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """
    Strictly validate CDISC USDM v4.0 required root envelope keys (Option A):
    - `usdmVersion`: string matching `4.*` (`4.0`, `4.0.0`, etc.; bare `4` is rejected)
    - `study`: JSON object
    - `study.versions` OR `study.studyVersions` OR root `studyVersions`: non-empty list of objects
    - active studyVersion `studyDesigns`: non-empty list of objects
    """
    raw_version = root.get("usdmVersion")
    if not isinstance(raw_version, str) or not _USDM_V4_VERSION_RE.match(raw_version.strip()):
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: Required root key 'usdmVersion' must be a CDISC USDM v4.x string (e.g. '4.0.0').",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    usdm_version = raw_version.strip()

    study = root.get("study")
    if not isinstance(study, dict):
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: Required root key 'study' must be a JSON object.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )

    versions_raw = (
        study.get("versions")
        if "versions" in study
        else study.get("studyVersions")
        if "studyVersions" in study
        else root.get("studyVersions")
    )
    if not isinstance(versions_raw, list) or len(versions_raw) == 0:
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: Required USDM v4.0 'study.versions' (or 'studyVersions') must be a non-empty array.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    if not isinstance(versions_raw[0], dict):
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: Active USDM studyVersion entry must be a JSON object.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    active_version: Dict[str, Any] = versions_raw[0]

    designs_raw = active_version.get("studyDesigns")
    if not isinstance(designs_raw, list) or len(designs_raw) == 0:
        raise UsdmValidationError(
            "INVALID_USDM_SCHEMA: Required USDM v4.0 'studyDesigns' must be a non-empty array.",
            code="INVALID_USDM_SCHEMA",
            status_code=422,
        )
    designs: List[Dict[str, Any]] = []
    for idx, d in enumerate(designs_raw):
        if not isinstance(d, dict):
            raise UsdmValidationError(
                f"INVALID_USDM_SCHEMA: 'studyDesigns[{idx}]' must be a JSON object.",
                code="INVALID_USDM_SCHEMA",
                status_code=422,
            )
        designs.append(d)

    return usdm_version, study, active_version, designs


def parse_usdm_v4_bytes(
    raw_bytes: bytes,
    *,
    fallback_title: str = "USDM Protocol",
) -> ParsedUsdmDocument:
    """
    Validate raw bytes as a CDISC USDM v4.0 JSON protocol and extract all four canonical
    read-only design views (Arms, Epochs/SoA, Eligibility Criteria, Endpoints/Estimands)
    plus graceful Option A degradation metadata for absent optional sections.
    """
    root = _parse_safe_json_object(raw_bytes)
    usdm_version, study, active_version, designs = _resolve_active_study_version(root)

    study_name = (
        _clean_str(study.get("name"))
        or _clean_str(study.get("label"))
        or _clean_str(active_version.get("name"))
        or fallback_title
    )
    study_meta = UsdmStudyMetadata(
        usdm_version=usdm_version,
        study_id=_clean_str(study.get("id")),
        study_name=study_name,
        study_label=_clean_str(study.get("label")),
        study_description=_clean_str(study.get("description")),
        version_identifier=_clean_str(active_version.get("versionIdentifier")),
        rationale=_clean_str(active_version.get("rationale")),
        system_name=_clean_str(root.get("systemName")),
        system_version=_clean_str(root.get("systemVersion")),
        study_design_count=len(designs),
    )

    # Global eligibilityCriterionItems dictionary lookup (USDM v4.0 studyVersion-level registry)
    criterion_items_by_id: Dict[str, Dict[str, Any]] = {}
    global_criterion_items = _require_optional_list_of_dicts(
        active_version, "eligibilityCriterionItems", context="studyVersion"
    )
    for item in global_criterion_items:
        cid = _clean_str(item.get("id"))
        if cid:
            criterion_items_by_id[cid] = item

    # Global intervention lookup for estimand treatment resolution
    interventions_by_id: Dict[str, str] = {}
    for iv in _require_optional_list_of_dicts(
        active_version, "studyInterventions", context="studyVersion"
    ):
        iv_id = _clean_str(iv.get("id"))
        iv_name = _clean_str(iv.get("name")) or _clean_str(iv.get("label"))
        if iv_id and iv_name:
            interventions_by_id[iv_id] = iv_name

    arms: List[UsdmArmItem] = []
    epochs: List[UsdmEpochItem] = []
    encounters: List[UsdmEncounterItem] = []
    eligibility_criteria: List[UsdmEligibilityCriterionItem] = []
    endpoints: List[UsdmEndpointItem] = []
    estimands: List[UsdmEstimandItem] = []

    arm_keys: Dict[str, int] = {}
    epoch_keys: Dict[str, int] = {}
    encounter_keys: Dict[str, int] = {}
    criteria_keys: Dict[str, int] = {}
    endpoint_keys: Dict[str, int] = {}
    estimand_keys: Dict[str, int] = {}

    for design_idx, design in enumerate(designs):
        design_ctx = f"studyDesigns[{design_idx}]"
        design_name = _clean_str(design.get("name")) or _clean_str(design.get("label"))

        # Design-local criterion items & interventions (optional variants)
        design_criterion_items = _require_optional_list_of_dicts(
            design, "eligibilityCriterionItems", context=design_ctx
        )
        for item in design_criterion_items:
            cid = _clean_str(item.get("id"))
            if cid:
                criterion_items_by_id[cid] = item

        for iv in _require_optional_list_of_dicts(
            design, "studyInterventions", context=design_ctx
        ):
            iv_id = _clean_str(iv.get("id"))
            iv_name = _clean_str(iv.get("name")) or _clean_str(iv.get("label"))
            if iv_id and iv_name:
                interventions_by_id[iv_id] = iv_name

        # 1. Study Arms
        for raw_arm in _require_optional_list_of_dicts(design, "arms", context=design_ctx):
            arm_id = _clean_str(raw_arm.get("id"))
            arm_identifier = _clean_str(raw_arm.get("identifier"))
            arm_name = _clean_str(raw_arm.get("name")) or _clean_str(raw_arm.get("label")) or "Unnamed Arm"
            arm_type = _extract_code_label(raw_arm.get("type"))
            arms.append(
                UsdmArmItem(
                    key=_make_stable_key(
                        item_id=arm_id,
                        identifier=arm_identifier,
                        name=arm_name,
                        discriminator=arm_type,
                        fallback_prefix="arm",
                        seen_counts=arm_keys,
                    ),
                    id=arm_id,
                    identifier=arm_identifier,
                    name=arm_name,
                    label=_clean_str(raw_arm.get("label")),
                    description=_clean_str(raw_arm.get("description")),
                    arm_type=arm_type,
                    data_origin_type=_extract_code_label(raw_arm.get("dataOriginType")),
                    design_name=design_name,
                )
            )

        # 2. Epochs & Schedule of Activities (Encounters, Timelines, Timings, Activities)
        epoch_name_by_id: Dict[str, str] = {}
        raw_epochs = _require_optional_list_of_dicts(design, "epochs", context=design_ctx)
        for seq_idx, raw_epoch in enumerate(raw_epochs, start=1):
            ep_id = _clean_str(raw_epoch.get("id"))
            ep_identifier = _clean_str(raw_epoch.get("identifier"))
            ep_name = _clean_str(raw_epoch.get("name")) or _clean_str(raw_epoch.get("label")) or f"Epoch {seq_idx}"
            ep_type = _extract_code_label(raw_epoch.get("type"))
            seq_val = raw_epoch.get("sequenceOrder")
            if isinstance(seq_val, bool) or not isinstance(seq_val, int):
                seq_val = seq_idx
            if ep_id:
                epoch_name_by_id[ep_id] = ep_name
            epochs.append(
                UsdmEpochItem(
                    key=_make_stable_key(
                        item_id=ep_id,
                        identifier=ep_identifier,
                        name=ep_name,
                        discriminator=ep_type,
                        fallback_prefix="epoch",
                        seen_counts=epoch_keys,
                    ),
                    id=ep_id,
                    identifier=ep_identifier,
                    name=ep_name,
                    label=_clean_str(raw_epoch.get("label")),
                    description=_clean_str(raw_epoch.get("description")),
                    epoch_type=ep_type,
                    sequence_order=seq_val,
                    design_name=design_name,
                )
            )

        activity_name_by_id: Dict[str, str] = {}
        for raw_act in _require_optional_list_of_dicts(design, "activities", context=design_ctx):
            act_id = _clean_str(raw_act.get("id"))
            act_name = _clean_str(raw_act.get("name")) or _clean_str(raw_act.get("label"))
            if act_id and act_name:
                activity_name_by_id[act_id] = act_name

        # Build SoA instance & timing lookup maps keyed by encounterId
        encounter_epoch_from_soa: Dict[str, str] = {}
        encounter_activities_from_soa: Dict[str, List[str]] = {}
        encounter_timing_from_soa: Dict[str, Dict[str, Optional[str]]] = {}

        design_timings = _require_optional_list_of_dicts(design, "timings", context=design_ctx)
        timings_by_instance: Dict[str, Dict[str, Any]] = {}
        for t in design_timings:
            for ref_key in ("relativeFromScheduledInstanceId", "relativeToScheduledInstanceId", "encounterId"):
                ref_id = _clean_str(t.get(ref_key))
                if ref_id and ref_id not in timings_by_instance:
                    timings_by_instance[ref_id] = t

        for raw_tl in _require_optional_list_of_dicts(design, "scheduleTimelines", context=design_ctx):
            tl_timings = _require_optional_list_of_dicts(raw_tl, "timings", context=f"{design_ctx}.scheduleTimelines")
            for t in tl_timings:
                for ref_key in ("relativeFromScheduledInstanceId", "relativeToScheduledInstanceId", "encounterId"):
                    ref_id = _clean_str(t.get(ref_key))
                    if ref_id and ref_id not in timings_by_instance:
                        timings_by_instance[ref_id] = t

            for inst in _require_optional_list_of_dicts(raw_tl, "instances", context=f"{design_ctx}.scheduleTimelines"):
                enc_id = _clean_str(inst.get("encounterId"))
                inst_id = _clean_str(inst.get("id"))
                if not enc_id:
                    continue
                ep_id = _clean_str(inst.get("epochId"))
                if ep_id and ep_id in epoch_name_by_id and enc_id not in encounter_epoch_from_soa:
                    encounter_epoch_from_soa[enc_id] = epoch_name_by_id[ep_id]

                act_ids = inst.get("activityIds")
                if isinstance(act_ids, list):
                    bucket = encounter_activities_from_soa.setdefault(enc_id, [])
                    for aid in act_ids:
                        aid_s = _clean_str(aid)
                        if aid_s:
                            resolved_act = activity_name_by_id.get(aid_s, aid_s)
                            if resolved_act not in bucket:
                                bucket.append(resolved_act)

                matched_timing = (
                    timings_by_instance.get(inst_id or "")
                    or timings_by_instance.get(enc_id)
                )
                if matched_timing and enc_id not in encounter_timing_from_soa:
                    encounter_timing_from_soa[enc_id] = {
                        "timing_value": _clean_str(matched_timing.get("valueLabel"))
                        or _clean_str(matched_timing.get("value")),
                        "window_before": _clean_str(matched_timing.get("windowLower"))
                        or _clean_str(matched_timing.get("windowBefore")),
                        "window_after": _clean_str(matched_timing.get("windowUpper"))
                        or _clean_str(matched_timing.get("windowAfter")),
                        "window_label": _clean_str(matched_timing.get("windowLabel")),
                    }

        for raw_enc in _require_optional_list_of_dicts(design, "encounters", context=design_ctx):
            enc_id = _clean_str(raw_enc.get("id"))
            enc_identifier = _clean_str(raw_enc.get("identifier"))
            enc_name = _clean_str(raw_enc.get("name")) or _clean_str(raw_enc.get("label")) or "Unnamed Encounter"
            enc_type = _extract_code_label(raw_enc.get("type"))
            direct_ep_id = _clean_str(raw_enc.get("epochId"))
            epoch_name = (
                (epoch_name_by_id.get(direct_ep_id) if direct_ep_id else None)
                or _clean_str(raw_enc.get("epochName"))
                or (encounter_epoch_from_soa.get(enc_id) if enc_id else None)
            )

            soa_timing = encounter_timing_from_soa.get(enc_id or "", {})
            direct_timing = raw_enc.get("timing") if isinstance(raw_enc.get("timing"), dict) else {}
            timing_value = (
                _clean_str(raw_enc.get("timingValue"))
                or _clean_str(direct_timing.get("valueLabel"))
                or _clean_str(direct_timing.get("value"))
                or soa_timing.get("timing_value")
            )
            window_before = (
                _clean_str(raw_enc.get("windowBefore"))
                or _clean_str(raw_enc.get("windowLower"))
                or _clean_str(direct_timing.get("windowBefore"))
                or _clean_str(direct_timing.get("windowLower"))
                or soa_timing.get("window_before")
            )
            window_after = (
                _clean_str(raw_enc.get("windowAfter"))
                or _clean_str(raw_enc.get("windowUpper"))
                or _clean_str(direct_timing.get("windowAfter"))
                or _clean_str(direct_timing.get("windowUpper"))
                or soa_timing.get("window_after")
            )
            window_label = _format_window_label(
                explicit_label=(
                    _clean_str(raw_enc.get("windowLabel"))
                    or _clean_str(direct_timing.get("windowLabel"))
                    or soa_timing.get("window_label")
                ),
                window_before=window_before,
                window_after=window_after,
            )

            # Collect activities from SoA timeline + optional direct activityIds/activities on encounter
            enc_activities: List[str] = list(encounter_activities_from_soa.get(enc_id or "", []))
            direct_act_ids = raw_enc.get("activityIds")
            if isinstance(direct_act_ids, list):
                for aid in direct_act_ids:
                    aid_s = _clean_str(aid)
                    if aid_s:
                        resolved_act = activity_name_by_id.get(aid_s, aid_s)
                        if resolved_act not in enc_activities:
                            enc_activities.append(resolved_act)
            direct_acts = raw_enc.get("activities")
            if isinstance(direct_acts, list):
                for act_entry in direct_acts:
                    act_label = (
                        _clean_str(act_entry.get("name")) or _clean_str(act_entry.get("label"))
                        if isinstance(act_entry, dict)
                        else _clean_str(act_entry)
                    )
                    if act_label and act_label not in enc_activities:
                        enc_activities.append(act_label)

            encounters.append(
                UsdmEncounterItem(
                    key=_make_stable_key(
                        item_id=enc_id,
                        identifier=enc_identifier,
                        name=enc_name,
                        discriminator=enc_type,
                        fallback_prefix="encounter",
                        seen_counts=encounter_keys,
                    ),
                    id=enc_id,
                    identifier=enc_identifier,
                    name=enc_name,
                    label=_clean_str(raw_enc.get("label")),
                    description=_clean_str(raw_enc.get("description")),
                    encounter_type=enc_type,
                    epoch_name=epoch_name,
                    timing_value=timing_value,
                    window_before=window_before,
                    window_after=window_after,
                    window_label=window_label,
                    activities=enc_activities,
                    design_name=design_name,
                )
            )

        # 3. Eligibility Criteria (supports design.eligibilityCriteria + criterionItemId lookup)
        raw_criteria = _require_optional_list_of_dicts(design, "eligibilityCriteria", context=design_ctx)
        for raw_crit in raw_criteria:
            crit_id = _clean_str(raw_crit.get("id"))
            item_ref_id = _clean_str(raw_crit.get("criterionItemId"))
            ref_item = criterion_items_by_id.get(item_ref_id) if item_ref_id else None

            identifier = _clean_str(raw_crit.get("identifier")) or (
                _clean_str(ref_item.get("identifier")) if ref_item else None
            )
            crit_name = (
                _clean_str(raw_crit.get("name"))
                or (ref_item and _clean_str(ref_item.get("name")))
                or identifier
                or "Unnamed Criterion"
            )
            crit_label = _clean_str(raw_crit.get("label")) or (
                _clean_str(ref_item.get("label")) if ref_item else None
            )
            category, category_label = _normalize_eligibility_category(
                raw_crit.get("category")
                if raw_crit.get("category") is not None
                else (ref_item.get("category") if ref_item else None)
            )
            crit_text = (
                _clean_str(raw_crit.get("text"))
                or (ref_item and _clean_str(ref_item.get("text")))
                or _clean_str(raw_crit.get("description"))
                or crit_label
                or crit_name
            )
            eligibility_criteria.append(
                UsdmEligibilityCriterionItem(
                    key=_make_stable_key(
                        item_id=crit_id,
                        identifier=identifier,
                        name=crit_name,
                        discriminator=category,
                        fallback_prefix="criterion",
                        seen_counts=criteria_keys,
                    ),
                    id=crit_id,
                    identifier=identifier,
                    name=crit_name,
                    label=crit_label,
                    category=category,
                    category_label=category_label,
                    text=crit_text,
                    design_name=design_name,
                )
            )

        # 4. Endpoints (from objectives[].endpoints[] and optional direct design.endpoints[])
        endpoints_by_id: Dict[str, str] = {}
        raw_objectives = _require_optional_list_of_dicts(design, "objectives", context=design_ctx)
        for obj_idx, raw_obj in enumerate(raw_objectives):
            obj_name = _clean_str(raw_obj.get("name")) or _clean_str(raw_obj.get("label")) or _clean_str(raw_obj.get("text"))
            obj_level = _extract_code_label(raw_obj.get("level"))
            for raw_ep in _require_optional_list_of_dicts(
                raw_obj, "endpoints", context=f"{design_ctx}.objectives[{obj_idx}]"
            ):
                ep_id = _clean_str(raw_ep.get("id"))
                ep_identifier = _clean_str(raw_ep.get("identifier"))
                ep_name = _clean_str(raw_ep.get("name")) or _clean_str(raw_ep.get("label")) or "Unnamed Endpoint"
                ep_level = _extract_code_label(raw_ep.get("level")) or obj_level
                if ep_id:
                    endpoints_by_id[ep_id] = ep_name
                endpoints.append(
                    UsdmEndpointItem(
                        key=_make_stable_key(
                            item_id=ep_id,
                            identifier=ep_identifier,
                            name=ep_name,
                            discriminator=ep_level,
                            fallback_prefix="endpoint",
                            seen_counts=endpoint_keys,
                        ),
                        id=ep_id,
                        identifier=ep_identifier,
                        name=ep_name,
                        label=_clean_str(raw_ep.get("label")),
                        description=_clean_str(raw_ep.get("description")) or _clean_str(raw_ep.get("text")),
                        purpose=_clean_str(raw_ep.get("purpose")),
                        level=ep_level,
                        objective_name=obj_name,
                        design_name=design_name,
                    )
                )

        for raw_ep in _require_optional_list_of_dicts(design, "endpoints", context=design_ctx):
            ep_id = _clean_str(raw_ep.get("id"))
            ep_identifier = _clean_str(raw_ep.get("identifier"))
            ep_name = _clean_str(raw_ep.get("name")) or _clean_str(raw_ep.get("label")) or "Unnamed Endpoint"
            ep_level = _extract_code_label(raw_ep.get("level"))
            if ep_id:
                endpoints_by_id[ep_id] = ep_name
            endpoints.append(
                UsdmEndpointItem(
                    key=_make_stable_key(
                        item_id=ep_id,
                        identifier=ep_identifier,
                        name=ep_name,
                        discriminator=ep_level,
                        fallback_prefix="endpoint",
                        seen_counts=endpoint_keys,
                    ),
                    id=ep_id,
                    identifier=ep_identifier,
                    name=ep_name,
                    label=_clean_str(raw_ep.get("label")),
                    description=_clean_str(raw_ep.get("description")) or _clean_str(raw_ep.get("text")),
                    purpose=_clean_str(raw_ep.get("purpose")),
                    level=ep_level,
                    objective_name=_clean_str(raw_ep.get("objectiveName")),
                    design_name=design_name,
                )
            )

        # 5. Estimands (ICH E9(R1) optional section in studyDesigns[].estimands[])
        for raw_est in _require_optional_list_of_dicts(design, "estimands", context=design_ctx):
            est_id = _clean_str(raw_est.get("id"))
            est_identifier = _clean_str(raw_est.get("identifier"))
            est_name = _clean_str(raw_est.get("name")) or _clean_str(raw_est.get("label")) or "Unnamed Estimand"

            treatment_val = _clean_str(raw_est.get("treatment"))
            if not treatment_val:
                iv_ids = raw_est.get("interventionIds")
                if isinstance(iv_ids, list) and iv_ids:
                    resolved = [
                        interventions_by_id.get(_clean_str(x) or "", _clean_str(x) or "")
                        for x in iv_ids
                        if _clean_str(x)
                    ]
                    treatment_val = ", ".join(resolved) if resolved else None

            voi_id = _clean_str(raw_est.get("variableOfInterestId"))
            variable_of_interest = (
                _clean_str(raw_est.get("variableOfInterest"))
                or (endpoints_by_id.get(voi_id, voi_id) if voi_id else None)
            )

            ice_items: List[UsdmIntercurrentEventItem] = []
            for raw_ice in _require_optional_list_of_dicts(
                raw_est, "intercurrentEvents", context=f"{design_ctx}.estimands"
            ):
                ice_name = _clean_str(raw_ice.get("name")) or _clean_str(raw_ice.get("label")) or "Intercurrent Event"
                ice_items.append(
                    UsdmIntercurrentEventItem(
                        id=_clean_str(raw_ice.get("id")),
                        name=ice_name,
                        text=_clean_str(raw_ice.get("text")) or _clean_str(raw_ice.get("description")),
                        strategy=_extract_code_label(raw_ice.get("strategy")),
                    )
                )

            estimands.append(
                UsdmEstimandItem(
                    key=_make_stable_key(
                        item_id=est_id,
                        identifier=est_identifier,
                        name=est_name,
                        fallback_prefix="estimand",
                        seen_counts=estimand_keys,
                    ),
                    id=est_id,
                    identifier=est_identifier,
                    name=est_name,
                    label=_clean_str(raw_est.get("label")),
                    description=_clean_str(raw_est.get("description")),
                    population_summary=_clean_str(raw_est.get("populationSummary")),
                    treatment=treatment_val,
                    variable_of_interest=variable_of_interest,
                    summary_measure=_clean_str(raw_est.get("summaryMeasure")),
                    intercurrent_events=ice_items,
                    design_name=design_name,
                )
            )

    # Fallback: if studyDesigns[].eligibilityCriteria[] was absent, synthesize from global eligibilityCriterionItems[]
    if not eligibility_criteria and global_criterion_items:
        for raw_item in global_criterion_items:
            cid = _clean_str(raw_item.get("id"))
            identifier = _clean_str(raw_item.get("identifier"))
            cname = _clean_str(raw_item.get("name")) or identifier or "Unnamed Criterion"
            category, category_label = _normalize_eligibility_category(raw_item.get("category"))
            ctext = _clean_str(raw_item.get("text")) or _clean_str(raw_item.get("label")) or cname
            eligibility_criteria.append(
                UsdmEligibilityCriterionItem(
                    key=_make_stable_key(
                        item_id=cid,
                        identifier=identifier,
                        name=cname,
                        discriminator=category,
                        fallback_prefix="criterion",
                        seen_counts=criteria_keys,
                    ),
                    id=cid,
                    identifier=identifier,
                    name=cname,
                    label=_clean_str(raw_item.get("label")),
                    category=category,
                    category_label=category_label,
                    text=ctext,
                    design_name=None,
                )
            )

    # Option A graceful degradation for missing/empty optional sections
    section_lists: Dict[UsdmSectionName, Sequence[Any]] = {
        "arms": arms,
        "epochs": epochs,
        "encounters": encounters,
        "eligibility_criteria": eligibility_criteria,
        "endpoints": endpoints,
        "estimands": estimands,
    }
    missing_optional: List[UsdmSectionName] = []
    warnings: List[str] = []
    for sec_name in _OPTIONAL_SECTION_ORDER:
        if len(section_lists[sec_name]) == 0:
            missing_optional.append(sec_name)
            warnings.append(
                f"Optional USDM v4.0 section '{sec_name}' is absent or empty; degraded to read-only empty state."
            )

    parse_warning: Optional[str] = None
    if missing_optional:
        joined = ", ".join(missing_optional)
        parse_warning = (
            f"CDISC USDM v{usdm_version} parsed with partial degradation: "
            f"missing optional section(s): {joined}."
        )

    title_display = study_meta.study_label or study_meta.study_name or fallback_title
    return ParsedUsdmDocument(
        title=title_display[:255],
        usdm_version=usdm_version,
        study=study_meta,
        arms=arms,
        epochs=epochs,
        encounters=encounters,
        eligibility_criteria=eligibility_criteria,
        endpoints=endpoints,
        estimands=estimands,
        missing_optional_sections=missing_optional,
        warnings=warnings,
        parse_warning=parse_warning,
    )


def build_usdm_structure_response(
    parsed: ParsedUsdmDocument,
    *,
    reference_id: str,
    project_id: str,
    filename: str,
    sha256: str,
    file_size: int,
) -> UsdmProtocolStructureResponse:
    return UsdmProtocolStructureResponse(
        reference_id=reference_id,
        project_id=project_id,
        filename=filename,
        sha256=sha256,
        file_size=file_size,
        usdm_version=parsed.usdm_version,
        study=parsed.study,
        arms=parsed.arms,
        epochs=parsed.epochs,
        encounters=parsed.encounters,
        eligibility_criteria=parsed.eligibility_criteria,
        endpoints=parsed.endpoints,
        estimands=parsed.estimands,
        missing_optional_sections=parsed.missing_optional_sections,
        warnings=parsed.warnings,
        read_only_notice=USDM_READ_ONLY_NOTICE,
    )


def render_usdm_searchable_sections(parsed: ParsedUsdmDocument) -> List[Tuple[int, Optional[str], str, str, str]]:
    """
    Render deterministic plain-text clinical summary blocks for `#15` `ReferenceSection`
    so USDM `.json` files participate in TOC navigation, pure local Okapi BM25 search,
    and `@references/<filename>` chat citations without adding new DB tables.

    Returns tuples of `(heading_level, section_number, heading_title, section_path, body_text)`.
    """
    rendered: List[Tuple[int, Optional[str], str, str, str]] = []

    overview_lines = [
        f"CDISC USDM Version: {parsed.usdm_version}",
        f"Study Name: {parsed.study.study_name}",
    ]
    if parsed.study.study_label:
        overview_lines.append(f"Study Label: {parsed.study.study_label}")
    if parsed.study.version_identifier:
        overview_lines.append(f"Protocol Version: {parsed.study.version_identifier}")
    if parsed.study.study_description:
        overview_lines.append(f"Description: {parsed.study.study_description}")
    if parsed.study.rationale:
        overview_lines.append(f"Amendment Rationale: {parsed.study.rationale}")
    rendered.append(
        (1, "1", "Study Overview (USDM v4.0)", "1 Study Overview (USDM v4.0)", "\n".join(overview_lines))
    )

    if parsed.arms:
        arm_lines = []
        for arm in parsed.arms:
            parts = [f"- {arm.name}"]
            if arm.arm_type:
                parts.append(f"[{arm.arm_type}]")
            if arm.label and arm.label != arm.name:
                parts.append(f"({arm.label})")
            if arm.description:
                parts.append(f": {arm.description}")
            arm_lines.append(" ".join(parts))
        rendered.append((2, "2", "Study Arms", "2 Study Arms", "\n".join(arm_lines)))

    if parsed.epochs or parsed.encounters:
        soa_lines: List[str] = []
        if parsed.epochs:
            soa_lines.append("Epochs:")
            for ep in parsed.epochs:
                desc = f" — {ep.description}" if ep.description else ""
                ep_type = f" [{ep.epoch_type}]" if ep.epoch_type else ""
                soa_lines.append(f"- {ep.sequence_order or ''}. {ep.name}{ep_type}{desc}")
        if parsed.encounters:
            soa_lines.append("Visits / Schedule of Activities:")
            for enc in parsed.encounters:
                meta_bits: List[str] = []
                if enc.epoch_name:
                    meta_bits.append(f"Epoch: {enc.epoch_name}")
                if enc.timing_value:
                    meta_bits.append(f"Timing: {enc.timing_value}")
                if enc.window_label:
                    meta_bits.append(f"Window: {enc.window_label}")
                if enc.activities:
                    meta_bits.append(f"Activities: {', '.join(enc.activities)}")
                suffix = f" ({'; '.join(meta_bits)})" if meta_bits else ""
                soa_lines.append(f"- {enc.name}{suffix}")
        rendered.append(
            (2, "3", "Epochs & Schedule of Activities (SoA)", "3 Epochs & Schedule of Activities (SoA)", "\n".join(soa_lines))
        )

    if parsed.eligibility_criteria:
        crit_lines = []
        for crit in parsed.eligibility_criteria:
            prefix = f"[{crit.category.upper()}]"
            ident = f" {crit.identifier}" if crit.identifier else ""
            crit_lines.append(f"- {prefix}{ident} {crit.name}: {crit.text}")
        rendered.append(
            (2, "4", "Eligibility Criteria", "4 Eligibility Criteria", "\n".join(crit_lines))
        )

    if parsed.endpoints or parsed.estimands:
        ep_lines: List[str] = []
        if parsed.endpoints:
            ep_lines.append("Endpoints:")
            for ep in parsed.endpoints:
                lvl = f"[{ep.level}] " if ep.level else ""
                desc = f": {ep.description}" if ep.description else ""
                ep_lines.append(f"- {lvl}{ep.name}{desc}")
        if parsed.estimands:
            ep_lines.append("Estimands:")
            for est in parsed.estimands:
                bits = [f"- {est.name}"]
                if est.population_summary:
                    bits.append(f"Population: {est.population_summary}")
                if est.treatment:
                    bits.append(f"Treatment: {est.treatment}")
                if est.variable_of_interest:
                    bits.append(f"Variable: {est.variable_of_interest}")
                if est.summary_measure:
                    bits.append(f"Summary Measure: {est.summary_measure}")
                if est.intercurrent_events:
                    ice_str = "; ".join(
                        f"{ice.name} ({ice.strategy or 'unspecified'})"
                        for ice in est.intercurrent_events
                    )
                    bits.append(f"Intercurrent Events: {ice_str}")
                ep_lines.append(" | ".join(bits))
        rendered.append(
            (2, "5", "Endpoints & Estimands", "5 Endpoints & Estimands", "\n".join(ep_lines))
        )

    return rendered


def _canonical_value(val: Any) -> Any:
    """Normalize Pydantic models or nested dicts/lists to deterministic JSON-comparable primitives."""
    if hasattr(val, "model_dump"):
        return val.model_dump(mode="json")
    if isinstance(val, list):
        return [_canonical_value(v) for v in val]
    if isinstance(val, dict):
        return {k: _canonical_value(v) for k, v in sorted(val.items())}
    return val


def _display_name_for_item(item_dict: Dict[str, Any]) -> str:
    ident = item_dict.get("identifier")
    name = item_dict.get("name") or item_dict.get("label") or item_dict.get("key") or "Unnamed"
    if ident and str(ident).lower() not in str(name).lower():
        return f"{ident} · {name}"
    return str(name)


def _comparable_signature(item: Dict[str, Any], fields: Tuple[str, ...]) -> str:
    """Order-independent canonical JSON signature of all semantic diff fields for an entity."""
    payload = {field_name: _canonical_value(item.get(field_name)) for field_name in fields}
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _extract_id_match_key(item: Dict[str, Any]) -> Optional[str]:
    raw_id = _clean_str(item.get("id"))
    return f"id:{raw_id}" if raw_id else None


def _extract_identifier_match_key(item: Dict[str, Any]) -> Optional[str]:
    raw_ident = _clean_str(item.get("identifier"))
    return f"ident:{_normalize_key_token(raw_ident)}" if raw_ident else None


def _make_name_match_key_fn(section_name: UsdmSectionName) -> Callable[[Dict[str, Any]], Optional[str]]:
    disc_field = _SECTION_DISCRIMINATOR_FIELD[section_name]

    def _extract(item: Dict[str, Any]) -> Optional[str]:
        norm_name = _normalize_key_token(_clean_str(item.get("name")))
        if not norm_name:
            return None
        norm_disc = _normalize_key_token(_clean_str(item.get(disc_field))) if disc_field else ""
        return f"name:{norm_name}|{norm_disc}" if norm_disc else f"name:{norm_name}"

    return _extract


def _intrinsic_unmatched_key(section_name: UsdmSectionName, item: Dict[str, Any]) -> str:
    """Highest-priority intrinsic base key (without positional `#N` suffix) for an unmatched item."""
    name_key_fn = _make_name_match_key_fn(section_name)
    return (
        _extract_id_match_key(item)
        or _extract_identifier_match_key(item)
        or name_key_fn(item)
        or str(item.get("key") or f"{section_name}:unnamed").split("#", 1)[0]
    )


def _diff_section_items(
    section_name: UsdmSectionName,
    base_models: Sequence[Any],
    target_models: Sequence[Any],
) -> Tuple[UsdmSectionDiffSummary, List[str]]:
    """
    Multi-pass deterministic entity matcher & field-level differ:
    - Pass 1: unique `id` match
    - Pass 2: unique `identifier` match among unmatched items
    - Pass 3: normalized `name (+ discriminator)` match among unmatched items
    - Within any duplicate-key group: exact canonical payload matches pair first as `unchanged`
      (eliminating false diffs on reordering), a single remaining 1-to-1 pair matches as `modified`,
      and genuinely ambiguous multi-item remainders fall back deterministically to `removed`/`added`
      with an explicit ambiguity warning (never positional guesswork).
    - Final `items` are deterministically sorted by `(key, status)` independent of input array order.
    """
    base_dicts = [m.model_dump(mode="json") for m in base_models]
    target_dicts = [m.model_dump(mode="json") for m in target_models]
    fields = _SECTION_DIFF_FIELDS[section_name]

    base_sigs = [_comparable_signature(item, fields) for item in base_dicts]
    target_sigs = [_comparable_signature(item, fields) for item in target_dicts]

    unmatched_base = set(range(len(base_dicts)))
    unmatched_target = set(range(len(target_dicts)))
    # Tuples of (base_idx, target_idx, base_match_key)
    matched_pairs: List[Tuple[int, int, str]] = []
    ambiguity_warnings: List[str] = []

    match_passes: Tuple[Tuple[Callable[[Dict[str, Any]], Optional[str]], bool], ...] = (
        (_extract_id_match_key, False),
        (_extract_identifier_match_key, False),
        (_make_name_match_key_fn(section_name), True),
    )

    for key_fn, is_final_pass in match_passes:
        b_groups: Dict[str, List[int]] = {}
        for bi in sorted(unmatched_base):
            k = key_fn(base_dicts[bi])
            if k is not None:
                b_groups.setdefault(k, []).append(bi)

        t_groups: Dict[str, List[int]] = {}
        for ti in sorted(unmatched_target):
            k = key_fn(target_dicts[ti])
            if k is not None:
                t_groups.setdefault(k, []).append(ti)

        for k in sorted(set(b_groups) & set(t_groups)):
            b_list = b_groups[k]
            t_list = t_groups[k]

            if len(b_list) == 1 and len(t_list) == 1:
                bi, ti = b_list[0], t_list[0]
                matched_pairs.append((bi, ti, k))
                unmatched_base.remove(bi)
                unmatched_target.remove(ti)
                continue

            # Duplicate-key group: pair exact normalized payload matches first (`unchanged`)
            b_by_sig: Dict[str, List[int]] = {}
            for bi in b_list:
                b_by_sig.setdefault(base_sigs[bi], []).append(bi)

            t_by_sig: Dict[str, List[int]] = {}
            for ti in t_list:
                t_by_sig.setdefault(target_sigs[ti], []).append(ti)

            for sig in sorted(set(b_by_sig) & set(t_by_sig)):
                pair_count = min(len(b_by_sig[sig]), len(t_by_sig[sig]))
                for idx in range(pair_count):
                    bi = b_by_sig[sig][idx]
                    ti = t_by_sig[sig][idx]
                    matched_pairs.append((bi, ti, k))
                    unmatched_base.remove(bi)
                    unmatched_target.remove(ti)

            rem_b = [bi for bi in b_list if bi in unmatched_base]
            rem_t = [ti for ti in t_list if ti in unmatched_target]

            if len(rem_b) == 1 and len(rem_t) == 1:
                bi, ti = rem_b[0], rem_t[0]
                matched_pairs.append((bi, ti, k))
                unmatched_base.remove(bi)
                unmatched_target.remove(ti)
            elif is_final_pass and rem_b and rem_t:
                ambiguity_warnings.append(
                    f"Ambiguous duplicate key '{k}' in section '{section_name}' "
                    f"({len(rem_b)} base vs {len(rem_t)} target unmatched items); "
                    f"reported deterministically as removed/added without positional guessing."
                )

    # Build raw records with order-independent sort keys so duplicate base_keys receive
    # deterministic `#2`, `#3` suffixes regardless of input array ordering.
    # Each entry: (base_key, status, content_sig, base_item_or_none, target_item_or_none, raw_changes_tuples)
    raw_entries: List[
        Tuple[
            str,
            UsdmDiffStatus,
            str,
            Optional[Dict[str, Any]],
            Optional[Dict[str, Any]],
            List[Tuple[str, Any, Any]],
        ]
    ] = []

    added = removed = modified = unchanged = 0

    for bi, ti, match_key in matched_pairs:
        b_item = base_dicts[bi]
        t_item = target_dicts[ti]
        raw_changes: List[Tuple[str, Any, Any]] = []
        for field_name in fields:
            b_val = _canonical_value(b_item.get(field_name))
            t_val = _canonical_value(t_item.get(field_name))
            if b_val != t_val:
                raw_changes.append((field_name, b_val, t_val))

        if raw_changes:
            modified += 1
            status: UsdmDiffStatus = "modified"
        else:
            unchanged += 1
            status = "unchanged"

        content_sig = f"{base_sigs[bi]}||{target_sigs[ti]}"
        raw_entries.append((match_key, status, content_sig, b_item, t_item, raw_changes))

    for ti in sorted(unmatched_target):
        t_item = target_dicts[ti]
        base_key = _intrinsic_unmatched_key(section_name, t_item)
        added += 1
        raw_entries.append((base_key, "added", target_sigs[ti], None, t_item, []))

    for bi in sorted(unmatched_base):
        b_item = base_dicts[bi]
        base_key = _intrinsic_unmatched_key(section_name, b_item)
        removed += 1
        raw_entries.append((base_key, "removed", base_sigs[bi], b_item, None, []))

    # Deterministic content-based ordering before assigning collision suffixes (`#2`, `#3`, ...)
    raw_entries.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

    key_counts: Dict[str, int] = {}
    diff_items: List[UsdmDiffItem] = []
    for base_key, status, _content_sig, b_item, t_item, raw_changes in raw_entries:
        seen = key_counts.get(base_key, 0) + 1
        key_counts[base_key] = seen
        final_key = base_key if seen == 1 else f"{base_key}#{seen}"

        display_source = t_item if t_item is not None else b_item
        assert display_source is not None
        field_changes = [
            UsdmFieldChange(
                field=field_name,
                path=f"/{section_name}/{final_key}/{field_name}",
                base_value=b_val,
                target_value=t_val,
            )
            for field_name, b_val, t_val in raw_changes
        ]
        diff_items.append(
            UsdmDiffItem(
                section=section_name,
                key=final_key,
                display_name=_display_name_for_item(display_source),
                status=status,
                base_item=b_item,
                target_item=t_item,
                field_changes=field_changes,
            )
        )

    diff_items.sort(key=lambda item: (item.key, item.status))

    return (
        UsdmSectionDiffSummary(
            section=section_name,
            added=added,
            removed=removed,
            modified=modified,
            unchanged=unchanged,
            total=len(diff_items),
            items=diff_items,
        ),
        ambiguity_warnings,
    )


def diff_usdm_protocols(
    *,
    project_id: str,
    base_reference_id: str,
    base_filename: str,
    base_sha256: str,
    base_parsed: ParsedUsdmDocument,
    target_reference_id: str,
    target_filename: str,
    target_sha256: str,
    target_parsed: ParsedUsdmDocument,
) -> UsdmProtocolDiffResponse:
    """Compute deterministic entity- and field-level structural diff between two USDM v4.0 protocols."""
    section_pairs: Dict[UsdmSectionName, Tuple[Sequence[Any], Sequence[Any]]] = {
        "arms": (base_parsed.arms, target_parsed.arms),
        "epochs": (base_parsed.epochs, target_parsed.epochs),
        "encounters": (base_parsed.encounters, target_parsed.encounters),
        "eligibility_criteria": (base_parsed.eligibility_criteria, target_parsed.eligibility_criteria),
        "endpoints": (base_parsed.endpoints, target_parsed.endpoints),
        "estimands": (base_parsed.estimands, target_parsed.estimands),
    }

    sections: Dict[UsdmSectionName, UsdmSectionDiffSummary] = {}
    section_warnings: List[str] = []
    total_added = total_removed = total_modified = total_unchanged = 0
    for sec_name in _OPTIONAL_SECTION_ORDER:
        b_list, t_list = section_pairs[sec_name]
        summary, sec_warns = _diff_section_items(sec_name, b_list, t_list)
        sections[sec_name] = summary
        section_warnings.extend(sec_warns)
        total_added += summary.added
        total_removed += summary.removed
        total_modified += summary.modified
        total_unchanged += summary.unchanged

    warnings: List[str] = []
    if base_parsed.missing_optional_sections:
        warnings.append(
            f"Base ({base_filename}) missing optional section(s): {', '.join(base_parsed.missing_optional_sections)}."
        )
    if target_parsed.missing_optional_sections:
        warnings.append(
            f"Target ({target_filename}) missing optional section(s): {', '.join(target_parsed.missing_optional_sections)}."
        )
    warnings.extend(section_warnings)

    return UsdmProtocolDiffResponse(
        project_id=project_id,
        base_reference_id=base_reference_id,
        base_filename=base_filename,
        base_sha256=base_sha256,
        base_usdm_version=base_parsed.usdm_version,
        target_reference_id=target_reference_id,
        target_filename=target_filename,
        target_sha256=target_sha256,
        target_usdm_version=target_parsed.usdm_version,
        counts=UsdmDiffCounts(
            added=total_added,
            removed=total_removed,
            modified=total_modified,
            unchanged=total_unchanged,
        ),
        sections=sections,
        warnings=warnings,
        read_only_notice=USDM_READ_ONLY_NOTICE,
    )


def compute_bytes_sha256(raw_bytes: bytes) -> str:
    return hashlib.sha256(raw_bytes).hexdigest()
