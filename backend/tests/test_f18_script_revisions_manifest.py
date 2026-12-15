"""
100% Synthetic Blackbox & Whitebox Test Suite for `PIS-F18` (`qitong/ICDE#18`):
- Content-addressed immutable `ScriptRevision` chain (`initial`, `edit`, `rollback`)
- Deterministic Myers line-level diff (`/api/scripts/{id}/revisions/diff`)
- Append-only rollback (`/api/scripts/{id}/revisions/{rev}/rollback`) preserving `v1..v_{max}`
- Permanent derived `DatasetLineage` script version & SHA-256 locking across `/execute`, `/derive`,
  MCP `icde_derive_dataset`, and `SYN-LINEAGE-DEMO`
- Type-level closed-set zero-free-text `manifest.json` export (`/api/projects/{id}/lineage-manifest`)
  with full-stream canary zero-leakage assertion (`#19` boundary)
- `#3` cross-project 404 isolation, `DeletionCoordinator` cascade cleanup, and `ICDE_TRIAL_MODE=1` 401 gate
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
from typing import Dict
import uuid

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.config as app_config
from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.mcp.tools import ICDEMCPTools
from app.models.base import Base
from app.models.dataset import Dataset, DatasetFile
from app.models.dataset_variable import DatasetVariable
from app.models.lineage import DatasetLineage
from app.models.script import Script, ScriptRevision, compute_code_sha256
from app.services.lineage_manifest_service import (
    LineageManifestDocument,
    compute_canonical_manifest_sha256,
)

SYN_RAW_CSV = """SUBJID,AGE,SEX,ARM,RANDFL,PPROTFL,SAFFL
SYN-SUBJ-0001,58,M,SYN-ARM-A,Y,N,Y
SYN-SUBJ-0002,64,F,SYN-ARM-B,Y,N,Y
SYN-SUBJ-0003,71,M,SYN-ARM-A,Y,Y,Y
SYN-SUBJ-0004,49,F,SYN-ARM-B,Y,N,Y
SYN-SUBJ-0005,53,M,SYN-ARM-A,N,N,N
"""

SYN_SCRIPT_V1 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    fas = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y")].copy()
    fas["POP_FLAG"] = "SYNTH_FAS_V1"
    return fas
"""

SYN_SCRIPT_V2 = """import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    fas = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y") & (df["AGE"] >= 50)].copy()
    fas["POP_FLAG"] = "SYNTH_FAS_V2"
    fas["AGE_BAND"] = "50_PLUS"
    return fas
"""


