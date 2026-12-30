"""Versioned F09-R1 request/result JSON Schema artifacts stay aligned with runtime models."""

import json
import math
from pathlib import Path
import re
import sys

from pydantic import ValidationError
import pytest

from app.schemas.survival_result import (
    MAX_FINITE_FLOAT64,
    MAX_FINITE_FLOAT64_INT,
    SurvivalRequestV1,
    SurvivalResultV1,
)


SCHEMA_DIR = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def _structural(value):
    """Ignore presentation-only schema annotations while freezing machine structure."""
    if isinstance(value, dict):
        return {
            key: _structural(item)
            for key, item in value.items()
            if key not in ("title", "description")
        }
    if isinstance(value, list):
        return [_structural(item) for item in value]
    return value


def _validate_json_schema(instance, schema: dict, root: dict) -> bool:
    """Minimal Draft 2020-12 JSON Schema evaluator for bidirectional contract verification."""
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/$defs/")
        target = root["$defs"][ref.split("/")[-1]]
        return _validate_json_schema(instance, target, root)

    if "anyOf" in schema:
        if not any(_validate_json_schema(instance, sub, root) for sub in schema["anyOf"]):
            return False

    if "allOf" in schema:
        for sub in schema["allOf"]:
            if not _validate_json_schema(instance, sub, root):
                return False

    if "if" in schema:
        if _validate_json_schema(instance, schema["if"], root):
            if "then" in schema and not _validate_json_schema(instance, schema["then"], root):
                return False
        elif "else" in schema and not _validate_json_schema(instance, schema["else"], root):
            return False

    if "const" in schema and instance != schema["const"]:
        return False
    if "enum" in schema and instance not in schema["enum"]:
        return False

    expected_type = schema.get("type")
    if expected_type == "null":
        return instance is None
    if expected_type == "boolean":
        return isinstance(instance, bool)
    if expected_type == "string":
        if not isinstance(instance, str):
            return False
        if "minLength" in schema and len(instance) < schema["minLength"]:
            return False
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            return False
    if expected_type == "number":
        if isinstance(instance, bool) or not isinstance(instance, (int, float)):
            return False
        if isinstance(instance, float) and not math.isfinite(instance):
            return False
        if "minimum" in schema and instance < schema["minimum"]:
            return False
        if "maximum" in schema and instance > schema["maximum"]:
            return False
    if expected_type == "integer":
        if isinstance(instance, bool) or not isinstance(instance, int):
            return False
    if expected_type == "array":
        if not isinstance(instance, list):
            return False
        if "minItems" in schema and len(instance) < schema["minItems"]:
            return False
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            return False
        if "items" in schema:
            for item in instance:
                if not _validate_json_schema(item, schema["items"], root):
                    return False
    if expected_type == "object" and not isinstance(instance, dict):
        return False
    if isinstance(instance, dict):
        for req in schema.get("required", []):
            if req not in instance:
                return False
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            if any(k not in props for k in instance):
                return False
        for key, val in instance.items():
            if key in props and not _validate_json_schema(val, props[key], root):
                return False

    return True


@pytest.mark.parametrize(
    "filename,model,urn",
    [
        ("survival-request-v1.schema.json", SurvivalRequestV1, "urn:icde:survival:request:v1"),
        ("survival-result-v1.schema.json", SurvivalResultV1, "urn:icde:survival:result:v1"),
    ],
)
def test_frozen_survival_schema_matches_runtime_contract(filename, model, urn):
    schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
    assert schema.pop("$id") == urn
    assert schema.pop("$schema") == "https://json-schema.org/draft/2020-12/schema"
    assert _structural(schema) == _structural(model.model_json_schema())


