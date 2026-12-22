"""SYN-DIFF-COMP-01/02: explicit composite Diff and C27 shared-entry regression."""

import hashlib
import stat
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import inspect, text

from app.models.dataset import Dataset, DatasetFile
from app.services.diff_calculator import DiffCalculator, DiffValidationError
from tests.test_c27_subject_coverage import table as _coverage_table, request as _coverage_request
from tests.test_f05_version_diff_stale import client, _create_project, _upload_csv_dataset  # noqa: F401


def _pair(client, project_id, old, new, suffix):
    base = _upload_csv_dataset(client, project_id=project_id, name=f"SYN_COMP_{suffix}_V1", df=pd.DataFrame(old))
    target = _upload_csv_dataset(client, project_id=project_id, name=f"SYN_COMP_{suffix}_V2", df=pd.DataFrame(new), parent_dataset_id=base["id"])
    return base, target


def _snapshot(test_db, ids):
    files = test_db.query(DatasetFile).filter(DatasetFile.dataset_id.in_(ids)).all()
    datasets = test_db.query(Dataset).filter(Dataset.id.in_(ids)).all()
    return (
        sorted((d.id, d.project_id, d.patient_id_column, d.is_stale) for d in datasets),
        sorted((f.id, f.dataset_id, f.file_path, stat.S_IMODE(Path(f.file_path).stat().st_mode), hashlib.sha256(Path(f.file_path).read_bytes()).hexdigest()) for f in files),
    )


def _db_snapshot(test_db):
    """Capture every SQLite table to prove the read-only Diff path writes nothing."""
    return {
        table: [tuple(row) for row in test_db.execute(text(f'SELECT * FROM "{table}" ORDER BY rowid'))]
        for table in inspect(test_db.bind).get_table_names()
    }


def test_syn_diff_comp_01_tuple_encoding_does_not_collide_or_compare_key_columns():
    old = pd.DataFrame([
        {"SYN_A": "SYN-x,y", "SYN_B": "SYN-z", "VALUE": 1},
        {"SYN_A": "SYN-x", "SYN_B": "SYN-y,z", "VALUE": 2},
    ])
    new = old.iloc[::-1].copy().reset_index(drop=True)
    new.loc[0, "VALUE"] = 3
    result = DiffCalculator().calculate_dataframe_diff(old, new, key_column=["SYN_A", "SYN_B"])
    assert (result["added_subjects"], result["removed_subjects"], result["modified_subjects"]) == (0, 0, 1)
    assert result["cell_changes"] == [{
        "subject_id": '["SYN-x","SYN-y,z"]', "column": "VALUE", "column_label": None,
        "old_value": 2, "new_value": 3,
    }]
    assert result["per_column_change_counts"] == {"VALUE": 1}


def test_syn_diff_comp_02_counts_invalid_rows_once_even_with_two_blank_components():
    old = pd.DataFrame([{"SYN_A": "", "SYN_B": " ", "VALUE": "SYN-secret"}])
    new = pd.DataFrame([{"SYN_A": "SYN-1", "SYN_B": "SYN-2", "VALUE": "SYN-safe"}])
    with pytest.raises(DiffValidationError) as error:
        DiffCalculator().calculate_dataframe_diff(old, new, key_column=["SYN_A", "SYN_B"])
    assert error.value.code == "NULL_OR_BLANK_PRIMARY_KEY"
    assert error.value.extra["old_null_or_blank_count"] == 1
    assert "SYN-secret" not in str(error.value.to_payload())


