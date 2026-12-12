"""
Automated 100% `SYN-*` positive (P1..P3) and negative (N1..N4) verification suite for
`qitong/ICDE#22` (2026-12-11 minimal sub-scope: synthetic lineage demo project & multi-hop graph).

All tests run strictly inside `tmp_path` (`isolate_upload_and_secret_paths` autouse fixture) so
`backend/uploads/` remains 100% untouched.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db
from app.harness.workspace_guard import ReadOnlyDatasetViolationError, WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.dataset import Dataset, DatasetFile, DatasetLineage
from app.models.project import Project
from app.models.script import Script
import app.routers.datasets as datasets_router
import app.services.synthetic_lineage_demo_seeder as seeder_mod
from app.services.synthetic_lineage_demo_seeder import (
    EXPECTED_DATASET_ORDER,
    EXPECTED_DERIVED_DATASETS,
    EXPECTED_RAW_DATASETS,
    LINEAGE_DEMO_MANIFEST_FILENAME,
    SYN_LINEAGE_DEMO_DESCRIPTION,
    SYN_LINEAGE_DEMO_MARKER,
    SYN_LINEAGE_DEMO_PROJECT_NAME,
    _compute_canonical_table_sha256_map,
)

SUBJID_PATTERN = re.compile(r"^SYN-SUBJ-\d{4}$")


@pytest.fixture
def f22_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated file-backed SQLite DB + isolated tmp upload_dir with clean teardown."""
    upload_dir = tmp_path / "f22_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "f22_test.sqlite"

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
    monkeypatch.delenv("ICDE_AUTH_ENABLED", raising=False)
    monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    application = create_app()

    def override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        yield {
            "client": client,
            "upload_dir": upload_dir,
            "db_file": db_file,
            "SessionFactory": SessionFactory,
            "engine": engine,
            "app": application,
        }

    application.dependency_overrides.clear()
    engine.dispose()

    # Unlock any remaining 0o444/0o555 files in tmp_path so pytest tmp cleanup succeeds cleanly
    if upload_dir.exists():
        WorkspaceGuard.unlock_for_deletion(upload_dir)


