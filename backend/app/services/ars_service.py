"""Map a frozen F08 aggregate to CDISC ARS and compare a read-only SAP shell."""

from decimal import Decimal
import json
import math
import re
from typing import Any, Iterator

from app.schemas.ars import ARS_VALIDATOR, MAX_SHELL_BYTES, MAX_SHELL_DEPTH, REPORTING_EVENT_VALIDATOR
from app.schemas.table1_result import Table1ResultV1, Table1Variable
from app.services.table1_statistics import _digest


METHOD_NAMES = {
    "welch_t": "Two-sided Welch t test",
    "mann_whitney_u": "Two-sided asymptotic Mann–Whitney U test",
    "fisher_2x2": "Two-sided Fisher exact test",
    "pearson_chi2": "Pearson chi-square test without Yates correction",
}
VARIABLE_ALIASES = frozenset({"AGE", "SEX", "BMI", "ECOG", "HEIGHT", "WEIGHT"})
ARM_ALIASES = frozenset({"CTRL", "TRT", "PLACEBO"})
CATEGORY_ALIASES = {"SEX": frozenset({"F", "M"})}
NE_REASONS = frozenset({
    "single_valid_numeric", "single_arm", "low_n", "zero_variance", "constant_or_empty",
    "multiarm", "multicategory", "display_off", "positive_level_required", "nonfinite",
    "not_2x2", "expected_below_5", "method_unconfirmed",
})
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")
VARIABLE_TOKEN = re.compile(r"VAR_[0-9a-f]{64}\Z")


class InvalidArs(ValueError):
    """The reporting event violates the C32 ARS contract."""


def _nodes(value: Any) -> Iterator[dict]:
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if not isinstance(item, (dict, list)):
            continue
        if depth > MAX_SHELL_DEPTH:
            raise InvalidArs("ARS maximum depth exceeded")
        if isinstance(item, dict):
            yield item
            stack.extend((child, depth + 1) for child in item.values())
        else:
            stack.extend((child, depth + 1) for child in item)


def _index(items: list[dict]) -> dict[str, dict]:
    indexed = {item["id"]: item for item in items}
    if len(indexed) != len(items) or "" in indexed:
        raise InvalidArs("Duplicate or empty ARS ID")
    return indexed


def validate_event(event: dict) -> None:
    nodes = list(_nodes(event))
    if not ARS_VALIDATOR.is_valid(event) or not REPORTING_EVENT_VALIDATOR.is_valid(event):
        raise InvalidArs("Invalid CDISC ARS v1.0.0 schema")
    analyses, methods, groups = (_index(event.get(key, [])) for key in
                                 ("analyses", "methods", "analysisGroupings"))
    operations = {key: _index(method["operations"]) for key, method in methods.items()}
    group_members = {key: _index(factor.get("groups", [])) for key, factor in groups.items()}
    categories = _index([category for node in _nodes(event.get("analysisOutputCategorizations", []))
                         for category in node.get("categories", [])])
    terms = {term for extension in event.get("terminologyExtensions", [])
             for term in _index(extension["sponsorTerms"])}
    subsections = {node["id"] for node in nodes if "id" in node and "text" in node}
    reference_targets = {
        "analysisId": analyses, "methodId": methods, "groupingId": groups,
        "analysisSetId": _index(event.get("analysisSets", [])),
        "dataSubsetId": _index(event.get("dataSubsets", [])),
        "outputId": _index(event.get("outputs", [])),
        "referenceDocumentId": _index(event.get("referenceDocuments", [])),
        "sponsorTermId": terms, "subSectionId": subsections,
    }
    subclauses = set(reference_targets["analysisSetId"]) | set(reference_targets["dataSubsetId"])
    subclauses.update(member for members in group_members.values() for member in members)
    for node in nodes:
        if any(key in node and node[key] not in targets for key, targets in reference_targets.items()):
            raise InvalidArs("Unresolved ARS entity reference")
        if "rawValue" in node and DECIMAL.fullmatch(node["rawValue"]) is None:
            raise InvalidArs("rawValue must be a finite decimal string")
        if any(category not in categories for category in node.get("categoryIds", [])):
            raise InvalidArs("Unresolved ARS category")
        if "subClauseId" in node and node["subClauseId"] not in subclauses:
            raise InvalidArs("Unresolved ARS sub-clause")
    for method_operations in operations.values():
        for operation in method_operations.values():
            for relation in operation.get("referencedOperationRelationships", []):
                target = (operations[analyses[relation["analysisId"]]["methodId"]]
                          if "analysisId" in relation else method_operations)
                if relation["operationId"] not in target:
                    raise InvalidArs("Unresolved ARS operation relationship")
    for analysis in analyses.values():
        analysis_operations = operations[analysis["methodId"]]
        relations = {relation["id"] for operation in analysis_operations.values()
                     for relation in operation.get("referencedOperationRelationships", [])}
        if any(ref["referencedOperationRelationshipId"] not in relations
               for ref in analysis.get("referencedAnalysisOperations", [])):
            raise InvalidArs("Unresolved ARS analysis operation relationship")
        declared_groups = {grouping["groupingId"] for grouping in analysis.get("orderedGroupings", [])}
        for result in analysis.get("results", []):
            if result["operationId"] not in analysis_operations:
                raise InvalidArs("Unresolved ARS result operation")
            for group in result.get("resultGroups", []):
                grouping_id = group["groupingId"]
                if (grouping_id not in declared_groups or
                        ("groupId" in group and group["groupId"] not in group_members[grouping_id])):
                    raise InvalidArs("Unresolved ARS result group")


