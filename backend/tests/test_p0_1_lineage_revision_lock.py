"""SYN-P0-1 end-to-end acceptance for atomic derived script revision locks."""

from __future__ import annotations

import io
import os
from pathlib import Path
import stat
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import app.config as app_config
import app.routers.datasets as datasets_router
from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.script import Script, ScriptRevision, compute_code_sha256
from app.services.script_revision_service import ScriptRevisionService


SYN_RAW = """SUBJID,AGE,RANDFL
SYN-P0-1-001,48,Y
SYN-P0-1-002,59,Y
SYN-P0-1-003,64,N
"""
SYN_V1 = """import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["RANDFL"] == "Y"].copy()
"""
SYN_V2 = """import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[(df["RANDFL"] == "Y") & (df["AGE"] >= 50)].copy()
"""


@pytest.fixture
def syn_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    upload_dir = tmp_path / "SYN-P0-1-uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    engine = create_engine(
        f"sqlite:///{tmp_path / 'SYN-P0-1.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    app = create_app(static_dir=tmp_path / "no-static")

    def override_get_db():
        with SessionFactory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client, SessionFactory, upload_dir
    app.dependency_overrides.clear()
    WorkspaceGuard.unlock_for_deletion(upload_dir)
    engine.dispose()


def _raw(client: TestClient, session_factory) -> tuple[str, str, Path, str]:
    project = client.post("/api/projects", json={"name": f"SYN-P0-1-{uuid.uuid4().hex[:8]}"})
    assert project.status_code == 201, project.text
    pid = project.json()["id"]
    dataset = client.post(
        "/api/datasets",
        json={"name": "SYN-P0-1-RAW", "project_id": pid, "patient_id_column": "SUBJID"},
    )
    assert dataset.status_code == 201, dataset.text
    raw_id = dataset.json()["id"]
    upload = client.post(
        f"/api/datasets/{raw_id}/files?project_id={pid}",
        files={"files": ("SYN-P0-1-RAW.csv", io.BytesIO(SYN_RAW.encode()), "text/csv")},
    )
    assert upload.status_code == 200, upload.text
    file_id = upload.json()[0]["id"]
    variables = client.patch(
        f"/api/datasets/{raw_id}/variables?project_id={pid}&file_id={file_id}",
        json={"variables": [{
            "column_name": "RANDFL",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "SYN randomized flag",
            "value_labels": {"Y": "Yes", "N": "No"},
        }]},
    )
    assert variables.status_code == 200, variables.text
    with session_factory() as db:
        raw_path = Path(db.query(DatasetFile).filter_by(dataset_id=raw_id).one().file_path)
    assert stat.S_IMODE(os.lstat(raw_path).st_mode) == 0o444
    return pid, raw_id, raw_path, WorkspaceGuard.compute_sha256(raw_path)