class TestF22SyntheticLineageDemoPositive:
    """Positive acceptance tests P1..P3 (`100% SYN-*` synthetic data)."""

    def test_p1_seed_idempotency_subjects_and_raw_locks(self, f22_env):
        """
        P1: First `POST /api/projects/seed-lineage-demo` returns `seeded`, second returns
        `already_seeded` with identical `project_id`; description contains `[SYNTHETIC DEMO]`;
        6 datasets + 3 scripts + previews work; 100% `^SYN-SUBJ-\\d{4}$`; RAW locked `0o444`/`0o555`.
        """
        client: TestClient = f22_env["client"]

        first_resp = client.post("/api/projects/seed-lineage-demo")
        assert first_resp.status_code == 200
        first = first_resp.json()
        assert first["status"] == "seeded"
        assert first["project_name"] == SYN_LINEAGE_DEMO_PROJECT_NAME
        assert SYN_LINEAGE_DEMO_MARKER in first["description"]
        assert first["dataset_count"] == 6
        assert first["script_count"] == 3
        assert first["edge_count"] == 5

        project_id = first["project_id"]
        focus_dataset_id = first["focus_dataset_id"]

        # Second invocation is strictly idempotent
        second_resp = client.post("/api/projects/seed-lineage-demo")
        assert second_resp.status_code == 200
        second = second_resp.json()
        assert second["status"] == "already_seeded"
        assert second["project_id"] == project_id
        assert second["focus_dataset_id"] == focus_dataset_id
        assert second["dataset_count"] == 6
        assert second["edge_count"] == 5

        # Verify 3 transformation scripts exist in project scope
        scripts_resp = client.get(f"/api/scripts?project_id={project_id}")
        assert scripts_resp.status_code == 200
        script_names = {s["name"] for s in scripts_resp.json()}
        assert script_names == {
            "syn_build_fas",
            "syn_build_safety",
            "syn_build_subgrp",
        }

        # Verify all 6 datasets, CSV previews, variable codebooks, SUBJID regex, and RAW locks
        ds_list_resp = client.get(f"/api/datasets?project_id={project_id}")
        assert ds_list_resp.status_code == 200
        datasets = ds_list_resp.json()
        assert {d["name"] for d in datasets} == set(EXPECTED_DATASET_ORDER)

        with f22_env["SessionFactory"]() as db:
            for ds_meta in datasets:
                ds_id = ds_meta["id"]
                ds_name = ds_meta["name"]
                assert len(ds_meta["files"]) == 1
                file_meta = ds_meta["files"][0]
                assert file_meta["parse_status"] == "parsed"

                # Preview endpoint works out of the box
                preview_resp = client.get(
                    f"/api/datasets/{ds_id}/files/{file_meta['id']}/preview?project_id={project_id}"
                )
                assert preview_resp.status_code == 200
                preview = preview_resp.json()
                assert preview["row_count"] > 0
                assert preview["column_count"] >= 7

                # Variables codebook endpoint works out of the box
                vars_resp = client.get(
                    f"/api/datasets/{ds_id}/variables?project_id={project_id}"
                )
                assert vars_resp.status_code == 200

                # Inspect CSV on disk: 100% `^SYN-SUBJ-\d{4}$` and RAW `0o444`/`0o555`
                orm_ds = db.query(Dataset).filter(Dataset.id == ds_id).one()
                orm_file = (
                    db.query(DatasetFile).filter(DatasetFile.dataset_id == ds_id).one()
                )
                folder_path = Path(orm_ds.folder_path)
                csv_path = Path(orm_file.file_path)

                df = pd.read_csv(csv_path)
                assert "SUBJID" in df.columns
                assert len(df) == preview["row_count"]
                for subjid in df["SUBJID"].astype(str).tolist():
                    assert SUBJID_PATTERN.fullmatch(subjid), (
                        f"Invalid SUBJID '{subjid}' in {ds_name}"
                    )

                if ds_name in EXPECTED_RAW_DATASETS:
                    assert len(df) == 60
                    assert stat.S_IMODE(os.lstat(csv_path).st_mode) == 0o444
                    assert stat.S_IMODE(os.lstat(folder_path).st_mode) == 0o555

    def test_p2_multihop_convergent_lineage_graph_and_legacy_compat(self, f22_env):
        """
        P2: `GET /api/datasets/{subgrp_id}/lineage` returns all 6 connected nodes and exact 5
        hop-by-hop edges (including dual-parent `DM_V2 -> SAFETY` and `LAB_V1 -> SAFETY`), with
        ZERO `DM_V1 -> SUBGRP` or `DM_V2 -> SUBGRP` shortcut edges, while preserving legacy
        `dataset`/`ancestors`/`descendants` fields; `GET /api/projects/{id}/lineage` returns
        full project lineage graph.
        """
        client: TestClient = f22_env["client"]
        seeded = client.post("/api/projects/seed-lineage-demo").json()
        project_id = seeded["project_id"]
        id_by_name: Dict[str, str] = {
            d["name"]: d["id"] for d in seeded["datasets"]
        }
        name_by_id: Dict[str, str] = {v: k for k, v in id_by_name.items()}

        subgrp_id = id_by_name["SYN_SUBGRP_DERIVED"]
        assert seeded["focus_dataset_id"] == subgrp_id

        lin_resp = client.get(
            f"/api/datasets/{subgrp_id}/lineage?project_id={project_id}"
        )
        assert lin_resp.status_code == 200
        lin = lin_resp.json()

        # Legacy fields remain intact
        assert lin["dataset"]["id"] == subgrp_id
        assert lin["dataset"]["name"] == "SYN_SUBGRP_DERIVED"
        assert lin["dataset"]["type"] == "DERIVED"
        assert isinstance(lin["ancestors"], list)
        assert isinstance(lin["descendants"], list)
        ancestor_names = {a["name"] for a in lin["ancestors"]}
        assert ancestor_names == {
            "SYN_FAS_DERIVED",
            "SYN_DM_RAW_V1",
            "SYN_DM_RAW_V2",
        }

        # Explicit multi-hop connected component nodes & hop distances
        nodes = lin["nodes"]
        assert len(nodes) == 6
        nodes_by_name = {n["name"]: n for n in nodes}
        assert set(nodes_by_name.keys()) == set(EXPECTED_DATASET_ORDER)
        assert nodes_by_name["SYN_SUBGRP_DERIVED"]["is_focused"] is True
        assert nodes_by_name["SYN_SUBGRP_DERIVED"]["hop_distance"] == 0
        assert nodes_by_name["SYN_FAS_DERIVED"]["hop_distance"] == 1
        assert nodes_by_name["SYN_DM_RAW_V2"]["hop_distance"] == 2
        assert nodes_by_name["SYN_DM_RAW_V1"]["hop_distance"] == 3
        assert nodes_by_name["SYN_SAFETY_DERIVED"]["hop_distance"] == 3
        assert nodes_by_name["SYN_LAB_RAW_V1"]["hop_distance"] == 4

        # Exact 5 hop-by-hop directed edges — zero shortcut edges!
        edges = lin["edges"]
        assert len(edges) == 5
        edge_tuples = {
            (
                name_by_id[e["source_id"]],
                name_by_id[e["target_id"]],
                e["relationship"],
                e["script_name"],
            )
            for e in edges
        }
        assert edge_tuples == {
            ("SYN_DM_RAW_V1", "SYN_DM_RAW_V2", "version_of", None),
            ("SYN_DM_RAW_V2", "SYN_FAS_DERIVED", "derived_from", "syn_build_fas.py"),
            ("SYN_DM_RAW_V2", "SYN_SAFETY_DERIVED", "derived_from", "syn_build_safety.py"),
            ("SYN_LAB_RAW_V1", "SYN_SAFETY_DERIVED", "derived_from", "syn_build_safety.py"),
            ("SYN_FAS_DERIVED", "SYN_SUBGRP_DERIVED", "derived_from", "syn_build_subgrp.py"),
        }
        shortcut_pairs = {
            ("SYN_DM_RAW_V1", "SYN_SUBGRP_DERIVED"),
            ("SYN_DM_RAW_V2", "SYN_SUBGRP_DERIVED"),
            ("SYN_DM_RAW_V1", "SYN_FAS_DERIVED"),
            ("SYN_DM_RAW_V1", "SYN_SAFETY_DERIVED"),
        }
        actual_pairs = {(name_by_id[e["source_id"]], name_by_id[e["target_id"]]) for e in edges}
        assert actual_pairs.isdisjoint(shortcut_pairs)

        # Project-wide read-only lineage endpoint returns identical 6 nodes & 5 edges
        proj_lin_resp = client.get(
            f"/api/projects/{project_id}/lineage?focus_dataset_id={subgrp_id}"
        )
        assert proj_lin_resp.status_code == 200
        proj_lin = proj_lin_resp.json()
        assert proj_lin["project_id"] == project_id
        assert proj_lin["dataset_count"] == 6
        assert proj_lin["edge_count"] == 5
        assert len(proj_lin["nodes"]) == 6
        assert len(proj_lin["edges"]) == 5

        missing_proj_resp = client.get("/api/projects/non-existent-project/lineage")
        assert missing_proj_resp.status_code == 404

    def test_p3_restart_persistence_tamper_detection_and_clean_reseed(self, f22_env):
        """
        P3: Across simulated server/DB restart, valid manifest returns `already_seeded`.
        Tampering with CSV bytes, manifest SHA-256, RAW file lock modes, or deleting an official
        table fails closed with `HTTP 409 LINEAGE_DEMO_INTEGRITY_ERROR` (never falsely reporting
        `already_seeded`). Deleting the project via `DeletionCoordinator` leaves zero files in
        `upload_dir` and permits a clean re-seed.
        """
        client: TestClient = f22_env["client"]
        upload_dir: Path = f22_env["upload_dir"]
        db_file: Path = f22_env["db_file"]

        seeded = client.post("/api/projects/seed-lineage-demo").json()
        assert seeded["status"] == "seeded"
        project_id = seeded["project_id"]
        id_by_name = {d["name"]: d["id"] for d in seeded["datasets"]}

        # 1. Simulate cold process restart with a brand-new SQLAlchemy engine & FastAPI app
        restarted_engine = create_engine(
            f"sqlite:///{db_file}",
            connect_args={"check_same_thread": False},
        )
        RestartSession = sessionmaker(
            autocommit=False, autoflush=False, bind=restarted_engine
        )
        restarted_app = create_app()

        def override_restart_db():
            db = RestartSession()
            try:
                yield db
            finally:
                db.close()

        restarted_app.dependency_overrides[get_db] = override_restart_db
        try:
            with TestClient(restarted_app) as restarted_client:
                after_restart = restarted_client.post("/api/projects/seed-lineage-demo")
                assert after_restart.status_code == 200
                assert after_restart.json()["status"] == "already_seeded"
                assert after_restart.json()["project_id"] == project_id
        finally:
            restarted_app.dependency_overrides.clear()
            restarted_engine.dispose()

        # 2. Tamper derived CSV file bytes -> SHA-256 mismatch -> HTTP 409 (not already_seeded)
        fas_dir = upload_dir / id_by_name["SYN_FAS_DERIVED"]
        fas_csv = fas_dir / "SYN_FAS_DERIVED.csv"
        original_fas_bytes = fas_csv.read_bytes()
        fas_csv.write_bytes(original_fas_bytes + b"\nTAMPERED_ROW\n")

        tamper_csv_resp = client.post("/api/projects/seed-lineage-demo")
        assert tamper_csv_resp.status_code == 409
        assert tamper_csv_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"
        fas_csv.write_bytes(original_fas_bytes)

        # 3. Corrupt manifest SHA-256 string -> HTTP 409
        fas_manifest = fas_dir / LINEAGE_DEMO_MANIFEST_FILENAME
        original_manifest_bytes = fas_manifest.read_bytes()
        corrupted_manifest = json.loads(original_manifest_bytes.decode("utf-8"))
        corrupted_manifest["datasets"]["SYN_FAS_DERIVED"]["sha256"] = "0" * 64
        fas_manifest.write_text(json.dumps(corrupted_manifest), encoding="utf-8")

        tamper_manifest_resp = client.post("/api/projects/seed-lineage-demo")
        assert tamper_manifest_resp.status_code == 409
        assert tamper_manifest_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"
        fas_manifest.write_bytes(original_manifest_bytes)

        # 4. Loosen RAW file mode from 0o444 to 0o644 -> HTTP 409
        raw_v1_csv = upload_dir / id_by_name["SYN_DM_RAW_V1"] / "SYN_DM_RAW_V1.csv"
        os.chmod(raw_v1_csv, 0o644)
        tamper_mode_resp = client.post("/api/projects/seed-lineage-demo")
        assert tamper_mode_resp.status_code == 409
        assert tamper_mode_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"
        os.chmod(raw_v1_csv, 0o444)

        # Verify restored project passes integrity check again
        restored_resp = client.post("/api/projects/seed-lineage-demo")
        assert restored_resp.status_code == 200
        assert restored_resp.json()["status"] == "already_seeded"

        # 5. Manually delete one official dataset -> HTTP 409 (never misreports already_seeded)
        del_ds_resp = client.delete(
            f"/api/datasets/{id_by_name['SYN_SUBGRP_DERIVED']}?project_id={project_id}"
        )
        assert del_ds_resp.status_code == 204

        missing_table_resp = client.post("/api/projects/seed-lineage-demo")
        assert missing_table_resp.status_code == 409
        assert missing_table_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"

        # 6. Delete entire project via 3-phase DeletionCoordinator -> 0 residue -> clean re-seed
        del_proj_resp = client.delete(f"/api/projects/{project_id}")
        assert del_proj_resp.status_code == 204
        assert list(upload_dir.iterdir()) == []

        reseed_resp = client.post("/api/projects/seed-lineage-demo")
        assert reseed_resp.status_code == 200
        assert reseed_resp.json()["status"] == "seeded"
        assert reseed_resp.json()["project_id"] != project_id

    def test_p4_concurrent_double_seeding_serialized_single_project(
        self, f22_env, monkeypatch: pytest.MonkeyPatch
    ):
        """
        P1-1 Regression: Concurrent dual-thread `POST /api/projects/seed-lineage-demo` requests
        synchronized at entry (with `_build_synthetic_tables` held mid-flight) serialize cleanly
        via `threading.Lock` + `fcntl.flock` + `session.expire_all()`, yielding exact 1 `seeded`
        + 1 `already_seeded`, identical `project_id`, 1 project + 6 datasets in DB, and 6 dirs on disk.
        """
        application = f22_env["app"]
        upload_dir: Path = f22_env["upload_dir"]
        orig_build = seeder_mod._build_synthetic_tables
        build_calls = 0
        build_lock = threading.Lock()

        def slow_build_synthetic_tables(seed: int = seeder_mod.SYN_LINEAGE_SEED):
            nonlocal build_calls
            with build_lock:
                build_calls += 1
            # Hold inside critical section so sibling thread is guaranteed to contend on the mutex
            time.sleep(0.06)
            return orig_build(seed)

        monkeypatch.setattr(
            seeder_mod, "_build_synthetic_tables", slow_build_synthetic_tables
        )

        start_barrier = threading.Barrier(2)
        results: List[Dict[str, Any]] = []
        errors: List[BaseException] = []
        res_lock = threading.Lock()

        def worker(local_client: TestClient) -> None:
            try:
                start_barrier.wait(timeout=5.0)
                resp = local_client.post("/api/projects/seed-lineage-demo")
                with res_lock:
                    results.append(
                        {
                            "status_code": resp.status_code,
                            "body": resp.json(),
                        }
                    )
            except BaseException as exc:  # pragma: no cover - captured for assertion
                with res_lock:
                    errors.append(exc)

        with TestClient(application) as client_1, TestClient(application) as client_2:
            t1 = threading.Thread(
                target=worker, args=(client_1,), name="f22-seed-worker-1"
            )
            t2 = threading.Thread(
                target=worker, args=(client_2,), name="f22-seed-worker-2"
            )
            t1.start()
            t2.start()
            t1.join(timeout=15.0)
            t2.join(timeout=15.0)

        assert not t1.is_alive() and not t2.is_alive()
        assert errors == []
        assert len(results) == 2
        assert [r["status_code"] for r in results] == [200, 200]

        statuses = sorted(r["body"]["status"] for r in results)
        assert statuses == ["already_seeded", "seeded"]
        assert results[0]["body"]["project_id"] == results[1]["body"]["project_id"]
        assert build_calls == 1

        seeded_project_id = results[0]["body"]["project_id"]
        with f22_env["SessionFactory"]() as db:
            same_name_projects = (
                db.query(Project)
                .filter(Project.name == SYN_LINEAGE_DEMO_PROJECT_NAME)
                .all()
            )
            assert len(same_name_projects) == 1
            assert same_name_projects[0].id == seeded_project_id
            assert (
                db.query(Dataset)
                .filter(Dataset.project_id == seeded_project_id)
                .count()
                == 6
            )
            assert (
                db.query(Script)
                .filter(Script.project_id == seeded_project_id)
                .count()
                == 3
            )
            assert db.query(DatasetLineage).count() == 5

        disk_entries = list(upload_dir.iterdir())
        assert len(disk_entries) == 6
        assert all(p.is_dir() for p in disk_entries)


