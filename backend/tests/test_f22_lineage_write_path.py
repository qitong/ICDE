"""
100% Synthetic (`SYN-*` / `SYNTH_*`) Whitebox & Blackbox Test Suite for `PIS-F22`
(`qitong/ICDE#22` Remaining Lineage Write-Path & Interactive Navigation Metadata Closure):

- Self-loop (`SYN_A -> SYN_A`) and 3-hop cycle (`SYN_A -> SYN_B -> SYN_C -> SYN_A` across mixed
  `VERSION_OF` + `DERIVED_FROM` edges and multi-parent DAGs) fail closed with `HTTP 422`
  (`code == "LINEAGE_CYCLE_DETECTED"`, exact `cycle_path`, `cycle_display`) and zero dirty edges.
- Valid 4-node 3-hop chain (`SYNTH_RAW_V1 -> SYNTH_RAW_V2 -> SYNTH_FAS -> SYNTH_SUBGRP`), manual
  rebind (including existing incoming-edge replacement without false-positive cycle rejection and
  multi-parent `SYN_SAFETY_DERIVED` deterministic replacement/unbind), and `relationship_type="none"`
  unbind preserve `RAW 0o444`/`0o555` permissions and file SHA-256 bytes 100% unchanged.
- `#5` stale propagation & unbind cleanup + `#18` `ScriptRevision` provenance lock + `#18`
  closed-set `GET /api/projects/{id}/lineage-manifest` canonical SHA-256 & zero-canary verification.
- `#3` project isolation: cross-project `source_dataset_id`, cross-project `script_id`, mismatched
  query/body `project_id`, foreign `project_id`, and legacy omitted-`project_id` inference all
  enforce strict single-project confinement with zero cross-project asset name leakage.
- `ICDE_TRIAL_MODE=1` unauthenticated `PUT /api/datasets/{id}/relationship` fails closed with
  `HTTP 401` and byte-identical SQLite SHA-256.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import stat
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.dataset import Dataset, DatasetFile, DatasetLineage
from app.models.script import compute_code_sha256
import app.routers.datasets as datasets_router
from app.services.lineage_manifest_service import (
    LineageManifestDocument,
    compute_canonical_manifest_sha256,
)

SYN_CSV_V1 = """SUBJID,AGE,SEX,ARM,RANDFL,PPROTFL,ECOG
SYN-SUBJ-0001,58,M,SYN-ARM-EXP,Y,N,0
SYN-SUBJ-0002,66,F,SYN-ARM-CTRL,Y,N,1
SYN-SUBJ-0003,71,M,SYN-ARM-EXP,Y,Y,2
SYN-SUBJ-0004,49,F,SYN-ARM-CTRL,Y,N,0
SYN-SUBJ-0005,53,M,SYN-ARM-EXP,N,N,1
"""

SYN_CSV_V2 = """SUBJID,AGE,SEX,ARM,RANDFL,PPROTFL,ECOG
SYN-SUBJ-0001,58,M,SYN-ARM-EXP,Y,N,0
SYN-SUBJ-0002,66,F,SYN-ARM-CTRL,Y,N,1
SYN-SUBJ-0003,71,M,SYN-ARM-EXP,Y,N,1
SYN-SUBJ-0004,49,F,SYN-ARM-CTRL,Y,N,0
SYN-SUBJ-0005,53,M,SYN-ARM-EXP,N,N,1
"""

SYN_SCRIPT_FAS_V1 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    out = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y")].copy()
    out["FASFL"] = "Y"
    return out
"""

SYN_SCRIPT_FAS_V2 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    out = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y") & (df["AGE"] >= 50)].copy()
    out["FASFL"] = "Y_V2"
    return out
"""

SYN_SCRIPT_SUBGRP_V1 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["ECOG"] <= 1].copy()
"""


