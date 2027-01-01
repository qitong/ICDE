"""SYN black-box tests for the C32 ARS source gates and numerical oracle."""

import hashlib
import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from tests.test_c26_baseline_preview import sqlite_state, syn_env  # noqa: F401
from tests.test_f10_reports import _confirmed_chain, _create


@pytest.fixture
def ars_chain(syn_env):
    client, _, db_path = syn_env
    ages = [52, 58, 61, 55, 64, 58, 48, 54, 50, 56, 52, 46]
    sexes = list("FMFMFFMMFMMF")
    rows = [dict(SUBJID=f"SYN-ARS-{i:02}", ARM="TRT" if i <= 6 else "CTRL",
                 AGE=age, SEX=sex, ALT=i, ECOG="1", NOTE="SYN private note")
            for i, (age, sex) in enumerate(zip(ages, sexes), 1)]
    pid, draft, table = _confirmed_chain(client, rows=rows)
    dataset, file_id = table["dataset_id"], table["file_id"]
    dictionary_url = f"/api/datasets/{dataset}/variables?project_id={pid}&file_id={file_id}"
    assert client.patch(dictionary_url, json={"variables": [
        {"column_name": "SEX", "effective_data_type": "categorical", "label": "SYN private label"},
    ]}).status_code == 200
    table["variables"] = [
        dict(column_name="AGE", p_enabled=True, method_confirmed=True, p_method="welch_t", show_smd=True),
        dict(column_name="SEX", p_enabled=True, method_confirmed=True, p_method="fisher_2x2",
             show_smd=True, positive_level="F"),
    ]
    result = client.post(f"/api/datasets/{dataset}/table1-results?ars_context=true", json=table)
    assert result.status_code == 200, result.text
    source = dict(source_kind="table1_result", cohort_draft_id=draft,
                  cohort_snapshot_id=result.headers["X-ARS-Cohort-Snapshot"],
                  table1_request=table, result_id=result.json()["result_id"])
    return client, db_path, pid, source


def test_syn_ars_pos_01_and_pos_02(ars_chain):
    client, db_path, pid, source = ars_chain
    before = sqlite_state(db_path)
    base = f"/api/projects/{pid}/ars"
    export = client.post(f"{base}/export", json=source)
    assert export.status_code == 200, export.text
    event, sidecar = export.json()["reporting_event"], export.json()["sidecar"]
    from app.schemas.ars import ARS_VALIDATOR, REPORTING_EVENT_VALIDATOR
    ARS_VALIDATOR.validate(event)
    REPORTING_EVENT_VALIDATOR.validate(event)
    assert sidecar["schema_version"] == "icde.ars_sidecar.v1"
    assert sidecar["analysis_set_digest"] == (
        "sha256:87fa106e3347668ec46b35828f2df60d339a64b7a387d0d34cb0efd0047c3c4f")
    assert sidecar["contrast_direction"] == "CTRL − TRT"
    by_variable = {a["variable"]: a for a in event["analyses"]}
    for name, expected in (("AGE", {"-3.031089", "0.012870", "-1.750000"}),
                           ("SEX", {"0.567100", "-0.707107"})):
        assert expected <= {r.get("rawValue") for r in by_variable[name]["results"]}
    assert "SYN-ARS-" not in export.text and "SYN private" not in export.text
    encoded = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert sidecar["canonical_sha256"] == f"sha256:{hashlib.sha256(encoded).hexdigest()}"

    shell = deepcopy(event)
    shell["methods"][0]["id"] = "mann_whitney_u"
    shell["analyses"][0]["methodId"] = "mann_whitney_u"
    shell["analyses"].append({**shell["analyses"][0], "id": "AN_BMI", "variable": "BMI"})
    compared = client.post(f"{base}/compare-shell", json={"source": source, "shell_json": json.dumps(shell)})
    assert compared.status_code == 200, compared.text
    assert compared.json()["counts"] == {"matched": 1, "method_mismatch": 1, "missing_analysis": 1}
    assert sqlite_state(db_path) == before


