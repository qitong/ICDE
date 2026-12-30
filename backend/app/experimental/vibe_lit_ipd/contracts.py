"""Offline, closed-schema gates and synthetic analysis-contract controls.

The five JSON schemas in schema_specs follow the approved VD-MVP-01..05
specification; the redteam root is additionally closed because its upstream
block omitted additionalProperties. The used Draft 2020-12 keywords are
implemented without adding a runtime dependency.
"""

from __future__ import annotations

import json
import math
import os
import platform
import re
from datetime import date, datetime
from pathlib import Path

from .common import GateError, canonical_json, content_hash, json_file_bytes, sha256_bytes

SCHEMA_DIR = Path(__file__).parent / "schema_specs"
SCHEMA_FILES = {
    "vd.semantic/0.1": "semantic.json",
    "vd.contract/0.1": "contract.json",
    "vd.lit_ipd/0.1": "lit_ipd.json",
    "vd.replay/0.1": "replay.json",
    "vd.redteam/0.1": "redteam.json",
}
DEFAULT_DATA_CUTOFF_DATE = date(2026, 12, 30)


def gate(code: str, path: str, expected: object, actual: object, rule: str = "CTR-R01") -> None:
    module = "VD-MVP-01" if code.startswith("SEM_") else "VD-MVP-04" if code.startswith(("RPL_", "REPLAY_", "HASH_")) else "VD-MVP-02"
    raise GateError(code, module, rule, path, expected, actual, "Correct the signed synthetic input and rerun the offline gate.")


def strict_object(value: object, required: set[str], optional: set[str], path: str, code: str = "CTR_SCHEMA_INVALID") -> dict:
    if not isinstance(value, dict):
        gate(code, path, "JSON object", type(value).__name__)
    missing = required - value.keys()
    extra = value.keys() - required - optional
    if missing or extra:
        gate(code, path, {"required": sorted(required), "additionalProperties": False}, {"missing": sorted(missing), "unknown": sorted(extra)})
    return value


def _types_match(value: object, declaration: str) -> bool:
    return {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "boolean": lambda: type(value) is bool,
        "integer": lambda: type(value) is int,
        "number": lambda: type(value) in (int, float) and math.isfinite(value),
        "null": lambda: value is None,
    }[declaration]()


def _json_equal(left: object, right: object) -> bool:
    """JSON value equality without Python's bool == int coercion."""
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    return left == right