def test_syn_diff_comp_01_two_and_three_column_exact_pairing(client, test_db):
    pid = _create_project(client, "SYN-DIFF-COMP-01")
    old = [
        {"SUBJID": "SYN-001", "VISIT": "01", "AESEQ": "1", "VALUE": "SYN-old-a"},
        {"SUBJID": "SYN-001", "VISIT": "02", "AESEQ": "1", "VALUE": "SYN-old-b"},
        {"SUBJID": "SYN-002", "VISIT": "01", "AESEQ": "1", "VALUE": "SYN-removed"},
    ]
    new = [
        {"SUBJID": "SYN-001", "VISIT": "02", "AESEQ": "1", "VALUE": "SYN-new-b"},
        {"SUBJID": "SYN-001", "VISIT": "01", "AESEQ": "1", "VALUE": "SYN-old-a"},
        {"SUBJID": "SYN-003", "VISIT": "01", "AESEQ": "1", "VALUE": "SYN-added"},
    ]
    base, target = _pair(client, pid, old, new, "GOOD")
    before = _snapshot(test_db, [base["id"], target["id"]])
    before_db = _db_snapshot(test_db)
    url = f"/api/datasets/{target['id']}/diff?project_id={pid}&base_dataset_id={base['id']}"
    single = client.get(url)
    assert single.status_code == 422 and single.json()["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"
    legacy_single_alias = client.post(url, json={"project_id": pid, "key_columns": ["SUBJID"]})
    assert legacy_single_alias.status_code == 422
    assert legacy_single_alias.json()["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"

    two = client.get(url + "&key_columns=SUBJID&key_columns=VISIT")
    assert two.status_code == 200, two.text
    body = two.json()
    assert body["key_columns"] == ["SUBJID", "VISIT"]
    assert (body["added_subjects"], body["removed_subjects"], body["modified_subjects"], body["unchanged_subjects"]) == (1, 1, 1, 1)
    assert body["added_subject_ids"] == ['["SYN-003","01"]']
    assert body["removed_subject_ids"] == ['["SYN-002","01"]']
    assert body["cell_changes"] == [{"subject_id": '["SYN-001","02"]', "column": "VALUE", "column_label": None, "old_value": "SYN-old-b", "new_value": "SYN-new-b"}]
    assert body["per_column_change_counts"] == {"VALUE": 1}

    three = client.post(url, json={"project_id": pid, "key_columns": ["SUBJID", "VISIT", "AESEQ"]})
    assert three.status_code == 200, three.text
    assert three.json()["key_columns"] == ["SUBJID", "VISIT", "AESEQ"]
    assert three.json()["cell_changes"][0]["subject_id"] == '["SYN-001","02","1"]'
    assert three.json()["total_cell_changes"] == 1
    assert _snapshot(test_db, [base["id"], target["id"]]) == before
    assert _db_snapshot(test_db) == before_db

    # C27 shares datasets.py; its count-only endpoint remains intact on the same project.
    anchor, _ = _coverage_table(client, pid, "SYN_COMP_C27_ANCHOR", ["SYN-C01", "SYN-C02"])
    companion, _ = _coverage_table(client, pid, "SYN_COMP_C27_COMPANION", ["SYN-C02", "SYN-C03"])
    coverage_before = _snapshot(test_db, [anchor["dataset_id"], companion["dataset_id"]])
    coverage_db_before = _db_snapshot(test_db)
    coverage = _coverage_request(client, pid, anchor, [companion])
    assert coverage.status_code == 200, coverage.text
    assert (coverage.json()["tables"][0]["matched_count"], coverage.json()["tables"][0]["table_only_count"]) == (1, 1)
    assert "SYN-C01" not in coverage.text
    assert _snapshot(test_db, [anchor["dataset_id"], companion["dataset_id"]]) == coverage_before
    assert _db_snapshot(test_db) == coverage_db_before
    assert _snapshot(test_db, [base["id"], target["id"]]) == before

    triple_old = [
        {"SUBJID": "SYN-T01", "VISIT": "01", "AESEQ": "01", "VALUE": "SYN-A"},
        {"SUBJID": "SYN-T01", "VISIT": "01", "AESEQ": "02", "VALUE": "SYN-B"},
    ]
    triple_new = [
        {"SUBJID": "SYN-T01", "VISIT": "01", "AESEQ": "02", "VALUE": "SYN-B-CHANGED"},
        {"SUBJID": "SYN-T01", "VISIT": "01", "AESEQ": "01", "VALUE": "SYN-A"},
    ]
    triple_base, triple_target = _pair(client, pid, triple_old, triple_new, "TRIPLE")
    triple_url = f"/api/datasets/{triple_target['id']}/diff?project_id={pid}&base_dataset_id={triple_base['id']}"
    assert client.get(triple_url + "&key_columns=SUBJID&key_columns=VISIT").json()["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"
    triple = client.get(triple_url + "&key_columns=SUBJID&key_columns=VISIT&key_columns=AESEQ")
    assert triple.status_code == 200, triple.text
    assert triple.json()["cell_changes"][0]["subject_id"] == '["SYN-T01","01","02"]'
    assert triple.json()["cell_changes"][0]["old_value"] == "SYN-B"
    assert triple.json()["cell_changes"][0]["new_value"] == "SYN-B-CHANGED"


def test_syn_diff_comp_02_rejects_invalid_keys_and_cross_project_without_mutation(client, test_db):
    pid = _create_project(client, "SYN-DIFF-COMP-02")
    other_pid = _create_project(client, "SYN-DIFF-COMP-OTHER")
    old = [{"SUBJID": "SYN-001", "VISIT": "01", "AESEQ": "1", "VALUE": "SYN-secret"}, {"SUBJID": "SYN-001", "VISIT": "02", "AESEQ": "1", "VALUE": "SYN-secret"}]
    base, target = _pair(client, pid, old, old, "BAD")
    foreign = _upload_csv_dataset(client, project_id=other_pid, name="SYN_COMP_FOREIGN", df=pd.DataFrame(old))
    before = _snapshot(test_db, [base["id"], target["id"], foreign["id"]])
    before_db = _db_snapshot(test_db)
    url = f"/api/datasets/{target['id']}/diff?project_id={pid}&base_dataset_id={base['id']}"

    cases = [
        (["SUBJID", "MISSING"], "MISSING_PRIMARY_KEY_COLUMN"),
        (["SUBJID", "VISIT", "VISIT"], "INVALID_COMPOSITE_KEY_COLUMNS"),
    ]
    for columns, code in cases:
        response = client.post(url, json={"project_id": pid, "key_columns": columns})
        assert response.status_code == 422 and response.json()["code"] == code, response.text
    assert _db_snapshot(test_db) == before_db

    duplicate = client.get(url + "&key_columns=SUBJID&key_columns=AESEQ")
    assert duplicate.status_code == 422 and duplicate.json()["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"
    assert "SYN-secret" not in duplicate.text

    blank = _upload_csv_dataset(client, project_id=pid, name="SYN_COMP_BLANK", df=pd.DataFrame([{"SUBJID": "SYN-001", "VISIT": " ", "AESEQ": "1", "VALUE": "SYN-secret"}]))
    before_blank = _snapshot(test_db, [base["id"], target["id"], foreign["id"], blank["id"]])
    before_blank_db = _db_snapshot(test_db)
    empty = client.get(f"/api/datasets/{blank['id']}/diff?project_id={pid}&base_dataset_id={base['id']}&key_columns=SUBJID&key_columns=VISIT")
    assert empty.status_code == 422 and empty.json()["code"] == "NULL_OR_BLANK_PRIMARY_KEY"
    assert "SYN-secret" not in empty.text
    assert _db_snapshot(test_db) == before_blank_db

    no_visit = _upload_csv_dataset(client, project_id=pid, name="SYN_COMP_NO_VISIT", df=pd.DataFrame([{"SUBJID": "SYN-001", "AESEQ": "1", "VALUE": "SYN-secret"}]))
    side_snapshot = _snapshot(test_db, [base["id"], no_visit["id"]])
    side_db_snapshot = _db_snapshot(test_db)
    missing_new = client.get(f"/api/datasets/{no_visit['id']}/diff?project_id={pid}&base_dataset_id={base['id']}&key_columns=SUBJID&key_columns=VISIT")
    assert missing_new.status_code == 422 and missing_new.json()["code"] == "MISSING_PRIMARY_KEY_COLUMN"
    assert missing_new.json()["missing_in_old"] is False and missing_new.json()["missing_in_new"] is True
    missing_old = client.get(f"/api/datasets/{base['id']}/diff?project_id={pid}&base_dataset_id={no_visit['id']}&key_columns=SUBJID&key_columns=VISIT")
    assert missing_old.status_code == 422 and missing_old.json()["code"] == "MISSING_PRIMARY_KEY_COLUMN"
    assert missing_old.json()["missing_in_old"] is True and missing_old.json()["missing_in_new"] is False
    assert _snapshot(test_db, [base["id"], no_visit["id"]]) == side_snapshot
    assert _db_snapshot(test_db) == side_db_snapshot

    cross = client.post(url, json={"project_id": pid, "base_dataset_id": foreign["id"], "key_columns": ["SUBJID", "VISIT"]})
    assert cross.status_code == 422 and cross.json()["code"] == "CROSS_PROJECT_DIFF_FORBIDDEN"
    assert _snapshot(test_db, [base["id"], target["id"], foreign["id"], blank["id"]]) == before_blank
    assert before == _snapshot(test_db, [base["id"], target["id"], foreign["id"]])
