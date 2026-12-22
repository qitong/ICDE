"""SYN-COVER-01/02: count-only lexical coverage, isolation, and RAW/SQLite invariance."""

import hashlib
import io
from pathlib import Path
import sqlite3
import stat

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app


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
    db_path = tmp_path / "syn-cover.sqlite"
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


def project(client: TestClient, name: str) -> str:
    response = client.post("/api/projects", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def table(client: TestClient, pid: str, name: str, values: list[str], *, version="SYN-FINAL"):
    response = client.post("/api/datasets", json={
        "name": name,
        "project_id": pid,
        "study_name": "SYN-TRIAL-301",
        "version_name": version,
        "patient_id_column": "SUBJID",
    })
    assert response.status_code == 201, response.text
    ds = response.json()["id"]
    content = ("SUBJID,SYN_MARK\n" + "".join(f"{value},SYN-CELL\n" for value in values)).encode()
    uploaded = client.post(
        f"/api/datasets/{ds}/files?project_id={pid}",
        files=[("files", (f"{name}.csv", io.BytesIO(content), "text/csv"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    file = uploaded.json()[0]
    return {"dataset_id": ds, "file_id": file["id"], "key_column": "SUBJID"}, file["file_name"]


def request(client, pid, anchor, tables):
    return client.post(f"/api/datasets/subject-coverage/preview?project_id={pid}", json={
        "project_id": pid,
        "study_name": "SYN-TRIAL-301",
        "version_name": "SYN-FINAL",
        "anchor": anchor,
        "tables": tables,
    })


def sqlite_state(path: Path):
    with sqlite3.connect(path) as db:
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return tables, {name: db.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}


def raw_state(upload: Path, assets):
    return {
        str(upload / item[0]["dataset_id"] / item[1]): (
            stat.S_IMODE((upload / item[0]["dataset_id"] / item[1]).stat().st_mode),
            hashlib.sha256((upload / item[0]["dataset_id"] / item[1]).read_bytes()).hexdigest(),
        )
        for item in assets
    }


def test_syn_cover_01_counts_missing_codes_lexical_and_invariance(syn_env):
    client, upload, db_path = syn_env
    pid = project(client, "SYN-COVER-01")
    anchor = table(client, pid, "SYN_ADSL", ["S001", "S002", "S003", "S004", "S005"])
    adae = table(client, pid, "SYN_ADAE", ["S001", "S001", "S003", "S006", ""])
    adlb = table(client, pid, "SYN_ADLB", ["S001", "S002", "S003", "S005"])
    assets = [anchor, adae, adlb]
    before_db, before_raw = sqlite_state(db_path), raw_state(upload, assets)
    assert all(mode == 0o444 for mode, _ in before_raw.values())

    response = request(client, pid, anchor[0], [adae[0], adlb[0]])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["anchor"]["row_count"] == body["anchor"]["unique_key_count"] == 5
    assert body["anchor"]["empty_key_row_count"] == body["anchor"]["duplicate_extra_row_count"] == 0
    assert not ({"matched_count", "anchor_missing_count", "table_only_count", "coverage_numerator", "coverage_denominator"} & body["anchor"].keys())
    a, b = body["tables"]
    assert tuple(a[k] for k in (
        "row_count", "unique_key_count", "matched_count", "anchor_missing_count",
        "table_only_count", "empty_key_row_count", "duplicate_extra_row_count",
        "coverage_numerator", "coverage_denominator",
    )) == (5, 3, 2, 3, 1, 1, 1, 2, 5)
    assert tuple(b[k] for k in (
        "row_count", "unique_key_count", "matched_count", "anchor_missing_count",
        "table_only_count", "empty_key_row_count", "duplicate_extra_row_count",
        "coverage_numerator", "coverage_denominator",
    )) == (4, 4, 4, 1, 0, 0, 0, 4, 5)
    assert body["common_coverage_count"] == 2
    assert body["common_coverage_denominator"] == 5
    assert [item["file_id"] for item in body["tables"]] == [adae[0]["file_id"], adlb[0]["file_id"]]
    assert all(secret not in response.text for secret in ("S001", "S006", "SYN-CELL", "sample_rows", "sample_values"))
    assert sqlite_state(db_path) == before_db
    assert raw_state(upload, assets) == before_raw

    # #17 declared key missing code and #7/#38 literal, not numeric, comparison.
    lexical = table(client, pid, "SYN_LEXICAL", ["S001", "S1", "MISS", "S003"])
    patched = client.patch(
        f"/api/datasets/{lexical[0]['dataset_id']}/variables?project_id={pid}&file_id={lexical[0]['file_id']}",
        json={"variables": [{"column_name": "SUBJID", "missing_codes": ["MISS"]}]},
    )
    assert patched.status_code == 200, patched.text
    lexical_response = request(client, pid, anchor[0], [lexical[0]])
    assert lexical_response.status_code == 200, lexical_response.text
    assert lexical_response.json()["tables"][0]["empty_key_row_count"] == 1
    assert lexical_response.json()["tables"][0]["table_only_count"] == 1
    assert lexical_response.json()["tables"][0]["matched_count"] == 2


@pytest.mark.parametrize("anchor_values,code", [
    (["S001", "S001"], "DUPLICATE_ANCHOR_KEY"),
    (["S001", ""], "EMPTY_ANCHOR_KEY"),
    (["", ""], "ZERO_VALID_ANCHOR_KEYS"),
])
def test_syn_cover_02_anchor_rejections_leave_files_and_db_unchanged(syn_env, anchor_values, code):
    client, upload, db_path = syn_env
    pid = project(client, "SYN-COVER-02")
    anchor = table(client, pid, "SYN_ADSL", anchor_values)
    companion = table(client, pid, "SYN_ADAE", ["S001", "S001"])
    assets = [anchor, companion]
    before_db, before_raw = sqlite_state(db_path), raw_state(upload, assets)
    response = request(client, pid, anchor[0], [companion[0]])
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert "S001" not in response.text
    assert sqlite_state(db_path) == before_db
    assert raw_state(upload, assets) == before_raw


def test_syn_cover_02_scope_files_columns_and_duplicates(syn_env):
    client, upload, db_path = syn_env
    pid = project(client, "SYN-COVER-02-A")
    other_pid = project(client, "SYN-COVER-02-B")
    anchor = table(client, pid, "SYN_ADSL", ["S001", "S002"])
    companion = table(client, pid, "SYN_ADAE", ["S001", "S001"])
    wrong_version = table(client, pid, "SYN_IA1", ["S001"], version="SYN-IA1")
    foreign = table(client, other_pid, "SYN_FOREIGN_SECRET", ["S001"])
    assets = [anchor, companion, wrong_version, foreign]
    before_db, before_raw = sqlite_state(db_path), raw_state(upload, assets)
    cases = [
        (companion[0] | {"key_column": "SYN_UNKNOWN"}, 422, "INVALID_KEY_COLUMN"),
        (wrong_version[0], 422, "LOCK_SCOPE_MISMATCH"),
        (foreign[0], 404, None),
        (companion[0] | {"file_id": "SYN-BOGUS"}, 404, None),
    ]
    for item, status, code in cases:
        response = request(client, pid, anchor[0], [item])
        assert response.status_code == status, response.text
        if code:
            assert response.json()["code"] == code
        assert "SYN_FOREIGN_SECRET" not in response.text
    repeated = request(client, pid, anchor[0], [companion[0], companion[0]])
    assert repeated.status_code == 422 and repeated.json()["code"] == "DUPLICATE_TABLE"
    mismatched = client.post(f"/api/datasets/subject-coverage/preview?project_id={pid}", json={
        "project_id": other_pid, "study_name": "SYN-TRIAL-301", "version_name": "SYN-FINAL",
        "anchor": anchor[0], "tables": [companion[0]],
    })
    assert mismatched.status_code == 422
    assert sqlite_state(db_path) == before_db
    assert raw_state(upload, assets) == before_raw


def test_syn_cover_02_unparsed_and_unassigned_assets(syn_env):
    client, upload, db_path = syn_env
    pid = project(client, "SYN-COVER-02")
    anchor = table(client, pid, "SYN_ADSL", ["S001", "S002"])
    unparsed = table(client, pid, "SYN_UNPARSED", ["S001"])
    unassigned = table(client, pid, "SYN_UNASSIGNED", ["S001"])
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE dataset_files SET parse_status='pending' WHERE id=?", (unparsed[0]["file_id"],))
        db.execute("UPDATE datasets SET project_id=NULL WHERE id=?", (unassigned[0]["dataset_id"],))
    assets = [anchor, unparsed, unassigned]
    before_db, before_raw = sqlite_state(db_path), raw_state(upload, assets)
    result = request(client, pid, anchor[0], [unparsed[0]])
    assert result.status_code == 422 and result.json()["code"] == "UNPARSED_TABLE"
    result = request(client, pid, anchor[0], [unassigned[0]])
    assert result.status_code == 404
    assert "SYN_UNASSIGNED" not in result.text
    assert sqlite_state(db_path) == before_db
    assert raw_state(upload, assets) == before_raw


def test_syn_cover_02_file_read_failure_is_redacted_and_retryable(syn_env):
    client, upload, db_path = syn_env
    pid = project(client, "SYN-COVER-02-READ")
    anchor = table(client, pid, "SYN_ADSL", ["S001"])
    companion = table(client, pid, "SYN_ADAE", ["S001"])
    with sqlite3.connect(db_path) as db:
        db.execute(
            "UPDATE dataset_files SET file_path=? WHERE id=?",
            (str(upload / "SYN-MISSING.csv"), companion[0]["file_id"]),
        )
    before_db = sqlite_state(db_path)
    before_raw = raw_state(upload, [anchor, companion])
    response = request(client, pid, anchor[0], [companion[0]])
    assert response.status_code == 422
    assert response.json()["code"] == "READ_FAILED"
    assert "SYN-MISSING.csv" not in response.text
    assert sqlite_state(db_path) == before_db
    assert raw_state(upload, [anchor, companion]) == before_raw
