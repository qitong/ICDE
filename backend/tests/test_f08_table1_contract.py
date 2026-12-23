"""Versioned F08 request/result JSON Schema artifacts stay aligned with runtime models."""

import json
from pathlib import Path

import pytest

from app.schemas.table1_result import Table1Request, Table1ResultV1


SCHEMA_DIR = Path(__file__).resolve().parents[2] / "docs" / "schemas"


def _structural(value):
    """Ignore presentation-only schema annotations while freezing machine structure."""
    if isinstance(value, dict):
        return {key: _structural(item) for key, item in value.items()
                if key not in ("title", "description")}
    if isinstance(value, list):
        return [_structural(item) for item in value]
    return value


@pytest.mark.parametrize("filename,model,urn", [
    ("table1-request-v1.schema.json", Table1Request, "urn:icde:table1:request:v1"),
    ("table1-result-v1.schema.json", Table1ResultV1, "urn:icde:table1:result:v1"),
])
def test_frozen_schema_matches_runtime_contract(filename, model, urn):
    schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
    assert schema.pop("$id") == urn
    assert schema.pop("$schema") == "https://json-schema.org/draft/2020-12/schema"
    assert _structural(schema) == _structural(model.model_json_schema())


def test_result_status_and_version_are_closed_sets():
    schema = json.loads((SCHEMA_DIR / "table1-result-v1.schema.json").read_text(encoding="utf-8"))
    assert schema["properties"]["schema_version"]["const"] == "icde.analysis-result.v1"
    assert schema["properties"]["kind"]["const"] == "table1"
    assert schema["properties"]["method_spec_version"]["const"] == "f08-r1-candidate"
    assert set(schema["$defs"]["Table1Metric"]["properties"]["status"]["enum"]) == {
        "ok", "suppressed", "not_estimable", "not_estimable_sparse_table",
        "not_estimable_single_arm", "deferred_multiarm", "deferred_multicategory_smd",
        "not_requested",
    }