def parse_shell(shell_json: str) -> dict:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict:
        result = dict(pairs)
        if len(pairs) != len(result):
            raise InvalidArs("Duplicate JSON key")
        return result

    def reject_constant(value: str) -> None:
        raise InvalidArs("Non-finite JSON number")

    if len(shell_json.encode("utf-8")) > MAX_SHELL_BYTES:
        raise InvalidArs("ARS shell exceeds 5 MiB")
    event = json.loads(shell_json, object_pairs_hook=unique_object, parse_constant=reject_constant)
    validate_event(event)
    return event


def _variable_token(name: str) -> str:
    return name if name in VARIABLE_ALIASES else f"VAR_{_digest(name)}"


def _decimal(value: float | int) -> str:
    if isinstance(value, int):
        return str(value)
    formatted = f"{value:.6f}"
    if value and float(formatted) == 0:
        return format(Decimal(str(value)), "f")
    return formatted


def _welch_statistic(variable: Table1Variable) -> float | None:
    if variable.p.status != "ok":
        return None
    first, second = variable.statistics[1:]
    # F08 freezes both arm means, sample SDs and valid N in its result.
    se = math.hypot(first.sd / math.sqrt(first.valid_n), second.sd / math.sqrt(second.valid_n))
    return (first.mean - second.mean) / se if se else None


