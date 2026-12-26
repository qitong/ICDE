"""SYN-DQG-01/02/03 count oracle, privacy, validation and read-only invariants."""

import csv
import hashlib
import os
from pathlib import Path
import stat

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.database import get_db
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project


def _snapshot(db):
    names = sorted(inspect(db.bind).get_table_names())
    return names, {name: sorted(repr(row) for row in db.execute(text(f'SELECT * FROM "{name}"')).all()) for name in names}


def _setup(test_db, tmp_path: Path):
    rows = []
    for i in range(60):
        rows.append({
            "SUBJID": f"SYN-{i:03d}", "ARM": "A", "AGE": "42",
            "AESTDTC": "2025-06-01", "AEENDTC": "2025-06-03",
        })
    for i in (3, 4):
        rows[i]["AEENDTC"] = "2025-05-30"
    for i in (5, 6, 7):
        rows[i]["AESTDTC"] = "2025-06"
    rows[8]["ARM"] = "OUTSIDER"
    rows[9]["AGE"] = "135"
    rows[10]["AESTDTC"] = "UNK"
    rows[11]["AGE"] = "dirty"
    rows[12]["AESTDTC"] = "2025-02-30"
    raw = tmp_path / "SYN_ADAE_DQ.csv"
    with raw.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    os.chmod(raw, 0o444)
    test_db.add_all([
        Project(id="syn-a", name="SYN-A"), Project(id="syn-b", name="SYN-B"),
        Dataset(id="syn-dq", name="SYN_ADAE_DQ", project_id="syn-a", type=DatasetType.RAW,
                folder_path=str(tmp_path), patient_id_column="SUBJID"),
        DatasetFile(id="syn-file", dataset_id="syn-dq", file_name=raw.name, original_name=raw.name,
                    file_path=str(raw), file_type="csv", file_size=raw.stat().st_size,
                    parse_status="parsed", column_info='[{"name":"SUBJID","data_type":"identifier"},{"name":"ARM","data_type":"categorical"},{"name":"AGE","data_type":"numeric"},{"name":"AESTDTC","data_type":"date"},{"name":"AEENDTC","data_type":"date"}]'),
        DatasetVariable(id="v-arm", dataset_id="syn-dq", file_id="syn-file", column_name="ARM",
                        column_order=1, inferred_data_type="categorical", effective_data_type="categorical",
                        clinical_role="treatment_arm", value_labels={"A": "Synthetic A", "B": "Synthetic B"}, missing_codes=[]),
        DatasetVariable(id="v-age", dataset_id="syn-dq", file_id="syn-file", column_name="AGE",
                        column_order=2, inferred_data_type="numeric", effective_data_type="numeric", missing_codes=[]),
        DatasetVariable(id="v-start", dataset_id="syn-dq", file_id="syn-file", column_name="AESTDTC",
                        column_order=3, inferred_data_type="date", effective_data_type="date", missing_codes=["UNK"]),
    ])
    test_db.commit()
    app = create_app(static_dir=tmp_path / "none")
    def db_override():
        yield test_db

    app.dependency_overrides[get_db] = db_override
    return app, raw


def _request(client, payload=None, project="syn-a"):
    return client.post(f"/api/datasets/syn-dq/quality-gate?project_id={project}", json=payload or {})


def _check(body, rule_id, col=None):
    return next(c for c in body["checks"] if c["rule_id"] == rule_id and c["column"] == col)


