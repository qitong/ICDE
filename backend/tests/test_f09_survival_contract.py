"""Versioned F09-R1 request/result JSON Schema artifacts stay aligned with runtime models."""

import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from app.schemas.survival_result import SurvivalRequestV1, SurvivalResultV1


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


def test_survival_request_cross_field_validators():
    base = {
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
    }
    req = SurvivalRequestV1(**base)
    assert req.zero_time_valid is False

    # Same arms rejected
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "comparison_arm": "A"})

    # Same event and censor codes rejected
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "censor_code": "0"})

    # Categorical covariate requires explicit reference_level
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "covariates": [{"column_name": "X", "kind": "categorical"}]})

    # Numeric covariate forbids reference_level
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "covariates": [{"column_name": "X", "kind": "numeric", "reference_level": "0"}]})

    # Negative or empty risk_table_times rejected
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "risk_table_times": [-1.0]})
    with pytest.raises(ValidationError):
        SurvivalRequestV1(**{**base, "risk_table_times": []})
