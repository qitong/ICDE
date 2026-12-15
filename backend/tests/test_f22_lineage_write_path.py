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
        # -> metadata-only provenance rebind does NOT recompute SYNTH_FAS CSV bytes on disk, so SYNTH_FAS
        #    and downstream SYNTH_SUBGRP accurately preserve `is_stale = True` until Re-derive runs!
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
        assert r_fas_v2.json()["is_stale"] is True
        assert "SYNTH_RAW_V2" in (r_fas_v2.json()["stale_reason"] or "")
        assert "Re-derive" in (r_fas_v2.json()["stale_reason"] or "")
        sub_after_rebind = client.get(f"/api/datasets/{subgrp['id']}?project_id={pid}").json()
        assert sub_after_rebind["is_stale"] is True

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


class TestF22VersionFamilyStaleAndDemoGovernance:
    """Codex Round-1 regressions: `P1-1` version-family/provenance staleness & `P2-1` SYN-LINEAGE-DEMO contract."""

    def test_p1_1_superseded_source_stale_inheritance_and_provenance_rebind_until_rederive(
        self,
        f22w_env,
    ):
        """
        P1-1 Regressions (`100% SYN-*`):
        (a) `V2 VERSION_OF V1` created first, then `D DERIVED_FROM V1` (with pre-existing `E DERIVED_FROM D`)
            -> `D.is_stale == True` (hop 1 naming `V2`) AND `E.is_stale == True` (hop 2 via `D`);
            plus branched multi-tip `V1 -> V2` and `V1 -> V2_ALT` marks `D_BRANCH DERIVED_FROM V1` stale.
        (b) `D2 DERIVED_FROM V1_B`, then `V2_B VERSION_OF V1_B` (`D2.is_stale == True`), then metadata-only
            `PUT /relationship` rebinding `D2 DERIVED_FROM V2_B` -> `D2.is_stale` remains `True` until
            `POST /datasets/{D2}/re-derive` recomputes bytes on disk and clears `D2.is_stale == False`;
            repointing an initially-fresh `D2` (`was_stale == False`) to another source `V_OTHER` via
            metadata-only `PUT /relationship` also sets `D2.is_stale == True` until `re-derive`.
        (c) Binding `F DERIVED_FROM D` where `D.is_stale == True` immediately inherits `F.is_stale == True`.
        """
        client: TestClient = f22w_env["client"]
        proj = _create_project(client, "SYN-F22W-P1-1-STALE-PROP")
        pid = proj["id"]

        sc_fas = _create_syn_script(
            client,
            project_id=pid,
            name="syn_p1_fas",
            display_name="Derive SYN P1 FAS",
            code=SYN_SCRIPT_FAS_V1,
        )
        sc_sub = _create_syn_script(
            client,
            project_id=pid,
            name="syn_p1_subgrp",
            display_name="Derive SYN P1 Subgroup",
            code=SYN_SCRIPT_SUBGRP_V1,
        )

        # --- (a) & (c): V2 VERSION_OF V1 FIRST, pre-existing E -> D, then bind D -> V1, then bind F -> D ---
        v1 = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1_RAW_V1", csv_text=SYN_CSV_V1, version_name="v1.0"
        )
        v2 = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1_RAW_V2", csv_text=SYN_CSV_V2, version_name="v2.0"
        )
        bind_v2 = client.put(
            f"/api/datasets/{v2['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "version",
                "source_dataset_id": v1["id"],
                "version_name": "v2.0",
            },
        )
        assert bind_v2.status_code == 200, bind_v2.text

        ds_d = _upload_syn_dataset(client, project_id=pid, name="SYN_P1_DERIVED_D", csv_text=SYN_CSV_V1)
        ds_e = _upload_syn_dataset(client, project_id=pid, name="SYN_P1_DERIVED_E", csv_text=SYN_CSV_V1)
        ds_f = _upload_syn_dataset(client, project_id=pid, name="SYN_P1_DERIVED_F", csv_text=SYN_CSV_V1)

        # Pre-bind E DERIVED_FROM D while D is still a fresh standalone tip -> E starts fresh
        bind_e_initial = client.put(
            f"/api/datasets/{ds_e['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": ds_d["id"],
                "script_id": sc_sub["id"],
            },
        )
        assert bind_e_initial.status_code == 200, bind_e_initial.text
        assert bind_e_initial.json()["is_stale"] is False

        # Now bind D DERIVED_FROM superseded V1 -> D MUST immediately be stale AND propagate to E!
        bind_d_to_v1 = client.put(
            f"/api/datasets/{ds_d['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": v1["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert bind_d_to_v1.status_code == 200, bind_d_to_v1.text
        d_body = bind_d_to_v1.json()
        assert d_body["is_stale"] is True
        assert d_body["stale_reason"] == (
            "Upstream source 'SYN_P1_RAW_V1 (v1.0)' has a newer lock version "
            "'SYN_P1_RAW_V2 (v2.0)' (hop 1)."
        )

        e_after_d_bind = client.get(f"/api/datasets/{ds_e['id']}?project_id={pid}").json()
        assert e_after_d_bind["is_stale"] is True
        assert "SYN_P1_RAW_V1 (v1.0)" in (e_after_d_bind["stale_reason"] or "")
        assert "SYN_P1_RAW_V2 (v2.0)" in (e_after_d_bind["stale_reason"] or "")
        assert "(hop 2)" in (e_after_d_bind["stale_reason"] or "")

        # (c) Bind F DERIVED_FROM stale D -> F immediately inherits is_stale == True
        bind_f_to_stale_d = client.put(
            f"/api/datasets/{ds_f['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": ds_d["id"],
                "script_id": sc_sub["id"],
            },
        )
        assert bind_f_to_stale_d.status_code == 200, bind_f_to_stale_d.text
        assert bind_f_to_stale_d.json()["is_stale"] is True
        assert "SYN_P1_DERIVED_D" in (bind_f_to_stale_d.json()["stale_reason"] or "")

        # Multi-tip branched supersession: link V2_ALT VERSION_OF V1, then bind D_BRANCH DERIVED_FROM V1
        v2_alt = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1_RAW_V2_ALT", csv_text=SYN_CSV_V2, version_name="v2.0-alt"
        )
        assert (
            client.put(
                f"/api/datasets/{v2_alt['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "version",
                    "source_dataset_id": v1["id"],
                    "version_name": "v2.0-alt",
                },
            ).status_code
            == 200
        )
        ds_branch = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1_DERIVED_BRANCH", csv_text=SYN_CSV_V1
        )
        bind_branch = client.put(
            f"/api/datasets/{ds_branch['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": v1["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert bind_branch.status_code == 200, bind_branch.text
        assert bind_branch.json()["is_stale"] is True
        assert "SYN_P1_RAW_V2 (v2.0)" in (bind_branch.json()["stale_reason"] or "")
        assert "SYN_P1_RAW_V2_ALT (v2.0-alt)" in (bind_branch.json()["stale_reason"] or "")

    def test_p1_1b_provenance_only_rebind_preserves_stale_until_rederive(
        self,
        f22w_env,
    ):
        """
        P1-1(b) Regression (`100% SYN-*`):
        `D2 DERIVED_FROM V1_B` -> `V2_B VERSION_OF V1_B` (`D2.is_stale == True`) -> metadata-only
        `PUT /relationship` rebinding `D2 DERIVED_FROM V2_B` keeps `D2.is_stale == True` until
        `POST /datasets/{D2}/re-derive` recomputes bytes on disk; repointing a fresh derived
        dataset to a different source via metadata-only `PUT /relationship` also sets `is_stale == True`.
        """
        client: TestClient = f22w_env["client"]
        proj = _create_project(client, "SYN-F22W-P1-1B-PROVENANCE-REBIND")
        pid = proj["id"]
        sc_fas = _create_syn_script(
            client,
            project_id=pid,
            name="syn_p1b_fas",
            display_name="Derive SYN P1B FAS",
            code=SYN_SCRIPT_FAS_V1,
        )

        # --- (b): D2 DERIVED_FROM V1_B -> V2_B VERSION_OF V1_B -> metadata PUT D2 -> V2_B stays stale until re-derive ---
        v1_b = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1B_RAW_V1", csv_text=SYN_CSV_V1, version_name="v1.0"
        )
        v2_b = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1B_RAW_V2", csv_text=SYN_CSV_V2, version_name="v2.0"
        )
        v_other = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1B_RAW_OTHER", csv_text=SYN_CSV_V1, version_name="v1.0"
        )
        d2 = _upload_syn_dataset(
            client, project_id=pid, name="SYN_P1B_DERIVED_D2", csv_text=SYN_CSV_V1, version_name="v1.0"
        )

        # Initial manual bind D2 -> V1_B (V1_B is currently the sole tip) -> fresh (`is_stale == False`)
        init_d2 = client.put(
            f"/api/datasets/{d2['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": v1_b["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert init_d2.status_code == 200, init_d2.text
        assert init_d2.json()["is_stale"] is False
        assert d2["row_count"] == 5  # Unfiltered CSV bytes initially had 5 rows

        # Link V2_B VERSION_OF V1_B -> marks D2 stale!
        assert (
            client.put(
                f"/api/datasets/{v2_b['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "version",
                    "source_dataset_id": v1_b["id"],
                    "version_name": "v2.0",
                },
            ).status_code
            == 200
        )
        assert client.get(f"/api/datasets/{d2['id']}?project_id={pid}").json()["is_stale"] is True

        # Metadata-only PUT /relationship rebinding D2 -> V2_B does NOT recompute CSV bytes, so is_stale MUST stay True!
        rebind_d2_v2 = client.put(
            f"/api/datasets/{d2['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": v2_b["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert rebind_d2_v2.status_code == 200, rebind_d2_v2.text
        assert rebind_d2_v2.json()["source_dataset_id"] == v2_b["id"]
        assert rebind_d2_v2.json()["is_stale"] is True
        assert rebind_d2_v2.json()["row_count"] == 5  # Disk bytes still un-recomputed (5 rows)

        # Running POST /api/datasets/{D2}/re-derive actually recomputes bytes against V2_B (4 FAS rows) and clears is_stale!
        rederive_d2 = client.post(
            f"/api/datasets/{d2['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_d2.status_code == 200, rederive_d2.text
        assert rederive_d2.json()["is_stale"] is False
        assert rederive_d2.json()["stale_reason"] is None
        assert rederive_d2.json()["row_count"] == 4

        # Repointing now-fresh D2 (`was_stale == False`, `prev_derived_parent_ids == {v2_b}`) to V_OTHER
        # via metadata-only PUT /relationship MUST mark D2 stale again because bytes on disk came from V2_B!
        repoint_fresh_d2 = client.put(
            f"/api/datasets/{d2['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": v_other["id"],
                "script_id": sc_fas["id"],
            },
        )
        assert repoint_fresh_d2.status_code == 200, repoint_fresh_d2.text
        assert repoint_fresh_d2.json()["is_stale"] is True
        assert "SYN_P1B_RAW_OTHER" in (repoint_fresh_d2.json()["stale_reason"] or "")

        # Re-deriving against V_OTHER (SYN_CSV_V1 -> 3 FAS rows) refreshes bytes and clears is_stale!
        rederive_other = client.post(
            f"/api/datasets/{d2['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_other.status_code == 200, rederive_other.text
        assert rederive_other.json()["is_stale"] is False
        assert rederive_other.json()["row_count"] == 3

    def test_p2_1_syn_lineage_demo_readonly_governance_preserves_reseed_idempotency(
        self,
        f22w_env,
    ):
        """
        P2-1 Regression:
        `POST /api/projects/seed-lineage-demo` -> `PUT /api/datasets/{SYN_SAFETY_DERIVED}/relationship`
        (`none`, `derived`, `version`) fails closed with `HTTP 409 DEMO_PROJECT_READ_ONLY` and zero DB/edge
        drift, so a subsequent `POST /api/projects/seed-lineage-demo` deterministically returns `HTTP 200`
        (`status == "already_seeded"`, 5 edges, `is_verified_synthetic_lineage_demo == True`).
        """
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        seed_1 = client.post("/api/projects/seed-lineage-demo")
        assert seed_1.status_code == 200, seed_1.text
        body_1 = seed_1.json()
        assert body_1["status"] == "seeded"
        demo_pid = body_1["project_id"]
        assert body_1["edge_count"] == 5
        id_by_name = {d["name"]: d["id"] for d in body_1["datasets"]}
        edges_before = _snapshot_lineage_edges(SessionFactory, demo_pid)
        assert len(edges_before) == 5

        for payload in (
            {"project_id": demo_pid, "relationship_type": "none"},
            {
                "project_id": demo_pid,
                "relationship_type": "derived",
                "source_dataset_id": id_by_name["SYN_DM_RAW_V2"],
            },
            {
                "project_id": demo_pid,
                "relationship_type": "version",
                "source_dataset_id": id_by_name["SYN_DM_RAW_V2"],
            },
        ):
            mut_resp = client.put(
                f"/api/datasets/{id_by_name['SYN_SAFETY_DERIVED']}/relationship?project_id={demo_pid}",
                json=payload,
            )
            assert mut_resp.status_code == 409, mut_resp.text
            mut_body = mut_resp.json()
            assert mut_body["code"] == "DEMO_PROJECT_READ_ONLY"
            assert "SYN-LINEAGE-DEMO" in mut_body["detail"]

        assert _snapshot_lineage_edges(SessionFactory, demo_pid) == edges_before
        proj_meta = client.get(f"/api/projects/{demo_pid}").json()
        assert proj_meta["is_verified_synthetic_lineage_demo"] is True

        seed_2 = client.post("/api/projects/seed-lineage-demo")
        assert seed_2.status_code == 200, seed_2.text
        body_2 = seed_2.json()
        assert body_2["status"] == "already_seeded"
        assert body_2["project_id"] == demo_pid
        assert body_2["edge_count"] == 5


SYN_AGE_SOURCE_CSV = """SUBJID,AGE,ARM
SYN-AGE-0001,28,SYN-ARM-CTRL
SYN-AGE-0002,45,SYN-ARM-EXP
SYN-AGE-0003,62,SYN-ARM-CTRL
SYN-AGE-0004,71,SYN-ARM-EXP
"""

SYN_SCRIPT_AGE_40 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["AGE"] >= 40].copy()
"""

SYN_SCRIPT_AGE_60_V1 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["AGE"] >= 60].copy()
"""

SYN_SCRIPT_AGE_65_V2 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["AGE"] >= 65].copy()
"""

SYN_SCRIPT_GRANDCHILD_IDENTITY = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["COHORT_FLAG"] = "SYN_GC"
    return out
"""


def _read_dataset_primary_csv_bytes(session_factory, dataset_id: str) -> bytes:
    with session_factory() as db:
        f_row = db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).one()
        return Path(f_row.file_path).read_bytes()


class TestF22SameSourceTransformProvenanceRebindStaleness:
    """
    Codex Round-2 P1 regressions (`100% SYN-*`):
    Full `(parent_id, script_id, script_revision_number, script_code_sha256)` provenance tuple
    staleness evaluation & multi-hop BFS propagation on metadata-only `PUT /relationship` (`derived`).
    """

    def test_same_source_script_switch_marks_derived_and_grandchild_stale_until_rederive(
        self,
        f22w_env,
    ):
        """
        Test 1 (Codex R2 exact repro + multi-hop descendant + re-derive recovery + None/multi-parent):
        - Bind `SYN_SCRIPT_DERIVED` to `(SYN_SCRIPT_SOURCE, SYN_SCRIPT_A [AGE >= 40])` and `POST /re-derive`
          to a fresh 3-row file (`is_stale == False`), then re-derive `SYN_SCRIPT_GRANDCHILD` (`is_stale == False`).
        - `PUT /api/datasets/{SYN_SCRIPT_DERIVED}/relationship` keeping `source_dataset_id=SYN_SCRIPT_SOURCE`
          while switching to `SYN_SCRIPT_B` (`AGE >= 60`):
          -> HTTP 200, `SYN_SCRIPT_DERIVED.is_stale == True`, `SYN_SCRIPT_GRANDCHILD.is_stale == True`,
             locked provenance points to `SYN_SCRIPT_B` `v1`, and disk CSV bytes remain the 3-row file
             until `POST /api/datasets/{SYN_SCRIPT_DERIVED}/re-derive` runs `SYN_SCRIPT_B` (2 rows, `is_stale == False`).
        - Also verifies `script_id <-> None` toggles and multi-parent `DERIVED_FROM` collapse mark `is_stale == True`.
        """
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        proj = _create_project(client, "SYN-F22W-R2-SCRIPT-SWITCH")
        pid = proj["id"]

        src = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_SOURCE",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        src_extra = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_SOURCE_EXTRA",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        derived = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_DERIVED",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        grandchild = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_GRANDCHILD",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        raw_snap_before = _snapshot_raw_disk_state(
            SessionFactory, [src["id"], src_extra["id"]]
        )

        script_a = _create_syn_script(
            client,
            project_id=pid,
            name="SYN_SCRIPT_A",
            display_name="SYN Filter AGE >= 40",
            code=SYN_SCRIPT_AGE_40,
        )
        script_b = _create_syn_script(
            client,
            project_id=pid,
            name="SYN_SCRIPT_B",
            display_name="SYN Filter AGE >= 60",
            code=SYN_SCRIPT_AGE_60_V1,
        )
        script_gc = _create_syn_script(
            client,
            project_id=pid,
            name="SYN_SCRIPT_GC",
            display_name="SYN Grandchild Cohort Flag",
            code=SYN_SCRIPT_GRANDCHILD_IDENTITY,
        )
        sha_b_v1 = compute_code_sha256(SYN_SCRIPT_AGE_60_V1)

        # 1. Initial manual bind SYN_SCRIPT_DERIVED -> (SYN_SCRIPT_SOURCE, SYN_SCRIPT_A) starts fresh,
        #    then POST /re-derive materializes the 3-row filtered CSV (`AGE >= 40`: 45, 62, 71).
        init_bind = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_a["id"],
            },
        )
        assert init_bind.status_code == 200, init_bind.text
        assert init_bind.json()["is_stale"] is False

        rederive_a = client.post(
            f"/api/datasets/{derived['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_a.status_code == 200, rederive_a.text
        assert rederive_a.json()["is_stale"] is False
        assert rederive_a.json()["row_count"] == 3
        bytes_after_script_a = _read_dataset_primary_csv_bytes(SessionFactory, derived["id"])
        assert len(bytes_after_script_a.decode("utf-8").strip().splitlines()) == 4  # header + 3 rows

        # Bind & re-derive SYN_SCRIPT_GRANDCHILD -> DERIVED_FROM SYN_SCRIPT_DERIVED (fresh, 3 rows)
        bind_gc = client.put(
            f"/api/datasets/{grandchild['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": derived["id"],
                "script_id": script_gc["id"],
            },
        )
        assert bind_gc.status_code == 200, bind_gc.text
        rederive_gc_1 = client.post(
            f"/api/datasets/{grandchild['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_gc_1.status_code == 200, rederive_gc_1.text
        assert rederive_gc_1.json()["is_stale"] is False
        assert rederive_gc_1.json()["row_count"] == 3

        # 2. Metadata-only PUT keeping source_dataset_id=SYN_SCRIPT_SOURCE while switching to SYN_SCRIPT_B
        switch_to_b = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert switch_to_b.status_code == 200, switch_to_b.text
        switched_body = switch_to_b.json()
        assert switched_body["script_id"] == script_b["id"]
        assert switched_body["is_stale"] is True
        assert "Transform script provenance changed" in (switched_body["stale_reason"] or "")
        assert "Re-derive" in (switched_body["stale_reason"] or "")
        assert switched_body["row_count"] == 3

        # Disk CSV bytes were NOT recomputed by PUT /relationship (still exact 3-row file from SYN_SCRIPT_A)
        assert _read_dataset_primary_csv_bytes(SessionFactory, derived["id"]) == bytes_after_script_a

        # Locked script provenance on DatasetLineage now points to SYN_SCRIPT_B v1
        lin_switched = client.get(
            f"/api/datasets/{derived['id']}/lineage?project_id={pid}"
        ).json()
        der_edges = [
            e
            for e in lin_switched["edges"]
            if e["source_id"] == src["id"] and e["target_id"] == derived["id"]
        ]
        assert len(der_edges) == 1
        assert der_edges[0]["script_id"] == script_b["id"]
        assert der_edges[0]["script_revision_number"] == 1
        assert der_edges[0]["script_code_sha256"] == sha_b_v1

        # Downstream grandchild MUST also be marked stale via multi-hop BFS!
        gc_after_switch = client.get(
            f"/api/datasets/{grandchild['id']}?project_id={pid}"
        ).json()
        assert gc_after_switch["is_stale"] is True
        assert "SYN_SCRIPT_DERIVED" in (gc_after_switch["stale_reason"] or "")

        # 3. POST /re-derive executes SYN_SCRIPT_B (`AGE >= 60` -> 2 rows: 62, 71) and clears is_stale!
        rederive_b = client.post(
            f"/api/datasets/{derived['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_b.status_code == 200, rederive_b.text
        assert rederive_b.json()["is_stale"] is False
        assert rederive_b.json()["stale_reason"] is None
        assert rederive_b.json()["row_count"] == 2
        bytes_after_script_b = _read_dataset_primary_csv_bytes(SessionFactory, derived["id"])
        assert bytes_after_script_b != bytes_after_script_a
        assert len(bytes_after_script_b.decode("utf-8").strip().splitlines()) == 3  # header + 2 rows

        # Refresh grandchild so both nodes are fresh again
        rederive_gc_2 = client.post(
            f"/api/datasets/{grandchild['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_gc_2.status_code == 200, rederive_gc_2.text
        assert rederive_gc_2.json()["is_stale"] is False
        assert rederive_gc_2.json()["row_count"] == 2

        # 4. Same-source `script_id -> None` toggle and `None -> script_id` toggle both mark stale!
        drop_script = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": None,
                "is_manual": True,
            },
        )
        assert drop_script.status_code == 200, drop_script.text
        assert drop_script.json()["is_stale"] is True
        assert (
            client.get(f"/api/datasets/{grandchild['id']}?project_id={pid}").json()["is_stale"]
            is True
        )

        # Reset via none -> fresh manual derived without script, then toggle `None -> script_b`
        assert (
            client.put(
                f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
                json={"project_id": pid, "relationship_type": "none"},
            ).status_code
            == 200
        )
        manual_no_script = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": None,
                "is_manual": True,
            },
        )
        assert manual_no_script.status_code == 200, manual_no_script.text
        assert manual_no_script.json()["is_stale"] is False

        attach_script = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert attach_script.status_code == 200, attach_script.text
        assert attach_script.json()["is_stale"] is True

        # Re-derive back to fresh, then inject a second DERIVED_FROM parent edge to test multi-parent collapse
        assert (
            client.post(
                f"/api/datasets/{derived['id']}/re-derive?project_id={pid}",
                json={"project_id": pid},
            ).status_code
            == 200
        )
        with SessionFactory() as db:
            db.add(
                DatasetLineage(
                    parent_id=src_extra["id"],
                    child_id=derived["id"],
                    relationship="DERIVED_FROM",
                    script_id=script_b["id"],
                    script_revision_number=1,
                    script_code_sha256=sha_b_v1,
                )
            )
            db.commit()

        collapse_multiparent = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert collapse_multiparent.status_code == 200, collapse_multiparent.text
        assert collapse_multiparent.json()["is_stale"] is True

        assert (
            _snapshot_raw_disk_state(SessionFactory, [src["id"], src_extra["id"]])
            == raw_snap_before
        )

    def test_idempotent_reput_stays_fresh_and_edited_script_v2_reput_marks_stale_until_rederive(
        self,
        f22w_env,
    ):
        """
        Test 2 (Idempotent no-op re-PUT + same `SYN_SCRIPT_B` edited `v1 -> v2` then re-PUT):
        - When `SYN_SCRIPT_DERIVED` is fresh on `(SYN_SCRIPT_SOURCE, SYN_SCRIPT_B, v1)`, idempotent `PUT`
          with unchanged `(SYN_SCRIPT_SOURCE, SYN_SCRIPT_B)` keeps `is_stale == False`.
        - Edit `SYN_SCRIPT_B` code `v1 -> v2` (`AGE >= 65` -> 1 row), then `PUT` with
          `(SYN_SCRIPT_SOURCE, SYN_SCRIPT_B)` -> locks `v2` without executing `v2`, marking
          `SYN_SCRIPT_DERIVED.is_stale == True` (and downstream grandchild `is_stale == True`)
          until `POST /re-derive` executes `v2` (updating disk CSV to 1 row and clearing `is_stale == False`),
          after which idempotent `PUT` on `(SYN_SCRIPT_SOURCE, SYN_SCRIPT_B, v2)` also keeps `is_stale == False`.
        """
        client: TestClient = f22w_env["client"]
        SessionFactory = f22w_env["SessionFactory"]

        proj = _create_project(client, "SYN-F22W-R2-REV-REPUT")
        pid = proj["id"]

        src = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_SOURCE",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        derived = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_DERIVED",
            csv_text=SYN_AGE_SOURCE_CSV,
        )
        grandchild = _upload_syn_dataset(
            client,
            project_id=pid,
            name="SYN_SCRIPT_GRANDCHILD",
            csv_text=SYN_AGE_SOURCE_CSV,
        )

        script_b = _create_syn_script(
            client,
            project_id=pid,
            name="SYN_SCRIPT_B",
            display_name="SYN Filter AGE >= 60 (v1)",
            code=SYN_SCRIPT_AGE_60_V1,
        )
        script_gc = _create_syn_script(
            client,
            project_id=pid,
            name="SYN_SCRIPT_GC",
            display_name="SYN Grandchild Pass",
            code=SYN_SCRIPT_GRANDCHILD_IDENTITY,
        )
        sha_b_v1 = compute_code_sha256(SYN_SCRIPT_AGE_60_V1)
        sha_b_v2 = compute_code_sha256(SYN_SCRIPT_AGE_65_V2)

        # Bind & re-derive SYN_SCRIPT_DERIVED on (SYN_SCRIPT_SOURCE, SYN_SCRIPT_B, v1) -> 2 rows, fresh
        assert (
            client.put(
                f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "derived",
                    "source_dataset_id": src["id"],
                    "script_id": script_b["id"],
                },
            ).status_code
            == 200
        )
        r_v1 = client.post(
            f"/api/datasets/{derived['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert r_v1.status_code == 200, r_v1.text
        assert r_v1.json()["is_stale"] is False
        assert r_v1.json()["row_count"] == 2
        bytes_v1 = _read_dataset_primary_csv_bytes(SessionFactory, derived["id"])

        assert (
            client.put(
                f"/api/datasets/{grandchild['id']}/relationship?project_id={pid}",
                json={
                    "project_id": pid,
                    "relationship_type": "derived",
                    "source_dataset_id": derived["id"],
                    "script_id": script_gc["id"],
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/datasets/{grandchild['id']}/re-derive?project_id={pid}",
                json={"project_id": pid},
            ).json()["is_stale"]
            is False
        )

        # 1. Idempotent no-op re-PUT of identical (SYN_SCRIPT_SOURCE, SYN_SCRIPT_B, v1, sha_b_v1)
        noop_v1 = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert noop_v1.status_code == 200, noop_v1.text
        assert noop_v1.json()["is_stale"] is False
        assert noop_v1.json()["stale_reason"] is None
        assert (
            client.get(f"/api/datasets/{grandchild['id']}?project_id={pid}").json()["is_stale"]
            is False
        )

        # 2. Edit SYN_SCRIPT_B code v1 -> v2 (`AGE >= 65`), then re-PUT (SYN_SCRIPT_SOURCE, SYN_SCRIPT_B)
        edit_b = client.put(
            f"/api/scripts/{script_b['id']}?project_id={pid}",
            json={"code": SYN_SCRIPT_AGE_65_V2},
        )
        assert edit_b.status_code == 200, edit_b.text
        assert edit_b.json()["current_revision_number"] == 2
        assert edit_b.json()["code_sha256"] == sha_b_v2

        # Before re-PUT, existing edge is still locked to v1 (`sha_b_v1`)
        with SessionFactory() as db:
            pre_edge = (
                db.query(DatasetLineage)
                .filter(DatasetLineage.child_id == derived["id"])
                .one()
            )
            assert pre_edge.script_revision_number == 1
            assert pre_edge.script_code_sha256 == sha_b_v1

        reput_v2 = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert reput_v2.status_code == 200, reput_v2.text
        assert reput_v2.json()["is_stale"] is True
        assert "Transform script provenance changed" in (reput_v2.json()["stale_reason"] or "")
        assert "Re-derive" in (reput_v2.json()["stale_reason"] or "")
        assert reput_v2.json()["row_count"] == 2
        assert _read_dataset_primary_csv_bytes(SessionFactory, derived["id"]) == bytes_v1

        with SessionFactory() as db:
            v2_edge = (
                db.query(DatasetLineage)
                .filter(DatasetLineage.child_id == derived["id"])
                .one()
            )
            assert v2_edge.script_revision_number == 2
            assert v2_edge.script_code_sha256 == sha_b_v2

        assert (
            client.get(f"/api/datasets/{grandchild['id']}?project_id={pid}").json()["is_stale"]
            is True
        )

        # Calling PUT again while already stale (`was_stale == True`) MUST NOT clear staleness without re-derive!
        repeat_while_stale = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert repeat_while_stale.status_code == 200, repeat_while_stale.text
        assert repeat_while_stale.json()["is_stale"] is True

        # 3. POST /re-derive executes SYN_SCRIPT_B v2 (`AGE >= 65` -> 1 row: 71) and clears is_stale!
        rederive_v2 = client.post(
            f"/api/datasets/{derived['id']}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_v2.status_code == 200, rederive_v2.text
        assert rederive_v2.json()["is_stale"] is False
        assert rederive_v2.json()["stale_reason"] is None
        assert rederive_v2.json()["row_count"] == 1
        bytes_v2 = _read_dataset_primary_csv_bytes(SessionFactory, derived["id"])
        assert bytes_v2 != bytes_v1
        assert len(bytes_v2.decode("utf-8").strip().splitlines()) == 2  # header + 1 row

        # 4. Idempotent no-op re-PUT on fresh (SYN_SCRIPT_SOURCE, SYN_SCRIPT_B, v2, sha_b_v2) stays fresh!
        noop_v2 = client.put(
            f"/api/datasets/{derived['id']}/relationship?project_id={pid}",
            json={
                "project_id": pid,
                "relationship_type": "derived",
                "source_dataset_id": src["id"],
                "script_id": script_b["id"],
            },
        )
        assert noop_v2.status_code == 200, noop_v2.text
        assert noop_v2.json()["is_stale"] is False
        assert noop_v2.json()["stale_reason"] is None