def _schema_check(value: object, schema: dict, root: dict, path: str) -> None:
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/"):
            gate("CTR_SCHEMA_INVALID", path, "local schema reference", ref)
        target = root
        for part in ref[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        _schema_check(value, target, root, path)
        return
    declaration = schema.get("type")
    if declaration and not any(_types_match(value, item) for item in (declaration if isinstance(declaration, list) else [declaration])):
        gate("CTR_SCHEMA_INVALID", path, declaration, type(value).__name__)
    if "const" in schema and not _json_equal(value, schema["const"]):
        gate("CTR_SCHEMA_INVALID", path, schema["const"], value)
    if "enum" in schema and not any(_json_equal(value, candidate) for candidate in schema["enum"]):
        gate("CTR_SCHEMA_INVALID", path, schema["enum"], value)
    if isinstance(value, dict):
        missing = set(schema.get("required", [])) - value.keys()
        if missing:
            gate("CTR_SCHEMA_INVALID", path, sorted(schema["required"]), {"missing": sorted(missing)})
        properties = schema.get("properties", {})
        pattern_properties = schema.get("patternProperties", {})
        additional = schema.get("additionalProperties", False if properties else True)
        for key, item in value.items():
            sub = properties.get(key)
            if sub is None:
                sub = next((s for pattern, s in pattern_properties.items() if re.search(pattern, key)), None)
            if sub is None:
                if additional is False:
                    gate("CTR_SCHEMA_INVALID", path + "." + key, "no unknown properties", key)
                sub = additional if isinstance(additional, dict) else {}
            _schema_check(item, sub, root, path + "." + key)
        if len(value) < schema.get("minProperties", 0):
            gate("CTR_SCHEMA_INVALID", path, f"minProperties={schema['minProperties']}", len(value))
        if len(value) > schema.get("maxProperties", float("inf")):
            gate("CTR_SCHEMA_INVALID", path, f"maxProperties={schema['maxProperties']}", len(value))
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", float("inf")):
            gate("CTR_SCHEMA_INVALID", path, "array length inside schema limits", len(value))
        for index, item in enumerate(value):
            _schema_check(item, schema.get("items", {}), root, f"{path}[{index}]")
        if schema.get("uniqueItems") and len({canonical_json(item) for item in value}) != len(value):
            gate("CTR_SCHEMA_INVALID", path, "unique items", value)
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", float("inf")):
            gate("CTR_SCHEMA_INVALID", path, "string length inside schema limits", value)
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            gate("CTR_SCHEMA_INVALID", path, schema["pattern"], value)
        if schema.get("format") in ("date", "date-time"):
            try:
                if schema["format"] == "date":
                    date.fromisoformat(value)
                else:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        raise ValueError("timezone required")
            except ValueError:
                gate("CTR_SCHEMA_INVALID", path, schema["format"], value)
    if type(value) in (int, float):
        if value < schema.get("minimum", -float("inf")) or value > schema.get("maximum", float("inf")):
            gate("CTR_SCHEMA_INVALID", path, "numeric value inside schema limits", value)
        if value <= schema.get("exclusiveMinimum", -float("inf")) or value >= schema.get("exclusiveMaximum", float("inf")):
            gate("CTR_SCHEMA_INVALID", path, "numeric value inside exclusive schema limits", value)
    for keyword in ("allOf",):
        for sub in schema.get(keyword, []):
            _schema_check(value, sub, root, path)
    for keyword in ("anyOf", "oneOf"):
        alternatives = schema.get(keyword)
        if alternatives:
            matches = 0
            for sub in alternatives:
                try:
                    _schema_check(value, sub, root, path)
                except GateError:
                    continue
                matches += 1
            if (keyword == "anyOf" and not matches) or (keyword == "oneOf" and matches != 1):
                gate("CTR_SCHEMA_INVALID", path, keyword + " schema match", matches)
    condition = schema.get("if")
    if condition:
        try:
            _schema_check(value, condition, root, path)
        except GateError:
            branch = schema.get("else")
        else:
            branch = schema.get("then")
        if branch:
            _schema_check(value, branch, root, path)


def validate_schema(value: object, version: str) -> dict:
    """Validate a complete authoritative VD-MVP document; reject nonobjects."""
    if version not in SCHEMA_FILES:
        gate("CTR_SCHEMA_INVALID", "schema_version", sorted(SCHEMA_FILES), version)
    document = strict_object(value, set(), set(value) if isinstance(value, dict) else set(), version)
    schema = json.loads((SCHEMA_DIR / SCHEMA_FILES[version]).read_text(encoding="utf-8"))
    _schema_check(document, schema, schema, version)
    return document


def validate_semantics(snapshot: object, request: object) -> dict:
    """Deterministic registry/request guard, including disambiguation and time zero."""
    registry = strict_object(snapshot, {"schema_version", "metrics", "aliases", "vqrs"}, {"entities"}, "semantic_snapshot", "CTR_SCHEMA_INVALID")
    if registry["schema_version"] != "vd.semantic/0.1" or not isinstance(registry["metrics"], list) or not isinstance(registry["aliases"], dict) or not isinstance(registry["vqrs"], dict):
        gate("CTR_SCHEMA_INVALID", "semantic_snapshot", "typed semantic registry", registry)
    for index, metric in enumerate(registry["metrics"]):
        strict_object(metric, {"metric_id", "status", "knowledge_origin"}, set(), f"semantic_snapshot.metrics[{index}]")
        if not isinstance(metric["metric_id"], str) or metric["status"] not in ("draft", "verified", "deprecated") or metric["knowledge_origin"] not in ("modeled", "learned") or (metric["knowledge_origin"] == "learned" and metric["status"] != "draft"):
            gate("CTR_SCHEMA_INVALID", f"semantic_snapshot.metrics[{index}]", "approved status and origin", metric)
    query = strict_object(request, {"metric_ref", "mode", "rigor"}, {"term", "explicit_metric_ref", "join", "physical_column", "calendar_systems", "vqr_id", "context_ref", "entity_id", "index_date", "event_date", "data_cutoff_date"}, "semantic_request")
    if query["mode"] not in ("analysis", "generation") or query["rigor"] not in ("exploratory", "confirmatory") or not isinstance(query["metric_ref"], str):
        gate("CTR_SCHEMA_INVALID", "semantic_request", "valid mode, rigor, and metric_ref", query)
    metrics = {item["metric_id"]: item for item in registry["metrics"]}
    metric = metrics.get(query["metric_ref"])
    if metric is None:
        gate("SEM_UNREGISTERED_METRIC", "semantic_request.metric_ref", "registered metric", query["metric_ref"], "SEM-R01")
    if metric["status"] == "deprecated":
        gate("SEM_DEPRECATED_VERSION", "semantic_request.metric_ref", "active metric version", query["metric_ref"], "SEM-R02")
    if metric["status"] == "draft" or metric["knowledge_origin"] == "learned":
        if query["rigor"] == "confirmatory" or query["mode"] == "generation":
            gate("SEM_DRAFT_BLOCKED_IN_CONFIRMATORY", "semantic_request.metric_ref", "verified modeled metric", metric, "SEM-R01")
    if "vqr_id" in query:
        if not isinstance(query["vqr_id"], str):
            gate("CTR_SCHEMA_INVALID", "semantic_request.vqr_id", "string", query["vqr_id"])
        target = registry["vqrs"].get(query["vqr_id"])
        if not isinstance(target, str) or target not in metrics or metrics[target]["status"] == "deprecated":
            gate("SEM_VQR_STALE_TARGET", "semantic_request.vqr_id", "active VQR metric", target, "SEM-R08")
        if (metrics[target]["status"] == "draft" or metrics[target]["knowledge_origin"] == "learned") and (query["rigor"] == "confirmatory" or query["mode"] == "generation"):
            gate("SEM_DRAFT_BLOCKED_IN_CONFIRMATORY", "semantic_request.vqr_id", "verified modeled VQR target", target, "SEM-R01")
    if "term" in query:
        candidates = registry["aliases"].get(query["term"], [])
        if len(candidates) > 1 and query.get("explicit_metric_ref") not in candidates:
            gate("SEM_AMBIGUOUS_TERM", "semantic_request.term", candidates, query["term"], "SEM-R05")
    if "join" in query:
        join = strict_object(query["join"], {"cardinality", "declared", "source_calendar", "target_calendar"}, {"dedup_key"}, "semantic_request.join")
        if join["cardinality"] not in ("1:1", "1:N", "N:1", "N:M") or type(join["declared"]) is not bool or not all(isinstance(join[name], str) for name in ("source_calendar", "target_calendar")):
            gate("CTR_SCHEMA_INVALID", "semantic_request.join", "valid cardinality, boolean declared, string calendars", join)
        if join["source_calendar"] != join["target_calendar"]:
            gate("SEM_CALENDAR_GRAIN_CONFLICT", "semantic_request.join", "same calendar grain", join, "SEM-R07")
        if join["cardinality"] == "N:M" or not join["declared"] or (join["cardinality"] == "1:N" and not join.get("dedup_key")):
            gate("SEM_UNDECLARED_NM_JOIN", "semantic_request.join", "declared cardinality and dedup key", join, "SEM-R03")
    if query.get("physical_column"):
        gate("SEM_RAW_COLUMN_BYPASS", "semantic_request.physical_column", "logical attribute only", query["physical_column"], "SEM-R04")
    calendars = query.get("calendar_systems", [])
    if not isinstance(calendars, list) or not all(isinstance(item, str) for item in calendars):
        gate("CTR_SCHEMA_INVALID", "semantic_request.calendar_systems", "list[str]", calendars)
    if len(set(calendars)) > 1:
        gate("SEM_CALENDAR_GRAIN_CONFLICT", "semantic_request.calendar_systems", "one calendar system", calendars, "SEM-R07")
    if query.get("context_ref") and not query.get("entity_id"):
        gate("CTR_AMBIGUOUS_CONTEXT_REF", "semantic_request.context_ref", "explicit entity_id", query["context_ref"], "CTR-R08")
    if query["metric_ref"].startswith("metric.rws."):
        if not query.get("index_date"):
            gate("SEM_MISSING_TIME_ZERO", "semantic_request.index_date", "index_date", None, "SEM-R06")
        try:
            start = date.fromisoformat(query["index_date"])
            event = date.fromisoformat(query["event_date"]) if query.get("event_date") else None
        except (TypeError, ValueError):
            gate("SEM_MISSING_TIME_ZERO", "semantic_request.index_date", "ISO dates", query, "SEM-R06")
        cutoff = _cutoff_date(query.get("data_cutoff_date"))
        if start > cutoff or event and (event < start or event > cutoff):
            gate("SEM_MISSING_TIME_ZERO", "semantic_request.event_date", "event between index_date and frozen data cutoff", query.get("event_date"), "SEM-R06")
    return {"passed": True, "metric_ref": query["metric_ref"]}


def pre_audit(record: object) -> dict:
    check = strict_object(record, {"sample_size", "event_count", "min_sample_size", "min_event_count", "dates_valid", "assumptions_passed", "rigor", "causal_language"}, {"method"}, "pre_execution_audit")
    if type(check["sample_size"]) is not int or type(check["event_count"]) is not int or type(check["min_sample_size"]) is not int or type(check["min_event_count"]) is not int or type(check["dates_valid"]) is not bool or type(check["assumptions_passed"]) is not bool or type(check["causal_language"]) is not bool or check["rigor"] not in ("exploratory", "confirmatory"):
        gate("CTR_SCHEMA_INVALID", "pre_execution_audit", "typed audit fields", check)
    failures = [name for name, okay in (("sample_size", check["sample_size"] >= check["min_sample_size"]), ("event_count", check["event_count"] >= check["min_event_count"]), ("dates_valid", check["dates_valid"]), ("assumptions_passed", check["assumptions_passed"])) if not okay]
    if check.get("method") in ("cox_model", "causal_tte") and ("sample_size" in failures or "event_count" in failures):
        gate("CTR_METHOD_DATA_MISMATCH", "pre_execution_audit.method", "method minimum sample and events", failures, "CTR-R02")
    if failures and (check["rigor"] == "confirmatory" or check["causal_language"]):
        gate("CTR_CONFIDENCE_LAUNDERING_BLOCKED" if check["causal_language"] else "CTR_PRE_AUDIT_FAILED", "pre_execution_audit", "all pre-audit checks pass", failures, "CTR-R02")
    return {"passed": not failures, "failures": failures}


def _cutoff_date(value: str | None) -> date:
    if value is None:
        return DEFAULT_DATA_CUTOFF_DATE
    if not isinstance(value, str):
        gate("CTR_SCHEMA_INVALID", "data_cutoff_date", "ISO date string", value)
    try:
        return date.fromisoformat(value)
    except ValueError:
        gate("CTR_SCHEMA_INVALID", "data_cutoff_date", "ISO date string", value)


def temporal_audit(index_date: str | None, event_date: str | None, data_cutoff_date: str | None = None) -> dict:
    if not index_date:
        gate("SEM_MISSING_TIME_ZERO", "index_date", "ISO time zero", index_date, "SEM-R06")
    try:
        start = date.fromisoformat(index_date)
        event = date.fromisoformat(event_date) if event_date else None
    except (TypeError, ValueError):
        gate("CTR_PRE_AUDIT_FAILED", "pre_execution_audit.dates", "ISO dates", [index_date, event_date], "CTR-R02")
    cutoff = _cutoff_date(data_cutoff_date)
    if start > cutoff or event and (event < start or event > cutoff):
        gate("CTR_TEMPORAL_INVERSION", "pre_execution_audit.dates", "event on or after time zero and no date beyond frozen cutoff", [index_date, event_date], "CTR-R02")
    return {"passed": True}


def _field_diff(parent: dict, child: dict) -> list[dict]:
    result = []
    for key in sorted(parent.keys() | child.keys()):
        if key not in child:
            result.append({"op": "remove", "path": "/" + key, "old": parent[key]})
        elif key not in parent:
            result.append({"op": "add", "path": "/" + key, "value": child[key]})
        elif parent[key] != child[key]:
            result.append({"op": "replace", "path": "/" + key, "old": parent[key], "value": child[key]})
    return result


class ForkLedger:
    def __init__(self, path: Path, root_contract: dict):
        self.path = path
        self.root_contract = root_contract

    def entries(self) -> list[dict]:
        if ".." in self.path.parts:
            gate("CTR_INVISIBLE_FORK_DETECTED", "fork_ledger.jsonl", "path without parent traversal", str(self.path))
        absolute = Path(os.path.abspath(self.path))
        if absolute.is_symlink() or any(p.is_symlink() and not (platform.system() == "Darwin" and str(p) in ("/tmp", "/var") and str(p.resolve()) == "/private" + str(p)) for p in absolute.parents):
            gate("CTR_INVISIBLE_FORK_DETECTED", "fork_ledger.jsonl", "regular path", "symlink")
        if not absolute.exists():
            return []
        try:
            return [json.loads(line) for line in absolute.read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError) as exc:
            gate("CTR_INVISIBLE_FORK_DETECTED", "fork_ledger.jsonl", "valid append-only JSONL", str(exc))

    def verify(self, expected_forks: int | None = None) -> dict:
        prior = self.root_contract
        if not isinstance(prior, dict):
            gate("CTR_INVISIBLE_FORK_DETECTED", "root_contract", "JSON object", type(prior).__name__)
        prior_hash = sha256_bytes(canonical_json(prior))
        seen = {prior_hash}
        entries = self.entries()
        for index, entry in enumerate(entries, 1):
            strict_object(entry, {"append_only_ledger_index", "parent_contract_sha256", "contract_sha256", "fork_reason", "field_diff", "contract", "previous_entry_sha256", "entry_sha256"}, set(), f"fork_ledger.jsonl[{index}]", "CTR_INVISIBLE_FORK_DETECTED")
            if not isinstance(entry["contract"], dict) or not isinstance(entry["fork_reason"], str) or not entry["fork_reason"].strip():
                gate("CTR_INVISIBLE_FORK_DETECTED", f"fork_ledger.jsonl[{index}]", "object contract and nonempty fork reason", entry)
            try:
                contract_hash = sha256_bytes(canonical_json(entry["contract"]))
                entry_hash = content_hash(entry, "entry_sha256")
            except (TypeError, ValueError) as exc:
                gate("CTR_INVISIBLE_FORK_DETECTED", f"fork_ledger.jsonl[{index}]", "finite canonical JSON", str(exc))
            previous_entry_hash = prior_hash if index == 1 else entries[index - 2]["entry_sha256"]
            if entry["append_only_ledger_index"] != index or entry["parent_contract_sha256"] != prior_hash or entry["previous_entry_sha256"] != previous_entry_hash or entry["field_diff"] != _field_diff(prior, entry["contract"]) or entry["contract_sha256"] != contract_hash or entry["contract_sha256"] in seen or entry["entry_sha256"] != entry_hash:
                gate("CTR_INVISIBLE_FORK_DETECTED", f"fork_ledger.jsonl[{index}]", "valid parent/child append chain", entry)
            prior, prior_hash = entry["contract"], entry["contract_sha256"]
            seen.add(prior_hash)
        if expected_forks is not None and len(entries) != expected_forks:
            gate("CTR_INVISIBLE_FORK_DETECTED", "fork_ledger.jsonl", expected_forks, len(entries))
        return {"fork_count": len(entries), "current_contract_sha256": prior_hash}

    def append(self, parent: dict, child: dict, reason: str) -> dict:
        state = self.verify()
        if not isinstance(parent, dict) or not isinstance(child, dict) or not isinstance(reason, str) or not reason.strip():
            gate("CTR_INVISIBLE_FORK_DETECTED", "fork_ledger.jsonl", "object parent/child and nonempty fork reason", [type(parent).__name__, type(child).__name__, reason])
        parent_hash = sha256_bytes(canonical_json(parent))
        child_hash = sha256_bytes(canonical_json(child))
        if parent_hash != state["current_contract_sha256"] or parent_hash == child_hash:
            gate("CTR_INVISIBLE_FORK_DETECTED", "parent_contract_sha256", state["current_contract_sha256"], parent_hash)
        entries = self.entries()
        entry = {"append_only_ledger_index": len(entries) + 1, "parent_contract_sha256": parent_hash, "contract_sha256": child_hash, "fork_reason": reason, "field_diff": _field_diff(parent, child), "contract": child, "previous_entry_sha256": entries[-1]["entry_sha256"] if entries else sha256_bytes(canonical_json(self.root_contract))}
        entry["entry_sha256"] = content_hash(entry, "entry_sha256")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, json_file_bytes(entry))
            os.fsync(fd)
        finally:
            os.close(fd)
        return entry


_SLOT = re.compile(r"<!-- metric:([a-z0-9_.]+) -->([^<]+)<!-- /metric -->")


def check_report(rendered: str, primary_metrics: dict) -> dict:
    """Recalculate all bound report slots against a sealed result table."""
    expected = {key: str(value) for key, value in primary_metrics.items()}
    matches = _SLOT.findall(rendered)
    actual = {key: value.strip() for key, value in matches}
    if len(matches) != len(actual) or set(actual) != set(expected):
        gate("RPL_REPORT_BACKCALC_MISMATCH", "report_rendered.md", sorted(expected), sorted(actual), "RPL-R03")
    for key, value in expected.items():
        if actual[key] != value:
            gate("RPL_REPORT_BACKCALC_MISMATCH", "report_rendered.md." + key, value, actual[key], "RPL-R03")
    return {"passed": True, "slots_checked": len(expected)}