def test_survival_result_version_and_closed_status_sets():
    schema = json.loads((SCHEMA_DIR / "survival-result-v1.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["schema_version"]["const"] == "icde.analysis-result.v1"
    assert schema["properties"]["kind"]["const"] == "survival"
    assert schema["properties"]["method_spec_version"]["const"] == "f09-r1-frozen"
    assert set(schema["$defs"]["SurvivalLogRankResult"]["properties"]["status"]["enum"]) == {
        "ok",
        "not_estimable",
    }
    assert set(schema["$defs"]["SurvivalMedianEstimate"]["properties"]["status"]["enum"]) == {
        "reached",
        "not_reached",
    }
    assert schema["$defs"]["SurvivalPhTestResult"]["properties"]["rmst_auto_switch"]["const"] is False


def _base_valid_request() -> dict:
    return {
        "project_id": "SYN-P",
        "dataset_id": "SYN-D",
        "file_id": "SYN-F",
        "analysis_population": "FAS",
        "endpoint_name": "OS",
        "time_origin": "Randomization",
        "time_unit": "days",
        "observation_cutoff": "2026-12-01",
        "subject_id_column": "USUBJID",
        "arm_column": "ARM",
        "reference_arm": "A",
        "comparison_arm": "B",
        "time_column": "AVAL",
        "status_column": "CNSR",
        "event_code": "0",
        "censor_code": "1",
        "zero_time_valid": False,
        "covariates": [],
    }


def test_survival_request_bidirectional_schema_and_runtime_consistency():
    schema = json.loads((SCHEMA_DIR / "survival-request-v1.schema.json").read_text(encoding="utf-8"))
    assert "x-runtime-invariants" in schema
    assert schema["properties"]["risk_table_times"]["anyOf"][0]["items"]["maximum"] == MAX_FINITE_FLOAT64
    assert MAX_FINITE_FLOAT64 == sys.float_info.max
    assert MAX_FINITE_FLOAT64_INT == int(sys.float_info.max)

    # Valid requests accepted by frozen JSON Schema, Pydantic model_validate, AND model_validate_json
    valid_payloads = [
        _base_valid_request(),
        {
            **_base_valid_request(),
            "covariates": [
                {"column_name": "AGE", "kind": "numeric"},
                {"column_name": "STAGE", "kind": "categorical", "reference_level": "I"},
            ],
            "risk_table_times": [0, 2, 4.5, 8],
        },
        {
            **_base_valid_request(),
            "risk_table_times": [0, 1e308],
        },
        {
            **_base_valid_request(),
            "risk_table_times": [0, MAX_FINITE_FLOAT64_INT],
        },
        {
            **_base_valid_request(),
            "covariates": [{"column_name": "X", "kind": "numeric", "reference_level": None}],
            "risk_table_times": None,
        },
    ]
    for payload in valid_payloads:
        assert _validate_json_schema(payload, schema, schema) is True, payload
        model = SurvivalRequestV1.model_validate(payload)
        assert model.endpoint_name == "OS"
        model_json = SurvivalRequestV1.model_validate_json(json.dumps(payload))
        assert model_json.endpoint_name == "OS"

    # Invalid requests rejected by frozen JSON Schema, Pydantic model_validate, AND model_validate_json
    invalid_both_payloads = [
        {**_base_valid_request(), "endpoint_name": ""},
        {**_base_valid_request(), "time_origin": "   "},
        {**_base_valid_request(), "endpoint_name": 123},
        {**_base_valid_request(), "cohort_draft_id": 456},
        {**_base_valid_request(), "zero_time_valid": "false"},
        {**_base_valid_request(), "zero_time_valid": "true"},
        {**_base_valid_request(), "zero_time_valid": 0},
        {**_base_valid_request(), "zero_time_valid": 1},
        {**_base_valid_request(), "covariates": [{"column_name": "STAGE", "kind": "categorical"}]},
        {**_base_valid_request(), "covariates": [{"column_name": "STAGE", "kind": "categorical", "reference_level": None}]},
        {**_base_valid_request(), "covariates": [{"column_name": "STAGE", "kind": "categorical", "reference_level": "   "}]},
        {**_base_valid_request(), "covariates": [{"column_name": "STAGE", "kind": "categorical", "reference_level": 1}]},
        {**_base_valid_request(), "covariates": [{"column_name": "AGE", "kind": "numeric", "reference_level": "0"}]},
        {**_base_valid_request(), "risk_table_times": ["1"]},  # Strict numeric: string coercion rejected by all layers!
        {**_base_valid_request(), "risk_table_times": [True]},
        {**_base_valid_request(), "risk_table_times": [-1]},
        {**_base_valid_request(), "risk_table_times": [-1.0]},
        {**_base_valid_request(), "risk_table_times": [MAX_FINITE_FLOAT64_INT + 1]},  # Exact int(max)+1 rejected before float rounding!
        {**_base_valid_request(), "risk_table_times": [10**400]},  # Overflow beyond finite float64 max rejected by all layers!
        {**_base_valid_request(), "risk_table_times": []},
        {**_base_valid_request(), "unexpected_extra": "forbid"},
    ]
    for payload in invalid_both_payloads:
        assert _validate_json_schema(payload, schema, schema) is False, f"Schema unexpectedly accepted: {payload}"
        with pytest.raises(ValidationError):
            SurvivalRequestV1.model_validate(payload)
        with pytest.raises(ValidationError):
            SurvivalRequestV1.model_validate_json(json.dumps(payload))


def test_survival_request_cross_field_runtime_invariants():
    base = _base_valid_request()
    with pytest.raises(ValidationError):
        SurvivalRequestV1.model_validate({**base, "comparison_arm": "A"})
    with pytest.raises(ValidationError):
        SurvivalRequestV1.model_validate({**base, "censor_code": "0"})
    with pytest.raises(ValidationError):
        SurvivalRequestV1.model_validate({**base, "time_column": "ARM"})
    with pytest.raises(ValidationError):
        SurvivalRequestV1.model_validate(
            {
                **base,
                "covariates": [
                    {"column_name": "X", "kind": "numeric"},
                    {"column_name": "X", "kind": "numeric"},
                ],
            }
        )