def test_syn_ars_neg_01_unconfirmed_drift_unverified_and_project_scope(ars_chain):
    client, db_path, pid, source = ars_chain
    draft, table = source["cohort_draft_id"], source["table1_request"]
    report = _create(client, pid, draft, table).json()
    report_source = dict(source_kind="verified_report", report_id=report["id"], revision=report["revision"])
    base = f"/api/projects/{pid}"
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert client.post(f"{base}/ars/export", json=report_source).status_code == 409
    assert client.post(f"{base}/reports/{report['id']}/verify").status_code == 200
    before = sqlite_state(db_path)
    assert client.post(f"{base}/ars/export", json=report_source).status_code == 200
    for scoped_source in (source, report_source):
        assert client.post(f"/api/projects/{other}/ars/export", json=scoped_source).status_code == 404
    bad = deepcopy(source)
    bad["table1_request"]["variables"][0]["method_confirmed"] = False
    assert client.post(f"{base}/ars/export", json=bad).status_code == 409
    with sqlite3.connect(db_path) as db:
        file_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?",
                                    (table["file_id"],)).fetchone()[0])
    file_path.write_bytes(file_path.read_bytes() + b"\n")
    for drifted_source in (source, report_source):
        assert client.post(f"{base}/ars/export", json=drifted_source).status_code == 409
    assert sqlite_state(db_path) == before


def test_syn_ars_neg_02_shell_validation(ars_chain):
    client, db_path, pid, source = ars_chain
    base = f"/api/projects/{pid}/ars"
    event = client.post(f"{base}/export", json=source).json()["reporting_event"]
    before = sqlite_state(db_path)
    wrong_number = deepcopy(event)
    wrong_number["analyses"][0]["results"][0]["rawValue"] = 12
    bad_operation = deepcopy(event)
    bad_operation["analyses"][0]["results"][0]["operationId"] = "MISSING_OP"
    non_decimal = deepcopy(event)
    non_decimal["analyses"][0]["results"][0]["rawValue"] = "NaN"
    shell_cases = [json.dumps({k: v for k, v in event.items() if k != "mainListOfContents"}),
                   json.dumps(wrong_number), json.dumps(bad_operation), json.dumps(non_decimal),
                   json.dumps({**event, "extra": True}), '{"id":"A","id":"B"}',
                   "[" * 50 + "]" * 50, " " * (5 * 1024 * 1024 + 1)]
    for shell in shell_cases:
        rejected = client.post(f"{base}/compare-shell", json={"source": source, "shell_json": shell})
        assert rejected.status_code == 422, rejected.text
    assert sqlite_state(db_path) == before


def test_syn_ars_rejects_cohort_drift_with_unchanged_membership(ars_chain):
    client, db_path, pid, source = ars_chain
    with sqlite3.connect(db_path) as db:
        path = Path(db.execute(
            "SELECT f.file_path FROM dataset_files f JOIN cohort_drafts d ON d.file_id = f.id WHERE d.id=?",
            (source["cohort_draft_id"],),
        ).fetchone()[0])
    before = sqlite_state(db_path)
    mode = path.stat().st_mode & 0o777
    path.chmod(0o644)
    path.write_bytes(path.read_bytes() + b"\n")
    path.chmod(mode)
    changed = path.read_bytes()
    rejected = client.post(f"/api/projects/{pid}/ars/export", json=source)
    assert rejected.status_code == 409, rejected.text
    assert path.read_bytes() == changed and path.stat().st_mode & 0o777 == mode
    assert sqlite_state(db_path) == before


def test_syn_ars_ne_does_not_serialize_value(ars_chain):
    client, _, pid, source = ars_chain
    table = source["table1_request"]
    table["variables"][1]["positive_level"] = None
    refreshed = client.post(f"/api/datasets/{table['dataset_id']}/table1-results?ars_context=true", json=table)
    assert refreshed.status_code == 200, refreshed.text
    source.update(result_id=refreshed.json()["result_id"],
                  cohort_snapshot_id=refreshed.headers["X-ARS-Cohort-Snapshot"])
    result = client.post(f"/api/projects/{pid}/ars/export", json=source)
    assert result.status_code == 200, result.text
    event = result.json()["reporting_event"]
    metric = next(r for r in event["analyses"][1]["results"] if r["operationId"] == "fisher_2x2_smd")
    assert metric == {"operationId": "fisher_2x2_smd", "formattedValue": "NE(positive_level_required)"}