class TestF22SyntheticLineageDemoNegative:
    """Negative security, isolation, immutability, and cycle-termination tests N1..N4."""

    def test_n1_trial_mode_unauthenticated_401_zero_disk_writes(
        self, f22_env, monkeypatch: pytest.MonkeyPatch
    ):
        """
        N1: With `ICDE_TRIAL_MODE=1` and auth token configured, unauthenticated calls to
        `POST /api/projects/seed-lineage-demo` and `GET /api/projects/{id}/lineage` return
        `HTTP 401` and write zero DB rows or disk files.
        """
        client: TestClient = f22_env["client"]
        upload_dir: Path = f22_env["upload_dir"]

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-f22-trial-token-2026")

        unauth_seed = client.post("/api/projects/seed-lineage-demo")
        assert unauth_seed.status_code == 401
        assert list(upload_dir.iterdir()) == []

        wrong_token_seed = client.post(
            "/api/projects/seed-lineage-demo",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert wrong_token_seed.status_code == 401
        assert list(upload_dir.iterdir()) == []

        unauth_proj_lin = client.get("/api/projects/any-project-id/lineage")
        assert unauth_proj_lin.status_code == 401

        # Authenticated request succeeds cleanly
        auth_headers = {"Authorization": "Bearer syn-f22-trial-token-2026"}
        auth_seed = client.post(
            "/api/projects/seed-lineage-demo", headers=auth_headers
        )
        assert auth_seed.status_code == 200
        project_id = auth_seed.json()["project_id"]

        # Unauthenticated read against real project_id still blocked with 401
        assert client.get(f"/api/projects/{project_id}/lineage").status_code == 401
        assert (
            client.get(
                f"/api/projects/{project_id}/lineage", headers=auth_headers
            ).status_code
            == 200
        )

    def test_n2_cross_project_404_and_same_name_non_manifest_409(self, f22_env):
        """
        N2: User-created same-name `SYN-LINEAGE-DEMO` project without bound manifest triggers
        fail-closed `HTTP 409 LINEAGE_DEMO_NAME_CONFLICT` with zero mutation to user project;
        cross-project dataset lineage queries return `HTTP 404` and never leak cross-project
        nodes or script names.
        """
        client: TestClient = f22_env["client"]

        # 1. User manually creates a project named `SYN-LINEAGE-DEMO` (even mimicking marker text)
        user_proj_resp = client.post(
            "/api/projects",
            json={
                "name": SYN_LINEAGE_DEMO_PROJECT_NAME,
                "description": f"{SYN_LINEAGE_DEMO_MARKER} User custom project",
            },
        )
        assert user_proj_resp.status_code == 201
        user_proj_id = user_proj_resp.json()["id"]

        user_ds_resp = client.post(
            "/api/datasets",
            json={"name": "SYN_USER_CUSTOM_TABLE", "project_id": user_proj_id},
        )
        assert user_ds_resp.status_code == 201
        user_ds_id = user_ds_resp.json()["id"]

        conflict_resp = client.post("/api/projects/seed-lineage-demo")
        assert conflict_resp.status_code == 409
        conflict_body = conflict_resp.json()
        assert conflict_body["code"] == "LINEAGE_DEMO_NAME_CONFLICT"

        # Verify user's project and dataset remain completely unmodified
        check_datasets = client.get(f"/api/datasets?project_id={user_proj_id}").json()
        assert [d["id"] for d in check_datasets] == [user_ds_id]

        # Delete user project, then seed official demo + a separate sibling project
        assert client.delete(f"/api/projects/{user_proj_id}").status_code == 204

        seeded = client.post("/api/projects/seed-lineage-demo").json()
        demo_proj_id = seeded["project_id"]
        demo_focus_id = seeded["focus_dataset_id"]

        other_proj = client.post(
            "/api/projects",
            json={"name": "SYN-OTHER-ISOLATED-PROJ", "description": "Isolated project"},
        ).json()
        other_proj_id = other_proj["id"]
        other_ds = client.post(
            "/api/datasets",
            json={"name": "SYN_SECRET_OTHER_DS", "project_id": other_proj_id},
        ).json()
        other_script = client.post(
            "/api/scripts",
            json={
                "project_id": other_proj_id,
                "name": "syn_secret_other_script",
                "display_name": "Secret Other Script",
                "description": "Cross-project script",
                "code": "def transform(df): return df",
            },
        ).json()

        # Cross-project lineage access fails closed with 404
        cross_resp = client.get(
            f"/api/datasets/{demo_focus_id}/lineage?project_id={other_proj_id}"
        )
        assert cross_resp.status_code == 404

        # Even if a dirty SQLite row links across projects, graph service strips cross-project nodes & script names
        with f22_env["SessionFactory"]() as db:
            db.add(
                DatasetLineage(
                    parent_id=other_ds["id"],
                    child_id=demo_focus_id,
                    relationship="DERIVED_FROM",
                    script_id=other_script["id"],
                )
            )
            db.commit()

        isolated_lin = client.get(
            f"/api/datasets/{demo_focus_id}/lineage?project_id={demo_proj_id}"
        ).json()
        node_ids = {n["id"] for n in isolated_lin["nodes"]}
        assert other_ds["id"] not in node_ids
        serialized = json.dumps(isolated_lin)
        assert "SYN_SECRET_OTHER_DS" not in serialized
        assert "syn_secret_other_script" not in serialized

    def test_n3_raw_files_immutable_permission_error(self, f22_env):
        """
        N3: Attempting to modify or unlink locked `RAW` files (`SYN_DM_RAW_V1`, `SYN_DM_RAW_V2`,
        `SYN_LAB_RAW_V1`) raises `PermissionError` and `WorkspaceGuard` blocks writes.
        """
        client: TestClient = f22_env["client"]
        upload_dir: Path = f22_env["upload_dir"]

        seeded = client.post("/api/projects/seed-lineage-demo").json()
        id_by_name = {d["name"]: d["id"] for d in seeded["datasets"]}

        with f22_env["SessionFactory"]() as db:
            guard = WorkspaceGuard(db, workspace_root=upload_dir)
            snapshot = guard.snapshot_raw_files()

            for raw_name in EXPECTED_RAW_DATASETS:
                raw_dir = upload_dir / id_by_name[raw_name]
                raw_csv = raw_dir / f"{raw_name}.csv"

                with pytest.raises(ReadOnlyDatasetViolationError):
                    guard.assert_writable(raw_csv)
                with pytest.raises(ReadOnlyDatasetViolationError):
                    guard.assert_writable(raw_dir / "injected.csv")

                if hasattr(os, "geteuid") and os.geteuid() != 0:
                    with pytest.raises(PermissionError):
                        raw_csv.write_text("MUTATED\n", encoding="utf-8")
                    with pytest.raises(PermissionError):
                        raw_csv.unlink()
                    with pytest.raises(PermissionError):
                        (raw_dir / "injected.csv").write_text("X", encoding="utf-8")

            assert guard.verify_raw_files_unchanged(snapshot) is True

    def test_n4_sqlite_injected_self_and_two_hop_cycles_terminate_safely(self, f22_env):
        """
        N4: Directly injecting a self-loop (`A -> A`) and a 2-hop cycle (`A <-> B`) with
        duplicate `DatasetLineage` rows into SQLite terminates in finite steps with accurate
        edge deduplication and zero infinite recursion.
        """
        client: TestClient = f22_env["client"]

        proj = client.post(
            "/api/projects",
            json={"name": "SYN-CYCLE-SAFETY-PROJ", "description": "Cycle test"},
        ).json()
        proj_id = proj["id"]

        ds_a = client.post(
            "/api/datasets",
            json={"name": "SYN_CYCLE_NODE_A", "project_id": proj_id},
        ).json()
        ds_b = client.post(
            "/api/datasets",
            json={"name": "SYN_CYCLE_NODE_B", "project_id": proj_id},
        ).json()

        with f22_env["SessionFactory"]() as db:
            orm_a = db.query(Dataset).filter(Dataset.id == ds_a["id"]).one()
            orm_b = db.query(Dataset).filter(Dataset.id == ds_b["id"]).one()
            sc = Script(
                project_id=proj_id,
                name="syn_cycle_step",
                display_name="Cycle Step",
                description="Synthetic cycle script",
                language="python",
                code="def transform(df): return df",
            )
            db.add(sc)
            db.flush()

            # Self-loop on A (`parent_dataset_id` + duplicate `DatasetLineage`)
            orm_a.parent_dataset_id = orm_a.id
            # Two-hop cycle A <-> B (`source_dataset_id` + duplicate `DatasetLineage` rows)
            orm_a.source_dataset_id = orm_b.id
            orm_a.script_id = sc.id
            orm_b.source_dataset_id = orm_a.id
            orm_b.script_id = sc.id

            db.add_all(
                [
                    DatasetLineage(
                        parent_id=orm_a.id,
                        child_id=orm_a.id,
                        relationship="VERSION_OF",
                    ),
                    DatasetLineage(
                        parent_id=orm_a.id,
                        child_id=orm_b.id,
                        relationship="DERIVED_FROM",
                        script_id=sc.id,
                    ),
                    DatasetLineage(
                        parent_id=orm_a.id,
                        child_id=orm_b.id,
                        relationship="DERIVED_FROM",
                        script_id=None,
                    ),
                    DatasetLineage(
                        parent_id=orm_b.id,
                        child_id=orm_a.id,
                        relationship="DERIVED_FROM",
                        script_id=sc.id,
                    ),
                ]
            )
            db.commit()

        resp = client.get(
            f"/api/datasets/{ds_a['id']}/lineage?project_id={proj_id}"
        )
        assert resp.status_code == 200
        payload = resp.json()

        assert len(payload["nodes"]) == 2
        # Self-loop A->A (version_of) + A->B (derived_from) + B->A (derived_from), zero duplicates
        assert len(payload["edges"]) == 3
        edge_set = {
            (e["source_id"], e["target_id"], e["relationship"], e["script_name"])
            for e in payload["edges"]
        }
        assert edge_set == {
            (ds_a["id"], ds_a["id"], "version_of", None),
            (ds_a["id"], ds_b["id"], "derived_from", "syn_cycle_step.py"),
            (ds_b["id"], ds_a["id"], "derived_from", "syn_cycle_step.py"),
        }
        # Legacy ancestors/descendants never include `ds_a` itself
        assert all(a["id"] != ds_a["id"] for a in payload["ancestors"])
        assert all(d["id"] != ds_a["id"] for d in payload["descendants"])

    def test_n5_extra_dirty_edge_and_asset_drift_fail_closed_409(self, f22_env):
        """
        P1-2 Regression: Appending an extra dirty edge (`SYN_DM_RAW_V1 -> SYN_SUBGRP_DERIVED` in
        `DatasetLineage` or via `Dataset.parent_dataset_id`) or drifting script records after
        seeding must fail closed with `HTTP 409 LINEAGE_DEMO_INTEGRITY_ERROR` (never misreporting
        `already_seeded`), and pre-existing duplicate `SYN-LINEAGE-DEMO` projects fail closed `409`.
        """
        client: TestClient = f22_env["client"]
        seeded_resp = client.post("/api/projects/seed-lineage-demo")
        assert seeded_resp.status_code == 200
        seeded = seeded_resp.json()
        project_id = seeded["project_id"]
        id_by_name = {d["name"]: d["id"] for d in seeded["datasets"]}

        # 1. Inject extra dirty DatasetLineage shortcut edge SYN_DM_RAW_V1 -> SYN_SUBGRP_DERIVED
        with f22_env["SessionFactory"]() as db:
            dirty_edge = DatasetLineage(
                parent_id=id_by_name["SYN_DM_RAW_V1"],
                child_id=id_by_name["SYN_SUBGRP_DERIVED"],
                relationship="DERIVED_FROM",
                script_id=None,
            )
            db.add(dirty_edge)
            db.commit()
            dirty_edge_id = dirty_edge.id

        # Full project lineage now has 6 edges; re-seeding MUST reject with 409 (not already_seeded)
        proj_graph = client.get(f"/api/projects/{project_id}/lineage").json()
        assert proj_graph["edge_count"] == 6

        dirty_resp = client.post("/api/projects/seed-lineage-demo")
        assert dirty_resp.status_code == 409
        assert dirty_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"

        # Remove dirty DatasetLineage row -> passes exact equality check again
        with f22_env["SessionFactory"]() as db:
            db.query(DatasetLineage).filter(DatasetLineage.id == dirty_edge_id).delete()
            db.commit()

        clean_again = client.post("/api/projects/seed-lineage-demo")
        assert clean_again.status_code == 200
        assert clean_again.json()["status"] == "already_seeded"

        # 2. Inject dirty edge purely via Dataset.parent_dataset_id column -> 409
        with f22_env["SessionFactory"]() as db:
            subgrp = (
                db.query(Dataset)
                .filter(Dataset.id == id_by_name["SYN_SUBGRP_DERIVED"])
                .one()
            )
            subgrp.parent_dataset_id = id_by_name["SYN_DM_RAW_V1"]
            db.commit()

        dirty_col_resp = client.post("/api/projects/seed-lineage-demo")
        assert dirty_col_resp.status_code == 409
        assert dirty_col_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"

        with f22_env["SessionFactory"]() as db:
            subgrp = (
                db.query(Dataset)
                .filter(Dataset.id == id_by_name["SYN_SUBGRP_DERIVED"])
                .one()
            )
            subgrp.parent_dataset_id = None
            db.commit()

        # 3. Extra unexpected script record inside SYN-LINEAGE-DEMO -> 409
        extra_sc_resp = client.post(
            "/api/scripts",
            json={
                "project_id": project_id,
                "name": "syn_unexpected_extra_script",
                "display_name": "Unexpected Extra Script",
                "description": "Drifted script count",
                "code": "def transform(df): return df",
            },
        )
        assert extra_sc_resp.status_code == 201
        extra_sc_id = extra_sc_resp.json()["id"]

        drifted_script_resp = client.post("/api/projects/seed-lineage-demo")
        assert drifted_script_resp.status_code == 409
        assert drifted_script_resp.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"

        assert (
            client.delete(
                f"/api/scripts/{extra_sc_id}?project_id={project_id}"
            ).status_code
            == 204
        )
        assert client.post("/api/projects/seed-lineage-demo").status_code == 200

        # 4. Duplicate historical SYN-LINEAGE-DEMO project in DB -> fail-closed 409 NAME_CONFLICT
        dup_proj_resp = client.post(
            "/api/projects",
            json={
                "name": SYN_LINEAGE_DEMO_PROJECT_NAME,
                "description": "Accidental historical duplicate project",
            },
        )
        assert dup_proj_resp.status_code == 201
        ambiguous_resp = client.post("/api/projects/seed-lineage-demo")
        assert ambiguous_resp.status_code == 409
        assert ambiguous_resp.json()["code"] == "LINEAGE_DEMO_NAME_CONFLICT"

    def test_n6_pre_commit_fault_injection_rolls_back_zero_residue_and_recovers(
        self, f22_env
    ):
        """
        P2-2 Regression: If `session.commit()` raises an exception after all 6 directories,
        manifests, and `0o444`/`0o555` RAW locks were staged on disk, the seeder unlocks and cleans
        every staged directory (`upload_dir` 0 residue), rolls back DB (`0` projects/datasets),
        and a subsequent retry succeeds cleanly with `status == 'seeded'`.
        """
        application = f22_env["app"]
        upload_dir: Path = f22_env["upload_dir"]
        SessionFactory = f22_env["SessionFactory"]
        should_fail_commit = True

        def faulty_get_db():
            db = SessionFactory()
            real_commit = db.commit

            def injected_commit():
                if should_fail_commit:
                    raise RuntimeError("Simulated SQLite commit failure")
                return real_commit()

            db.commit = injected_commit  # type: ignore[method-assign]
            try:
                yield db
            finally:
                db.close()

        application.dependency_overrides[get_db] = faulty_get_db

        with TestClient(application, raise_server_exceptions=False) as faulty_client:
            failed_resp = faulty_client.post("/api/projects/seed-lineage-demo")
            assert failed_resp.status_code == 500

            # Disk and DB must have ZERO leftover directories, files, or rows
            assert list(upload_dir.iterdir()) == []
            with SessionFactory() as db:
                assert db.query(Project).count() == 0
                assert db.query(Dataset).count() == 0
                assert db.query(DatasetFile).count() == 0
                assert db.query(Script).count() == 0
                assert db.query(DatasetLineage).count() == 0

            # Clear fault injection -> retry succeeds cleanly
            should_fail_commit = False
            retry_resp = faulty_client.post("/api/projects/seed-lineage-demo")
            assert retry_resp.status_code == 200
            retry_body = retry_resp.json()
            assert retry_body["status"] == "seeded"
            assert retry_body["dataset_count"] == 6
            assert retry_body["edge_count"] == 5
            assert len(list(upload_dir.iterdir())) == 6

    def test_n7_synchronized_csv_and_manifest_sha256_forgery_rejected_409(
        self, f22_env
    ):
        """
        Round-2 P1-2 Regression: After seeding `SYN-LINEAGE-DEMO`, replacing a subject ID in
        `SYN_FAS_DERIVED.csv` with `NON-SYN-0001` AND synchronously rewriting the `sha256` field in
        all three `.lineage_demo_manifest.json` files to the tampered CSV's SHA-256 MUST fail closed
        against `_compute_canonical_table_sha256_map()` with `HTTP 409 LINEAGE_DEMO_INTEGRITY_ERROR`
        (never `already_seeded`), and `GET /api/projects` + `GET /api/projects/{id}` MUST report
        `is_verified_synthetic_lineage_demo == False`.
        """
        client: TestClient = f22_env["client"]
        upload_dir: Path = f22_env["upload_dir"]

        seeded_resp = client.post("/api/projects/seed-lineage-demo")
        assert seeded_resp.status_code == 200
        seeded = seeded_resp.json()
        assert seeded["status"] == "seeded"
        project_id = seeded["project_id"]
        id_by_name = {d["name"]: d["id"] for d in seeded["datasets"]}

        # Initially verified as True
        initial_projects = client.get("/api/projects").json()
        assert len(initial_projects) == 1
        assert initial_projects[0]["id"] == project_id
        assert initial_projects[0]["is_verified_synthetic_lineage_demo"] is True
        assert (
            client.get(f"/api/projects/{project_id}").json()[
                "is_verified_synthetic_lineage_demo"
            ]
            is True
        )

        fas_csv = upload_dir / id_by_name["SYN_FAS_DERIVED"] / "SYN_FAS_DERIVED.csv"
        original_fas_text = fas_csv.read_text(encoding="utf-8")
        canonical_fas_sha = _compute_canonical_table_sha256_map()["SYN_FAS_DERIVED"]
        assert WorkspaceGuard.compute_sha256(fas_csv) == canonical_fas_sha

        manifest_paths = [
            upload_dir / id_by_name[derived_name] / LINEAGE_DEMO_MANIFEST_FILENAME
            for derived_name in EXPECTED_DERIVED_DATASETS
        ]
        original_manifests = {p: p.read_bytes() for p in manifest_paths}

        # 1. Exact reproduction: replace one subject ID with `NON-SYN-0001` and rewrite all 3 manifests
        assert "SYN-SUBJ-0001" in original_fas_text
        forged_fas_text = original_fas_text.replace("SYN-SUBJ-0001", "NON-SYN-0001", 1)
        fas_csv.write_text(forged_fas_text, encoding="utf-8")
        forged_sha = WorkspaceGuard.compute_sha256(fas_csv)
        assert forged_sha != canonical_fas_sha

        for m_path in manifest_paths:
            m_obj = json.loads(m_path.read_text(encoding="utf-8"))
            m_obj["datasets"]["SYN_FAS_DERIVED"]["sha256"] = forged_sha
            m_path.write_text(
                json.dumps(m_obj, indent=2, ensure_ascii=False), encoding="utf-8"
            )

        reseed_forged = client.post("/api/projects/seed-lineage-demo")
        assert reseed_forged.status_code == 409
        assert reseed_forged.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"

        projects_after_forgery = client.get("/api/projects").json()
        demo_entry = next(p for p in projects_after_forgery if p["id"] == project_id)
        assert demo_entry["is_verified_synthetic_lineage_demo"] is False
        assert (
            client.get(f"/api/projects/{project_id}").json()[
                "is_verified_synthetic_lineage_demo"
            ]
            is False
        )

        # 2. Same-byte-length replacement (`SYN-SUBJ-0001` -> `NON-SUBJ-0001`, exact 13 bytes so
        #    file_size, row_count, and column_count remain identical) + all 3 manifests updated
        same_size_forged_text = original_fas_text.replace(
            "SYN-SUBJ-0001", "NON-SUBJ-0001", 1
        )
        assert len(same_size_forged_text.encode("utf-8")) == len(
            original_fas_text.encode("utf-8")
        )
        fas_csv.write_text(same_size_forged_text, encoding="utf-8")
        same_size_forged_sha = WorkspaceGuard.compute_sha256(fas_csv)
        assert same_size_forged_sha != canonical_fas_sha

        for m_path in manifest_paths:
            m_obj = json.loads(m_path.read_text(encoding="utf-8"))
            m_obj["datasets"]["SYN_FAS_DERIVED"]["sha256"] = same_size_forged_sha
            m_path.write_text(
                json.dumps(m_obj, indent=2, ensure_ascii=False), encoding="utf-8"
            )

        reseed_same_size = client.post("/api/projects/seed-lineage-demo")
        assert reseed_same_size.status_code == 409
        assert reseed_same_size.json()["code"] == "LINEAGE_DEMO_INTEGRITY_ERROR"
        assert (
            client.get("/api/projects").json()[0][
                "is_verified_synthetic_lineage_demo"
            ]
            is False
        )

        # Restore canonical CSV + manifests -> verification recovers to True and already_seeded
        fas_csv.write_text(original_fas_text, encoding="utf-8")
        for m_path, raw_bytes in original_manifests.items():
            m_path.write_bytes(raw_bytes)

        recovered_seed = client.post("/api/projects/seed-lineage-demo")
        assert recovered_seed.status_code == 200
        assert recovered_seed.json()["status"] == "already_seeded"
        assert (
            client.get("/api/projects").json()[0][
                "is_verified_synthetic_lineage_demo"
            ]
            is True
        )

    def test_n8_user_spoofed_same_name_and_marker_project_never_verified(
        self, f22_env
    ):
        """
        Round-2 P2-1 Regression: Creating a user project via `POST /api/projects` with
        `name="SYN-LINEAGE-DEMO"` and `description="[SYNTHETIC DEMO — ZERO REAL PATIENT DATA] ..."`
        (even matching `SYN_LINEAGE_DEMO_DESCRIPTION` verbatim and attempting to smuggle
        `is_verified_synthetic_lineage_demo: True` in request JSON) MUST return
        `is_verified_synthetic_lineage_demo == False` across `POST /api/projects`,
        `GET /api/projects`, and `GET /api/projects/{id}`, and `POST /api/projects/seed-lineage-demo`
        MUST fail closed with `HTTP 409`. After deleting the spoofed project and seeding the official
        demo, `GET /api/projects` returns `is_verified_synthetic_lineage_demo == True` solely for
        the verified official demo project.
        """
        client: TestClient = f22_env["client"]

        create_spoof_resp = client.post(
            "/api/projects",
            json={
                "name": SYN_LINEAGE_DEMO_PROJECT_NAME,
                "description": SYN_LINEAGE_DEMO_DESCRIPTION,
                "is_verified_synthetic_lineage_demo": True,
            },
        )
        assert create_spoof_resp.status_code == 201
        spoof_proj = create_spoof_resp.json()
        spoof_id = spoof_proj["id"]
        assert spoof_proj["name"] == SYN_LINEAGE_DEMO_PROJECT_NAME
        assert SYN_LINEAGE_DEMO_MARKER in spoof_proj["description"]
        assert spoof_proj["is_verified_synthetic_lineage_demo"] is False

        list_spoof = client.get("/api/projects").json()
        assert len(list_spoof) == 1
        assert list_spoof[0]["id"] == spoof_id
        assert list_spoof[0]["is_verified_synthetic_lineage_demo"] is False

        get_spoof = client.get(f"/api/projects/{spoof_id}").json()
        assert get_spoof["is_verified_synthetic_lineage_demo"] is False

        conflict_seed = client.post("/api/projects/seed-lineage-demo")
        assert conflict_seed.status_code == 409
        assert conflict_seed.json()["code"] == "LINEAGE_DEMO_NAME_CONFLICT"

        # Clean up spoofed project, create an ordinary project + official demo project
        assert client.delete(f"/api/projects/{spoof_id}").status_code == 204

        ordinary_proj = client.post(
            "/api/projects",
            json={
                "name": "SYN-ORDINARY-STUDY",
                "description": f"{SYN_LINEAGE_DEMO_MARKER} Ordinary user study",
            },
        ).json()
        assert ordinary_proj["is_verified_synthetic_lineage_demo"] is False

        official_seed = client.post("/api/projects/seed-lineage-demo")
        assert official_seed.status_code == 200
        official_id = official_seed.json()["project_id"]

        all_projects = {p["id"]: p for p in client.get("/api/projects").json()}
        assert all_projects[official_id]["is_verified_synthetic_lineage_demo"] is True
        assert (
            all_projects[ordinary_proj["id"]]["is_verified_synthetic_lineage_demo"]
            is False
        )
        assert (
            client.get(f"/api/projects/{official_id}").json()[
                "is_verified_synthetic_lineage_demo"
            ]
            is True
        )