def _script(client: TestClient, pid: str) -> str:
    response = client.post(
        "/api/scripts",
        json={
            "project_id": pid,
            "name": "syn_p0_1_transform",
            "display_name": "SYN-P0-1 transform",
            "description": "Synthetic revision lock acceptance",
            "code": SYN_V1,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _derive(client: TestClient, pid: str, raw_id: str, script_id: str, *, route: str = "derive") -> str:
    if route == "run":
        response = client.post(
            f"/api/scripts/{script_id}/run?project_id={pid}",
            json={"source_dataset_id": raw_id, "output_name": "SYN-P0-1-RUN"},
        )
    else:
        response = client.post(
            f"/api/datasets/{raw_id}/derive?project_id={pid}",
            json={"script_id": script_id, "output_name": "SYN-P0-1-DERIVE"},
        )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.mark.parametrize("route", ["derive", "run"])
def test_syn_p0_1_derive_and_run_contract_manifest_and_history(syn_env, route):
    client, session_factory, _ = syn_env
    pid, raw_id, raw_path, raw_sha = _raw(client, session_factory)
    script_id = _script(client, pid)
    derived_id = _derive(client, pid, raw_id, script_id, route=route)
    expected_sha = compute_code_sha256(SYN_V1)

    with session_factory() as db:
        edge = db.query(DatasetLineage).filter_by(child_id=derived_id, relationship="DERIVED_FROM").one()
        assert (edge.script_revision_number, edge.script_code_sha256) == (1, expected_sha)
        assert db.query(ScriptRevision).filter_by(script_id=script_id).count() == 1

    contract = client.get(f"/api/scripts/{script_id}/contract?project_id={pid}")
    assert contract.status_code == 200, contract.text
    body = contract.json()
    assert body["downstream_aligned_latest"] == 1
    assert body["downstream_datasets"][0]["alignment_status"] == "aligned_latest"
    assert [(r["revision_number"], r["code_sha256"]) for r in body["available_revisions"]] == [(1, expected_sha)]

    manifest = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
    assert manifest.status_code == 200, manifest.text
    edge_doc = next(e for e in manifest.json()["lineage_edges"] if e["target_dataset_id"] == derived_id)
    assert edge_doc["is_locked_to_script_revision"] is True
    assert edge_doc["locked_script_revision_number"] == 1
    assert edge_doc["locked_script_code_sha256"] == expected_sha

    history = client.get(f"/api/scripts/{script_id}/revisions?project_id={pid}")
    assert history.status_code == 200, history.text
    assert [r["revision_number"] for r in history.json()] == [1]
    assert [d["dataset_id"] for d in history.json()[0]["locked_datasets"]] == [derived_id]
    assert stat.S_IMODE(os.lstat(raw_path).st_mode) == 0o444
    assert WorkspaceGuard.compute_sha256(raw_path) == raw_sha


def test_syn_p0_1_f06_confirm_creates_v1_and_locks_lineage(syn_env):
    client, session_factory, _ = syn_env
    pid, raw_id, _, _ = _raw(client, session_factory)
    draft = client.post(
        f"/api/datasets/{raw_id}/cohorts/drafts?project_id={pid}",
        json={
            "name": "SYN-P0-1-F06",
            "criteria": [
                {"step_id": "syn_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"}
            ],
        },
    )
    assert draft.status_code == 201, draft.text
    confirmed = client.post(f"/api/cohorts/drafts/{draft.json()['id']}/confirm?project_id={pid}")
    assert confirmed.status_code == 201, confirmed.text
    script_id = confirmed.json()["script"]["id"]
    derived_id = confirmed.json()["derived_dataset"]["id"]
    with session_factory() as db:
        script = db.query(Script).filter_by(id=script_id).one()
        revision = db.query(ScriptRevision).filter_by(script_id=script_id).one()
        edge = db.query(DatasetLineage).filter_by(child_id=derived_id, relationship="DERIVED_FROM").one()
        assert script.code_sha256 == revision.code_sha256 == compute_code_sha256(script.code)
        assert (revision.revision_number, revision.change_kind) == (1, "initial")
        assert (edge.script_revision_number, edge.script_code_sha256) == (1, script.code_sha256)

    contract = client.get(f"/api/scripts/{script_id}/contract?project_id={pid}")
    assert contract.status_code == 200, contract.text
    assert contract.json()["available_revisions"]
    assert contract.json()["downstream_datasets"][0]["alignment_status"] == "aligned_latest"


def test_syn_p0_1_rederive_upgrades_lock_to_v2(syn_env):
    client, session_factory, _ = syn_env
    pid, raw_id, raw_path, raw_sha = _raw(client, session_factory)
    script_id = _script(client, pid)
    derived_id = _derive(client, pid, raw_id, script_id)
    updated = client.put(f"/api/scripts/{script_id}?project_id={pid}", json={"code": SYN_V2})
    assert updated.status_code == 200, updated.text
    assert updated.json()["current_revision_number"] == 2
    rerun = client.post(f"/api/datasets/{derived_id}/re-derive?project_id={pid}", json={})
    assert rerun.status_code == 200, rerun.text
    with session_factory() as db:
        edge = db.query(DatasetLineage).filter_by(child_id=derived_id, relationship="DERIVED_FROM").one()
        assert (edge.script_revision_number, edge.script_code_sha256) == (2, compute_code_sha256(SYN_V2))
    contract = client.get(f"/api/scripts/{script_id}/contract?project_id={pid}").json()
    assert contract["downstream_datasets"][0]["alignment_status"] == "aligned_latest"
    history = client.get(f"/api/scripts/{script_id}/revisions?project_id={pid}").json()
    assert [r["revision_number"] for r in history] == [2, 1]
    assert len(history[0]["locked_datasets"]) == 1
    assert history[1]["locked_datasets"] == []
    assert stat.S_IMODE(os.lstat(raw_path).st_mode) == 0o444
    assert WorkspaceGuard.compute_sha256(raw_path) == raw_sha


@pytest.mark.parametrize("route", ["derive", "run"])
def test_syn_p0_1_rollback_discards_unlocked_dataset_and_initial_revision(syn_env, monkeypatch, route):
    client, session_factory, upload_dir = syn_env
    pid, raw_id, raw_path, raw_sha = _raw(client, session_factory)
    script_id = str(uuid.uuid4())
    with session_factory() as db:
        db.add(Script(id=script_id, project_id=pid, name="syn_p0_1_legacy", display_name="SYN-P0-1 legacy", description="Synthetic rollback probe", code=SYN_V1, code_sha256=""))
        db.commit()
        # Reproduce a persisted pre-F18 script without its revision using SQL, bypassing
        # the current model's automatic backfill hook so this transaction must create v1.
        db.execute(text("DELETE FROM script_revisions WHERE script_id = :id"), {"id": script_id})
        db.execute(text("UPDATE scripts SET code_sha256 = '' WHERE id = :id"), {"id": script_id})
        db.commit()

    def fail_lock(cls, db, **kwargs):
        raise RuntimeError("SYN-P0-1 injected lock failure")

    monkeypatch.setattr(ScriptRevisionService, "lock_dataset_lineage_to_script", classmethod(fail_lock))
    with pytest.raises(RuntimeError, match="SYN-P0-1 injected lock failure"):
        _derive(client, pid, raw_id, script_id, route=route)

    with session_factory() as db:
        assert db.query(Dataset).filter_by(project_id=pid, type=DatasetType.DERIVED).count() == 0
        assert db.query(DatasetLineage).filter_by(script_id=script_id).count() == 0
        assert db.query(ScriptRevision).filter_by(script_id=script_id).count() == 0
        assert db.query(Script).filter_by(id=script_id).one().code_sha256 == ""
    assert {p.name for p in upload_dir.iterdir()} == {raw_id}
    assert stat.S_IMODE(os.lstat(raw_path).st_mode) == 0o444
    assert WorkspaceGuard.compute_sha256(raw_path) == raw_sha