@pytest.fixture
def f18_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    upload_dir = tmp_path / "f18_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    import app.routers.datasets as datasets_router

    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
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
            "app": application,
            "client": client,
            "engine": engine,
            "SessionFactory": SessionFactory,
            "upload_dir": upload_dir,
        }

    application.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def _create_project(client: TestClient, name: str, description: str = "SYN study") -> Dict:
    resp = client.post("/api/projects", json={"name": name, "description": description})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _upload_raw_dataset(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    filename: str,
    csv_text: str,
) -> Dict:
    create_resp = client.post(
        "/api/datasets",
        json={
            "name": name,
            "project_id": project_id,
            "study_name": "SYN-F18-STUDY",
            "version_name": "v1.0",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ds = create_resp.json()

    up_resp = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files={"files": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert up_resp.status_code == 200, up_resp.text

    detail = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}")
    assert detail.status_code == 200, detail.text
    return detail.json()


class TestF18ScriptRevisionsAndLineageLock:
    """Acceptance Case 1: Multi-version Myers diff, append-only rollback & derived version lock."""

    def test_acceptance_1_diff_append_rollback_and_permanent_derived_version_lock(
        self,
        f18_env,
    ):
        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        proj = _create_project(client, "SYN-REPRO-F18")
        pid = proj["id"]

        raw_ds = _upload_raw_dataset(
            client,
            project_id=pid,
            name="SYN_DM_RAW",
            filename="SYN_DM_RAW.csv",
            csv_text=SYN_RAW_CSV,
        )
        raw_id = raw_ds["id"]

        with SessionFactory() as db:
            raw_file_row = (
                db.query(DatasetFile).filter(DatasetFile.dataset_id == raw_id).one()
            )
            raw_csv_path = Path(raw_file_row.file_path)

        assert stat.S_IMODE(os.lstat(raw_csv_path).st_mode) == 0o444
        raw_initial_sha256 = WorkspaceGuard.compute_sha256(raw_csv_path)

        # 1. Create transformation script v1
        v1_expected_sha = compute_code_sha256(SYN_SCRIPT_V1)
        sc_resp = client.post(
            "/api/scripts",
            json={
                "project_id": pid,
                "name": "syn_derive_fas",
                "display_name": "Derive Synthetic FAS",
                "description": "Synthetic FAS cohort derivation",
                "code": SYN_SCRIPT_V1,
            },
        )
        assert sc_resp.status_code == 201, sc_resp.text
        sc_v1 = sc_resp.json()
        script_id = sc_v1["id"]
        assert sc_v1["current_revision_number"] == 1
        assert sc_v1["code_sha256"] == v1_expected_sha

        # Execute v1 via POST /api/scripts/{id}/execute to derive SYNTH_FAS
        exec_resp = client.post(
            f"/api/scripts/{script_id}/execute?project_id={pid}",
            json={
                "source_dataset_id": raw_id,
                "output_name": "SYNTH_FAS",
                "project_id": pid,
            },
        )
        assert exec_resp.status_code == 201, exec_resp.text
        synth_fas = exec_resp.json()
        synth_fas_id = synth_fas["id"]
        assert synth_fas["row_count"] == 3

        # 2. Metadata-only update MUST NOT append a redundant code revision
        meta_only_resp = client.put(
            f"/api/scripts/{script_id}?project_id={pid}",
            json={"description": "Updated description without changing code"},
        )
        assert meta_only_resp.status_code == 200
        assert meta_only_resp.json()["current_revision_number"] == 1

        # Re-saving identical code MUST NOT append a redundant revision either
        same_code_resp = client.put(
            f"/api/scripts/{script_id}?project_id={pid}",
            json={"code": SYN_SCRIPT_V1},
        )
        assert same_code_resp.status_code == 200
        assert same_code_resp.json()["current_revision_number"] == 1

        # 3. Edit code and save as v2
        v2_expected_sha = compute_code_sha256(SYN_SCRIPT_V2)
        assert v2_expected_sha != v1_expected_sha
        edit_resp = client.put(
            f"/api/scripts/{script_id}?project_id={pid}",
            json={"code": SYN_SCRIPT_V2},
        )
        assert edit_resp.status_code == 200, edit_resp.text
        sc_v2 = edit_resp.json()
        assert sc_v2["current_revision_number"] == 2
        assert sc_v2["code_sha256"] == v2_expected_sha

        # 4. Compute Myers line-level diff v1 -> v2
        diff_resp = client.get(
            f"/api/scripts/{script_id}/revisions/diff"
            f"?project_id={pid}&from_revision=1&to_revision=2"
        )
        assert diff_resp.status_code == 200, diff_resp.text
        diff_body = diff_resp.json()
        assert diff_body["from_revision"] == 1
        assert diff_body["to_revision"] == 2
        assert diff_body["from_sha256"] == v1_expected_sha
        assert diff_body["to_sha256"] == v2_expected_sha
        assert diff_body["removed_lines"] == 2
        assert diff_body["added_lines"] == 3
        assert diff_body["unchanged_lines"] == 5

        deleted_contents = [
            line["content"].strip()
            for line in diff_body["lines"]
            if line["tag"] == "delete"
        ]
        inserted_contents = [
            line["content"].strip()
            for line in diff_body["lines"]
            if line["tag"] == "insert"
        ]
        assert any('SYNTH_FAS_V1' in item for item in deleted_contents)
        assert any('AGE_BAND' in item for item in inserted_contents)
        assert all(
            (line["old_line_no"] is not None and line["new_line_no"] is None)
            for line in diff_body["lines"]
            if line["tag"] == "delete"
        )
        assert all(
            (line["old_line_no"] is None and line["new_line_no"] is not None)
            for line in diff_body["lines"]
            if line["tag"] == "insert"
        )

        # 5. Append-only rollback to v1 -> creates v3 while keeping v1 and v2 immutable!
        rb_resp = client.post(
            f"/api/scripts/{script_id}/revisions/1/rollback?project_id={pid}"
        )
        assert rb_resp.status_code == 200, rb_resp.text
        rb_body = rb_resp.json()
        assert rb_body["revision_number"] == 3
        assert rb_body["change_kind"] == "rollback"
        assert rb_body["source_revision_number"] == 1
        assert rb_body["code_sha256"] == v1_expected_sha
        assert rb_body["script"]["current_revision_number"] == 3
        assert rb_body["script"]["code"] == SYN_SCRIPT_V1

        # Verify all 3 revisions exist in DESC order (v3, v2, v1) and v1 owns SYNTH_FAS lock
        revs_resp = client.get(f"/api/scripts/{script_id}/revisions?project_id={pid}")
        assert revs_resp.status_code == 200, revs_resp.text
        revs = revs_resp.json()
        assert [r["revision_number"] for r in revs] == [3, 2, 1]
        assert revs[0]["change_kind"] == "rollback"
        assert revs[0]["source_revision_number"] == 1
        assert revs[0]["code_sha256"] == v1_expected_sha
        assert revs[0]["is_current"] is True
        assert revs[0]["locked_datasets"] == []

        assert revs[1]["change_kind"] == "edit"
        assert revs[1]["code_sha256"] == v2_expected_sha
        assert revs[1]["is_current"] is False

        assert revs[2]["change_kind"] == "initial"
        assert revs[2]["code_sha256"] == v1_expected_sha
        assert [d["dataset_name"] for d in revs[2]["locked_datasets"]] == ["SYNTH_FAS"]

        # Verify individual revision detail endpoint
        v2_detail = client.get(f"/api/scripts/{script_id}/revisions/2?project_id={pid}")
        assert v2_detail.status_code == 200
        assert v2_detail.json()["code"] == SYN_SCRIPT_V2

        # 6. Verify SYNTH_FAS lineage graph & manifest.json STILL permanently lock v1!
        ds_lin_resp = client.get(
            f"/api/datasets/{synth_fas_id}/lineage?project_id={pid}"
        )
        assert ds_lin_resp.status_code == 200, ds_lin_resp.text
        derived_edges = [
            e
            for e in ds_lin_resp.json()["edges"]
            if e["target_id"] == synth_fas_id and e["relationship"] == "derived_from"
        ]
        assert len(derived_edges) == 1
        assert derived_edges[0]["script_revision_number"] == 1
        assert derived_edges[0]["script_code_sha256"] == v1_expected_sha

        manifest_resp = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
        assert manifest_resp.status_code == 200, manifest_resp.text
        assert f'filename="icde-lineage-manifest-{pid}.json"' in manifest_resp.headers.get(
            "content-disposition", ""
        )
        manifest = LineageManifestDocument.model_validate(manifest_resp.json())
        assert manifest.script_count == 1
        assert manifest.scripts[0].current_revision_number == 3
        assert manifest.scripts[0].total_revisions == 3
        assert [r.revision_number for r in manifest.scripts[0].revisions] == [1, 2, 3]
        assert manifest.lineage_edge_count == 1
        edge_manifest = manifest.lineage_edges[0]
        assert edge_manifest.is_locked_to_script_revision is True
        assert edge_manifest.locked_script_revision_number == 1
        assert edge_manifest.locked_script_code_sha256 == v1_expected_sha

        # 7. Verify RAW file remained 0o444 and byte-for-byte unchanged throughout
        assert stat.S_IMODE(os.lstat(raw_csv_path).st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(raw_csv_path) == raw_initial_sha256

    def test_mcp_derive_and_datasets_derive_routes_also_freeze_exact_revision(
        self,
        f18_env,
    ):
        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]
        upload_dir: Path = f18_env["upload_dir"]

        proj = _create_project(client, "SYN-MCP-LOCK")
        pid = proj["id"]
        raw_ds = _upload_raw_dataset(
            client,
            project_id=pid,
            name="SYN_RAW_BASE",
            filename="SYN_RAW_BASE.csv",
            csv_text=SYN_RAW_CSV,
        )

        with SessionFactory() as db:
            mcp = ICDEMCPTools(db, upload_dir=upload_dir, project_id=pid)
            saved_v1 = mcp.icde_save_script(
                name="syn_mcp_filter",
                display_name="SYN MCP Filter",
                description="MCP v1 filter",
                code=SYN_SCRIPT_V1,
            )
            script_id = saved_v1["script"]["id"]

            derived_v1 = mcp.icde_derive_dataset(
                source_dataset_id=raw_ds["id"],
                script_id=script_id,
                output_name="SYNTH_MCP_V1",
            )
            ds_v1_id = derived_v1["dataset"]["id"]

            # Update script via MCP to v2
            mcp.icde_save_script(
                script_id=script_id,
                name="syn_mcp_filter",
                display_name="SYN MCP Filter",
                description="MCP v2 filter",
                code=SYN_SCRIPT_V2,
            )

        # Derive a second dataset at v2 via `/api/datasets/{id}/derive`
        derive_v2_resp = client.post(
            f"/api/datasets/{raw_ds['id']}/derive?project_id={pid}",
            json={"script_id": script_id, "output_name": "SYNTH_API_V2"},
        )
        assert derive_v2_resp.status_code == 201, derive_v2_resp.text
        ds_v2_id = derive_v2_resp.json()["id"]

        manifest_resp = client.get(f"/api/projects/{pid}/lineage-manifest")
        assert manifest_resp.status_code == 200
        manifest = LineageManifestDocument.model_validate(manifest_resp.json())
        edges_by_target = {e.target_dataset_id: e for e in manifest.lineage_edges}

        assert edges_by_target[ds_v1_id].locked_script_revision_number == 1
        assert edges_by_target[ds_v1_id].locked_script_code_sha256 == compute_code_sha256(
            SYN_SCRIPT_V1
        )
        assert edges_by_target[ds_v2_id].locked_script_revision_number == 2
        assert edges_by_target[ds_v2_id].locked_script_code_sha256 == compute_code_sha256(
            SYN_SCRIPT_V2
        )


class TestF18ZeroFreeTextManifestCanaryGate:
    """Acceptance Case 2: Closed-set `manifest.json` zero canary literal leakage proof."""

    def test_acceptance_2_canary_injection_across_all_layers_produces_zero_leakage(
        self,
        f18_env,
    ):
        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        canary_subj = "CANARY_SUBJ_999"
        canary_host_prefix = "/" + "Users" + "/"
        canary_host_path = canary_host_prefix + "canary_path/secret_table.csv"
        canary_secret = "sk-canary-12345"

        # 1. Inject canaries into project name & description
        proj = _create_project(
            client,
            name=f"SYN-PROJ-{canary_subj}-{canary_secret}",
            description=f"Study at {canary_host_path} for {canary_subj} ({canary_secret})",
        )
        pid = proj["id"]

        # 2. Inject canaries into CSV data rows, dataset name, study_name, version_name, description
        canary_csv = (
            "SUBJID,AGE,RANDFL,PPROTFL,SECRET_NOTE,HOST_TRACE\n"
            f"{canary_subj},61,Y,N,{canary_secret},{canary_host_path}\n"
            f"SYN-SUBJ-0002,55,Y,N,{canary_secret},{canary_host_path}\n"
        )
        raw_ds = _upload_raw_dataset(
            client,
            project_id=pid,
            name=f"SYN_RAW_{canary_subj}_{canary_secret}",
            filename=f"{canary_subj}_canary_path.csv",
            csv_text=canary_csv,
        )
        raw_id = raw_ds["id"]

        # 3. Inject canaries into script name, display_name, description, code, and prompt (v1 & v2)
        canary_code_v1 = (
            "import pandas as pd\n\n"
            "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
            f'    # {canary_subj} {canary_host_path} {canary_secret}\n'
            "    out = df[df['RANDFL'] == 'Y'].copy()\n"
            "    return out\n"
        )
        canary_code_v2 = (
            "import pandas as pd\n\n"
            "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
            f'    """Canary v2: {canary_subj} | {canary_host_path} | {canary_secret}"""\n'
            "    return df.copy()\n"
        )
        sc_resp = client.post(
            "/api/scripts",
            json={
                "project_id": pid,
                "name": f"syn_canary_{canary_subj.lower()}",
                "display_name": f"Script {canary_subj} {canary_host_path}",
                "description": f"Desc {canary_subj} {canary_secret} {canary_host_path}",
                "code": canary_code_v1,
                "created_from_prompt": f"Prompt mentioning {canary_subj} {canary_secret} {canary_host_path}",
                "input_requirements": canary_host_path,
                "output_description": canary_secret,
            },
        )
        assert sc_resp.status_code == 201, sc_resp.text
        script_id = sc_resp.json()["id"]

        derive_resp = client.post(
            f"/api/scripts/{script_id}/execute?project_id={pid}",
            json={
                "source_dataset_id": raw_id,
                "output_name": f"SYNTH_DERIVED_{canary_subj}",
                "project_id": pid,
            },
        )
        assert derive_resp.status_code == 201, derive_resp.text

        # Append v2 with canary code as well
        assert (
            client.put(
                f"/api/scripts/{script_id}?project_id={pid}",
                json={"code": canary_code_v2},
            ).status_code
            == 200
        )

        # 4. Inject canaries into DatasetVariable codebook (sample_values, missing_codes, labels)
        #    AND inject a simulated unconfined host path row directly in SQLite
        with SessionFactory() as db:
            raw_file = db.query(DatasetFile).filter(DatasetFile.dataset_id == raw_id).one()
            raw_file.column_info = json.dumps(
                [
                    {
                        "name": "SUBJID",
                        "data_type": "text",
                        "non_null_count": 2,
                        "unique_count": 2,
                        "sample_values": [canary_subj, canary_host_path, canary_secret],
                    }
                ]
            )
            db.add(
                DatasetVariable(
                    id=str(uuid.uuid4()),
                    dataset_id=raw_id,
                    file_id=raw_file.id,
                    column_name="SUBJID",
                    column_order=0,
                    inferred_data_type="identifier",
                    effective_data_type="identifier",
                    label=f"Label {canary_subj}",
                    description=f"Notes {canary_host_path} {canary_secret}",
                    value_labels=json.dumps({canary_subj: canary_secret}),
                    missing_codes=json.dumps([canary_subj, canary_secret, canary_host_path]),
                )
            )
            unconfined_ds_id = str(uuid.uuid4())
            db.add(
                Dataset(
                    id=unconfined_ds_id,
                    name=f"SYN_HOST_PATH_{canary_subj}",
                    description=canary_host_path,
                    project_id=pid,
                    folder_path=canary_host_path,
                    file_count=1,
                    total_size=128,
                    row_count=2,
                    column_count=2,
                )
            )
            db.add(
                DatasetFile(
                    id=str(uuid.uuid4()),
                    dataset_id=unconfined_ds_id,
                    file_name=f"{canary_subj}.csv",
                    original_name=f"{canary_secret}.csv",
                    file_path=canary_host_path,
                    file_type="csv",
                    file_size=128,
                    row_count=2,
                    column_count=2,
                    parse_status="parsed",
                )
            )
            db.commit()

        # 5. Export manifest.json and assert 0 canary occurrences in raw bytes & headers
        export_resp = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
        assert export_resp.status_code == 200, export_resp.text

        raw_bytes = export_resp.content
        raw_text = raw_bytes.decode("utf-8")
        headers_blob = "\n".join(f"{k}: {v}" for k, v in export_resp.headers.items())

        forbidden_canaries = (
            canary_subj,
            "CANARY_SUBJ",
            "canary_path",
            canary_host_prefix,
            canary_secret,
            "sk-canary",
        )
        for token in forbidden_canaries:
            assert token.encode("utf-8") not in raw_bytes, f"Canary leaked in JSON body: {token}"
            assert token.lower() not in raw_text.lower(), f"Case-insensitive canary leak: {token}"
            assert token.lower() not in headers_blob.lower(), f"Canary leaked in headers: {token}"

        # 6. Validate strict extra='forbid' Pydantic schema & cryptographic self-hash
        parsed = json.loads(raw_text)
        validated = LineageManifestDocument.model_validate(parsed)
        assert validated.source_code_included is False
        assert validated.tabular_data_included is False
        assert validated.free_text_included is False
        assert validated.dataset_count == 3
        assert validated.script_count == 1
        assert validated.scripts[0].total_revisions == 2
        assert validated.scripts[0].revisions[0].code_sha256 == compute_code_sha256(canary_code_v1)
        assert validated.scripts[0].revisions[1].code_sha256 == compute_code_sha256(canary_code_v2)
        assert validated.lineage_edges[0].locked_script_revision_number == 1
        assert validated.lineage_edges[0].locked_script_code_sha256 == compute_code_sha256(
            canary_code_v1
        )

        # Verify self-hash matches canonical payload digest
        without_self_hash = {k: v for k, v in parsed.items() if k != "manifest_content_sha256"}
        assert (
            compute_canonical_manifest_sha256(without_self_hash)
            == validated.manifest_content_sha256
        )

        # Confirm closed-set schema actively rejects any injected free-text field
        with pytest.raises(ValidationError):
            LineageManifestDocument.model_validate({**parsed, "project_name": "SYN-FORBIDDEN"})


class TestF18IsolationCascadeAndAuthGates:
    """Security, cross-project 404 isolation, cascade deletion, TrialAuth 401 & SYN-LINEAGE-DEMO."""

    def test_cross_project_404_missing_rev_404_cascade_delete_and_trial_auth_401(
        self,
        f18_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        proj_a = _create_project(client, "SYN-ISO-A")
        proj_b = _create_project(client, "SYN-ISO-B")
        pid_a, pid_b = proj_a["id"], proj_b["id"]

        sc_a = client.post(
            "/api/scripts",
            json={
                "project_id": pid_a,
                "name": "syn_script_a",
                "display_name": "SYN Script A",
                "description": "Scoped to project A",
                "code": SYN_SCRIPT_V1,
            },
        ).json()
        sid_a = sc_a["id"]

        # Append v2 in project A
        assert (
            client.put(
                f"/api/scripts/{sid_a}?project_id={pid_a}",
                json={"code": SYN_SCRIPT_V2},
            ).status_code
            == 200
        )

        # 1. Cross-project access MUST return HTTP 404 across all new F18 endpoints
        assert (
            client.get(f"/api/scripts/{sid_a}/revisions?project_id={pid_b}").status_code
            == 404
        )
        assert (
            client.get(f"/api/scripts/{sid_a}/revisions/1?project_id={pid_b}").status_code
            == 404
        )
        assert (
            client.get(
                f"/api/scripts/{sid_a}/revisions/diff?project_id={pid_b}&from_revision=1&to_revision=2"
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/scripts/{sid_a}/revisions/1/rollback?project_id={pid_b}"
            ).status_code
            == 404
        )
        assert (
            client.get(f"/api/projects/{str(uuid.uuid4())}/lineage-manifest").status_code
            == 404
        )
        assert (
            client.get(
                f"/api/projects/{pid_a}/lineage-manifest?project_id={pid_b}"
            ).status_code
            == 404
        )

        # Missing project_id fails closed with HTTP 422
        assert client.get(f"/api/scripts/{sid_a}/revisions").status_code == 422

        # 2. Non-existent revision numbers return HTTP 404 SCRIPT_REVISION_NOT_FOUND
        for bad_url, method in (
            (f"/api/scripts/{sid_a}/revisions/99?project_id={pid_a}", "GET"),
            (f"/api/scripts/{sid_a}/revisions/0?project_id={pid_a}", "GET"),
            (
                f"/api/scripts/{sid_a}/revisions/diff?project_id={pid_a}&from_revision=1&to_revision=99",
                "GET",
            ),
            (f"/api/scripts/{sid_a}/revisions/99/rollback?project_id={pid_a}", "POST"),
        ):
            resp = client.request(method, bad_url)
            assert resp.status_code == 404, f"{method} {bad_url} -> {resp.status_code}"
            assert resp.json()["code"] == "SCRIPT_REVISION_NOT_FOUND"

        # 3. ICDE_TRIAL_MODE=1 unauthenticated requests return 401 with ZERO DB writes
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-trial-f18-token")

        assert client.get(f"/api/scripts/{sid_a}/revisions?project_id={pid_a}").status_code == 401
        assert (
            client.get(
                f"/api/scripts/{sid_a}/revisions/diff?project_id={pid_a}&from_revision=1&to_revision=2"
            ).status_code
            == 401
        )
        unauth_rb = client.post(
            f"/api/scripts/{sid_a}/revisions/1/rollback?project_id={pid_a}"
        )
        assert unauth_rb.status_code == 401
        assert client.get(f"/api/projects/{pid_a}/lineage-manifest").status_code == 401

        # Verify unauthenticated rollback performed ZERO writes (still 2 revisions, not 3!)
        auth_headers = {"Authorization": "Bearer syn-trial-f18-token"}
        authed_revs = client.get(
            f"/api/scripts/{sid_a}/revisions?project_id={pid_a}",
            headers=auth_headers,
        )
        assert authed_revs.status_code == 200
        assert len(authed_revs.json()) == 2

        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        # 4. Script deletion & Project DeletionCoordinator cascade leave ZERO orphan ScriptRevisions
        sc_b = client.post(
            "/api/scripts",
            json={
                "project_id": pid_b,
                "name": "syn_script_b",
                "display_name": "SYN Script B",
                "description": "Scoped to project B",
                "code": SYN_SCRIPT_V1,
            },
        ).json()
        sid_b = sc_b["id"]
        assert (
            client.delete(f"/api/scripts/{sid_b}?project_id={pid_b}").status_code == 204
        )
        with SessionFactory() as db:
            assert (
                db.query(ScriptRevision).filter(ScriptRevision.script_id == sid_b).count()
                == 0
            )
            assert (
                db.query(ScriptRevision).filter(ScriptRevision.script_id == sid_a).count()
                == 2
            )

        assert client.delete(f"/api/projects/{pid_a}").status_code == 204
        with SessionFactory() as db:
            assert db.query(ScriptRevision).count() == 0
            assert db.query(Script).count() == 0

    def test_legacy_sqlite_backfill_null_lineage_compat_syn_lineage_demo_and_uploads_clean(
        self,
        f18_env,
        tmp_path: Path,
    ):
        client: TestClient = f18_env["client"]

        # 1. Legacy pre-F18 SQLite file migration backfills v1 and tolerates NULL lineage lock cols
        legacy_db_path = tmp_path / "legacy_pre_f18.db"
        legacy_engine = create_engine(f"sqlite:///{legacy_db_path}")
        with legacy_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE projects ("
                    "id VARCHAR(36) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
                    "description TEXT, created_at DATETIME, updated_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE datasets ("
                    "id VARCHAR(36) PRIMARY KEY, name VARCHAR(255) NOT NULL, "
                    "description TEXT, type VARCHAR(20) NOT NULL, project_id VARCHAR(36), "
                    "study_name VARCHAR(255), version_name VARCHAR(100), "
                    "parent_dataset_id VARCHAR(36), source_dataset_id VARCHAR(36), "
                    "script_id VARCHAR(36), crf_version VARCHAR(50), crf_name VARCHAR(255), "
                    "patient_id_column VARCHAR(100), row_count INTEGER, column_count INTEGER, "
                    "diff_summary TEXT, is_stale BOOLEAN DEFAULT 0, stale_reason TEXT, "
                    "is_manual BOOLEAN DEFAULT 0, folder_path VARCHAR(512) NOT NULL DEFAULT '', "
                    "file_count INTEGER DEFAULT 0, total_size INTEGER DEFAULT 0, "
                    "created_at DATETIME, updated_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE scripts ("
                    "id VARCHAR(36) PRIMARY KEY, project_id VARCHAR(36), "
                    "name VARCHAR(100) NOT NULL, display_name VARCHAR(255) NOT NULL, "
                    "description TEXT NOT NULL, keywords TEXT, language VARCHAR(20), "
                    "code TEXT NOT NULL, input_requirements TEXT, output_description TEXT, "
                    "parameters_schema TEXT, returns_schema TEXT, functions TEXT, "
                    "use_cases TEXT, example_calls TEXT, created_by VARCHAR(50), "
                    "created_from_prompt TEXT, usage_count INTEGER DEFAULT 0, "
                    "last_used_at DATETIME, version INTEGER DEFAULT 1, "
                    "parent_script_id VARCHAR(36), created_at DATETIME, updated_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE dataset_lineage ("
                    "id VARCHAR(36) PRIMARY KEY, parent_id VARCHAR(36) NOT NULL, "
                    "child_id VARCHAR(36) NOT NULL, relationship VARCHAR(50) NOT NULL, "
                    "script_id VARCHAR(36), created_at DATETIME)"
                )
            )
            leg_pid = str(uuid.uuid4())
            leg_raw_id = str(uuid.uuid4())
            leg_der_id = str(uuid.uuid4())
            leg_sc_id = str(uuid.uuid4())
            conn.execute(
                text("INSERT INTO projects (id, name) VALUES (:id, 'SYN-LEGACY')"),
                {"id": leg_pid},
            )
            conn.execute(
                text(
                    "INSERT INTO scripts (id, project_id, name, display_name, description, code) "
                    "VALUES (:id, :pid, 'syn_leg', 'Legacy', 'Legacy desc', :code)"
                ),
                {"id": leg_sc_id, "pid": leg_pid, "code": SYN_SCRIPT_V1},
            )
            conn.execute(
                text(
                    "INSERT INTO datasets (id, name, type, project_id) "
                    "VALUES (:id, 'SYN_LEG_RAW', 'RAW', :pid)"
                ),
                {"id": leg_raw_id, "pid": leg_pid},
            )
            conn.execute(
                text(
                    "INSERT INTO datasets (id, name, type, project_id, source_dataset_id, script_id) "
                    "VALUES (:id, 'SYN_LEG_DER', 'DERIVED', :pid, :src, :sc)"
                ),
                {"id": leg_der_id, "pid": leg_pid, "src": leg_raw_id, "sc": leg_sc_id},
            )
            conn.execute(
                text(
                    "INSERT INTO dataset_lineage (id, parent_id, child_id, relationship, script_id) "
                    "VALUES (:id, :p, :c, 'DERIVED_FROM', :sc)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "p": leg_raw_id,
                    "c": leg_der_id,
                    "sc": leg_sc_id,
                },
            )

        # Running init_db twice must idempotently migrate & backfill v1 revision
        init_db(legacy_engine)
        init_db(legacy_engine)
        LegacySession = sessionmaker(bind=legacy_engine)
        with LegacySession() as leg_db:
            backfilled_revs = (
                leg_db.query(ScriptRevision)
                .filter(ScriptRevision.script_id == leg_sc_id)
                .all()
            )
            assert len(backfilled_revs) == 1
            assert backfilled_revs[0].revision_number == 1
            assert backfilled_revs[0].change_kind == "initial"
            assert backfilled_revs[0].code_sha256 == compute_code_sha256(SYN_SCRIPT_V1)

            from app.services.lineage_manifest_service import LineageManifestService

            leg_manifest = LineageManifestService.build_project_lineage_manifest(
                leg_db, project_id=leg_pid
            )
            assert leg_manifest is not None
            assert leg_manifest.lineage_edges[0].is_locked_to_script_revision is False
            assert leg_manifest.lineage_edges[0].locked_script_revision_number is None
        legacy_engine.dispose()

        # 2. Official SYN-LINEAGE-DEMO zero regression + manifest export verification
        seed_resp = client.post("/api/projects/seed-lineage-demo")
        assert seed_resp.status_code == 200, seed_resp.text
        demo_pid = seed_resp.json()["project_id"]

        reseed_resp = client.post("/api/projects/seed-lineage-demo")
        assert reseed_resp.status_code == 200
        assert reseed_resp.json()["status"] == "already_seeded"

        demo_manifest_resp = client.get(f"/api/projects/{demo_pid}/lineage-manifest")
        assert demo_manifest_resp.status_code == 200
        demo_manifest = LineageManifestDocument.model_validate(demo_manifest_resp.json())
        assert demo_manifest.dataset_count == 6
        assert demo_manifest.script_count == 3
        assert demo_manifest.lineage_edge_count == 5
        derived_locked = [
            e for e in demo_manifest.lineage_edges if e.relationship_type == "DERIVED_FROM"
        ]
        assert len(derived_locked) == 4
        assert all(
            e.is_locked_to_script_revision and e.locked_script_revision_number == 1
            for e in derived_locked
        )

        # 3. Repository backend/uploads/ hygiene gate: strictly only `.gitkeep`
        repo_uploads = Path(__file__).resolve().parent.parent / "uploads"
        if repo_uploads.exists():
            entries = sorted(p.name for p in repo_uploads.iterdir())
            assert entries == [".gitkeep"], f"Unexpected residue in backend/uploads: {entries}"


class TestF18CodexRound1Regressions:
    """Codex Round 1 independent review regressions (`P1-1`, `P1-2`, `P2-1`)."""

    def test_p1_1_non_uuid_syn_canary_primary_keys_map_to_opaque_uuidv5_in_body_and_headers(
        self,
        f18_env,
    ):
        import re
        from app.models.dataset import DatasetType
        from app.models.project import Project

        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]
        upload_dir: Path = f18_env["upload_dir"]

        uuid_re = re.compile(
            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
        )
        adv_proj_id = "SYN-CANARY_SUBJ_999"
        adv_raw_ds_id = "SYN-DS-CANARY_SUBJ_999"
        adv_der_ds_id = "SYN-DS-DERIVED_CANARY_999"
        adv_file_id = "SYN-FILE-CANARY_SUBJ_999"
        adv_script_id = "SYN-SECRET_CANARY_123"
        adv_lineage_id = "SYN-LIN-SECRET_CANARY_123"

        ds_folder = upload_dir / "syn_opaque_folder"
        ds_folder.mkdir(parents=True, exist_ok=True)
        csv_file = ds_folder / "syn_raw.csv"
        csv_file.write_text(SYN_RAW_CSV, encoding="utf-8")

        with SessionFactory() as db:
            db.add(
                Project(
                    id=adv_proj_id,
                    name="SYN-CANARY_SUBJ_999",
                    description="Adversarial SYN-* primary key canary test",
                )
            )
            db.flush()
            db.add(
                Script(
                    id=adv_script_id,
                    project_id=adv_proj_id,
                    name="syn_adv_script",
                    display_name="SYN Adv Script",
                    description="Desc",
                    code=SYN_SCRIPT_V1,
                )
            )
            db.add(
                Dataset(
                    id=adv_raw_ds_id,
                    name="SYN_RAW_CANARY",
                    type=DatasetType.RAW,
                    project_id=adv_proj_id,
                    folder_path=str(ds_folder),
                    file_count=1,
                    total_size=csv_file.stat().st_size,
                    row_count=5,
                    column_count=7,
                )
            )
            db.add(
                DatasetFile(
                    id=adv_file_id,
                    dataset_id=adv_raw_ds_id,
                    file_name="syn_raw.csv",
                    original_name="syn_raw.csv",
                    file_path=str(csv_file),
                    file_type="csv",
                    file_size=csv_file.stat().st_size,
                    row_count=5,
                    column_count=7,
                    parse_status="parsed",
                )
            )
            db.add(
                Dataset(
                    id=adv_der_ds_id,
                    name="SYN_DER_CANARY",
                    type=DatasetType.DERIVED,
                    project_id=adv_proj_id,
                    source_dataset_id=adv_raw_ds_id,
                    script_id=adv_script_id,
                    folder_path=str(ds_folder),
                    file_count=0,
                    total_size=0,
                    row_count=3,
                    column_count=8,
                )
            )
            db.flush()
            db.add(
                DatasetLineage(
                    id=adv_lineage_id,
                    parent_id=adv_raw_ds_id,
                    child_id=adv_der_ds_id,
                    relationship="DERIVED_FROM",
                    script_id=adv_script_id,
                )
            )
            db.commit()

        resp = client.get(f"/api/projects/{adv_proj_id}/lineage-manifest?download=1")
        assert resp.status_code == 200, resp.text
        raw_text = resp.content.decode("utf-8")
        headers_blob = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())

        for canary in ("CANARY_SUBJ_999", "SECRET_CANARY_123", "CANARY_999", "SYN-"):
            assert canary.lower() not in raw_text.lower(), f"Canary ID leaked in body: {canary}"
            assert (
                canary.lower() not in headers_blob.lower()
            ), f"Canary ID leaked in headers: {canary}"

        manifest = LineageManifestDocument.model_validate(resp.json())
        assert uuid_re.fullmatch(manifest.project_id)
        assert (
            f'filename="icde-lineage-manifest-{manifest.project_id}.json"'
            in resp.headers.get("content-disposition", "")
        )

        ds_uuid_set = {d.dataset_id for d in manifest.datasets}
        assert len(ds_uuid_set) == 2
        assert all(uuid_re.fullmatch(uid) for uid in ds_uuid_set)
        assert all(
            uuid_re.fullmatch(f.file_id) for d in manifest.datasets for f in d.files
        )

        sc_uuid_set = {s.script_id for s in manifest.scripts}
        assert len(sc_uuid_set) == 1
        assert all(uuid_re.fullmatch(uid) for uid in sc_uuid_set)
        assert all(
            uuid_re.fullmatch(r.revision_id)
            for s in manifest.scripts
            for r in s.revisions
        )

        assert len(manifest.lineage_edges) == 1
        edge = manifest.lineage_edges[0]
        assert uuid_re.fullmatch(edge.lineage_id)
        assert edge.source_dataset_id in ds_uuid_set
        assert edge.target_dataset_id in ds_uuid_set
        assert edge.source_dataset_id != edge.target_dataset_id
        assert edge.script_id in sc_uuid_set

        # Verify SYN-ONCO-2026 (`seed-synthetic-demo`) also exports HTTP 200 with intact UUIDv5 edges
        onco_seed = client.post("/api/projects/seed-synthetic-demo")
        assert onco_seed.status_code == 200, onco_seed.text
        onco_pid = onco_seed.json()["project"]["id"]

        onco_exp = client.get(f"/api/projects/{onco_pid}/lineage-manifest?download=1")
        assert onco_exp.status_code == 200, onco_exp.text
        onco_manifest = LineageManifestDocument.model_validate(onco_exp.json())
        onco_ds_ids = {d.dataset_id for d in onco_manifest.datasets}
        onco_sc_ids = {s.script_id for s in onco_manifest.scripts}
        assert len(onco_manifest.lineage_edges) >= 2
        for e in onco_manifest.lineage_edges:
            assert e.source_dataset_id in onco_ds_ids
            assert e.target_dataset_id in onco_ds_ids
            if e.script_id is not None:
                assert e.script_id in onco_sc_ids

    def test_p1_2_demo_seeder_code_repair_and_direct_orm_drift_append_immutable_revisions(
        self,
        f18_env,
    ):
        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        # 1. Seed SYN-ONCO-2026 (v1)
        seed1 = client.post("/api/projects/seed-synthetic-demo")
        assert seed1.status_code == 200, seed1.text
        pid = seed1.json()["project"]["id"]

        scripts_resp = client.get(f"/api/scripts?project_id={pid}")
        assert scripts_resp.status_code == 200
        fas_script = next(
            s for s in scripts_resp.json() if s["name"] == "syn_fas_population_filter"
        )
        script_id = fas_script["id"]
        canonical_v1_code = fas_script["code"]
        canonical_v1_sha = compute_code_sha256(canonical_v1_code)
        assert fas_script["current_revision_number"] == 1
        assert fas_script["code_sha256"] == canonical_v1_sha

        # 2. Edit via PUT /api/scripts/{id} -> creates v2 with # SYN_EDIT_CANARY
        edited_v2_code = canonical_v1_code + "\n# SYN_EDIT_CANARY\n"
        edited_v2_sha = compute_code_sha256(edited_v2_code)
        put_resp = client.put(
            f"/api/scripts/{script_id}?project_id={pid}",
            json={"code": edited_v2_code},
        )
        assert put_resp.status_code == 200, put_resp.text
        assert put_resp.json()["current_revision_number"] == 2
        assert put_resp.json()["code_sha256"] == edited_v2_sha

        # 3. Re-run SYN-ONCO-2026 demo seeder -> repairs canonical code by APPENDING v3 (keeping v1 & v2!)
        seed2 = client.post("/api/projects/seed-synthetic-demo")
        assert seed2.status_code == 200, seed2.text
        assert seed2.json()["status"] == "seeded"

        repaired_sc = client.get(f"/api/scripts/{script_id}?project_id={pid}").json()
        assert repaired_sc["current_revision_number"] == 3
        assert repaired_sc["code"] == canonical_v1_code
        assert repaired_sc["code_sha256"] == canonical_v1_sha

        revs = client.get(f"/api/scripts/{script_id}/revisions?project_id={pid}").json()
        assert [r["revision_number"] for r in revs] == [3, 2, 1]
        assert revs[0]["code_sha256"] == canonical_v1_sha
        assert revs[0]["change_kind"] == "edit"
        assert revs[0]["is_current"] is True
        assert revs[1]["code_sha256"] == edited_v2_sha
        assert revs[2]["code_sha256"] == canonical_v1_sha

        # 4. Defense-in-depth: direct out-of-band ORM mutation of `Script.code` also appends v4!
        direct_v4_code = canonical_v1_code + "\n# SYN_DIRECT_ORM_DRIFT\n"
        direct_v4_sha = compute_code_sha256(direct_v4_code)
        with SessionFactory() as db:
            orm_sc = db.query(Script).filter(Script.id == script_id).one()
            orm_sc.code = direct_v4_code
            db.commit()

        after_orm_sc = client.get(f"/api/scripts/{script_id}?project_id={pid}").json()
        assert after_orm_sc["current_revision_number"] == 4
        assert after_orm_sc["code_sha256"] == direct_v4_sha
        revs_after_orm = client.get(
            f"/api/scripts/{script_id}/revisions?project_id={pid}"
        ).json()
        assert [r["revision_number"] for r in revs_after_orm] == [4, 3, 2, 1]
        assert revs_after_orm[0]["code_sha256"] == direct_v4_sha

    def test_p2_1_eof_trailing_newline_and_crlf_line_ending_diffs_report_nonzero_changes(
        self,
        f18_env,
    ):
        client: TestClient = f18_env["client"]
        proj = _create_project(client, "SYN-EOF-DIFF")
        pid = proj["id"]

        # v1 has trailing LF ("x = 1\n"); v2 omits trailing EOF newline ("x = 1")
        sc = client.post(
            "/api/scripts",
            json={
                "project_id": pid,
                "name": "syn_eof_script",
                "display_name": "SYN EOF Script",
                "description": "EOF newline diff test",
                "code": "x = 1\n",
            },
        ).json()
        sid = sc["id"]

        put_v2 = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={"code": "x = 1"},
        )
        assert put_v2.status_code == 200
        assert put_v2.json()["current_revision_number"] == 2

        diff_eof = client.get(
            f"/api/scripts/{sid}/revisions/diff?project_id={pid}&from_revision=1&to_revision=2"
        )
        assert diff_eof.status_code == 200, diff_eof.text
        d_body = diff_eof.json()
        assert d_body["from_sha256"] != d_body["to_sha256"]
        assert d_body["eof_newline_changed"] is True
        assert d_body["removed_lines"] == 1
        assert d_body["added_lines"] == 1
        assert d_body["added_lines"] + d_body["removed_lines"] > 0
        assert [ln["line_ending"] for ln in d_body["lines"]] == ["lf", "none"]

        # v3 switches line ending to CRLF ("x = 1\r\n") -> diff v1 ("x = 1\n") vs v3 ("x = 1\r\n")
        put_v3 = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={"code": "x = 1\r\n"},
        )
        assert put_v3.status_code == 200
        assert put_v3.json()["current_revision_number"] == 3

        diff_crlf = client.get(
            f"/api/scripts/{sid}/revisions/diff?project_id={pid}&from_revision=1&to_revision=3"
        ).json()
        assert diff_crlf["from_sha256"] != diff_crlf["to_sha256"]
        assert diff_crlf["added_lines"] + diff_crlf["removed_lines"] > 0
        assert [ln["line_ending"] for ln in diff_crlf["lines"]] == ["lf", "crlf"]

    def test_r2_p2_1_whitespace_and_case_variant_primary_keys_remain_distinct_with_zero_self_loops(
        self,
        f18_env,
    ):
        import re
        from app.models.dataset import DatasetType

        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        uuid_re = re.compile(
            r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
        )
        proj = _create_project(client, "SYN-COLLISION-PROOF")
        pid = proj["id"]

        parent_syn_id = "SYN-DS-COLLISION"
        child_syn_trailing_space_id = "SYN-DS-COLLISION "
        upper_uuid_id = "550E8400-E29B-41D4-A716-446655440000"
        lower_uuid_id = "550e8400-e29b-41d4-a716-446655440000"

        with SessionFactory() as db:
            for ds_id, ds_name, ds_type in (
                (parent_syn_id, "SYN_COLLISION_PARENT", DatasetType.RAW),
                (child_syn_trailing_space_id, "SYN_COLLISION_CHILD", DatasetType.DERIVED),
                (upper_uuid_id, "SYN_UPPER_UUID", DatasetType.RAW),
                (lower_uuid_id, "SYN_LOWER_UUID", DatasetType.DERIVED),
            ):
                db.add(
                    Dataset(
                        id=ds_id,
                        name=ds_name,
                        type=ds_type,
                        project_id=pid,
                        row_count=5,
                        column_count=3,
                    )
                )
            db.flush()
            db.add(
                DatasetLineage(
                    id="SYN-EDGE-COLLISION",
                    parent_id=parent_syn_id,
                    child_id=child_syn_trailing_space_id,
                    relationship="DERIVED_FROM",
                )
            )
            db.add(
                DatasetLineage(
                    id="SYN-EDGE-COLLISION ",
                    parent_id=upper_uuid_id,
                    child_id=lower_uuid_id,
                    relationship="VERSION_OF",
                )
            )
            db.commit()

        resp = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
        assert resp.status_code == 200, resp.text
        raw_text = resp.content.decode("utf-8")
        assert "SYN-" not in raw_text
        assert "COLLISION" not in raw_text.upper()

        manifest = LineageManifestDocument.model_validate(resp.json())
        assert manifest.dataset_count == 4
        exported_ds_ids = [d.dataset_id for d in manifest.datasets]
        assert len(set(exported_ds_ids)) == 4
        assert all(uuid_re.fullmatch(uid) for uid in exported_ds_ids)
        assert lower_uuid_id in exported_ds_ids

        assert manifest.lineage_edge_count == 2
        exported_edge_ids = [e.lineage_id for e in manifest.lineage_edges]
        assert len(set(exported_edge_ids)) == 2
        for edge in manifest.lineage_edges:
            assert edge.source_dataset_id in exported_ds_ids
            assert edge.target_dataset_id in exported_ds_ids
            assert edge.source_dataset_id != edge.target_dataset_id

    def test_r3_p1_1_cold_start_fresh_subprocesses_import_all_tiers_cleanly_and_sync_orm(
        self,
    ):
        import subprocess
        import sys

        backend_root = Path(__file__).resolve().parent.parent
        env = {
            **os.environ,
            "DATABASE_URL": "sqlite:///:memory:",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

        for entrypoint_stmt in (
            "from app.main import app; assert app is not None",
            "import app.services",
            "import app.schemas",
            "import app.models",
        ):
            proc = subprocess.run(
                [sys.executable, "-c", entrypoint_stmt],
                cwd=str(backend_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert proc.returncode == 0, (
                f"Cold-start failed for `{entrypoint_stmt}`:\n"
                f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
            )
            assert "Traceback" not in proc.stderr
            assert "ImportError" not in proc.stderr

        # Also verify in a fresh subprocess starting from `from app.main import app` that
        # direct ORM Script creation & mutation keep ScriptRevision rows 100% synced
        orm_sync_probe = """
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.main import app
from app.database import init_db
from app.models.project import Project
from app.models.script import Script, ScriptRevision

engine = create_engine("sqlite:///:memory:")
init_db(engine)
Session = sessionmaker(bind=engine)
with Session() as db:
    p = Project(id="syn-subproc-proj", name="SYN-SUBPROC")
    db.add(p)
    db.flush()
    sc = Script(
        project_id=p.id,
        name="syn_subproc_sc",
        display_name="SYN Subproc",
        description="Cold-start ORM sync check",
        code="def transform(df):\\n    return df\\n",
    )
    db.add(sc)
    db.commit()
    assert sc.current_revision_number == 1
    assert db.query(ScriptRevision).filter(ScriptRevision.script_id == sc.id).count() == 1

    sc.code = "def transform(df):\\n    return df.copy()\\n"
    db.commit()
    assert sc.current_revision_number == 2
    assert db.query(ScriptRevision).filter(ScriptRevision.script_id == sc.id).count() == 2
"""
        orm_proc = subprocess.run(
            [sys.executable, "-c", orm_sync_probe],
            cwd=str(backend_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert orm_proc.returncode == 0, (
            f"Fresh subprocess ORM sync probe failed:\n"
            f"STDOUT: {orm_proc.stdout}\nSTDERR: {orm_proc.stderr}"
        )

    def test_r3_p2_1_disjoint_uuidv4_passthrough_vs_uuidv5_hash_image_prevents_alias_collision(
        self,
        f18_env,
    ):
        from app.models.dataset import DatasetType
        from app.services.lineage_manifest_service import _to_opaque_manifest_uuid

        client: TestClient = f18_env["client"]
        SessionFactory = f18_env["SessionFactory"]

        proj = _create_project(client, "SYN-R3-DISJOINT")
        pid = proj["id"]

        raw_parent = "SYN-DS-COLLISION"
        # Dataset B intentionally uses the exact UUIDv5 image of Dataset A (`version == 5`)!
        raw_child_u5_alias = _to_opaque_manifest_uuid("dataset", raw_parent)
        assert uuid.UUID(raw_child_u5_alias).version == 5

        with SessionFactory() as db:
            db.add(
                Dataset(
                    id=raw_parent,
                    name="SYN_PARENT_A",
                    type=DatasetType.RAW,
                    project_id=pid,
                    row_count=5,
                    column_count=3,
                )
            )
            db.add(
                Dataset(
                    id=raw_child_u5_alias,
                    name="SYN_CHILD_B_U5_ALIAS",
                    type=DatasetType.DERIVED,
                    project_id=pid,
                    source_dataset_id=raw_parent,
                    row_count=4,
                    column_count=3,
                )
            )
            db.flush()
            db.add(
                DatasetLineage(
                    id=str(uuid.uuid4()),
                    parent_id=raw_parent,
                    child_id=raw_child_u5_alias,
                    relationship="DERIVED_FROM",
                )
            )
            db.commit()

        resp = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
        assert resp.status_code == 200, resp.text
        manifest = LineageManifestDocument.model_validate(resp.json())
        assert manifest.dataset_count == 2
        exported_ds_ids = [d.dataset_id for d in manifest.datasets]
        assert len(set(exported_ds_ids)) == 2

        assert manifest.lineage_edge_count == 1
        edge = manifest.lineage_edges[0]
        assert edge.source_dataset_id in exported_ds_ids
        assert edge.target_dataset_id in exported_ds_ids
        assert edge.source_dataset_id != edge.target_dataset_id


def test_four_feature_coexistence_rederive_manifest_and_fk_project_deletion(f18_env):
    """
    4-Feature (#29 PIS-F05 × #30 PIS-F06 × #31 PIS-F14 × #32 PIS-F18) Cross-Integration Gate:
    1. #29 × #32: Upload RAW V1, derive D1 with script v1 (locks v1), edit script -> v2, upload
       RAW V2 (marks D1 stale), re-derive D1 -> fresh & locked to v2, rollback script -> v3 and
       re-derive D1 in-place on RAW V2 -> locked to v3.
    2. #30 × #32: Create CohortDraft with partial clinical date, adjudicate via
       CohortDateAdjudication, and confirm cohort dataset C1 -> cohort script gets v1
       ScriptRevision and C1 lineage locks v1.
    3. #31: Persist Conversation, ChatMessage, HarnessApprovalRecord, ChatTurnAudit, and
       ChatTurnEvent with synthetic secret canary (verified scrubbed).
    4. #32: Export `/api/projects/{id}/lineage-manifest?download=1` -> HTTP 200, valid
       manifest_content_sha256, all 4 datasets (RAW V1, RAW V2, D1, C1) & 2 scripts exported
       with opaque UUIDs, and 0 `SYN-CANARY` / `SYN-` hits in body or Content-Disposition.
    5. Strict `PRAGMA foreign_keys = ON` `DELETE /api/projects/{id}` -> HTTP 204, 0 remaining
       rows across all 15 SQLite tables, and 0 leftover upload directories.
    """
    import re
    from sqlalchemy import event as sa_event
    from app.harness.approval_store import ApprovalStore
    from app.models.chat import ChatMessage, Conversation
    from app.services.chat_audit_service import ChatAuditService

    client: TestClient = f18_env["client"]
    engine = f18_env["engine"]
    SessionFactory = f18_env["SessionFactory"]
    upload_dir: Path = f18_env["upload_dir"]

    uuid_re = re.compile(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    )

    proj = _create_project(
        client,
        name="SYN-CANARY-4FEAT-PROJ",
        description="SYN-CANARY-4FEAT cross-feature integration study",
    )
    pid = proj["id"]

    # --- 1. #29 (Version Diff & Stale Re-derive) × #32 (ScriptRevision & Lineage Lock) ---
    raw_v1_csv = (
        "SUBJID,AGE,SEX,ARM,RANDFL,PPROTFL,SAFFL,RANDDT\n"
        "SYN-SUBJ-0001,58,M,SYN-ARM-A,Y,N,Y,2025-03-10\n"
        "SYN-SUBJ-0002,64,F,SYN-ARM-B,Y,N,Y,2025-06\n"
        "SYN-SUBJ-0003,71,M,SYN-ARM-A,Y,Y,Y,2025-04-12\n"
        "SYN-SUBJ-0004,49,F,SYN-ARM-B,Y,N,Y,2025-05-01\n"
        "SYN-SUBJ-0005,53,M,SYN-ARM-A,N,N,N,2024-11-20\n"
    )
    raw_v1 = _upload_raw_dataset(
        client,
        project_id=pid,
        name="SYN-CANARY-RAW-V1",
        filename="SYN-CANARY-RAW-V1.csv",
        csv_text=raw_v1_csv,
    )
    raw_v1_id = raw_v1["id"]

    # Materialize #17 DatasetVariable rows for RAW V1
    vars_v1_resp = client.get(f"/api/datasets/{raw_v1_id}/variables?project_id={pid}")
    assert vars_v1_resp.status_code == 200, vars_v1_resp.text

    sc_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid,
            "name": "syn_canary_fas_transform",
            "display_name": "SYN-CANARY FAS Transform",
            "description": "SYN-CANARY transform script",
            "code": SYN_SCRIPT_V1,
        },
    )
    assert sc_resp.status_code == 201, sc_resp.text
    script_id = sc_resp.json()["id"]
    v1_sha = compute_code_sha256(SYN_SCRIPT_V1)
    v2_sha = compute_code_sha256(SYN_SCRIPT_V2)

    d1_resp = client.post(
        f"/api/datasets/{raw_v1_id}/derive?project_id={pid}",
        json={"script_id": script_id, "output_name": "SYN-CANARY-DERIVED-D1"},
    )
    assert d1_resp.status_code == 201, d1_resp.text
    d1_id = d1_resp.json()["id"]
    assert d1_resp.json()["row_count"] == 3  # 0001 (58), 0002 (64), 0004 (49)

    with SessionFactory() as db:
        d1_edge_v1 = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == d1_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .one()
        )
        assert d1_edge_v1.parent_id == raw_v1_id
        assert d1_edge_v1.script_revision_number == 1
        assert d1_edge_v1.script_code_sha256 == v1_sha

    # Edit script to v2 (AGE >= 50)
    put_v2 = client.put(
        f"/api/scripts/{script_id}?project_id={pid}",
        json={"code": SYN_SCRIPT_V2},
    )
    assert put_v2.status_code == 200, put_v2.text
    assert put_v2.json()["current_revision_number"] == 2
    assert put_v2.json()["code_sha256"] == v2_sha

    # Upload RAW V2 linked to RAW V1 -> marks D1 stale via #29
    raw_v2_csv = (
        raw_v1_csv
        + "SYN-SUBJ-0006,61,F,SYN-ARM-B,Y,N,Y,2025-07-19\n"
    )
    create_v2_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN-CANARY-RAW-V2",
            "project_id": pid,
            "parent_dataset_id": raw_v1_id,
            "study_name": "SYN-F18-STUDY",
            "version_name": "v2.0",
        },
    )
    assert create_v2_resp.status_code == 201, create_v2_resp.text
    raw_v2_id = create_v2_resp.json()["id"]

    up_v2_resp = client.post(
        f"/api/datasets/{raw_v2_id}/files?project_id={pid}",
        files={
            "files": (
                "SYN-CANARY-RAW-V2.csv",
                io.BytesIO(raw_v2_csv.encode("utf-8")),
                "text/csv",
            )
        },
    )
    assert up_v2_resp.status_code == 200, up_v2_resp.text

    # Link relationship to trigger stale propagation on D1 & verify #29 version diff
    rel_resp = client.put(
        f"/api/datasets/{raw_v2_id}/relationship?project_id={pid}",
        json={
            "relationship_type": "version",
            "parent_dataset_id": raw_v1_id,
            "version_name": "v2.0",
        },
    )
    assert rel_resp.status_code == 200, rel_resp.text

    diff_resp = client.get(f"/api/datasets/{raw_v2_id}/diff?project_id={pid}")
    assert diff_resp.status_code == 200, diff_resp.text
    assert diff_resp.json()["added_subjects"] == 1

    d1_stale = client.get(f"/api/datasets/{d1_id}?project_id={pid}").json()
    assert d1_stale["is_stale"] is True
    assert d1_stale["stale_reason"]

    # Trigger #29 re-derive on D1 -> switches parent RAW V1 -> RAW V2 and locks script v2!
    rederive_resp = client.post(
        f"/api/datasets/{d1_id}/re-derive?project_id={pid}",
        json={"project_id": pid, "cascade_upstream": False},
    )
    assert rederive_resp.status_code == 200, rederive_resp.text
    d1_fresh = rederive_resp.json()
    assert d1_fresh["is_stale"] is False
    assert d1_fresh["stale_reason"] is None
    assert d1_fresh["source_dataset_id"] == raw_v2_id
    # Under RAW V2 + script v2 (AGE >= 50): 0001 (58), 0002 (64), 0006 (61) -> 3 rows (0004 AGE=49 excluded)
    assert d1_fresh["row_count"] == 3

    with SessionFactory() as db:
        d1_edge_v2 = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == d1_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .one()
        )
        assert d1_edge_v2.parent_id == raw_v2_id
        assert d1_edge_v2.script_revision_number == 2
        assert d1_edge_v2.script_code_sha256 == v2_sha

    # Also test same-parent in-place re-derive after append-only rollback v2 -> v3 (from v1)
    rb_v3 = client.post(
        f"/api/scripts/{script_id}/revisions/1/rollback?project_id={pid}"
    )
    assert rb_v3.status_code == 200, rb_v3.text
    assert rb_v3.json()["revision_number"] == 3

    rederive_v3_resp = client.post(
        f"/api/datasets/{d1_id}/re-derive?project_id={pid}",
        json={"project_id": pid, "cascade_upstream": False},
    )
    assert rederive_v3_resp.status_code == 200, rederive_v3_resp.text
    # Under RAW V2 + script v3 (restored v1 logic): 0001, 0002, 0004, 0006 -> 4 rows
    assert rederive_v3_resp.json()["row_count"] == 4

    with SessionFactory() as db:
        d1_edge_v3 = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == d1_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .one()
        )
        assert d1_edge_v3.parent_id == raw_v2_id
        assert d1_edge_v3.script_revision_number == 3
        assert d1_edge_v3.script_code_sha256 == v1_sha

    # --- 2. #30 (CohortDraft + CohortDateAdjudication + Confirm Cohort) × #32 ---
    patch_vars = client.patch(
        f"/api/datasets/{raw_v2_id}/variables?project_id={pid}",
        json={
            "variables": [
                {
                    "column_name": "RANDFL",
                    "effective_data_type": "categorical",
                    "label": "SYN Randomized Flag",
                },
                {
                    "column_name": "PPROTFL",
                    "effective_data_type": "categorical",
                    "label": "SYN Per-Protocol Deviation Flag",
                },
                {
                    "column_name": "RANDDT",
                    "effective_data_type": "date",
                    "label": "SYN Randomization Date",
                },
            ]
        },
    )
    assert patch_vars.status_code == 200, patch_vars.text

    draft_resp = client.post(
        f"/api/datasets/{raw_v2_id}/cohorts/drafts?project_id={pid}",
        json={
            "project_id": pid,
            "name": "SYN-CANARY-COHORT-DRAFT",
            "description": "SYN-CANARY CONSORT draft with partial date",
            "subject_key": "SUBJID",
            "criteria": [
                {
                    "criterion_type": "inclusion",
                    "label": "Randomized subjects",
                    "column_name": "RANDFL",
                    "operator": "eq",
                    "value": "Y",
                },
                {
                    "criterion_type": "inclusion",
                    "label": "Randomized in or after 2025",
                    "column_name": "RANDDT",
                    "operator": "gte",
                    "value": "2025-01-01",
                },
                {
                    "criterion_type": "exclusion",
                    "label": "Major protocol deviation",
                    "column_name": "PPROTFL",
                    "operator": "eq",
                    "value": "Y",
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_body = draft_resp.json()
    draft_id = draft_body["id"]
    assert draft_body["consort"]["total_pending_adjudication_count"] == 1
    date_step_id = draft_body["consort"]["steps"][1]["step_id"]

    adj_resp = client.put(
        f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
        json={
            "project_id": pid,
            "items": [
                {
                    "step_id": date_step_id,
                    "subject_id": "SYN-SUBJ-0002",
                    "raw_date_value": "2025-06",
                    "column_name": "RANDDT",
                    "decision": "pass_step",
                    "note": "SYN-CANARY partial date confirmed within 2025 window",
                }
            ],
        },
    )
    assert adj_resp.status_code == 200, adj_resp.text
    assert adj_resp.json()["consort"]["total_pending_adjudication_count"] == 0

    confirm_resp = client.post(
        f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}",
        json={
            "project_id": pid,
            "output_dataset_name": "SYN-CANARY-COHORT-C1",
            "script_name": "syn_canary_cohort_c1",
            "script_display_name": "SYN-CANARY Cohort C1",
            "description": "SYN-CANARY confirmed CONSORT cohort",
        },
    )
    assert confirm_resp.status_code == 201, confirm_resp.text
    confirm_body = confirm_resp.json()
    c1_id = confirm_body["derived_dataset"]["id"]
    cohort_script_id = confirm_body["script"]["id"]
    assert confirm_body["derived_dataset"]["row_count"] == 4

    cohort_revs_resp = client.get(
        f"/api/scripts/{cohort_script_id}/revisions?project_id={pid}"
    )
    assert cohort_revs_resp.status_code == 200, cohort_revs_resp.text
    cohort_revs = cohort_revs_resp.json()
    assert len(cohort_revs) == 1
    assert cohort_revs[0]["revision_number"] == 1
    assert cohort_revs[0]["change_kind"] == "initial"

    # --- 3. #31 (Chat Conversation + Secret Canary + Tool Call + Approval + Audit/Event) ---
    syn_secret_canary = "sk-SYN-CANARY-SECRET-KEY-9876543210ABCDEF9876543210"
    with SessionFactory() as db:
        conv = Conversation(
            id=str(uuid.uuid4()),
            project_id=pid,
            title="SYN-CANARY-4FEAT Audit Session",
        )
        db.add(conv)
        db.flush()

        user_msg = ChatMessage(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            role="user",
            content="Inspect SYN-CANARY-RAW-V2 and confirm clinical cohort.",
            status="success",
        )
        asst_msg = ChatMessage(
            id=str(uuid.uuid4()),
            conversation_id=conv.id,
            role="assistant",
            content="Completed cohort inspection and recorded PI approval.",
            provider="openai",
            model="gpt-4o-mini",
            tokens_used=128,
            status="success",
            execution_mode="opencode_harness",
        )
        db.add_all([user_msg, asst_msg])
        db.commit()

        approval_store = ApprovalStore(db)
        checkpoint = approval_store.create(
            action="confirm_cohort_criteria",
            title="SYN-CANARY Confirm CONSORT Criteria",
            summary=f"Verify SYN-CANARY cohort token api_key={syn_secret_canary}",
            options=["Approve", "Reject"],
            project_id=pid,
            conversation_id=conv.id,
        )

        audit_svc = ChatAuditService(db)
        turn_audit = audit_svc.start_turn(
            project_id=pid,
            conversation_id=conv.id,
            user_message_id=user_msg.id,
            assistant_message_id=asst_msg.id,
            model_name="gpt-4o-mini",
            execution_mode="opencode_harness",
        )
        audit_svc.record_tool_call_event(
            turn_audit,
            call_id="call_syn_4feat_1",
            tool_name="icde_inspect_dataset",
            raw_status="completed",
            arguments={"dataset_id": raw_v2_id, "api_key": syn_secret_canary},
            output={"dataset": {"id": raw_v2_id}, "note": f"Bearer {syn_secret_canary}"},
            duration_ms=42,
        )
        audit_svc.record_approval_event(
            turn_audit,
            approval_id=checkpoint.approval_id,
            action=checkpoint.action,
            title=checkpoint.title,
            summary=checkpoint.summary,
            options=checkpoint.options,
            status="pending",
        )
        resolved_cp = approval_store.resolve(
            checkpoint.approval_id,
            decision="approved",
            selected_option="Approve",
            comment=f"Approved by synthetic PI (token={syn_secret_canary})",
            project_id=pid,
        )
        audit_svc.resolve_approval_event(resolved_cp)
        conv_id = conv.id

    audit_resp = client.get(
        f"/api/chat/conversations/{conv_id}/audit?project_id={pid}"
    )
    assert audit_resp.status_code == 200, audit_resp.text
    assert syn_secret_canary not in audit_resp.text
    assert audit_resp.json()["summary"]["tool_call_count"] == 1
    assert audit_resp.json()["summary"]["approval_count"] == 1

    # --- 4. #32 Closed-Set Lineage Manifest Export Across All 4 Features ---
    manifest_resp = client.get(f"/api/projects/{pid}/lineage-manifest?download=1")
    assert manifest_resp.status_code == 200, manifest_resp.text
    manifest_raw = manifest_resp.content.decode("utf-8")
    manifest_headers = "\n".join(f"{k}: {v}" for k, v in manifest_resp.headers.items())

    for forbidden_canary in ("SYN-CANARY", "SYN-", syn_secret_canary):
        assert forbidden_canary.lower() not in manifest_raw.lower()
        assert forbidden_canary.lower() not in manifest_headers.lower()

    manifest_json = manifest_resp.json()
    manifest_doc = LineageManifestDocument.model_validate(manifest_json)
    payload_without_hash = {
        k: v for k, v in manifest_json.items() if k != "manifest_content_sha256"
    }
    assert (
        manifest_doc.manifest_content_sha256
        == compute_canonical_manifest_sha256(payload_without_hash)
    )

    assert manifest_doc.dataset_count == 4  # RAW V1, RAW V2, D1, C1
    assert manifest_doc.script_count == 2  # FAS script (v1..v3) + Cohort script (v1)
    assert manifest_doc.lineage_edge_count == 3  # RAW V1->V2, V2->D1, V2->C1

    assert uuid_re.fullmatch(manifest_doc.project_id)
    assert all(uuid_re.fullmatch(d.dataset_id) for d in manifest_doc.datasets)
    assert all(uuid_re.fullmatch(s.script_id) for s in manifest_doc.scripts)
    assert sorted(s.total_revisions for s in manifest_doc.scripts) == [1, 3]

    derived_edges = [
        e for e in manifest_doc.lineage_edges if e.relationship_type == "DERIVED_FROM"
    ]
    assert len(derived_edges) == 2
    assert all(e.is_locked_to_script_revision for e in derived_edges)
    assert sorted(e.locked_script_revision_number for e in derived_edges) == [1, 3]

    # --- 5. Strict `PRAGMA foreign_keys = ON` Project Deletion Across All 15 Tables ---
    all_expected_15_tables = {
        "projects",
        "datasets",
        "dataset_files",
        "dataset_variables",
        "dataset_lineage",
        "scripts",
        "script_revisions",
        "cohort_drafts",
        "cohort_date_adjudications",
        "conversations",
        "chat_messages",
        "chat_turn_audits",
        "chat_turn_events",
        "harness_approvals",
        "llm_settings",
    }

    def _enable_sqlite_fk(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    sa_event.listen(engine, "connect", _enable_sqlite_fk)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            existing_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                ).fetchall()
            }
            assert all_expected_15_tables.issubset(existing_tables)
            for populated_tbl in all_expected_15_tables - {"llm_settings"}:
                cnt_before = conn.execute(
                    text(f'SELECT COUNT(*) FROM "{populated_tbl}"')
                ).scalar()
                assert (
                    cnt_before and cnt_before >= 1
                ), f"Expected rows in {populated_tbl} before project delete"

        del_resp = client.delete(f"/api/projects/{pid}")
        assert del_resp.status_code == 204, del_resp.text

        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            for tbl_name in sorted(all_expected_15_tables):
                remaining = conn.execute(
                    text(f'SELECT COUNT(*) FROM "{tbl_name}"')
                ).scalar()
                assert (
                    remaining == 0
                ), f"Table {tbl_name} still has {remaining} row(s) after DELETE /api/projects/{pid}"
    finally:
        sa_event.remove(engine, "connect", _enable_sqlite_fk)

    leftover_upload_entries = [p.name for p in upload_dir.iterdir()]
    assert (
        leftover_upload_entries == []
    ), f"Unexpected leftover upload directories after project deletion: {leftover_upload_entries}"
