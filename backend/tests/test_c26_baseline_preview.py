"""SYN-STRAT-DESC-01/02: aggregate-only single-table baseline acceptance."""

import hashlib
import io
from pathlib import Path
import sqlite3
import stat

from fastapi.testclient import TestClient
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.main import create_app
from app.harness.workspace_guard import WorkspaceGuard


@pytest.fixture
def syn_env(tmp_path: Path, monkeypatch):
    import app.config as app_config
    import app.routers.datasets as datasets_router
    import app.routers.projects as projects_router

    upload = tmp_path / "uploads"
    upload.mkdir(exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload)
    if hasattr(projects_router, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router, "UPLOAD_DIR", upload)
    db_path = tmp_path / "syn.sqlite"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    init_db(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    app = create_app(static_dir=tmp_path / "none")

    def db_override():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    with TestClient(app) as client:
        yield client, upload, db_path
    WorkspaceGuard.unlock_for_deletion(upload)
    engine.dispose()


def make_table(client: TestClient, rows: list[dict], name="SYN_FAS"):
    project = client.post("/api/projects", json={"name": "SYN-C26"}).json()
    pid = project["id"]
    dataset = client.post("/api/datasets", json={
        "name": name, "project_id": pid, "patient_id_column": "SUBJID",
    }).json()
    ds_id = dataset["id"]
    data = pd.DataFrame(rows).to_csv(index=False).encode()
    uploaded = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=[("files", (f"{name}.csv", io.BytesIO(data), "text/csv"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    file_id = uploaded.json()[0]["id"]
    patch = client.patch(f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_id}", json={"variables": [
        {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
        {"column_name": "ARM", "effective_data_type": "categorical", "missing_codes": ["UNK"]},
        {"column_name": "AGE", "effective_data_type": "numeric", "missing_codes": ["999"]},
        {"column_name": "ALT", "effective_data_type": "numeric", "missing_codes": ["999"]},
        {"column_name": "ECOG", "effective_data_type": "categorical", "missing_codes": ["UNK"], "value_labels": {"0": "正常", "1": "受限"}},
        {"column_name": "NOTE", "effective_data_type": "text"},
    ]})
    assert patch.status_code == 200, patch.text
    return pid, ds_id, file_id, uploaded.json()[0]["file_name"]


def rows60():
    return [dict(
        SUBJID=f"SYN-{i:03d}", ARM="SYN-A" if i <= 30 else "SYN-B",
        AGE="999" if i in (2, 32) else str(20 + i % 10),
        ALT="" if i in (3, 33) else str(i),
        ECOG="UNK" if i in (4, 34) else str(i % 2), NOTE=f"SYN note {i}",
    ) for i in range(1, 61)]


def one_group(rows):
    for row in rows:
        row["ARM"] = "SYN-A"


def too_many_groups(rows):
    for i, row in enumerate(rows):
        row["ARM"] = f"SYN-{i % 11:02d}"


def all_missing_group(rows):
    for row in rows:
        row["ARM"] = "UNK"


def request(client, pid, ds, fid, group="ARM", columns=None):
    return client.post(f"/api/datasets/{ds}/baseline-preview?project_id={pid}", json={
        "group_column": group, "analysis_columns": columns or ["AGE", "ALT", "ECOG"], "file_id": fid,
    })


def sqlite_state(path: Path):
    with sqlite3.connect(path) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return tables, {name: db.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}


def test_syn_strat_desc_01_independent_oracle_and_invariance(syn_env):
    client, upload, db_path = syn_env
    rows = rows60()
    pid, ds, fid, filename = make_table(client, rows)
    raw = upload / ds / filename
    digest_before = hashlib.sha256(raw.read_bytes()).hexdigest()
    state_before = sqlite_state(db_path)
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    response = request(client, pid, ds, fid)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_n"] == 60
    assert [(g["value"], g["n"]) for g in body["groups"]] == [("SYN-A", 30), ("SYN-B", 30)]
    assert "sample_values" not in response.text and '"p_value"' not in response.text and '"smd"' not in response.text
    for variable in body["variables"]:
        col = variable["column_name"]
        for summary in variable["statistics"]:
            subset = rows if summary["group_value"] is None else [r for r in rows if r["ARM"] == summary["group_value"]]
            missing = {"AGE": {"999"}, "ALT": {"", "999"}, "ECOG": {"UNK"}}[col]
            present = [r[col] for r in subset if r[col] not in missing]
            assert (summary["n"], summary["valid_n"], summary["missing_n"]) == (len(subset), len(present), len(subset) - len(present))
            assert summary["missing_percent"] == round(100 * (len(subset) - len(present)) / len(subset), 2)
            if col in ("AGE", "ALT"):
                series = pd.Series([float(v) for v in present])
                for key, oracle in {
                    "mean": series.mean(), "sd": series.std(ddof=1), "median": series.median(),
                    "q1": series.quantile(.25), "q3": series.quantile(.75), "min": series.min(), "max": series.max(),
                }.items():
                    assert summary[key] == round(float(oracle), 6)
            else:
                for category in summary["categories"]:
                    count = present.count(category["value"])
                    assert category["n"] == count
                    assert category["percent"] == round(100 * count / len(present), 2)
                    assert category["label"] in ("正常", "受限")
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest_before
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == state_before


@pytest.mark.parametrize("change,group,columns,code", [
    ({0: {"ARM": ""}}, "ARM", ["AGE"], "MISSING_GROUP_VALUES"),
    ({0: {"ARM": "UNK"}}, "ARM", ["AGE"], "MISSING_GROUP_VALUES"),
    ({0: {"SUBJID": ""}}, "ARM", ["AGE"], "MISSING_SUBJECT_KEY_VALUES"),
    ({1: {"SUBJID": "SYN-001"}}, "ARM", ["AGE"], "DUPLICATE_SUBJECT_KEY"),
    ({}, "SUBJID", ["AGE"], "INVALID_GROUP_COLUMN"),
    ({}, "NOTE", ["AGE"], "INVALID_GROUP_COLUMN"),
    ({}, "ARM", ["SUBJID"], "INVALID_ANALYSIS_COLUMN"),
    ({}, "ARM", ["NOTE"], "INVALID_ANALYSIS_COLUMN"),
])
def test_syn_strat_desc_02_rejections(syn_env, change, group, columns, code):
    client, upload, db_path = syn_env
    rows = rows60()
    for index, edits in change.items():
        rows[index].update(edits)
    pid, ds, fid, filename = make_table(client, rows)
    raw = upload / ds / filename
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()
    before = sqlite_state(db_path)
    result = request(client, pid, ds, fid, group, columns)
    assert result.status_code == 422, result.text
    assert result.json()["code"] == code
    assert "SYN-001" not in result.text
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == before


@pytest.mark.parametrize("mutate,code", [
    (one_group, "GROUP_CARDINALITY_OUT_OF_RANGE"),
    (too_many_groups, "GROUP_CARDINALITY_OUT_OF_RANGE"),
    (all_missing_group, "MISSING_GROUP_VALUES"),
])
def test_syn_strat_desc_02_group_cardinality(syn_env, mutate, code):
    client, _, _ = syn_env
    rows = rows60()
    mutate(rows)
    pid, ds, fid, _ = make_table(client, rows)
    result = request(client, pid, ds, fid)
    assert result.status_code == 422, result.text
    assert result.json()["code"] == code


def test_syn_strat_desc_02_single_valid_value_redacted_and_cross_project(syn_env):
    client, _, _ = syn_env
    rows = rows60()
    for row in rows[:29]:
        row["AGE"] = "999"
    pid, ds, fid, _ = make_table(client, rows)
    result = request(client, pid, ds, fid, columns=["AGE"])
    assert result.status_code == 200, result.text
    stat_a = result.json()["variables"][0]["statistics"][1]
    assert stat_a["valid_n"] == 1
    assert all(stat_a[key] is None for key in ("mean", "sd", "median", "q1", "q3", "min", "max"))
    stat_total = result.json()["variables"][0]["statistics"][0]
    assert all(stat_total[key] is None for key in ("mean", "sd", "median", "q1", "q3", "min", "max"))
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert request(client, other, ds, fid).status_code == 404