def build_ars_package(table: Table1ResultV1, cohort: dict, source_kind: str) -> dict:
    arm_ids = {group.value: f"ARM_{index}" for index, group in enumerate(table.groups, 1)}
    arm_names = {value: value if value in ARM_ALIASES else f"Arm {index}"
                 for index, value in enumerate(arm_ids, 1)}
    groupings = [{
        "id": "ARM", "name": "Analysis arm", "dataDriven": False,
        "groups": [{"id": arm_ids[value], "name": arm_names[value], "order": index, "level": 1}
                   for index, value in enumerate(arm_ids, 1)],
    }]
    analyses = []
    methods: dict[str, dict] = {}
    estimability: dict[str, dict] = {}
    set_id = "AS_SYN_ARS_01"
    for variable, option in zip(table.variables, table.configuration.variable_options, strict=True):
        token = _variable_token(variable.column_name)
        analysis_id = f"AN_{token}"
        method_id = table.configuration.confirmed_methods[variable.column_name]
        method = methods.setdefault(method_id, {"id": method_id, "name": METHOD_NAMES[method_id],
                                                "operations": []})
        results: list[dict] = []
        statuses: list[dict] = []
        estimability[analysis_id] = {
            "p": variable.p.status, "smd": variable.smd.status, "results": statuses,
        }

        def add(operation: str, name: str, value: float | int | None, *,
                groups: tuple[dict, ...] = (), reason: str | None = None) -> None:
            operation_id = f"{method_id}_{operation}"
            if not any(item["id"] == operation_id for item in method["operations"]):
                method["operations"].append({"id": operation_id, "name": name,
                                             "order": len(method["operations"]) + 1})
            result = {"operationId": operation_id}
            if groups:
                result["resultGroups"] = list(groups)
            if value is None or not math.isfinite(value):
                safe_reason = reason if reason in NE_REASONS else "unavailable"
                result["formattedValue"] = f"NE({safe_reason})"
                statuses.append({"result_index": len(results), "status": "not_estimable",
                                 "reason": safe_reason})
            else:
                result["rawValue"] = _decimal(value)
                result["formattedValue"] = result["rawValue"]
            results.append(result)

        category_values = sorted({cat.value for stat in variable.statistics for cat in stat.categories or []})
        category_group = f"CAT_{token}"
        category_ids = {value: f"CATEGORY_{index}" for index, value in enumerate(category_values, 1)}
        if category_values:
            aliases = CATEGORY_ALIASES.get(token, ())
            groupings.append({
                "id": category_group, "name": "Category", "dataDriven": False,
                "groups": [{"id": category_ids[value], "name": value if value in aliases else f"Category {index}",
                            "level": 1, "order": index} for index, value in enumerate(category_values, 1)],
            })
            if variable.smd.positive_level in category_ids:
                estimability[analysis_id]["positive_level_group_id"] = category_ids[variable.smd.positive_level]
        single_valid_arm = any(stat.valid_n == 1 for stat in variable.statistics[1:])
        for stat in variable.statistics:
            groups = () if stat.group_value is None else (
                {"groupingId": "ARM", "groupId": arm_ids[stat.group_value]},
            )
            for operation, name in (("n", "N"), ("valid_n", "Valid N"),
                                    ("missing_n", "Missing N"), ("missing_percent", "Missing percent")):
                add(operation, name, getattr(stat, operation), groups=groups)
            if variable.data_type == "numeric":
                # F08 suppresses the singleton arm and Total, and has no summary for an empty arm.
                summary_reason = None
                if stat.valid_n == 0:
                    summary_reason = "low_n"
                elif stat.valid_n == 1 or (stat.group_value is None and single_valid_arm):
                    summary_reason = "single_valid_numeric"
                for operation, name in (("mean", "Mean"), ("sd", "Sample SD"), ("median", "Median"),
                                        ("q1", "Lower quartile"), ("q3", "Upper quartile")):
                    add(operation, name, getattr(stat, operation), groups=groups, reason=summary_reason)
            for category in stat.categories or []:
                category_groups = (*groups, {"groupingId": category_group,
                                             "groupId": category_ids[category.value]})
                add("category_n", "Category N", category.n, groups=category_groups)
                add("category_percent", "Category percent", category.percent, groups=category_groups)
        add("p", "Two-sided P value", variable.p.value, reason=variable.p.reason)
        if method_id == "welch_t":
            add("t", "Welch t statistic", _welch_statistic(variable), reason=variable.p.reason)
        if option.show_smd:
            add("smd", "Standardized mean difference", variable.smd.value, reason=variable.smd.reason)
        analyses.append({
            "id": analysis_id, "name": f"Baseline analysis {token}", "variable": token,
            "reason": {"controlledTerm": "DATA DRIVEN"},
            "purpose": {"controlledTerm": "EXPLORATORY OUTCOME MEASURE"},
            "methodId": method_id, "analysisSetId": set_id,
            "orderedGroupings": [{"order": index, "groupingId": group, "resultsByGroup": True}
                                 for index, group in enumerate(
                                     ["ARM", category_group] if category_values else ["ARM"], 1)],
            "results": results,
        })

    event = {
        "id": "RE_SYN_TABLE1", "name": "Synthetic Table 1 baseline results", "version": 1,
        "mainListOfContents": {"name": "Baseline analyses", "contentsList": {"listItems": [
            {"name": analysis["name"], "analysisId": analysis["id"], "level": 1, "order": index}
            for index, analysis in enumerate(analyses, 1)
        ]}},
        "analysisSets": [{"id": set_id, "name": "Confirmed Synthetic Cohort", "level": 1, "order": 1}],
        "analysisGroupings": groupings, "analyses": analyses, "methods": list(methods.values()),
    }
    validate_event(event)
    sidecar = {
        "schema_version": "icde.ars_sidecar.v1", "analysis_domain": "table1_baseline",
        "ars_schema_version": "1.0.0", "source_kind": source_kind, "result_id": table.result_id,
        "cohort_snapshot_id": cohort["snapshot_id"], "raw_sha256": table.source.raw_sha256,
        "cohort_source_sha256": cohort["source_sha256"],
        "analysis_set_digest": table.source.analysis_set_digest,
        "canonical_sha256": f"sha256:{_digest(event)}", "scipy_version": table.engine["scipy"],
        "contrast_direction": " − ".join(arm_names.values()) if len(arm_names) == 2 else None,
        "estimability_status": estimability,
    }
    return {"reporting_event": event, "sidecar": sidecar}


def compare_shell(event: dict, shell: dict) -> dict:
    current = {item["id"]: item for item in event["analyses"]}
    counts = dict(matched=0, method_mismatch=0, missing_analysis=0)
    rows = []
    for index, expected in enumerate(shell.get("analyses", []), 1):
        actual = current.get(expected["id"])
        variable = expected.get("variable")
        if actual is not None and actual["variable"] != variable:
            actual = None
        if actual is None:
            status = "missing_analysis"
        elif expected["methodId"] != actual["methodId"]:
            status = "method_mismatch"
        else:
            status = "matched"
        counts[status] += 1
        rows.append({
            "shell_position": index, "status": status,
            "variable": variable if isinstance(variable, str) and (
                variable in VARIABLE_ALIASES or VARIABLE_TOKEN.fullmatch(variable)) else None,
            "expected_method": expected["methodId"] if expected["methodId"] in METHOD_NAMES else None,
            "actual_method": actual["methodId"] if actual else None,
        })
    return {"counts": counts, "rows": rows}