@pytest.fixture
def f22w_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated file-backed SQLite DB + isolated tmp upload_dir (zero touch on backend/uploads)."""
    upload_dir = tmp_path / "f22w_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    db_file = tmp_path / "f22w_test.sqlite"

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
    init_db(engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    application = create_app(static_dir=tmp_path / "no_static")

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
    Base.metadata.drop_all(bind=engine)
    engine.dispose()
    if upload_dir.exists():
        WorkspaceGuard.unlock_for_deletion(upload_dir)


def _create_project(client: TestClient, name: str, description: str = "SYN study") -> Dict[str, Any]:
    resp = client.post("/api/projects", json={"name": name, "description": description})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _upload_syn_dataset(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    csv_text: str = SYN_CSV_V1,
    version_name: str = "v1.0",
) -> Dict[str, Any]:
    create_resp = client.post(
        "/api/datasets",
        json={
            "name": name,
            "project_id": project_id,
            "study_name": "SYN-F22W-STUDY",
            "version_name": version_name,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ds = create_resp.json()

    up_resp = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files={"files": (f"{name}.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert up_resp.status_code == 200, up_resp.text

    detail = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}")
    assert detail.status_code == 200, detail.text
    return detail.json()


def _create_syn_script(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    display_name: str,
    code: str,
    description: str = "100% synthetic script",
) -> Dict[str, Any]:
    resp = client.post(
        "/api/scripts",
        json={
            "project_id": project_id,
            "name": name,
            "display_name": display_name,
            "description": description,
            "code": code,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _snapshot_raw_disk_state(
    session_factory,
    dataset_ids: List[str],
) -> Dict[str, Tuple[int, int, str]]:
    """Capture `(folder_mode, file_mode, file_sha256)` for each dataset ID."""
    snap: Dict[str, Tuple[int, int, str]] = {}
    with session_factory() as db:
        for ds_id in dataset_ids:
            ds = db.query(Dataset).filter(Dataset.id == ds_id).one()
            f_row = db.query(DatasetFile).filter(DatasetFile.dataset_id == ds_id).one()
            folder_p = Path(ds.folder_path)
            file_p = Path(f_row.file_path)
            folder_mode = stat.S_IMODE(os.lstat(folder_p).st_mode)
            file_mode = stat.S_IMODE(os.lstat(file_p).st_mode)
            sha = WorkspaceGuard.compute_sha256(file_p)
            snap[ds_id] = (folder_mode, file_mode, sha)
    return snap


def _snapshot_lineage_edges(
    session_factory,
    project_id: str,
) -> List[Tuple[str, str, str, Any, Any, Any]]:
    with session_factory() as db:
        ds_ids = [
            d.id for d in db.query(Dataset).filter(Dataset.project_id == project_id).all()
        ]
        if not ds_ids:
            return []
        rows = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id.in_(ds_ids),
                DatasetLineage.child_id.in_(ds_ids),
            )
            .order_by(
                DatasetLineage.parent_id.asc(),
                DatasetLineage.child_id.asc(),
                DatasetLineage.relationship.asc(),
            )
            .all()
        )
        return [
            (
                r.parent_id,
                r.child_id,
                r.relationship,
                r.script_id,
                r.script_revision_number,
                r.script_code_sha256,
            )
            for r in rows
        ]


class TestF22CycleDetectionAndWritePath:
    """DAG reachability DFS cycle guard, 4-node 3-hop bind/rebind/unbind & RAW 0o444 invariance."""

    def test_self_loop_and_3hop_mixed_and_multiparent_cycles_return_422_zero_dirty_writes(
        self,
        f22w_env,
    ):
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        proj = _create_project(client, "SYN-F22W-CYCLE-GUARD")
        pid = proj["id"]

        syn_a = _upload_syn_dataset(client, project_id=pid, name="SYN_A")
        syn_b = _upload_syn_dataset(client, project_id=pid, name="SYN_B", csv_text=SYN_CSV_V2)
        syn_c = _upload_syn_dataset(client, project_id=pid, name="SYN_C")
        raw_snap_before = _snapshot_raw_disk_state(
            SessionFactory, [syn_a["id"], syn_b["id"], syn_c["id"]]
        )
        for ds_id, (dir_mode, file_mode, _) in raw_snap_before.items():
            assert dir_mode == 0o555, ds_id
            assert file_mode == 0o444, ds_id

        # 1. Self-loop SYN_A -> SYN_A (both derived and version via source_dataset_id) -> 422
        for rel_kind in ("derived", "version"):
            self_resp = client.put(
                f"/api/datasets/{syn_a['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": rel_kind,
                    "source_dataset_id": syn_a["id"],
                },
            )
            assert self_resp.status_code == 422, self_resp.text
            body = self_resp.json()
            assert body["code"] == "LINEAGE_CYCLE_DETECTED"
            assert body["detail"]["code"] == "LINEAGE_CYCLE_DETECTED"
            assert body["cycle_display"] == "SYN_A -> SYN_A"
            assert body["detail"]["cycle_display"] == "SYN_A -> SYN_A"
            assert body["cycle_path"] == [
                {"dataset_id": syn_a["id"], "dataset_name": "SYN_A"},
                {"dataset_id": syn_a["id"], "dataset_name": "SYN_A"},
            ]
            assert _snapshot_lineage_edges(SessionFactory, pid) == []

        # 2. Build mixed 2-edge chain: SYN_A --(VERSION_OF)--> SYN_B --(DERIVED_FROM)--> SYN_C
        sc_fas = _create_syn_script(
            client,
            project_id=pid,
            name="syn_build_fas",
            display_name="Build Synthetic FAS",
            code=SYN_SCRIPT_FAS_V1,
        )
        ab_resp = client.put(
            f"/api/datasets/{syn_b['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "version",
                "source_dataset_id": syn_a["id"],
                "version_name": "v2.0",
            },
        )
        assert ab_resp.status_code == 200, ab_resp.text

        bc_resp = client.put(
            f"/api/datasets/{syn_c['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": syn_b["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert bc_resp.status_code == 200, bc_resp.text

        edges_before_cycle = _snapshot_lineage_edges(SessionFactory, pid)
        assert len(edges_before_cycle) == 2

        # 3. Attempt closing 3-hop cycle SYN_C -> SYN_A (`target=SYN_A`, `source=SYN_C`)
        #    and also rotating (`SYN_B -> SYN_C` exists; if chain were B -> C -> A, linking A -> B):
        #    First test target=SYN_A, source=SYN_C -> cycle [SYN_C, SYN_A, SYN_B, SYN_C]
        ca_cycle = client.put(
            f"/api/datasets/{syn_a['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": syn_c["id"],
            },
        )
        assert ca_cycle.status_code == 422, ca_cycle.text
        ca_body = ca_cycle.json()
        assert ca_body["code"] == "LINEAGE_CYCLE_DETECTED"
        assert ca_body["detail"]["code"] == "LINEAGE_CYCLE_DETECTED"
        assert [step["dataset_name"] for step in ca_body["cycle_path"]] == [
            "SYN_C",
            "SYN_A",
            "SYN_B",
            "SYN_C",
        ]
        assert ca_body["cycle_display"] == "SYN_C -> SYN_A -> SYN_B -> SYN_C"
        # Zero dirty edges written to SQLite!
        assert _snapshot_lineage_edges(SessionFactory, pid) == edges_before_cycle

        # Also test exact rotation producing `"SYN_A -> SYN_B -> SYN_C -> SYN_A"`:
        # Unbind SYN_B & SYN_C, link SYN_B -> SYN_C -> SYN_A, then attempt SYN_A -> SYN_B (`target=SYN_B`, `source=SYN_A`)
        assert (
            client.put(
                f"/api/datasets/{syn_b['id']}/relationship?project_id={pid}",
                json={"project_id": pid, "relationship_type": "none"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/datasets/{syn_c['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "version",
                    "source_dataset_id": syn_b["id"],
                },
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"/api/datasets/{syn_a['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "derived",
                    "source_dataset_id": syn_c["id"],
                    "script_id": sc_fas["id"],
                },
            ).status_code
            == 200
        )
        edges_bca = _snapshot_lineage_edges(SessionFactory, pid)

        ab_cycle = client.put(
            f"/api/datasets/{syn_b['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "version",
                "source_dataset_id": syn_a["id"],
            },
        )
        assert ab_cycle.status_code == 422, ab_cycle.text
        ab_body = ab_cycle.json()
        assert ab_body["code"] == "LINEAGE_CYCLE_DETECTED"
        assert ab_body["cycle_display"] == "SYN_A -> SYN_B -> SYN_C -> SYN_A"
        assert ab_body["detail"]["cycle_display"] == "SYN_A -> SYN_B -> SYN_C -> SYN_A"
        assert ab_body["cycle_path"] == [
            {"dataset_id": syn_a["id"], "dataset_name": "SYN_A"},
            {"dataset_id": syn_b["id"], "dataset_name": "SYN_B"},
            {"dataset_id": syn_c["id"], "dataset_name": "SYN_C"},
            {"dataset_id": syn_a["id"], "dataset_name": "SYN_A"},
        ]
        assert _snapshot_lineage_edges(SessionFactory, pid) == edges_bca

        # 4. Rebinding target=SYN_A from SYN_C directly to SYN_B (replacing SYN_C -> SYN_A with SYN_B -> SYN_A
        #    while SYN_B -> SYN_C remains) MUST succeed without false-positive cycle rejection!
        valid_rebind = client.put(
            f"/api/datasets/{syn_a['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": syn_b["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert valid_rebind.status_code == 200, valid_rebind.text

        # 5. Multi-parent DAG cycle rejection on official seeded SYN-LINEAGE-DEMO topology:
        #    SYN_LAB_RAW_V1 -> SYN_SAFETY_DERIVED (dual-parent with SYN_DM_RAW_V2);
        #    attempting SYN_SAFETY_DERIVED -> SYN_LAB_RAW_V1 MUST fail 422 LINEAGE_CYCLE_DETECTED!
        demo = client.post("/api/projects/seed-lineage-demo").json()
        demo_pid = demo["project_id"]
        demo_ids = {d["name"]: d["id"] for d in demo["datasets"]}
        demo_edges_before = _snapshot_lineage_edges(SessionFactory, demo_pid)

        multiparent_cycle = client.put(
            f"/api/datasets/{demo_ids['SYN_LAB_RAW_V1']}/relationship?project_id={demo_pid}",
            json={
                "project_id": demo_pid,
                "relationship_type": "derived",
                "source_dataset_id": demo_ids["SYN_SAFETY_DERIVED"],
            },
        )
        assert multiparent_cycle.status_code == 422, multiparent_cycle.text
        mp_body = multiparent_cycle.json()
        assert mp_body["code"] == "LINEAGE_CYCLE_DETECTED"
        assert (
            mp_body["cycle_display"]
            == "SYN_SAFETY_DERIVED -> SYN_LAB_RAW_V1 -> SYN_SAFETY_DERIVED"
        )
        assert _snapshot_lineage_edges(SessionFactory, demo_pid) == demo_edges_before

        # Verify RAW 0o444/0o555 & SHA-256 on SYN_A, SYN_B, SYN_C remained 100% untouched!
        raw_snap_after = _snapshot_raw_disk_state(
            SessionFactory, [syn_a["id"], syn_b["id"], syn_c["id"]]
        )
        assert raw_snap_after == raw_snap_before

    def test_4node_3hop_chain_rebind_unbind_stale_sync_and_raw_0o444_invariance(
        self,
        f22w_env,
    ):
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        proj = _create_project(client, "SYN-F22W-4NODE-CHAIN")
        pid = proj["id"]

        raw_v1 = _upload_syn_dataset(
            client, project_id=pid, name="SYNTH_RAW_V1", csv_text=SYN_CSV_V1, version_name="v1.0"
        )
        raw_v2 = _upload_syn_dataset(
            client, project_id=pid, name="SYNTH_RAW_V2", csv_text=SYN_CSV_V2, version_name="v2.0"
        )
        fas = _upload_syn_dataset(client, project_id=pid, name="SYNTH_FAS", csv_text=SYN_CSV_V2)
        subgrp = _upload_syn_dataset(
            client, project_id=pid, name="SYNTH_SUBGRP", csv_text=SYN_CSV_V2
        )

        all_four_ids = [raw_v1["id"], raw_v2["id"], fas["id"], subgrp["id"]]
        disk_before = _snapshot_raw_disk_state(SessionFactory, all_four_ids)
        for ds_id, (dir_mode, file_mode, _) in disk_before.items():
            assert dir_mode == 0o555, ds_id
            assert file_mode == 0o444, ds_id

        sc_fas = _create_syn_script(
            client,
            project_id=pid,
            name="synth_derive_fas",
            display_name="Derive Synthetic FAS",
            code=SYN_SCRIPT_FAS_V1,
        )
        sc_sub = _create_syn_script(
            client,
            project_id=pid,
            name="synth_derive_subgrp",
            display_name="Derive Synthetic Subgroup",
            code=SYN_SCRIPT_SUBGRP_V1,
        )

        # First bind SYNTH_FAS -> SYNTH_RAW_V1 and SYNTH_SUBGRP -> SYNTH_FAS
        r_fas_v1 = client.put(
            f"/api/datasets/{fas['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": raw_v1["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert r_fas_v1.status_code == 200, r_fas_v1.text
        assert r_fas_v1.json()["type"] == "DERIVED"
        assert r_fas_v1.json()["script_id"] == sc_fas["id"]
        assert r_fas_v1.json()["is_manual"] is False

        r_sub = client.put(
            f"/api/datasets/{subgrp['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": fas["id"],
                "script_id": sc_sub["id"],
            },
        )
        assert r_sub.status_code == 200, r_sub.text

        # Now bind SYNTH_RAW_V2 as VERSION_OF SYNTH_RAW_V1 -> #5 stale propagation marks FAS & SUBGRP stale!
        r_v2 = client.put(
            f"/api/datasets/{raw_v2['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "version",
                "source_dataset_id": raw_v1["id"],
                "version_name": "v2.0",
            },
        )
        assert r_v2.status_code == 200, r_v2.text
        assert r_v2.json()["parent_dataset_id"] == raw_v1["id"]
        assert r_v2.json()["type"] == "RAW"

        fas_stale = client.get(f"/api/datasets/{fas['id']}?project_id={pid}").json()
        sub_stale = client.get(f"/api/datasets/{subgrp['id']}?project_id={pid}").json()
        assert fas_stale["is_stale"] is True
        assert sub_stale["is_stale"] is True

        # Rebind SYNTH_FAS directly to SYNTH_RAW_V2 (`SYNTH_RAW_V1 -> SYNTH_RAW_V2 -> SYNTH_FAS -> SYNTH_SUBGRP`)
        # -> clears SYNTH_FAS is_stale=False and establishes clean 4-node 3-hop chain!
        r_fas_v2 = client.put(
            f"/api/datasets/{fas['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": raw_v2["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert r_fas_v2.status_code == 200, r_fas_v2.text
        assert r_fas_v2.json()["source_dataset_id"] == raw_v2["id"]
        assert r_fas_v2.json()["is_stale"] is False
        assert r_fas_v2.json()["stale_reason"] is None

        # Verify enriched readable metadata on GET /api/projects/{pid}/lineage & GET /api/datasets/{id}/lineage
        proj_graph = client.get(
            f"/api/projects/{pid}/lineage?focus_dataset_id={subgrp['id']}"
        ).json()
        assert proj_graph["dataset_count"] == 4
        assert proj_graph["edge_count"] == 3
        edge_summaries = {
            (
                e["parent_name"],
                e["child_name"],
                e["relationship"],
                e["script_name"],
                e["script_display_name"],
                e["script_revision_number"],
            )
            for e in proj_graph["edges"]
        }
        assert edge_summaries == {
            ("SYNTH_RAW_V1", "SYNTH_RAW_V2", "version_of", None, None, None),
            (
                "SYNTH_RAW_V2",
                "SYNTH_FAS",
                "derived_from",
                "synth_derive_fas.py",
                "Derive Synthetic FAS",
                1,
            ),
            (
                "SYNTH_FAS",
                "SYNTH_SUBGRP",
                "derived_from",
                "synth_derive_subgrp.py",
                "Derive Synthetic Subgroup",
                1,
            ),
        }

        # Unbind SYNTH_SUBGRP (`relationship_type="none"`) -> clears all upstream pointers, script & stale fields
        unbind_sub = client.put(
            f"/api/datasets/{subgrp['id']}/relationship?project_id={pid}",
            json={"project_id": pid, "relationship_type": "none"},
        )
        assert unbind_sub.status_code == 200, unbind_sub.text
        unbound_body = unbind_sub.json()
        assert unbound_body["type"] == "RAW"
        assert unbound_body["parent_dataset_id"] is None
        assert unbound_body["source_dataset_id"] is None
        assert unbound_body["script_id"] is None
        assert unbound_body["is_stale"] is False
        assert unbound_body["stale_reason"] is None

        sub_lin = client.get(f"/api/datasets/{subgrp['id']}/lineage?project_id={pid}").json()
        assert sub_lin["ancestors"] == []
        assert len(sub_lin["nodes"]) == 1
        assert sub_lin["edges"] == []

        # Every file's 0o444/0o555 permission bits and SHA-256 digest remained 100% unchanged!
        disk_after = _snapshot_raw_disk_state(SessionFactory, all_four_ids)
        assert disk_after == disk_before


class TestF22ScriptRevisionLockAndManifestCompat:
    """`#18` ScriptRevision locking on manual `derived` bind + zero-canary `lineage-manifest` export."""

    def test_manual_derived_locks_script_revision_and_manifest_passes_zero_canary(
        self,
        f22w_env,
    ):
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        canary_tokens = [
            "CANARY_SUBJ_999",
            "SECRET_CANARY_123",
            "sk-canary-12345",
            "canary_host_path_segment",
        ]
        canary_csv = (
            "SUBJID,AGE,NOTES\n"
            "SYN-SUBJ-0001,60,CANARY_SUBJ_999\n"
            "SYN-SUBJ-0002,64,SECRET_CANARY_123\n"
        )

        proj = _create_project(
            client,
            "SYN-F22W-MANIFEST-CANARY",
            description="Project with SECRET_CANARY_123 and sk-canary-12345",
        )
        pid = proj["id"]

        ds_raw = _upload_syn_dataset(
            client, project_id=pid, name="SYN_RAW_CANARY_SUBJ_999", csv_text=canary_csv
        )
        ds_der = _upload_syn_dataset(
            client, project_id=pid, name="SYN_DER_canary_host_path_segment", csv_text=canary_csv
        )

        v1_sha = compute_code_sha256(SYN_SCRIPT_FAS_V1)
        v2_sha = compute_code_sha256(SYN_SCRIPT_FAS_V2)
        sc = _create_syn_script(
            client,
            project_id=pid,
            name="syn_canary_script",
            display_name="Script sk-canary-12345",
            description="Contains CANARY_SUBJ_999",
            code=SYN_SCRIPT_FAS_V1,
        )

        # 1. Manual derived bind with script_id locks revision v1 + v1_sha
        bind_resp = client.put(
            f"/api/datasets/{ds_der['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": ds_raw["id"],
                "script_id": sc["id"],
            },
        )
        assert bind_resp.status_code == 200, bind_resp.text

        # 2. Edit script to v2 -> existing DatasetLineage edge MUST stay locked to v1 & v1_sha!
        edit_resp = client.put(
            f"/api/scripts/{sc['id']}?project_id={pid}",
            json={"code": SYN_SCRIPT_FAS_V2},
        )
        assert edit_resp.status_code == 200, edit_resp.text
        assert edit_resp.json()["current_revision_number"] == 2
        assert edit_resp.json()["code_sha256"] == v2_sha

        lin_after_v2 = client.get(
            f"/api/datasets/{ds_der['id']}/lineage?project_id={pid}"
        ).json()
        assert len(lin_after_v2["edges"]) == 1
        locked_edge = lin_after_v2["edges"][0]
        assert locked_edge["script_revision_number"] == 1
        assert locked_edge["script_code_sha256"] == v1_sha

        # 3. Export #18 lineage-manifest after manual bind -> 200, valid SHA-256, 0 canary hits
        manifest_resp_1 = client.get(f"/api/projects/{pid}/lineage-manifest")
        assert manifest_resp_1.status_code == 200, manifest_resp_1.text
        raw_text_1 = manifest_resp_1.text
        for token in canary_tokens:
            assert token not in raw_text_1
            assert token not in str(dict(manifest_resp_1.headers))

        doc_1 = LineageManifestDocument.model_validate_json(raw_text_1)
        assert doc_1.lineage_edge_count == 1
        assert doc_1.lineage_edges[0].is_locked_to_script_revision is True
        assert doc_1.lineage_edges[0].locked_script_revision_number == 1
        assert doc_1.lineage_edges[0].locked_script_code_sha256 == v1_sha
        payload_1 = doc_1.model_dump(mode="json")
        recorded_sha_1 = payload_1.pop("manifest_content_sha256")
        assert recorded_sha_1 == compute_canonical_manifest_sha256(payload_1)

        # 4. Re-bind to current script (locks v2), then unbind (`none`), and re-verify manifest!
        rebind_v2 = client.put(
            f"/api/datasets/{ds_der['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": ds_raw["id"],
                "script_id": sc["id"],
            },
        )
        assert rebind_v2.status_code == 200, rebind_v2.text
        with SessionFactory() as db:
            edge_row = (
                db.query(DatasetLineage)
                .filter(DatasetLineage.child_id == ds_der["id"])
                .one()
            )
            assert edge_row.script_revision_number == 2
            assert edge_row.script_code_sha256 == v2_sha

        unbind_resp = client.put(
            f"/api/datasets/{ds_der['id']}/relationship?project_id={pid}",
            json={"project_id": pid, "relationship_type": "none"},
        )
        assert unbind_resp.status_code == 200, unbind_resp.text

        manifest_resp_2 = client.get(f"/api/projects/{pid}/lineage-manifest")
        assert manifest_resp_2.status_code == 200, manifest_resp_2.text
        for token in canary_tokens:
            assert token not in manifest_resp_2.text
        doc_2 = LineageManifestDocument.model_validate_json(manifest_resp_2.text)
        assert doc_2.lineage_edge_count == 0
        payload_2 = doc_2.model_dump(mode="json")
        recorded_sha_2 = payload_2.pop("manifest_content_sha256")
        assert recorded_sha_2 == compute_canonical_manifest_sha256(payload_2)


class TestF22ProjectIsolationAndTrialAuth:
    """`#3` cross-project fail-closed isolation & `ICDE_TRIAL_MODE=1` `401` byte-identical DB guard."""

    def test_cross_project_dataset_script_scope_conflicts_fail_closed_zero_name_leak(
        self,
        f22w_env,
    ):
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        proj_a = _create_project(client, "SYN-F22W-PROJ-ALPHA")
        proj_b = _create_project(client, "SYN-F22W-PROJ-BETA")
        pid_a = proj_a["id"]
        pid_b = proj_b["id"]

        ds_a1 = _upload_syn_dataset(client, project_id=pid_a, name="SYN_ALPHA_TARGET")
        ds_a2 = _upload_syn_dataset(client, project_id=pid_a, name="SYN_ALPHA_SOURCE")
        ds_b_secret = _upload_syn_dataset(
            client, project_id=pid_b, name="SYN_BETA_CONFIDENTIAL_TABLE"
        )
        sc_b_secret = _create_syn_script(
            client,
            project_id=pid_b,
            name="syn_beta_confidential_script",
            display_name="SYN_BETA_CONFIDENTIAL_SCRIPT",
            code=SYN_SCRIPT_FAS_V1,
        )

        # 1. Mismatched query project_id vs body project_id -> 422 CROSS_PROJECT_RELATIONSHIP_FORBIDDEN
        mismatch_resp = client.put(
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={pid_a}",
            json={
                "project_id": pid_b,
                "relationship_type": "version",
                "source_dataset_id": ds_a2["id"],
            },
        )
        assert mismatch_resp.status_code == 422
        assert mismatch_resp.json()["code"] == "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN"

        # 2. Foreign project_id on target dataset -> 404 (zero name leakage)
        foreign_target = client.put(
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={pid_b}",
            json={
                "project_id": pid_b,
                "relationship_type": "none",
            },
        )
        assert foreign_target.status_code == 404
        assert "SYN_ALPHA_TARGET" not in foreign_target.text

        # 3. Cross-project source_dataset_id (both explicit project_id and legacy omitted project_id)
        for url in (
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={pid_a}",
            f"/api/datasets/{ds_a1['id']}/relationship",
        ):
            cross_src = client.put(
                url,
                json={
                    "relationship_type": "derived",
                    "source_dataset_id": ds_b_secret["id"],
                },
            )
            assert cross_src.status_code == 422, cross_src.text
            assert cross_src.json()["code"] == "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN"
            assert "SYN_BETA_CONFIDENTIAL_TABLE" not in cross_src.text

        # 4. Cross-project script_id (both explicit project_id and legacy omitted project_id)
        for url in (
            f"/api/datasets/{ds_a1['id']}/relationship?project_id={pid_a}",
            f"/api/datasets/{ds_a1['id']}/relationship",
        ):
            cross_sc = client.put(
                url,
                json={
                    "relationship_type": "derived",
                    "source_dataset_id": ds_a2["id"],
                    "script_id": sc_b_secret["id"],
                },
            )
            assert cross_sc.status_code == 422, cross_sc.text
            assert cross_sc.json()["code"] == "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN"
            assert "syn_beta_confidential_script" not in cross_sc.text
            assert "SYN_BETA_CONFIDENTIAL_SCRIPT" not in cross_sc.text

        assert _snapshot_lineage_edges(SessionFactory, pid_a) == []
        assert _snapshot_lineage_edges(SessionFactory, pid_b) == []

        # 5. Legacy caller omitting project_id succeeds when target and upstream share project_id
        legacy_ok = client.put(
            f"/api/datasets/{ds_a1['id']}/relationship",
            json={
                "relationship_type": "version",
                "parent_dataset_id": ds_a2["id"],
            },
        )
        assert legacy_ok.status_code == 200, legacy_ok.text
        assert legacy_ok.json()["parent_dataset_id"] == ds_a2["id"]

    def test_trial_mode_unauthenticated_put_relationship_returns_401_byte_identical_sqlite(
        self,
        f22w_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        client: TestClient = f22w_env["client"]
        db_file: Path = f22w_env["db_file"]
        engine = f22w_env["engine"]

        proj = _create_project(client, "SYN-F22W-TRIAL-AUTH")
        pid = proj["id"]
        ds_1 = _upload_syn_dataset(client, project_id=pid, name="SYN_TRIAL_DS_1")
        ds_2 = _upload_syn_dataset(client, project_id=pid, name="SYN_TRIAL_DS_2")

        # Checkpoint / flush SQLite file on disk before measuring SHA-256
        engine.dispose()
        sqlite_sha_before = hashlib.sha256(db_file.read_bytes()).hexdigest()

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-f22w-trial-secret-token")

        unauth_resp = client.put(
            f"/api/datasets/{ds_1['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "version",
                "source_dataset_id": ds_2["id"],
            },
        )
        assert unauth_resp.status_code == 401, unauth_resp.text

        bad_token_resp = client.put(
            f"/api/datasets/{ds_1['id']}/relationship?project_id={pid}",
            headers={"Authorization": "Bearer wrong-token"},
            json={
                "project_id": pid,
                "relationship_type": "none",
            },
        )
        assert bad_token_resp.status_code == 401, bad_token_resp.text

        engine.dispose()
        sqlite_sha_after = hashlib.sha256(db_file.read_bytes()).hexdigest()
        assert sqlite_sha_after == sqlite_sha_before
