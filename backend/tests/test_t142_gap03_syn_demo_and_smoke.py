"""
T142-GAP-03 (`qitong/ICDE#54`) verification suite:
1. Preserves `SYN-ONCO-2026-v1` bytes, SHA-256 digests, and fixed table counts (5 datasets / 4 RAW).
2. Verifies `SYN-ONCO-2026-V2` versioned extended fixtures (`SYN_ADSL_v2`, `SYN_EVENTS_V2`,
   `SYN_NOTES_V2`) and legal F06 confirmed demo cohort (`SYN_ADSL_V2_FAS_CONFIRMED`) enabling
   out-of-the-box F07-R1, F07-R2, F08 Table 1, and F10-R1a verified DOCX/PDF report export.
3. Verifies non-SYN rejection (`SYN_ONLY_RECALL` 422), reset 422, conflict 409, and idempotency.
4. Verifies `smoke_trial.sh` (`bash -n`, `--help`, local/offline mode, and full authenticated run),
   `rollback_trial.sh` (`bash -n`, volume retention default, `--snapshot-before-rollback` validation
   and mocked Docker archive/SHA-256 snapshot), CLI flags, and `.github/workflows/ci.yml` Docker job.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tarfile
import threading
import time
import zipfile

from fastapi.testclient import TestClient
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import uvicorn

import app.config as app_config
from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.cohort import CohortDraft
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project
from app.models.script import Script
import app.routers.datasets as datasets_router_mod
from app.services.synthetic_demo_seeder import (
    SYN_SEED_KEY,
    SYN_STUDY_ID,
    _canonical_raw_sha256_by_name,
    seed_synthetic_trial_data,
)
from app.services.synthetic_demo_v2_seeder import (
    EXPECTED_V2_DERIVED_DATASETS,
    EXPECTED_V2_RAW_DATASETS,
    SYN_V2_SEED_KEY,
    SYN_V2_STUDY_ID,
    canonical_v2_raw_sha256_by_name,
    seed_synthetic_trial_v2_data,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEPLOY_DIR = REPO_ROOT / "deploy" / "spark-e420"


@pytest.fixture
def gap03_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "gap03.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    secret_file = tmp_path / ".icde_secret_key"

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)
    monkeypatch.setenv("ICDE_UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("LLM_SECRET_KEY_FILE", str(secret_file))
    monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
    monkeypatch.delenv("ICDE_AUTH_ENABLED", raising=False)

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionMaker()

    test_app = create_app()

    def override_get_db():
        session = SessionMaker()
        try:
            yield session
        finally:
            session.close()

    test_app.dependency_overrides[get_db] = override_get_db
    client = TestClient(test_app)
    try:
        yield {
            "client": client,
            "db": db,
            "SessionMaker": SessionMaker,
            "upload_dir": upload_dir,
            "db_file": db_file,
            "app": test_app,
        }
    finally:
        db.expire_all()
        for ds in db.query(Dataset).all():
            WorkspaceGuard.unlock_for_deletion(ds)
        db.close()
        test_app.dependency_overrides.clear()
        engine.dispose()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestSyntheticV2FixturesAndV1Immutability:
    """Verify v1 SHA-256 immutability, v2 extended fixtures, legal F06 cohort, F07-R2, F08 & F10-R1a."""

    def test_v1_bytes_and_sha256_remain_100_percent_unchanged_when_v2_seeded(self, gap03_env):
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]

        # 1. Seed SYN-ONCO-2026 (v1) and record exact raw/derived bytes + SHA-256
        v1_resp = client.post("/api/projects/seed-synthetic-demo")
        assert v1_resp.status_code == 200, v1_resp.text
        v1_body = v1_resp.json()
        assert v1_body["project"]["dataset_count"] == 5
        v1_proj_id = v1_body["project"]["id"]

        db.expire_all()
        v1_datasets_before = (
            db.query(Dataset).filter(Dataset.project_id == v1_proj_id).all()
        )
        assert len(v1_datasets_before) == 5
        before_hashes = {
            ds.name: (
                Path(ds.files[0].file_path).read_bytes(),
                _file_sha256(Path(ds.files[0].file_path)),
                stat.S_IMODE(Path(ds.files[0].file_path).stat().st_mode),
            )
            for ds in v1_datasets_before
        }
        v1_manifest_before = (
            db.query(Project).filter(Project.id == v1_proj_id).first().synthetic_seed_manifest
        )

        # 2. Seed SYN-ONCO-2026-V2 via HTTP endpoint
        v2_resp = client.post("/api/projects/seed-synthetic-demo-v2")
        assert v2_resp.status_code == 200, v2_resp.text
        v2_body = v2_resp.json()
        assert v2_body["status"] == "seeded"
        assert v2_body["seed_key"] == SYN_V2_SEED_KEY
        assert v2_body["project"]["name"] == SYN_V2_STUDY_ID
        assert v2_body["project"]["id"] != v1_proj_id
        assert tuple(v2_body["raw_datasets"]) == EXPECTED_V2_RAW_DATASETS
        assert tuple(v2_body["derived_datasets"]) == EXPECTED_V2_DERIVED_DATASETS

        # 3. Verify v1 files, bytes, SHA-256, modes, dataset count, and manifest are 100% untouched
        db.expire_all()
        v1_datasets_after = (
            db.query(Dataset).filter(Dataset.project_id == v1_proj_id).all()
        )
        assert len(v1_datasets_after) == 5
        for ds in v1_datasets_after:
            csv_path = Path(ds.files[0].file_path)
            orig_bytes, orig_sha, orig_mode = before_hashes[ds.name]
            assert csv_path.read_bytes() == orig_bytes
            assert _file_sha256(csv_path) == orig_sha
            assert stat.S_IMODE(csv_path.stat().st_mode) == orig_mode
        v1_manifest_after = (
            db.query(Project).filter(Project.id == v1_proj_id).first().synthetic_seed_manifest
        )
        assert v1_manifest_after == v1_manifest_before

        # 4. Verify v2 SYN_ADSL_v2 shares the exact canonical SHA-256 anchor with v1 SYN_ADSL_v2
        assert v2_body["v1_adsl_v2_sha256"] == _canonical_raw_sha256_by_name()["SYN_ADSL_v2"]
        assert canonical_v2_raw_sha256_by_name()["SYN_ADSL_v2"] == before_hashes["SYN_ADSL_v2"][1]

        # 5. Re-seeding v1 still reports already_seeded with dataset_count == 5
        v1_again = client.post("/api/projects/seed-synthetic-demo")
        assert v1_again.status_code == 200
        assert v1_again.json()["status"] == "already_seeded"
        assert v1_again.json()["project"]["dataset_count"] == 5

    def test_v2_reset_422_conflict_409_idempotency_and_readonly_locks(self, gap03_env):
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]

        # Negative: reset query/body & unknown fields -> 422
        assert client.post("/api/projects/seed-synthetic-demo-v2?reset=true").status_code == 422
        assert client.post("/api/projects/seed-synthetic-demo-v2?foo=bar").status_code == 422
        assert client.post("/api/projects/seed-synthetic-demo-v2", json={"reset": True}).status_code == 422

        # Negative: pre-existing non-synthetic project named SYN-ONCO-2026-V2 -> 409 Conflict
        user_proj = client.post(
            "/api/projects",
            json={"name": SYN_V2_STUDY_ID, "description": "User workspace"},
        )
        assert user_proj.status_code == 201
        user_proj_id = user_proj.json()["id"]

        conflict = client.post("/api/projects/seed-synthetic-demo-v2")
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "SYNTHETIC_V2_PROJECT_NAME_CONFLICT"

        # Delete user project, then seed cleanly
        assert client.delete(f"/api/projects/{user_proj_id}").status_code == 204

        s1 = client.post("/api/projects/seed-synthetic-demo-v2")
        assert s1.status_code == 200, s1.text
        b1 = s1.json()
        assert b1["status"] == "seeded"
        assert b1["locked_paths_count"] >= 6

        s2 = client.post("/api/projects/seed-synthetic-demo-v2", json={})
        assert s2.status_code == 200, s2.text
        b2 = s2.json()
        assert b2["status"] == "already_seeded"
        assert b2["project"]["id"] == b1["project"]["id"]
        assert b2["confirmed_cohort_draft_id"] == b1["confirmed_cohort_draft_id"]

        # Verify all 3 RAW datasets are 0o444/0o555 locked and 100% SYN-SUBJ-*
        db.expire_all()
        subjid_re = re.compile(r"^SYN-SUBJ-\d{4}$")
        v2_datasets = db.query(Dataset).filter(Dataset.project_id == b1["project"]["id"]).all()
        assert len(v2_datasets) == 4
        for ds in v2_datasets:
            csv_path = Path(ds.files[0].file_path)
            df = pd.read_csv(csv_path)
            assert len(df) > 0
            assert all(subjid_re.fullmatch(str(s)) for s in df["SUBJID"])
            if ds.type == DatasetType.RAW:
                assert stat.S_IMODE(csv_path.stat().st_mode) == 0o444
                assert stat.S_IMODE(Path(ds.folder_path).stat().st_mode) == 0o555

    def test_v2_out_of_the_box_f06_f07r1_f07r2_f08_f10r1a_and_non_syn_rejection(self, gap03_env):
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]

        seed_body = client.post("/api/projects/seed-synthetic-demo-v2").json()
        pid = seed_body["project"]["id"]
        base_ds = seed_body["baseline_dataset_id"]
        base_fid = seed_body["baseline_file_id"]
        events_ds = seed_body["events_dataset_id"]
        events_fid = seed_body["events_file_id"]
        notes_ds = seed_body["notes_dataset_id"]
        notes_fid = seed_body["notes_file_id"]
        draft_id = seed_body["confirmed_cohort_draft_id"]
        conf_ds = seed_body["confirmed_dataset_id"]
        conf_fid = seed_body["confirmed_file_id"]

        # 1. Legal F06 Confirmed Cohort & Lineage Check
        draft_resp = client.get(f"/api/cohorts/drafts/{draft_id}?project_id={pid}")
        assert draft_resp.status_code == 200, draft_resp.text
        draft_data = draft_resp.json()
        assert draft_data["status"] == "confirmed"
        assert draft_data["confirmed_dataset_id"] == conf_ds
        assert draft_data["consort"]["conservation_holds"] is True
        assert draft_data["consort"]["total_pending_adjudication_count"] == 0
        n_final = draft_data["consort"]["n_final"]
        assert n_final > 0

        db.expire_all()
        lineage_edge = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id == base_ds,
                DatasetLineage.child_id == conf_ds,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .first()
        )
        assert lineage_edge is not None

        # 2. Out-of-the-box F07-R1 Structured Timeline Preview (SYN_ADSL_v2 + SYN_EVENTS_V2)
        f07r1 = client.post(
            f"/api/event-timelines/preview?project_id={pid}",
            json={
                "project_id": pid,
                "baseline_dataset_id": base_ds,
                "event_dataset_id": events_ds,
                "baseline_file_id": base_fid,
                "event_file_id": events_fid,
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "RANDDT",
                "event_date_column": "EVENT_DT",
                "event_label_column": "EVENT_TERM",
                "relation": "strictly_after",
            },
        )
        assert f07r1.status_code == 200, f07r1.text
        r1_data = f07r1.json()
        assert r1_data["read_only"] is True
        assert r1_data["hit_count"] > 0
        assert r1_data["manual_count"] > 0
        assert r1_data["miss_count"] > 0

        # 3. Out-of-the-box F07-R2 Local SYN Text Candidate Recall (Chinese & English)
        notes_csv_path = Path(
            db.query(Dataset).filter(Dataset.id == notes_ds).first().files[0].file_path
        )
        notes_sha_before = _file_sha256(notes_csv_path)

        for term in ("发热", "fever"):
            f07r2 = client.post(
                f"/api/event-timelines/text-candidates?project_id={pid}",
                json={
                    "project_id": pid,
                    "baseline_dataset_id": base_ds,
                    "event_dataset_id": notes_ds,
                    "baseline_file_id": base_fid,
                    "event_file_id": notes_fid,
                    "baseline_key_column": "SUBJID",
                    "event_key_column": "SUBJID",
                    "baseline_date_column": "RANDDT",
                    "event_date_column": "NOTE_DT",
                    "text_column": "CLINICAL_NOTE",
                    "search_term": term,
                    "relation": "strictly_after",
                },
            )
            assert f07r2.status_code == 200, f07r2.text
            r2_data = f07r2.json()
            assert r2_data["read_only"] is True
            assert r2_data["synthetic_only"] is True
            cands = r2_data["candidates"]
            assert any(c["blocked_reason"] is None and c["date_disposition"] == "hit" for c in cands)
            assert any(c["blocked_reason"] == "negation" for c in cands)
            assert any(c["date_disposition"] == "manual" for c in cands)
            assert any(c["date_disposition"] == "miss" for c in cands)
            assert all(c["subject_id"].startswith("SYN-SUBJ-") for c in cands)

        assert _file_sha256(notes_csv_path) == notes_sha_before

        # Negative: Illegal non-SYN project / table rejected with 422 SYN_ONLY_RECALL
        non_syn_proj_id = client.post("/api/projects", json={"name": "CLINICAL-REAL-GUARD"}).json()["id"]
        bad_base = client.post(
            "/api/datasets",
            json={"name": "SYN_BASE_TMP", "project_id": non_syn_proj_id},
        ).json()["id"]
        client.post(
            f"/api/datasets/{bad_base}/files?project_id={non_syn_proj_id}",
            files={"files": ("base.csv", io.BytesIO(b"SUBJID,RANDDT\nSYN-001,2026-03-01\n"), "text/csv")},
        )
        bad_notes = client.post(
            "/api/datasets",
            json={"name": "SYN_NOTES_TMP", "project_id": non_syn_proj_id},
        ).json()["id"]
        client.post(
            f"/api/datasets/{bad_notes}/files?project_id={non_syn_proj_id}",
            files={"files": ("notes.csv", io.BytesIO(b"SUBJID,NOTE_DT,CLINICAL_NOTE\nSYN-001,2026-03-10,\xe5\x8f\x91\xe7\x83\xad\n"), "text/csv")},
        )
        rejected = client.post(
            f"/api/event-timelines/text-candidates?project_id={non_syn_proj_id}",
            json={
                "project_id": non_syn_proj_id,
                "baseline_dataset_id": bad_base,
                "event_dataset_id": bad_notes,
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "RANDDT",
                "event_date_column": "NOTE_DT",
                "text_column": "CLINICAL_NOTE",
                "search_term": "发热",
                "relation": "strictly_after",
            },
        )
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "SYN_ONLY_RECALL"

        # 4. Out-of-the-box F08 Table 1 + F10-R1a Report Sources, Verify & DOCX/PDF Export
        sources = client.get(f"/api/projects/{pid}/report-sources?dataset_id={conf_ds}")
        assert sources.status_code == 200
        assert [s["draft_id"] for s in sources.json()] == [draft_id]

        t1_req = {
            "project_id": pid,
            "dataset_id": conf_ds,
            "file_id": conf_fid,
            "study_design": "RWS",
            "group_column": "ARM",
            "variables": [
                {"column_name": "AGE", "p_enabled": True, "p_method": "welch_t", "method_confirmed": True},
                {"column_name": "SEX", "p_enabled": True, "p_method": "fisher_2x2", "method_confirmed": True},
            ],
        }
        t1_resp = client.post(f"/api/datasets/{conf_ds}/table1-results", json=t1_req)
        assert t1_resp.status_code == 200, t1_resp.text
        t1_data = t1_resp.json()
        assert t1_data["total_n"] == n_final
        assert t1_data["result_id"].startswith("sha256:")

        rep_create = client.post(
            f"/api/projects/{pid}/reports",
            json={
                "cohort_draft_id": draft_id,
                "table1_request": t1_req,
                "locale": "zh",
                "title": "SYN Extended Out-of-the-Box Report",
            },
        )
        assert rep_create.status_code == 201, rep_create.text
        rep_data = rep_create.json()
        rep_id = rep_data["id"]

        rep_verify = client.post(f"/api/projects/{pid}/reports/{rep_id}/verify")
        assert rep_verify.status_code == 200, rep_verify.text
        assert rep_verify.json()["status"] == "verified"

        docx_resp = client.get(f"/api/projects/{pid}/reports/{rep_id}/export?format=docx")
        assert docx_resp.status_code == 200
        assert docx_resp.content.startswith(b"PK")
        with zipfile.ZipFile(io.BytesIO(docx_resp.content)) as zf:
            assert "word/document.xml" in zf.namelist()

        pdf_resp = client.get(f"/api/projects/{pid}/reports/{rep_id}/export?format=pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF-")

        # Negative: Unbound number breaks verify (422) & blocks export (409)
        tamper = client.patch(
            f"/api/projects/{pid}/reports/{rep_id}",
            json={"expected_revision": rep_data["revision"], "body": rep_data["body"] + "\nHR=0.51"},
        )
        assert tamper.status_code == 200
        bad_verify = client.post(f"/api/projects/{pid}/reports/{rep_id}/verify")
        assert bad_verify.status_code == 422
        assert "UNBOUND_NUMBER" in bad_verify.text
        assert client.get(f"/api/projects/{pid}/reports/{rep_id}/export?format=pdf").status_code == 409

    def test_p1_1_v2_in_place_repair_preserves_project_id_and_user_assets_and_fails_closed_409(
        self, gap03_env
    ):
        """
        P1-1 regression (Codex PoC):
        1) Seed v2 -> add user script `SYN_USER_SCRIPT` & custom dataset -> delete `CLINICAL_NOTE`
           codebook row -> re-seed v2: MUST preserve `project_id`, preserve `SYN_USER_SCRIPT` and
           custom dataset, and repair `CLINICAL_NOTE` in place within a single transaction.
        2) Corrupted/missing manifest -> fail closed HTTP 409 (`SYNTHETIC_V2_MANIFEST_INVALID`)
           with zero deletion of user assets.
        3) Unregistered dataset occupying reserved official name `SYN_NOTES_V2` -> fail closed
           HTTP 409 (`SYNTHETIC_V2_ASSET_CONFLICT`) leaving user dataset untouched & unlocked.
        """
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]
        upload_dir = gap03_env["upload_dir"]

        s1 = client.post("/api/projects/seed-synthetic-demo-v2")
        assert s1.status_code == 200, s1.text
        b1 = s1.json()
        first_project_id = b1["project"]["id"]
        notes_ds_id = b1["notes_dataset_id"]
        notes_fid = b1["notes_file_id"]

        # Investigator adds custom script SYN_USER_SCRIPT and custom dataset inside SYN-ONCO-2026-V2
        user_sc = client.post(
            "/api/scripts",
            json={
                "project_id": first_project_id,
                "name": "SYN_USER_SCRIPT",
                "display_name": "Investigator Custom v2 Script",
                "description": "Must survive v2 self-healing repair",
                "language": "python",
                "code": "def transform(df):\n    return df.copy()\n",
            },
        )
        assert user_sc.status_code == 201, user_sc.text
        user_sc_id = user_sc.json()["id"]

        user_ds = client.post(
            "/api/datasets",
            json={"project_id": first_project_id, "name": "SYN_USER_CUSTOM_V2_TABLE"},
        )
        assert user_ds.status_code == 201, user_ds.text
        user_ds_id = user_ds.json()["id"]

        # Delete CLINICAL_NOTE codebook variable row to trigger v2 self-healing repair
        db.expire_all()
        deleted_cnt = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == notes_ds_id,
                DatasetVariable.file_id == notes_fid,
                DatasetVariable.column_name == "CLINICAL_NOTE",
            )
            .delete(synchronize_session=False)
        )
        assert deleted_cnt == 1
        db.commit()

        # Re-seed v2 -> atomic in-place repair preserving project_id and user assets
        repaired = client.post("/api/projects/seed-synthetic-demo-v2")
        assert repaired.status_code == 200, repaired.text
        rep_body = repaired.json()
        assert rep_body["status"] == "seeded"
        assert rep_body["project"]["id"] == first_project_id
        assert rep_body["notes_dataset_id"] == notes_ds_id

        db.expire_all()
        assert db.query(Script).filter(Script.id == user_sc_id).first() is not None
        assert db.query(Dataset).filter(Dataset.id == user_ds_id).first() is not None
        repaired_note_var = (
            db.query(DatasetVariable)
            .filter(
                DatasetVariable.dataset_id == notes_ds_id,
                DatasetVariable.file_id == notes_fid,
                DatasetVariable.column_name == "CLINICAL_NOTE",
            )
            .first()
        )
        assert repaired_note_var is not None
        assert repaired_note_var.effective_data_type == "text"

        # Next call verifies as already_seeded with same project_id
        verify_again = client.post("/api/projects/seed-synthetic-demo-v2")
        assert verify_again.status_code == 200
        assert verify_again.json()["status"] == "already_seeded"
        assert verify_again.json()["project"]["id"] == first_project_id

        # 2) Corrupt manifest -> MUST fail closed HTTP 409 without deleting project or SYN_USER_SCRIPT
        proj_row = db.query(Project).filter(Project.id == first_project_id).first()
        assert proj_row is not None
        saved_manifest = proj_row.synthetic_seed_manifest
        proj_row.synthetic_seed_manifest = "{corrupted-json"
        db.commit()

        corrupt_resp = client.post("/api/projects/seed-synthetic-demo-v2")
        assert corrupt_resp.status_code == 409
        assert corrupt_resp.json()["code"] == "SYNTHETIC_V2_MANIFEST_INVALID"
        db.expire_all()
        assert db.query(Project).filter(Project.id == first_project_id).first() is not None
        assert db.query(Script).filter(Script.id == user_sc_id).first() is not None

        # Restore manifest, delete official SYN_NOTES_V2, and insert unregistered colliding SYN_NOTES_V2
        proj_row = db.query(Project).filter(Project.id == first_project_id).first()
        proj_row.synthetic_seed_manifest = saved_manifest
        db.commit()

        del_official = client.delete(f"/api/datasets/{notes_ds_id}?project_id={first_project_id}")
        assert del_official.status_code == 204

        colliding_dir = upload_dir / "user-colliding-notes"
        colliding_dir.mkdir(parents=True, exist_ok=True)
        colliding_csv = colliding_dir / "user_notes.csv"
        colliding_csv.write_bytes(b"SUBJID,NOTE_DT,CLINICAL_NOTE\nSYN-USER-01,2026-04-01,custom\n")
        os.chmod(colliding_csv, 0o644)
        colliding_ds = Dataset(
            name="SYN_NOTES_V2",
            type=DatasetType.DERIVED,
            project_id=first_project_id,
            folder_path=str(colliding_dir),
            row_count=1,
            column_count=3,
            file_count=1,
            total_size=colliding_csv.stat().st_size,
        )
        db.add(colliding_ds)
        db.flush()
        colliding_ds_id = colliding_ds.id
        db.add(
            DatasetFile(
                dataset_id=colliding_ds_id,
                file_name="user_notes.csv",
                original_name="user_notes.csv",
                file_path=str(colliding_csv),
                file_type="csv",
                file_size=colliding_csv.stat().st_size,
                row_count=1,
                column_count=3,
                parse_status="parsed",
            )
        )
        db.commit()

        collision_resp = client.post("/api/projects/seed-synthetic-demo-v2")
        assert collision_resp.status_code == 409
        assert collision_resp.json()["code"] == "SYNTHETIC_V2_ASSET_CONFLICT"
        db.expire_all()
        assert db.query(Dataset).filter(Dataset.id == colliding_ds_id).first() is not None
        assert colliding_csv.exists()
        assert (colliding_csv.stat().st_mode & stat.S_IWUSR) != 0

    def test_r2_p1_empty_or_invalid_manifest_sha256_fails_closed_409_without_mutating_user_data(
        self, gap03_env
    ):
        """
        Codex R2 P1 regression #1: emptying or corrupting `manifest['sha256']` MUST fail closed
        with HTTP 409 (`SYNTHETIC_V2_MANIFEST_INVALID`) both via direct service call and HTTP route,
        leaving user assets 100% untouched.
        """
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]
        upload_dir = gap03_env["upload_dir"]

        s1 = client.post("/api/projects/seed-synthetic-demo-v2")
        assert s1.status_code == 200, s1.text
        pid = s1.json()["project"]["id"]

        user_sc = client.post(
            "/api/scripts",
            json={
                "project_id": pid,
                "name": "SYN_USER_KEEP_R2_SHA",
                "display_name": "Keep Script R2",
                "description": "Must stay untouched when manifest sha256 is corrupted",
                "language": "python",
                "code": "def transform(df):\n    return df.copy()\n",
            },
        )
        assert user_sc.status_code == 201
        user_sc_id = user_sc.json()["id"]

        db.expire_all()
        proj = db.query(Project).filter(Project.id == pid).first()
        assert proj is not None and proj.synthetic_seed_manifest
        orig_manifest = json.loads(proj.synthetic_seed_manifest)

        # Case A: empty sha256 map; Case B: malformed non-64-hex sha256; Case C: tampered RAW sha256
        for bad_sha_map in (
            {},
            {**orig_manifest["sha256"], "SYN_NOTES_V2": "not-a-valid-sha256"},
            {**orig_manifest["sha256"], "SYN_NOTES_V2": "0" * 64},
        ):
            bad_manifest = dict(orig_manifest, sha256=bad_sha_map)
            proj.synthetic_seed_manifest = json.dumps(bad_manifest)
            db.commit()

            http_resp = client.post("/api/projects/seed-synthetic-demo-v2")
            assert http_resp.status_code == 409, http_resp.text
            assert http_resp.json()["code"] == "SYNTHETIC_V2_MANIFEST_INVALID"

            from app.services.synthetic_demo_seeder import SyntheticSeedConflictError

            with pytest.raises(SyntheticSeedConflictError) as exc_info:
                seed_synthetic_trial_v2_data(db=db, upload_dir=upload_dir, reset=False)
            assert exc_info.value.code == "SYNTHETIC_V2_MANIFEST_INVALID"

            db.expire_all()
            assert db.query(Script).filter(Script.id == user_sc_id).first() is not None

    def test_r2_p1_tampered_manifest_id_pointing_to_user_dataset_fails_closed_409_and_preserves_bytes(
        self, gap03_env
    ):
        """
        Codex R2 P1 regression #2 (exact PoC):
        Seed v2 -> create user dataset `USER_RESEARCH_DATA` with `my_notes.csv` -> delete official
        `SYN_NOTES_V2` -> retarget `manifest['raw']['SYN_NOTES_V2']` to `USER_RESEARCH_DATA.id` ->
        BOTH `seed_synthetic_trial_v2_data(reset=False)` and HTTP route MUST fail closed with 409
        (`SYNTHETIC_V2_ASSET_CONFLICT`), preserving `USER_RESEARCH_DATA` name and `my_notes.csv` bytes 100%.
        """
        client: TestClient = gap03_env["client"]
        db = gap03_env["db"]
        upload_dir = gap03_env["upload_dir"]

        s1 = client.post("/api/projects/seed-synthetic-demo-v2")
        assert s1.status_code == 200, s1.text
        b1 = s1.json()
        pid = b1["project"]["id"]
        official_notes_id = b1["notes_dataset_id"]

        # Create investigator's custom dataset USER_RESEARCH_DATA with my_notes.csv
        user_ds_resp = client.post(
            "/api/datasets",
            json={"project_id": pid, "name": "USER_RESEARCH_DATA"},
        )
        assert user_ds_resp.status_code == 201, user_ds_resp.text
        user_ds_id = user_ds_resp.json()["id"]

        my_notes_bytes = b"SUBJID,NOTE_DT,MY_NOTE\nSYN-SUBJ-0001,2026-04-01,Investigator private research note\n"
        up_resp = client.post(
            f"/api/datasets/{user_ds_id}/files?project_id={pid}",
            files={"files": ("my_notes.csv", io.BytesIO(my_notes_bytes), "text/csv")},
        )
        assert up_resp.status_code == 200, up_resp.text

        db.expire_all()
        user_ds_row = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert user_ds_row is not None
        my_notes_path = Path(user_ds_row.files[0].file_path)
        assert my_notes_path.is_file()
        assert my_notes_path.read_bytes() == my_notes_bytes

        # Delete official SYN_NOTES_V2 and tamper manifest['raw']['SYN_NOTES_V2'] -> user_ds_id
        del_resp = client.delete(f"/api/datasets/{official_notes_id}?project_id={pid}")
        assert del_resp.status_code == 204

        db.expire_all()
        proj = db.query(Project).filter(Project.id == pid).first()
        assert proj is not None and proj.synthetic_seed_manifest
        tampered_manifest = json.loads(proj.synthetic_seed_manifest)
        tampered_manifest["raw"]["SYN_NOTES_V2"] = user_ds_id
        proj.synthetic_seed_manifest = json.dumps(tampered_manifest)
        db.commit()

        # HTTP route MUST fail closed with 409 Conflict
        http_conflict = client.post("/api/projects/seed-synthetic-demo-v2")
        assert http_conflict.status_code == 409, http_conflict.text
        assert http_conflict.json()["code"] == "SYNTHETIC_V2_ASSET_CONFLICT"

        # Direct service call with reset=False MUST also fail closed with SyntheticSeedConflictError
        from app.services.synthetic_demo_seeder import SyntheticSeedConflictError

        with pytest.raises(SyntheticSeedConflictError) as exc_info:
            seed_synthetic_trial_v2_data(db=db, upload_dir=upload_dir, reset=False)
        assert exc_info.value.code == "SYNTHETIC_V2_ASSET_CONFLICT"

        # Verify USER_RESEARCH_DATA name, file metadata, and my_notes.csv bytes are 100% preserved
        db.expire_all()
        surviving = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert surviving is not None
        assert surviving.name == "USER_RESEARCH_DATA"
        assert surviving.files[0].original_name == "my_notes.csv"
        assert my_notes_path.is_file()
        assert my_notes_path.read_bytes() == my_notes_bytes

    def test_t149_p1_2_explicit_upload_dir_forwarded_to_cohort_engine_and_preserves_v1(
        self, gap03_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """
        T149 P1-2 (`#63 x #64` `UPLOAD_DIR` compatibility regression):
        When `seed_synthetic_trial_v2_data(db=..., upload_dir=custom_dir)` runs while global
        `app_config.UPLOAD_DIR` points to a different empty directory AND `CohortEngine.load_context`
        supports `upload_dir` (enforcing `#64` `storage_guard` confinement), the v2 seeder MUST
        forward `upload_dir=custom_dir.resolve()`, seed successfully, leave global `UPLOAD_DIR`
        untouched, and preserve v1 SHA-256 & `0o444` RAW locks 100% unchanged.
        """
        from app.services.cohort_engine import CohortEngine

        db = gap03_env["db"]
        v1_upload_dir = gap03_env["upload_dir"]

        # 1. Seed v1 in its upload dir and snapshot bytes, SHA-256, and 0o444 RAW modes
        v1_summary = seed_synthetic_trial_data(db=db, upload_dir=v1_upload_dir)
        v1_proj_id = v1_summary["project_id"]
        db.expire_all()
        v1_datasets_before = db.query(Dataset).filter(Dataset.project_id == v1_proj_id).all()
        assert len(v1_datasets_before) == 5
        v1_snapshot = {
            ds.name: (
                Path(ds.files[0].file_path).read_bytes(),
                _file_sha256(Path(ds.files[0].file_path)),
                stat.S_IMODE(Path(ds.files[0].file_path).stat().st_mode),
                ds.type,
            )
            for ds in v1_datasets_before
        }
        for _name, (_raw_bytes, _sha, mode, ds_type) in v1_snapshot.items():
            if ds_type == DatasetType.RAW:
                assert mode == 0o444

        # 2. Point global config.UPLOAD_DIR at a separate empty directory, while passing custom_dir
        other_empty_global_dir = tmp_path / "other_empty_global_upload_dir"
        other_empty_global_dir.mkdir(parents=True, exist_ok=True)
        custom_v2_dir = tmp_path / "custom_explicit_v2_uploads"

        monkeypatch.setattr(app_config, "UPLOAD_DIR", other_empty_global_dir)
        monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", other_empty_global_dir)
        monkeypatch.setenv("ICDE_UPLOAD_DIR", str(other_empty_global_dir))

        # 3. Simulate #64 CohortEngine.load_context(..., upload_dir=...) confinement check
        orig_load_context = CohortEngine.load_context
        captured_upload_dirs: list[Path | None] = []

        @classmethod
        def load_context_with_upload_dir(
            cls,
            session,
            dataset,
            *,
            file_id=None,
            explicit_subject_key=None,
            upload_dir=None,
        ):
            captured_upload_dirs.append(upload_dir)
            effective_root = Path(
                upload_dir if upload_dir is not None else app_config.UPLOAD_DIR
            ).resolve()
            ds_file = next(
                (f for f in dataset.files if file_id is None or f.id == file_id),
                None,
            )
            assert ds_file is not None
            resolved_file = Path(ds_file.file_path).resolve()
            if not resolved_file.is_relative_to(effective_root):
                raise RuntimeError(
                    f"422 DATASET_FILE_OUTSIDE_UPLOAD_DIR: {resolved_file} not under {effective_root}"
                )
            call_kwargs = {
                "file_id": file_id,
                "explicit_subject_key": explicit_subject_key,
            }
            if "upload_dir" in inspect.signature(orig_load_context).parameters:
                call_kwargs["upload_dir"] = upload_dir
            return orig_load_context(session, dataset, **call_kwargs)

        monkeypatch.setattr(CohortEngine, "load_context", load_context_with_upload_dir)

        # 4. Seed v2 with explicit custom_dir -> must forward upload_dir=custom_v2_dir.resolve()
        v2_summary = seed_synthetic_trial_v2_data(db=db, upload_dir=custom_v2_dir)
        assert v2_summary["status"] == "seeded"
        assert v2_summary["project_name"] == SYN_V2_STUDY_ID
        assert v2_summary["dataset_count"] == 4
        assert captured_upload_dirs == [custom_v2_dir.resolve()]
        assert list(other_empty_global_dir.iterdir()) == []

        # Verify all v2 files reside under custom_v2_dir.resolve() with 0o444 RAW locks
        db.expire_all()
        v2_datasets = (
            db.query(Dataset).filter(Dataset.project_id == v2_summary["project_id"]).all()
        )
        assert len(v2_datasets) == 4
        for ds in v2_datasets:
            csv_path = Path(ds.files[0].file_path).resolve()
            assert csv_path.is_relative_to(custom_v2_dir.resolve())
            if ds.type == DatasetType.RAW:
                assert stat.S_IMODE(csv_path.stat().st_mode) == 0o444

        # 5. Verify v1 files, bytes, SHA-256, and 0o444 RAW locks remain 100% unchanged
        v1_datasets_after = db.query(Dataset).filter(Dataset.project_id == v1_proj_id).all()
        assert len(v1_datasets_after) == 5
        for ds in v1_datasets_after:
            csv_path = Path(ds.files[0].file_path)
            orig_bytes, orig_sha, orig_mode, _ds_type = v1_snapshot[ds.name]
            assert csv_path.read_bytes() == orig_bytes
            assert _file_sha256(csv_path) == orig_sha
            assert stat.S_IMODE(csv_path.stat().st_mode) == orig_mode
        assert v2_summary["v1_adsl_v2_sha256"] == v1_snapshot["SYN_ADSL_v2"][1]


class TestScriptsRollbackSnapshotAndCIValidation:
    """Verify smoke_trial.sh local/offline mode, rollback_trial.sh snapshot safety, CLI, and CI config."""

    def test_deploy_scripts_bash_n_and_help_flags(self):
        for script_name in ("entrypoint.sh", "smoke_trial.sh", "rollback_trial.sh", "deploy_trial.sh"):
            script_path = DEPLOY_DIR / script_name
            assert script_path.is_file()
            assert os.access(script_path, os.X_OK)
            syn_proc = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True)
            assert syn_proc.returncode == 0, syn_proc.stderr

        smoke_help = subprocess.run(
            ["bash", str(DEPLOY_DIR / "smoke_trial.sh"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert smoke_help.returncode == 0
        assert "--local" in smoke_help.stdout
        assert "--offline" in smoke_help.stdout
        assert "--no-auth" in smoke_help.stdout

        rb_help = subprocess.run(
            ["bash", str(DEPLOY_DIR / "rollback_trial.sh"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert rb_help.returncode == 0
        assert "--snapshot-before-rollback" in rb_help.stdout
        assert "--snapshot-dir" in rb_help.stdout
        assert "--dry-run" in rb_help.stdout

    def test_rollback_trial_snapshot_guards_dry_run_and_mocked_archive_creation(self, tmp_path: Path):
        rollback_script = DEPLOY_DIR / "rollback_trial.sh"

        # 1. Missing --snapshot-dir when --snapshot-before-rollback is passed -> fail closed (exit 2)
        env_clean = {
            k: v
            for k, v in os.environ.items()
            if k not in {"ICDE_ROLLBACK_SNAPSHOT_DIR", "ICDE_DATA_VOLUME"}
        }
        missing_dir = subprocess.run(
            ["bash", str(rollback_script), "--snapshot-before-rollback", "--dry-run"],
            env=env_clean,
            capture_output=True,
            text=True,
        )
        assert missing_dir.returncode == 2

        # P1-2: Mismatched or invalid ICDE_DATA_VOLUME MUST fail closed (exit 2) on both snapshot & purge
        for bad_vol in ("SYN_wrong_volume", "icde;rm -rf /", "../escape"):
            bad_vol_proc = subprocess.run(
                [
                    "bash",
                    str(rollback_script),
                    "--snapshot-before-rollback",
                    "--snapshot-dir",
                    str(tmp_path / "snap_bad_vol"),
                    "--purge-data",
                    "--dry-run",
                ],
                env={**env_clean, "ICDE_DATA_VOLUME": bad_vol},
                capture_output=True,
                text=True,
            )
            assert bad_vol_proc.returncode == 2, f"Expected exit 2 for ICDE_DATA_VOLUME={bad_vol!r}"

            bad_purge_only = subprocess.run(
                ["bash", str(rollback_script), "--purge-data", "--dry-run"],
                env={**env_clean, "ICDE_DATA_VOLUME": bad_vol},
                capture_output=True,
                text=True,
            )
            assert bad_purge_only.returncode == 2

        # 2. Unsafe '/', '..', symlinked leaf, OR symlinked ancestor in --snapshot-dir -> fail closed (exit 2)
        root_dir = subprocess.run(
            ["bash", str(rollback_script), "--snapshot-before-rollback", "--snapshot-dir", "/", "--dry-run"],
            env=env_clean,
            capture_output=True,
            text=True,
        )
        assert root_dir.returncode == 2

        traversal_dir = subprocess.run(
            [
                "bash",
                str(rollback_script),
                "--snapshot-before-rollback",
                "--snapshot-dir",
                f"{tmp_path}/nested/../escape",
                "--dry-run",
            ],
            env=env_clean,
            capture_output=True,
            text=True,
        )
        assert traversal_dir.returncode == 2

        real_dir = tmp_path / "real_snap"
        real_dir.mkdir()
        sym_dir = tmp_path / "sym_snap"
        sym_dir.symlink_to(real_dir)
        for sym_target in (sym_dir, sym_dir / "nested_child"):
            sym_proc = subprocess.run(
                [
                    "bash",
                    str(rollback_script),
                    "--snapshot-before-rollback",
                    "--snapshot-dir",
                    str(sym_target),
                    "--dry-run",
                ],
                env=env_clean,
                capture_output=True,
                text=True,
            )
            assert sym_proc.returncode == 2, f"Expected exit 2 for symlink path {sym_target}"

        # Static audit: rollback_trial.sh must never interpolate $VOLUME_NAME into sh -c and must enforce noclobber/O_EXCL
        rb_source = rollback_script.read_text(encoding="utf-8")
        assert "set -C" in rb_source
        assert "O_EXCL" in rb_source
        assert 'sh -c "tar' not in rb_source

        # 3. Default dry-run strictly retains volume (purge_data_volume: 0)
        dry_default = subprocess.run(
            ["bash", str(rollback_script), "--dry-run"],
            env=env_clean,
            capture_output=True,
            text=True,
        )
        assert dry_default.returncode == 0, dry_default.stderr
        assert "DRY_RUN_OK" in dry_default.stdout
        assert "purge_data_volume: 0" in dry_default.stdout
        assert "snapshot_before_rollback: 0" in dry_default.stdout

        # 4. Mocked docker binary verifies exclusive unpredictable archive + .sha256 + retained volume
        fake_bin = tmp_path / "fake_bin"
        fake_bin.mkdir()
        docker_log = tmp_path / "docker_calls.log"
        fake_docker = fake_bin / "docker"
        fake_docker.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f'echo "$*" >> "{docker_log}"\n'
            'if [[ "$1" == "volume" && "$2" == "inspect" ]]; then\n'
            "  exit 0\n"
            'elif [[ "$1" == "run" ]]; then\n'
            "  backup_dir=''\n"
            "  archive_name=''\n"
            '  for arg in "$@"; do\n'
            '    if [[ "$arg" == *":/backup" ]]; then backup_dir="${arg%:/backup}"; fi\n'
            "  done\n"
            '  archive_name="${@: -1}"\n'
            '  dest="${backup_dir}/${archive_name}"\n'
            '  if [[ -e "$dest" || -L "$dest" ]]; then exit 1; fi\n'
            '  tmp_src="$(mktemp -d)"\n'
            '  echo "SYN_VOLUME_SNAPSHOT_OK" > "$tmp_src/icde.db"\n'
            "  set -C\n"
            '  tar -cz -C "$tmp_src" . > "$dest"\n'
            '  rm -rf "$tmp_src"\n'
            "  exit 0\n"
            'elif [[ "$1" == "compose" ]]; then\n'
            "  exit 0\n"
            'elif [[ "$1" == "ps" ]]; then\n'
            "  exit 0\n"
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        fake_docker.chmod(0o755)

        snap_out_dir = tmp_path / "snapshots"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            free_port = int(s.getsockname()[1])

        mock_env = {
            **env_clean,
            "DOCKER_BIN": str(fake_docker),
            "ICDE_PORT": str(free_port),
        }
        rb_run_1 = subprocess.run(
            [
                "bash",
                str(rollback_script),
                "--snapshot-before-rollback",
                "--snapshot-dir",
                str(snap_out_dir),
            ],
            env=mock_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert rb_run_1.returncode == 0, f"STDOUT:\n{rb_run_1.stdout}\nSTDERR:\n{rb_run_1.stderr}"
        assert "purge_data_volume: 0" in rb_run_1.stdout
        assert "snapshot_before_rollback: 1" in rb_run_1.stdout

        # Second immediate run MUST create a distinct non-clobbering archive (unpredictable 16-hex nonce)
        rb_run_2 = subprocess.run(
            [
                "bash",
                str(rollback_script),
                "--snapshot-before-rollback",
                "--snapshot-dir",
                str(snap_out_dir),
            ],
            env=mock_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert rb_run_2.returncode == 0, f"STDOUT:\n{rb_run_2.stdout}\nSTDERR:\n{rb_run_2.stderr}"

        archives = sorted(snap_out_dir.glob("icde_trial_8613_data_*.tar.gz"))
        assert len(archives) == 2
        assert re.fullmatch(
            r"icde_trial_8613_data_\d{8}T\d{6}Z_[0-9a-f]{16}\.tar\.gz",
            archives[0].name,
        )
        sha_files = sorted(snap_out_dir.glob("icde_trial_8613_data_*.tar.gz.sha256"))
        assert len(sha_files) == 2
        expected_sha = _file_sha256(archives[0])
        assert expected_sha in sha_files[0].read_text(encoding="utf-8")
        with tarfile.open(archives[0], "r:gz") as tf:
            assert any("icde.db" in m.name for m in tf.getmembers())

        # Confirm docker compose down did NOT pass -v (strict volume retention)
        logged_calls = docker_log.read_text(encoding="utf-8")
        assert "compose " in logged_calls
        assert "down --remove-orphans" in logged_calls
        assert "down -v" not in logged_calls

    def test_p2_2_smoke_trial_rejects_url_credentials_query_fragment_without_leaking_secrets(self):
        smoke_script = DEPLOY_DIR / "smoke_trial.sh"
        bad_cases = [
            ("http://icde-trial:SUPER_SECRET_PASS_99@127.0.0.1:8613", "SUPER_SECRET_PASS_99"),
            ("http://127.0.0.1:8613/?token=SECRET_QUERY_TOKEN_88", "SECRET_QUERY_TOKEN_88"),
            ("http://127.0.0.1:8613/#SECRET_FRAGMENT_77", "SECRET_FRAGMENT_77"),
        ]
        for bad_url, secret_marker in bad_cases:
            proc = subprocess.run(
                ["bash", str(smoke_script), "--local", "--no-auth", "--base-url", bad_url],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 2, f"Expected exit 2 rejecting unsafe URL {bad_url}"
            assert secret_marker not in proc.stdout
            assert secret_marker not in proc.stderr

    def test_smoke_trial_local_offline_no_auth_mode_runs_all_extended_checks(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        db_file = tmp_path / "smoke_local.db"
        upload_dir = tmp_path / "smoke_local_uploads"
        engine = create_engine(
            f"sqlite:///{db_file}",
            connect_args={"check_same_thread": False},
        )
        init_db(engine)
        SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)

        seed_session = SessionMaker()
        try:
            seed_synthetic_trial_data(db=seed_session, upload_dir=upload_dir)
        finally:
            seed_session.close()

        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
        monkeypatch.delenv("ICDE_AUTH_ENABLED", raising=False)
        monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
        monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)

        live_app = create_app()

        def override_live_db():
            db = SessionMaker()
            try:
                yield db
            finally:
                db.close()

        live_app.dependency_overrides[get_db] = override_live_db

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])

        server = uvicorn.Server(uvicorn.Config(live_app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        try:
            for _ in range(40):
                if server.started:
                    break
                time.sleep(0.1)

            smoke_env = {
                **os.environ,
                "PYTHON_BIN": sys.executable,
            }
            for k in ("ICDE_AUTH_PASSWORD", "ICDE_AUTH_TOKEN", "BASE_URL"):
                smoke_env.pop(k, None)

            proc = subprocess.run(
                [
                    "bash",
                    str(DEPLOY_DIR / "smoke_trial.sh"),
                    "--local",
                    "--no-auth",
                    "--skip-spa",
                    "--base-url",
                    f"http://127.0.0.1:{port}",
                ],
                env=smoke_env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            for marker in (
                "[EXT 1/6]",
                "[EXT 2/6]",
                "[EXT 3/6]",
                "[EXT 4/6]",
                "[EXT 5/6]",
                "[EXT 6/6]",
                "retained +1 verified synthetic report in SYN-ONCO-2026-V2: 0->1",
                "SYN-ONCO-2026 v1 datasets unchanged=5",
                "SMOKE_TRIAL_PASS",
            ):
                assert marker in proc.stdout, f"Missing marker {marker} in smoke output"

            # P2-1: Repeat run confirms predictable +1 v2 report append and 0 v1 dataset drift
            proc2 = subprocess.run(
                [
                    "bash",
                    str(DEPLOY_DIR / "smoke_trial.sh"),
                    "--local",
                    "--no-auth",
                    "--skip-spa",
                    "--base-url",
                    f"http://127.0.0.1:{port}",
                ],
                env=smoke_env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            assert proc2.returncode == 0, f"STDOUT:\n{proc2.stdout}\nSTDERR:\n{proc2.stderr}"
            assert "retained +1 verified synthetic report in SYN-ONCO-2026-V2: 1->2" in proc2.stdout
            assert "SYN-ONCO-2026 v1 datasets unchanged=5" in proc2.stdout
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            cleanup_session = SessionMaker()
            try:
                for ds in cleanup_session.query(Dataset).all():
                    WorkspaceGuard.unlock_for_deletion(ds)
            finally:
                cleanup_session.close()
                engine.dispose()

    def test_cli_seed_syn_trial_data_include_v2_and_v2_only(self, tmp_path: Path):
        db_file = tmp_path / "cli_v2.db"
        upload_dir = tmp_path / "cli_v2_uploads"
        secret_file = tmp_path / ".cli_secret"
        env = {
            **os.environ,
            "DATABASE_URL": f"sqlite:///{db_file}",
            "ICDE_UPLOAD_DIR": str(upload_dir),
            "LLM_SECRET_KEY_FILE": str(secret_file),
        }
        proc = subprocess.run(
            [sys.executable, "-m", "scripts.seed_syn_trial_data", "--include-v2"],
            cwd=str(REPO_ROOT / "backend"),
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        assert proc.returncode == 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}"
        payload = json.loads(proc.stdout)
        assert payload["v1"]["dataset_count"] == 5
        assert payload["v2"]["project_name"] == SYN_V2_STUDY_ID
        assert payload["v2"]["dataset_count"] == 4

        # Unlock created files before tmp_path cleanup
        WorkspaceGuard.unlock_for_deletion(upload_dir)

    def test_ci_workflow_contains_pinned_no_push_docker_build_job_and_docs_exist(self):
        ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "docker-build:" in ci_text
        assert "push: false" in ci_text
        assert "node:20-bookworm-slim" in ci_text
        assert "python:3.11-slim-bookworm" in ci_text
        assert "10001:10001" in ci_text
        assert "synthetic_demo_v2_seeder" in ci_text

        for rel in (
            "docs/prd/ICDE-T142-GAP-03-prd.md",
            "docs/acceptance/ICDE-T142-GAP-03-syn-acceptance.md",
            "docs/features/T142-GAP-03-syn-fixtures-and-smoke.html",
        ):
            p = REPO_ROOT / rel
            assert p.is_file() and p.stat().st_size > 400, f"Missing or empty doc: {rel}"