def test_syn_dqg_01_independent_counts_and_no_cell_values(test_db, tmp_path):
    app, _ = _setup(test_db, tmp_path)
    with TestClient(app) as client:
        response = _request(client, {"key_columns": ["AGE", "AESTDTC"],
            "date_order_rules": [{"start_col": "AESTDTC", "end_col": "AEENDTC"}],
            "numeric_range_rules": [{"column": "AGE", "min": 0, "max": 120}]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["row_count"] == 60
    assert _check(body, "date_order", "AESTDTC")["violation_count"] == 2
    assert _check(body, "date_order", "AESTDTC")["skipped_count"] == 5
    assert _check(body, "iso_date_distribution", "AESTDTC")["partial_date_count"] == 3
    assert _check(body, "iso_date_distribution", "AESTDTC")["invalid_date_count"] == 1
    assert _check(body, "iso_date_distribution", "AESTDTC")["status"] == "failed"
    assert _check(body, "declared_code_list", "ARM")["violation_count"] == 1
    assert _check(body, "numeric_range", "AGE")["violation_count"] == 1
    assert _check(body, "numeric_parse", "AGE")["violation_count"] == 1
    for secret in ("SYN-003", "OUTSIDER", "135", "dirty", "2025-05-30", "2025-02-30", "UNK"):
        assert secret not in response.text


def test_syn_dqg_02_unconfigured_and_declared_missing_precedence(test_db, tmp_path):
    app, _ = _setup(test_db, tmp_path)
    with TestClient(app) as client:
        response = _request(client, {"key_columns": ["AESTDTC"]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert _check(body, "date_order")["status"] == "not_configured"
    assert _check(body, "numeric_range")["status"] == "not_configured"
    date = _check(body, "iso_date_distribution", "AESTDTC")
    assert (date["partial_date_count"], date["invalid_date_count"], date["missing_count"]) == (3, 1, 1)
    completeness = _check(body, "key_completeness", "AESTDTC")
    assert (completeness["null_count"], completeness["declared_missing_count"], completeness["missing_rate"]) == (0, 1, round(1 / 60, 6))

    clean = tmp_path / "SYN_CLEAN_DQ.csv"
    clean.write_text("SUBJID,AGE,AESTDTC,AEENDTC\nSYN-C01,42,2025-06-01,2025-06-02\n", encoding="utf-8")
    os.chmod(clean, 0o444)
    test_db.add_all([
        Dataset(id="syn-clean", name="SYN_CLEAN_DQ", project_id="syn-a", type=DatasetType.RAW,
                folder_path=str(tmp_path), patient_id_column="SUBJID"),
        DatasetFile(id="syn-clean-file", dataset_id="syn-clean", file_name=clean.name, original_name=clean.name,
                    file_path=str(clean), file_type="csv", file_size=clean.stat().st_size, parse_status="parsed",
                    column_info='[{"name":"SUBJID","data_type":"identifier"},{"name":"AGE","data_type":"numeric"},{"name":"AESTDTC","data_type":"date"},{"name":"AEENDTC","data_type":"date"}]'),
    ])
    test_db.commit()
    with TestClient(app) as client:
        clean_response = client.post("/api/datasets/syn-clean/quality-gate?project_id=syn-a", json={
            "date_order_rules": [{"start_col": "AESTDTC", "end_col": "AEENDTC"}],
            "numeric_range_rules": [{"column": "AGE", "min": 0, "max": 120}],
        })
    assert clean_response.status_code == 200, clean_response.text
    assert all(item["status"] == "passed" and item["violation_count"] == 0 for item in clean_response.json()["checks"])


def test_syn_dqg_03_scope_validation_and_zero_mutations(test_db, tmp_path):
    app, raw = _setup(test_db, tmp_path)
    before = _snapshot(test_db)
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()
    with TestClient(app) as client:
        assert _request(client, project="syn-b").status_code == 404
        assert _request(client, {"numeric_range_rules": [{"column": "AGE", "min": 120, "max": 0}]}).status_code == 422
        assert _request(client, {"date_order_rules": [{"start_col": "ARM", "end_col": "AEENDTC"}]}).status_code == 422
        assert _request(client, {"date_order_rules": [{"start_col": "MISSING", "end_col": "AEENDTC"}]}).status_code == 422
        assert _request(client, {"numeric_range_rules": [{"column": "ARM", "min": 0}]}).status_code == 422
        assert _request(client, {"numeric_range_rules": [{"column": "AGE", "threshold": 120}]}).status_code == 422
        assert _request(client).status_code == 200
    assert _snapshot(test_db) == before
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest
