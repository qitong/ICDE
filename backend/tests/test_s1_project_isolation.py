"""
Comprehensive `SYN-*` Synthetic Verification Suite for `qitong/ICDE#3` S1:
- F03-POS-1: Multi-project (`SYN-PROJ-NSCLC` vs `SYN-PROJ-HTN`) dataset/script/mentionable/conversation
  isolation, per-project duplicate script names (`syn_lung_fas`), unassigned (`project_id IS NULL`)
  separate listing & manual assignment, 3-round conversation restoration, and clean `HTTP 204`
  deletion with zero `.deleting/` residue.
- F03-NEG-1: Cross-project lineage (`CROSS_PROJECT_LINK_FORBIDDEN`), nonexistent project dataset
  creation (`HTTP 404` + zero disk dir), cross-project script CRUD/run/derive
  (`CROSS_PROJECT_SCRIPT_ACCESS_DENIED`), bound `icde-mcp` tools (`CROSS_PROJECT_TOOL_ACCESS_DENIED`),
  cross-project conversations (`CONVERSATION_PROJECT_MISMATCH`), and pre-S1 SQLite schema migration.
- F03-NEG-2: Dual-entry (`DELETE /api/projects/{id}` AND `DELETE /api/datasets/{id}`) 3-phase
  fault injection (A: staging PermissionError/OSError; B: SQLite `OperationalError` on `db.commit()`;
  C1: post-commit `rmtree` failure + `reconcile_staged_deletions`; C2: uncommitted crash with path
  collision AND persistent permission/IO error preserving `quarantined_alert` tombstone; D: cross-FS
  `st_dev` mismatch).

100% synthetic `SYN-*` data inside `tmp_path` — zero real patient data, zero `backend/uploads/` residue.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.config import BASE_DIR
from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import app
from app.mcp.icde_mcp_server import ICDEMCPServer
from app.mcp.tools import (
    CrossProjectToolAccessError,
    ICDEMCPTools,
    ProjectScopeRequiredError,
)
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.project import Project
from app.models.script import Script
from app.services.deletion_coordinator import reconcile_staged_deletions
from app.services.file_parser import FileParser
from app.services.llm_providers import LLMResponse, OpenAIProvider
from app.services.llm_service import LLMService


def _generate_syn_adsl_lung_csv() -> str:
    """Generate 30 synthetic NSCLC subjects (`SYN-SUBJ-0001` .. `SYN-SUBJ-0030`)."""
    lines = ["STUDYID,SUBJID,AGE,SEX,STAGE,RANDFL,PPROTFL,SAFFL"]
    for idx in range(1, 31):
        subjid = f"SYN-SUBJ-{idx:04d}"
        age = 48 + (idx % 26)
        sex = "M" if idx % 2 == 1 else "F"
        stage = "IIIB" if idx % 3 == 0 else "IVA"
        randfl = "N" if idx % 10 == 0 else "Y"
        pprotfl = "Y" if idx % 7 == 0 else "N"
        saffl = randfl
        lines.append(f"SYN-NSCLC-01,{subjid},{age},{sex},{stage},{randfl},{pprotfl},{saffl}")
    return "\n".join(lines) + "\n"


def _generate_syn_adsl_bp_csv() -> str:
    """Generate 20 synthetic hypertension subjects (`SYN-SUBJ-1001` .. `SYN-SUBJ-1020`)."""
    lines = ["STUDYID,SUBJID,AGE,SEX,SBP_BL,DBP_BL,RANDFL,PPROTFL,SAFFL"]
    for idx in range(1001, 1021):
        subjid = f"SYN-SUBJ-{idx:04d}"
        age = 52 + (idx % 22)
        sex = "F" if idx % 2 == 0 else "M"
        sbp = 145 + (idx % 25)
        dbp = 92 + (idx % 14)
        randfl = "Y"
        pprotfl = "Y" if idx % 5 == 0 else "N"
        lines.append(f"SYN-HTN-01,{subjid},{age},{sex},{sbp},{dbp},{randfl},{pprotfl},Y")
    return "\n".join(lines) + "\n"


def _parse_sse_frames(raw_sse: str) -> List[Dict]:
    frames = []
    for line in raw_sse.splitlines():
        if line.startswith("data: "):
            frames.append(json.loads(line[6:]))
    return frames


@pytest.fixture
def s1_client(test_db: Session):
    """FastAPI TestClient bound to isolated `test_db` and `tmp_path` uploads."""
    def override_get_db():
        yield test_db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


def _upload_syn_csv_dataset(
    client: TestClient,
    *,
    name: str,
    filename: str,
    csv_text: str,
    project_id: str,
    study_name: str = "SYN-STUDY",
    version_name: str = "v1.0",
) -> Dict:
    payload: Dict = {
        "name": name,
        "study_name": study_name,
        "version_name": version_name,
        "project_id": project_id,
    }

    create_resp = client.post("/api/datasets", json=payload)
    assert create_resp.status_code == 201, create_resp.text
    ds = create_resp.json()

    upload_resp = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files={"files": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert upload_resp.status_code == 200, upload_resp.text

    detail_resp = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}")
    assert detail_resp.status_code == 200
    return detail_resp.json()


def _seed_legacy_unassigned_dataset(
    db: Session,
    upload_dir: Path,
    *,
    name: str,
    filename: str,
    csv_text: str,
    study_name: str = "SYN-LEGACY",
    version_name: str = "v1.0",
    parent_dataset_id: str | None = None,
    source_dataset_id: str | None = None,
) -> Dataset:
    """Insert a pre-S1 legacy `project_id IS NULL` dataset directly into SQLite + isolated upload_dir."""
    import uuid

    ds_id = str(uuid.uuid4())
    ds_dir = upload_dir / ds_id
    ds_dir.mkdir(parents=True, exist_ok=True)
    file_id = str(uuid.uuid4())
    csv_path = ds_dir / f"{file_id}.csv"
    csv_path.write_text(csv_text, encoding="utf-8")
    rows, cols, _, col_info = FileParser.parse_file(csv_path)

    ds = Dataset(
        id=ds_id,
        name=name,
        folder_path=str(ds_dir),
        file_count=1,
        total_size=csv_path.stat().st_size,
        row_count=rows,
        column_count=cols,
        type=DatasetType.DERIVED if source_dataset_id else DatasetType.RAW,
        parent_dataset_id=parent_dataset_id,
        source_dataset_id=source_dataset_id,
        patient_id_column="SUBJID",
        project_id=None,
        study_name=study_name,
        version_name=version_name,
    )
    db.add(ds)
    db.flush()

    ds_file = DatasetFile(
        id=file_id,
        dataset_id=ds_id,
        file_name=csv_path.name,
        original_name=filename,
        file_path=str(csv_path),
        file_type="csv",
        file_size=csv_path.stat().st_size,
        row_count=rows,
        column_count=cols,
        column_info=col_info,
        parse_status="parsed",
    )
    db.add(ds_file)
    db.commit()
    if ds.type == DatasetType.RAW:
        WorkspaceGuard(db, workspace_root=upload_dir).lock_raw_dataset_files(ds.id)
    db.refresh(ds)
    return ds


def _seed_legacy_unassigned_script(
    db: Session,
    *,
    name: str,
    display_name: str = "Legacy Unassigned Script",
    description: str = "Pre-S1 unassigned script",
    code: str = "def transform(df): return df.copy()\n",
) -> Script:
    """Insert a pre-S1 legacy `project_id IS NULL` script directly into SQLite."""
    sc = Script(
        project_id=None,
        name=name,
        display_name=display_name,
        description=description,
        code=code,
        language="python",
    )
    db.add(sc)
    db.commit()
    db.refresh(sc)
    return sc


# ==============================================================================
# 1. F03-POS-1: Full End-to-End Positive Flow (`SYN-PROJ-NSCLC` vs `SYN-PROJ-HTN`)
# ==============================================================================


class TestF03PositiveFlow:
    """F03-POS-1 positive multi-project isolation, same-name scripts, history restore, unassigned assignment, and 204 cleanup."""

    def test_f03_pos_1_end_to_end_isolation_history_restore_unassigned_and_clean_delete(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

        # 1. Create SYN-PROJ-NSCLC and SYN-PROJ-HTN + verify rename & blank-name rejection
        nsclc_resp = s1_client.post(
            "/api/projects",
            json={"name": "SYN-PROJ-NSCLC-DRAFT", "description": "Synthetic NSCLC project"},
        )
        assert nsclc_resp.status_code == 201
        nsclc_id = nsclc_resp.json()["id"]

        blank_rename = s1_client.put(f"/api/projects/{nsclc_id}", json={"name": "   "})
        assert blank_rename.status_code == 422

        rename_resp = s1_client.put(f"/api/projects/{nsclc_id}", json={"name": "SYN-PROJ-NSCLC"})
        assert rename_resp.status_code == 200
        assert rename_resp.json()["name"] == "SYN-PROJ-NSCLC"

        htn_resp = s1_client.post(
            "/api/projects",
            json={"name": "SYN-PROJ-HTN", "description": "Synthetic Hypertension project"},
        )
        assert htn_resp.status_code == 201
        htn_id = htn_resp.json()["id"]

        # 2. Upload SYN_ADSL_LUNG.csv (30 rows) to NSCLC and SYN_ADSL_BP.csv (20 rows) to HTN
        ds_lung = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_LUNG",
            filename="SYN_ADSL_LUNG.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=nsclc_id,
            study_name="SYN-NSCLC-01",
        )
        ds_bp = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_BP",
            filename="SYN_ADSL_BP.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=htn_id,
            study_name="SYN-HTN-01",
        )
        assert ds_lung["row_count"] == 30
        assert ds_bp["row_count"] == 20

        lung_ds_row = test_db.query(Dataset).filter(Dataset.id == ds_lung["id"]).first()
        lung_raw_file = Path(lung_ds_row.files[0].file_path)
        lung_sha_before = WorkspaceGuard.compute_sha256(lung_raw_file)

        # 3. Create same-name `syn_lung_fas` in BOTH projects + `syn_bp_clean` in HTN
        sc_nsclc_resp = s1_client.post(
            "/api/scripts",
            json={
                "project_id": nsclc_id,
                "name": "syn_lung_fas",
                "display_name": "NSCLC FAS Filter",
                "description": "Filter NSCLC randomized subjects without protocol deviations",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[(df['RANDFL'] == 'Y') & (df['PPROTFL'] != 'Y')].copy()\n"
                ),
            },
        )
        assert sc_nsclc_resp.status_code == 201, sc_nsclc_resp.text
        sc_nsclc_id = sc_nsclc_resp.json()["id"]

        # Duplicate script name within the SAME project must fail with HTTP 409
        dup_same_proj = s1_client.post(
            "/api/scripts",
            json={
                "project_id": nsclc_id,
                "name": "syn_lung_fas",
                "display_name": "Duplicate in NSCLC",
                "description": "Must be rejected with 409",
                "code": "def transform(df): return df",
            },
        )
        assert dup_same_proj.status_code == 409

        # Same script name `syn_lung_fas` in DIFFERENT project SYN-PROJ-HTN MUST succeed (201)!
        sc_htn_same_resp = s1_client.post(
            "/api/scripts",
            json={
                "project_id": htn_id,
                "name": "syn_lung_fas",
                "display_name": "HTN FAS Filter (Same Name)",
                "description": "Same machine name allowed in isolated HTN project",
                "code": "def transform(df): return df[df['RANDFL'] == 'Y'].copy()\n",
            },
        )
        assert sc_htn_same_resp.status_code == 201, sc_htn_same_resp.text

        sc_bp_clean_resp = s1_client.post(
            "/api/scripts",
            json={
                "project_id": htn_id,
                "name": "syn_bp_clean",
                "display_name": "HTN BP Cleaner",
                "description": "Filter baseline SBP >= 150",
                "code": "def transform(df): return df[df['SBP_BL'] >= 150].copy()\n",
            },
        )
        assert sc_bp_clean_resp.status_code == 201

        # 4. Seed pre-S1 legacy unassigned (`project_id IS NULL`) dataset & script
        ds_legacy_row = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_ADSL_LEGACY_UNASSIGNED",
            filename="SYN_ADSL_LEGACY.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            study_name="SYN-LEGACY",
        )
        ds_legacy = {"id": ds_legacy_row.id, "name": ds_legacy_row.name}
        sc_legacy_row = _seed_legacy_unassigned_script(
            test_db,
            name="syn_legacy_helper",
            display_name="Legacy Unassigned Script",
            description="Pre-S1 unassigned script",
        )
        sc_legacy_id = sc_legacy_row.id

        # 5. Verify strict project isolation across datasets, scripts, mentionables (zero cross-project or NULL mixing!)
        nsclc_datasets = s1_client.get(f"/api/datasets?project_id={nsclc_id}").json()
        htn_datasets = s1_client.get(f"/api/datasets?project_id={htn_id}").json()
        assert [d["name"] for d in nsclc_datasets] == ["SYN_ADSL_LUNG"]
        assert [d["name"] for d in htn_datasets] == ["SYN_ADSL_BP"]

        nsclc_scripts = s1_client.get(f"/api/scripts?project_id={nsclc_id}").json()
        htn_scripts = s1_client.get(f"/api/scripts?project_id={htn_id}").json()
        assert [s["name"] for s in nsclc_scripts] == ["syn_lung_fas"]
        assert {s["name"] for s in htn_scripts} == {"syn_lung_fas", "syn_bp_clean"}

        nsclc_mentions = s1_client.get(f"/api/chat/mentionables?project_id={nsclc_id}").json()
        htn_mentions = s1_client.get(f"/api/chat/mentionables?project_id={htn_id}").json()
        assert [d["name"] for d in nsclc_mentions["datasets"]] == ["SYN_ADSL_LUNG"]
        assert [f["name"] for f in nsclc_mentions["files"]] == ["SYN_ADSL_LUNG.csv"]
        assert [s["id"] for s in nsclc_mentions["scripts"]] == [sc_nsclc_id]
        assert [d["name"] for d in htn_mentions["datasets"]] == ["SYN_ADSL_BP"]
        assert all(s["id"] != sc_nsclc_id and s["id"] != sc_legacy_id for s in htn_mentions["scripts"])

        # 6. Verify unassigned assets endpoint & manual assignment into SYN-PROJ-NSCLC
        unassigned = s1_client.get("/api/projects/unassigned").json()
        assert [d["id"] for d in unassigned["datasets"]] == [ds_legacy["id"]]
        assert [s["id"] for s in unassigned["scripts"]] == [sc_legacy_id]

        assign_ds_resp = s1_client.post(
            f"/api/datasets/{ds_legacy['id']}/assign-project",
            json={"project_id": nsclc_id},
        )
        assert assign_ds_resp.status_code == 200
        assert assign_ds_resp.json()["project_id"] == nsclc_id

        assign_sc_resp = s1_client.post(
            f"/api/scripts/{sc_legacy_id}/assign-project",
            json={"project_id": nsclc_id},
        )
        assert assign_sc_resp.status_code == 200
        assert assign_sc_resp.json()["project_id"] == nsclc_id

        unassigned_after = s1_client.get("/api/projects/unassigned").json()
        assert unassigned_after["dataset_count"] == 0
        assert unassigned_after["script_count"] == 0
        assert {d["name"] for d in s1_client.get(f"/api/datasets?project_id={nsclc_id}").json()} == {
            "SYN_ADSL_LUNG",
            "SYN_ADSL_LEGACY_UNASSIGNED",
        }
        assert {s["name"] for s in s1_client.get(f"/api/scripts?project_id={nsclc_id}").json()} == {
            "syn_lung_fas",
            "syn_legacy_helper",
        }

        # 7. Create 2-round conversation `conv_nsclc` in SYN-PROJ-NSCLC, verify isolation, restore, and continue round 3
        llm_svc = LLMService(test_db)
        llm_svc.update_setting("openai", api_key="sk-syn-test-key-1234", model="gpt-4o", enabled=True, is_default=True)

        round_counter = {"n": 0}

        async def _fake_stream(_self, messages):
            round_counter["n"] += 1
            rn = round_counter["n"]
            if rn == 3:
                # Confirm prior 2 rounds (4 user/assistant history messages + system + new user = 6) are loaded!
                assert len(messages) == 6
                for tok in ["SYN-NSCLC ", "round-3 ", "continued after restore."]:
                    yield tok
            else:
                for tok in [f"SYN-NSCLC ", f"round-{rn} ", "summary."]:
                    yield tok

        with patch.object(OpenAIProvider, "stream_chat", _fake_stream):
            r1 = s1_client.post(
                "/api/chat/stream",
                json={
                    "message": "Round 1: Summarize @SYN-NSCLC-01/SYN_ADSL_LUNG",
                    "project_id": nsclc_id,
                    "provider": "openai",
                    "mode": "chat",
                },
            )
            assert r1.status_code == 200
            r1_frames = _parse_sse_frames(r1.text)
            conv_nsclc_id = next(f["conversation_id"] for f in r1_frames if f.get("conversation_id"))

            r2 = s1_client.post(
                "/api/chat/stream",
                json={
                    "message": "Round 2: Check FAS eligibility flags",
                    "conversation_id": conv_nsclc_id,
                    "project_id": nsclc_id,
                    "provider": "openai",
                    "mode": "chat",
                },
            )
            assert r2.status_code == 200

            # HTN conversation list must be completely empty
            htn_convs = s1_client.get(f"/api/chat/conversations?project_id={htn_id}").json()
            assert htn_convs == []

            nsclc_convs = s1_client.get(f"/api/chat/conversations?project_id={nsclc_id}").json()
            assert len(nsclc_convs) == 1
            assert nsclc_convs[0]["id"] == conv_nsclc_id
            assert nsclc_convs[0]["message_count"] == 4

            # Restore conv_nsclc and continue round 3
            restored = s1_client.get(
                f"/api/chat/conversations/{conv_nsclc_id}?project_id={nsclc_id}"
            )
            assert restored.status_code == 200
            assert len(restored.json()["messages"]) == 4

            r3 = s1_client.post(
                "/api/chat/stream",
                json={
                    "message": "Round 3: Stratify by STAGE IVA vs IIIB",
                    "conversation_id": conv_nsclc_id,
                    "project_id": nsclc_id,
                    "provider": "openai",
                    "mode": "chat",
                },
            )
            assert r3.status_code == 200
            r3_text = "".join(f.get("content", "") for f in _parse_sse_frames(r3.text))
            assert "round-3 continued after restore." in r3_text

        restored_after_r3 = s1_client.get(
            f"/api/chat/conversations/{conv_nsclc_id}?project_id={nsclc_id}"
        ).json()
        assert restored_after_r3["message_count"] == 6

        # 8. Verify accurate project asset counts before deleting SYN-PROJ-HTN
        htn_meta = s1_client.get(f"/api/projects/{htn_id}").json()
        assert htn_meta["dataset_count"] == 1
        assert htn_meta["script_count"] == 2
        assert htn_meta["conversation_count"] == 0

        htn_ds_folder = upload_dir / ds_bp["id"]
        assert htn_ds_folder.exists()

        # 9. Clean normal delete of SYN-PROJ-HTN -> HTTP 204, zero `.deleting/` or original dir residue
        del_htn = s1_client.delete(f"/api/projects/{htn_id}")
        assert del_htn.status_code == 204
        assert not htn_ds_folder.exists()
        assert not (upload_dir / ".deleting").exists()
        assert s1_client.get(f"/api/projects/{htn_id}").status_code == 404
        assert s1_client.get(f"/api/datasets?project_id={htn_id}").json() == []
        assert s1_client.get(f"/api/scripts?project_id={htn_id}").json() == []

        # SYN-PROJ-NSCLC RAW files, scripts, and 3-round conversation remain 100% intact
        assert WorkspaceGuard.compute_sha256(lung_raw_file) == lung_sha_before
        assert stat.S_IMODE(lung_raw_file.stat().st_mode) == 0o444
        assert len(s1_client.get(f"/api/datasets?project_id={nsclc_id}").json()) == 2
        assert len(s1_client.get(f"/api/scripts?project_id={nsclc_id}").json()) == 2
        assert (
            s1_client.get(f"/api/chat/conversations/{conv_nsclc_id}?project_id={nsclc_id}")
            .json()["message_count"]
            == 6
        )


# ==============================================================================
# 2. F03-NEG-1: Negative Cross-Project Isolation (API, MCP, Conversations, Migration)
# ==============================================================================


class TestF03NegativeIsolationAndMigration:
    """F03-NEG-1 fail-closed negative boundary checks across REST APIs, `icde-mcp`, chat, and pre-S1 SQLite."""

    def test_f03_neg_1_api_cross_project_lineage_nonexistent_project_and_script_guards(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

        nsclc_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-NSCLC"}).json()["id"]
        htn_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-HTN"}).json()["id"]

        # 1. POST /api/datasets with nonexistent project_id -> HTTP 404 & ZERO directory created on disk
        dirs_before = set(upload_dir.iterdir())
        bad_proj_resp = s1_client.post(
            "/api/datasets",
            json={"name": "SYN_ORPHAN_SHOULD_NOT_EXIST", "project_id": "syn-nonexistent-uuid"},
        )
        assert bad_proj_resp.status_code == 404
        assert set(upload_dir.iterdir()) == dirs_before

        # 2. Cross-project lineage linking -> HTTP 422 (CROSS_PROJECT_LINK_FORBIDDEN)
        ds_nsclc = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_LUNG",
            filename="SYN_ADSL_LUNG.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=nsclc_id,
        )
        ds_htn = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_BP",
            filename="SYN_ADSL_BP.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=htn_id,
        )
        ds_unassigned = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_ADSL_UNASSIGNED",
            filename="SYN_UNASSIGNED.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
        )

        cross_ver = s1_client.put(
            f"/api/datasets/{ds_htn['id']}/relationship?project_id={htn_id}",
            json={
                "relationship_type": "version",
                "parent_dataset_id": ds_nsclc["id"],
                "version_name": "v2.0",
            },
        )
        assert cross_ver.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in cross_ver.json()["detail"]

        cross_der = s1_client.put(
            f"/api/datasets/{ds_htn['id']}/relationship?project_id={htn_id}",
            json={
                "relationship_type": "derived",
                "source_dataset_id": ds_nsclc["id"],
                "is_manual": True,
            },
        )
        assert cross_der.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in cross_der.json()["detail"]

        unassigned_cross = s1_client.put(
            f"/api/datasets/{ds_unassigned.id}/relationship?project_id={nsclc_id}",
            json={
                "relationship_type": "version",
                "parent_dataset_id": ds_nsclc["id"],
            },
        )
        assert unassigned_cross.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in unassigned_cross.json()["detail"]

        create_cross_parent = s1_client.post(
            "/api/datasets",
            json={
                "name": "SYN_CROSS_PARENT_ATTEMPT",
                "project_id": htn_id,
                "parent_dataset_id": ds_nsclc["id"],
            },
        )
        assert create_cross_parent.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in create_cross_parent.json()["detail"]

        # 3. Cross-project script GET / PUT / DELETE / RUN / DERIVE -> CROSS_PROJECT_SCRIPT_ACCESS_DENIED
        sc_nsclc = s1_client.post(
            "/api/scripts",
            json={
                "project_id": nsclc_id,
                "name": "syn_lung_fas",
                "display_name": "NSCLC FAS",
                "description": "NSCLC only",
                "code": "def transform(df): return df[df['RANDFL'] == 'Y'].copy()\n",
            },
        ).json()

        for method, url, kwargs in [
            ("GET", f"/api/scripts/{sc_nsclc['id']}?project_id={htn_id}", {}),
            (
                "PUT",
                f"/api/scripts/{sc_nsclc['id']}?project_id={htn_id}",
                {"json": {"description": "Cross-project tamper"}},
            ),
            ("DELETE", f"/api/scripts/{sc_nsclc['id']}?project_id={htn_id}", {}),
            (
                "POST",
                f"/api/scripts/{sc_nsclc['id']}/run",
                {
                    "json": {
                        "source_dataset_id": ds_htn["id"],
                        "output_name": "SYN_FORBIDDEN_DERIVED_1",
                        "project_id": htn_id,
                    }
                },
            ),
            (
                "POST",
                f"/api/datasets/{ds_htn['id']}/derive?project_id={htn_id}",
                {
                    "json": {
                        "script_id": sc_nsclc["id"],
                        "output_name": "SYN_FORBIDDEN_DERIVED_2",
                    }
                },
            ),
        ]:
            resp = getattr(s1_client, method.lower())(url, **kwargs)
            assert resp.status_code in (404, 422), f"{method} {url} -> {resp.status_code}: {resp.text}"
            assert "CROSS_PROJECT_SCRIPT_ACCESS_DENIED" in resp.json()["detail"]

        # Zero derived datasets created in HTN or NSCLC
        assert [d["name"] for d in s1_client.get(f"/api/datasets?project_id={htn_id}").json()] == [
            "SYN_ADSL_BP"
        ]
        assert s1_client.get(f"/api/scripts/{sc_nsclc['id']}?project_id={nsclc_id}").status_code == 200

    def test_f03_neg_1_mcp_tools_fail_closed_across_projects(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        nsclc_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-NSCLC"}).json()["id"]
        htn_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-HTN"}).json()["id"]

        ds_nsclc = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_LUNG",
            filename="SYN_ADSL_LUNG.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=nsclc_id,
        )
        ds_htn = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_BP",
            filename="SYN_ADSL_BP.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=htn_id,
        )
        _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_UNASSIGNED_DS",
            filename="SYN_UNASSIGNED.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
        )

        sc_nsclc = s1_client.post(
            "/api/scripts",
            json={
                "project_id": nsclc_id,
                "name": "syn_lung_fas",
                "display_name": "NSCLC FAS",
                "description": "NSCLC FAS",
                "code": "def transform(df): return df.copy()\n",
            },
        ).json()
        sc_htn = s1_client.post(
            "/api/scripts",
            json={
                "project_id": htn_id,
                "name": "syn_bp_clean",
                "display_name": "HTN Clean",
                "description": "HTN BP filter",
                "code": "def transform(df): return df.copy()\n",
            },
        ).json()
        _seed_legacy_unassigned_script(
            test_db,
            name="syn_null_script",
            display_name="Unassigned Script",
            description="NULL project script",
        )

        # 1. Direct Python `ICDEMCPTools` bound to `SYN-PROJ-HTN`
        htn_tools = ICDEMCPTools(test_db, upload_dir=upload_dir, project_id=htn_id)

        listed_ds = htn_tools.icde_list_datasets()
        assert [d["id"] for d in listed_ds["datasets"]] == [ds_htn["id"]]

        listed_sc = htn_tools.icde_list_scripts()
        assert [s["id"] for s in listed_sc["scripts"]] == [sc_htn["id"]]

        with pytest.raises(CrossProjectToolAccessError, match="CROSS_PROJECT_TOOL_ACCESS_DENIED"):
            htn_tools.icde_list_datasets(project_id=nsclc_id)

        with pytest.raises(CrossProjectToolAccessError, match="CROSS_PROJECT_TOOL_ACCESS_DENIED"):
            htn_tools.icde_inspect_dataset(ds_nsclc["id"])

        with pytest.raises(CrossProjectToolAccessError, match="CROSS_PROJECT_TOOL_ACCESS_DENIED"):
            htn_tools.icde_derive_dataset(
                source_dataset_id=ds_nsclc["id"],
                script_id=sc_htn["id"],
                output_name="SYN_MCP_FORBIDDEN_1",
            )

        with pytest.raises(CrossProjectToolAccessError, match="CROSS_PROJECT_TOOL_ACCESS_DENIED"):
            htn_tools.icde_derive_dataset(
                source_dataset_id=ds_htn["id"],
                script_id=sc_nsclc["id"],
                output_name="SYN_MCP_FORBIDDEN_2",
            )

        # 2. JSON-RPC 2.0 `ICDEMCPServer` bound to `SYN-PROJ-HTN`
        mcp_server = ICDEMCPServer.from_session(
            test_db, upload_dir=upload_dir, project_id=htn_id
        )
        rpc_inspect = mcp_server.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 101,
                "method": "tools/call",
                "params": {
                    "name": "icde_inspect_dataset",
                    "arguments": {"dataset_id": ds_nsclc["id"]},
                },
            }
        )
        assert rpc_inspect is not None
        assert rpc_inspect["result"]["isError"] is True
        assert rpc_inspect["result"]["structuredContent"]["code"] == "CROSS_PROJECT_TOOL_ACCESS_DENIED"

        # Confirm zero derived dataset was created
        assert (
            test_db.query(Dataset)
            .filter(Dataset.name.in_(["SYN_MCP_FORBIDDEN_1", "SYN_MCP_FORBIDDEN_2"]))
            .count()
            == 0
        )

    def test_f03_neg_1_cross_project_conversations_fail_closed_with_zero_leakage_or_writes(
        self,
        s1_client: TestClient,
        test_db: Session,
    ):
        nsclc_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-NSCLC"}).json()["id"]
        htn_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-HTN"}).json()["id"]

        ds_nsclc = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_LUNG",
            filename="SYN_ADSL_LUNG.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=nsclc_id,
        )

        conv_nsclc = Conversation(title="SYN NSCLC Secret Analysis", project_id=nsclc_id)
        test_db.add(conv_nsclc)
        test_db.commit()
        test_db.add_all(
            [
                ChatMessage(
                    conversation_id=conv_nsclc.id,
                    role="user",
                    content="Analyze SYN-SUBJ-0001..0030 NSCLC cohort",
                ),
                ChatMessage(
                    conversation_id=conv_nsclc.id,
                    role="assistant",
                    content="NSCLC FAS has 23 synthetic subjects.",
                ),
            ]
        )
        test_db.commit()

        # 1. Cross-project GET fails closed with CONVERSATION_PROJECT_MISMATCH and leaks zero messages
        get_cross = s1_client.get(
            f"/api/chat/conversations/{conv_nsclc.id}?project_id={htn_id}"
        )
        assert get_cross.status_code in (404, 422)
        assert "CONVERSATION_PROJECT_MISMATCH" in get_cross.json()["detail"]
        assert "NSCLC FAS has 23" not in get_cross.text

        # 2. Cross-project DELETE fails closed with CONVERSATION_PROJECT_MISMATCH and deletes zero rows
        del_cross = s1_client.delete(
            f"/api/chat/conversations/{conv_nsclc.id}?project_id={htn_id}"
        )
        assert del_cross.status_code in (404, 422)
        assert "CONVERSATION_PROJECT_MISMATCH" in del_cross.json()["detail"]

        # 3. Cross-project POST /api/chat/stream fails closed BEFORE streaming or writing messages
        stream_cross = s1_client.post(
            "/api/chat/stream",
            json={
                "message": "Attempt cross-project append from HTN",
                "conversation_id": conv_nsclc.id,
                "project_id": htn_id,
                "provider": "openai",
                "mode": "chat",
            },
        )
        assert stream_cross.status_code in (404, 422)
        assert "CONVERSATION_PROJECT_MISMATCH" in stream_cross.json()["detail"]

        # 4. Mentioning an NSCLC dataset inside an HTN stream request also fails closed
        mention_cross = s1_client.post(
            "/api/chat/stream",
            json={
                "message": "Attempt reading @SYN_ADSL_LUNG inside HTN",
                "project_id": htn_id,
                "provider": "openai",
                "mode": "chat",
                "mentions": [
                    {
                        "type": "dataset",
                        "id": ds_nsclc["id"],
                        "path": "@SYN_ADSL_LUNG",
                        "name": "SYN_ADSL_LUNG",
                    }
                ],
            },
        )
        assert mention_cross.status_code in (404, 422)
        assert "CONVERSATION_PROJECT_MISMATCH" in mention_cross.json()["detail"]

        # Verify original NSCLC conversation still has its exact 2 messages untouched
        check_nsclc = s1_client.get(
            f"/api/chat/conversations/{conv_nsclc.id}?project_id={nsclc_id}"
        )
        assert check_nsclc.status_code == 200
        assert check_nsclc.json()["message_count"] == 2

    def test_legacy_pre_s1_sqlite_migration_preserves_unassigned_and_allows_per_project_same_name(
        self,
        tmp_path: Path,
    ):
        """
        Verify a pre-S1 SQLite database (where `scripts` lacks `project_id` and enforces
        table-wide `UNIQUE(name)`) migrates safely and idempotently via `init_db(engine)`.
        """
        legacy_db_path = tmp_path / "syn_legacy_pre_s1.sqlite"
        raw_sqlite = sqlite3.connect(str(legacy_db_path))
        try:
            raw_sqlite.executescript(
                """
                CREATE TABLE projects (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    description TEXT,
                    created_at DATETIME,
                    updated_at DATETIME
                );
                CREATE TABLE scripts (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL UNIQUE,
                    display_name VARCHAR(255) NOT NULL,
                    description TEXT NOT NULL,
                    keywords TEXT,
                    language VARCHAR(20),
                    code TEXT NOT NULL,
                    input_requirements TEXT,
                    output_description TEXT,
                    parameters_schema TEXT,
                    returns_schema TEXT,
                    functions TEXT,
                    use_cases TEXT,
                    example_calls TEXT,
                    created_by VARCHAR(50),
                    created_from_prompt TEXT,
                    usage_count INTEGER DEFAULT 0,
                    last_used_at DATETIME,
                    version INTEGER DEFAULT 1,
                    parent_script_id VARCHAR(36),
                    created_at DATETIME,
                    updated_at DATETIME
                );
                INSERT INTO projects (id, name, description) VALUES
                    ('syn-proj-nsclc', 'SYN-PROJ-NSCLC', 'Synthetic NSCLC'),
                    ('syn-proj-htn', 'SYN-PROJ-HTN', 'Synthetic HTN');
                INSERT INTO scripts (
                    id, name, display_name, description, language, code, created_by, usage_count, version
                ) VALUES (
                    'syn-legacy-sc-1',
                    'syn_lung_fas',
                    'Pre-S1 Legacy FAS',
                    'Legacy unassigned script before S1',
                    'python',
                    'def transform(df): return df',
                    'user',
                    4,
                    2
                );
                """
            )
            raw_sqlite.commit()
        finally:
            raw_sqlite.close()

        legacy_engine = create_engine(
            f"sqlite:///{legacy_db_path}",
            connect_args={"check_same_thread": False},
        )
        try:
            # Run init_db twice to verify both migration AND idempotency
            init_db(legacy_engine)
            init_db(legacy_engine)

            SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=legacy_engine)
            with SessionMaker() as session:
                # 1. Legacy row preserved with project_id IS NULL and all fields intact
                legacy_sc = session.query(Script).filter(Script.id == "syn-legacy-sc-1").first()
                assert legacy_sc is not None
                assert legacy_sc.project_id is None
                assert legacy_sc.name == "syn_lung_fas"
                assert legacy_sc.usage_count == 4
                assert legacy_sc.version == 2

                # 2. Both projects can create scripts with the EXACT SAME name `syn_lung_fas`!
                sc_a = Script(
                    id="syn-sc-nsclc",
                    project_id="syn-proj-nsclc",
                    name="syn_lung_fas",
                    display_name="NSCLC FAS",
                    description="Scoped to NSCLC",
                    code="def transform(df): return df",
                )
                sc_b = Script(
                    id="syn-sc-htn",
                    project_id="syn-proj-htn",
                    name="syn_lung_fas",
                    display_name="HTN FAS",
                    description="Scoped to HTN",
                    code="def transform(df): return df",
                )
                session.add_all([sc_a, sc_b])
                session.commit()

                assert (
                    session.query(Script)
                    .filter(Script.project_id == "syn-proj-nsclc")
                    .count()
                    == 1
                )
                assert (
                    session.query(Script)
                    .filter(Script.project_id == "syn-proj-htn")
                    .count()
                    == 1
                )
                assert (
                    session.query(Script)
                    .filter(Script.project_id.is_(None))
                    .count()
                    == 1
                )

                # 3. Duplicate name within the same project or within unassigned NULL pool hits partial unique index
                from sqlalchemy.exc import IntegrityError

                session.add(
                    Script(
                        id="syn-sc-dup-nsclc",
                        project_id="syn-proj-nsclc",
                        name="syn_lung_fas",
                        display_name="Dup",
                        description="Dup",
                        code="def transform(df): return df",
                    )
                )
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()

                session.add(
                    Script(
                        id="syn-sc-dup-null",
                        project_id=None,
                        name="syn_lung_fas",
                        display_name="Dup Null",
                        description="Dup Null",
                        code="def transform(df): return df",
                    )
                )
                with pytest.raises(IntegrityError):
                    session.commit()
                session.rollback()
        finally:
            legacy_engine.dispose()


# ==============================================================================
# 3. F03-NEG-2: Dual-Entry 3-Phase Crash-Safe Deletion Fault Injection
# ==============================================================================


class TestF03FaultInjectionDeletion:
    """
    F03-NEG-2 whitebox + blackbox fault injection across BOTH:
    - `DELETE /api/projects/{project_id}` (`SYN-PROJ-FAULT` with 2 `0o444` RAW CSVs)
    - `DELETE /api/datasets/{dataset_id}` (`0o444` RAW CSV)
    """

    @staticmethod
    def _seed_fault_project(client: TestClient, db: Session) -> Dict:
        proj = client.post(
            "/api/projects",
            json={"name": "SYN-PROJ-FAULT", "description": "Fault injection synthetic project"},
        ).json()
        proj_id = proj["id"]

        ds1 = _upload_syn_csv_dataset(
            client,
            name="SYN_ADSL_F1",
            filename="SYN_ADSL_F1.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=proj_id,
        )
        ds2 = _upload_syn_csv_dataset(
            client,
            name="SYN_ADSL_F2",
            filename="SYN_ADSL_F2.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=proj_id,
        )
        sc = client.post(
            "/api/scripts",
            json={
                "project_id": proj_id,
                "name": "syn_fault_fas",
                "display_name": "Fault Project Script",
                "description": "Synthetic script",
                "code": "def transform(df): return df.copy()\n",
            },
        ).json()

        ds1_row = db.query(Dataset).filter(Dataset.id == ds1["id"]).first()
        ds2_row = db.query(Dataset).filter(Dataset.id == ds2["id"]).first()
        f1_path = Path(ds1_row.files[0].file_path)
        f2_path = Path(ds2_row.files[0].file_path)
        d1_path = Path(ds1_row.folder_path)
        d2_path = Path(ds2_row.folder_path)

        assert stat.S_IMODE(f1_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(f2_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(d1_path.stat().st_mode) == 0o555
        assert stat.S_IMODE(d2_path.stat().st_mode) == 0o555

        return {
            "project_id": proj_id,
            "ds1_id": ds1["id"],
            "ds2_id": ds2["id"],
            "script_id": sc["id"],
            "d1_path": d1_path,
            "d2_path": d2_path,
            "f1_path": f1_path,
            "f2_path": f2_path,
            "f1_sha": WorkspaceGuard.compute_sha256(f1_path),
            "f2_sha": WorkspaceGuard.compute_sha256(f2_path),
        }

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_injection_a_staging_permission_error_restores_staged_dirs_and_preserves_sqlite(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        target_kind: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = self._seed_fault_project(s1_client, test_db)

        real_replace = os.replace
        fail_src_str = (
            str(ctx["d2_path"].resolve())
            if target_kind == "project"
            else str(ctx["d1_path"].resolve())
        )

        def injected_replace(src, dst):
            # For project delete: allow ds1 to stage into `.deleting/<op_id>/`, then fail on ds2
            # so reverse rollback of already-staged ds1 is exercised!
            if str(Path(src).resolve()) == fail_src_str and ".deleting" in str(dst):
                raise PermissionError(f"Simulated staging PermissionError on {src}")
            return real_replace(src, dst)

        monkeypatch.setattr("app.services.deletion_coordinator.os.replace", injected_replace)

        endpoint = (
            f"/api/projects/{ctx['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx['ds1_id']}?project_id={ctx['project_id']}"
        )
        resp = s1_client.delete(endpoint)
        assert resp.status_code in (409, 500)
        assert resp.status_code != 204
        assert resp.json()["code"] == "STAGING_PERMISSION_ERROR"

        # Original directories, 0o444/0o555 locks, and RAW SHA-256 digests 100% preserved
        assert ctx["d1_path"].is_dir() and ctx["d2_path"].is_dir()
        assert stat.S_IMODE(ctx["d1_path"].stat().st_mode) == 0o555
        assert stat.S_IMODE(ctx["d2_path"].stat().st_mode) == 0o555
        assert stat.S_IMODE(ctx["f1_path"].stat().st_mode) == 0o444
        assert stat.S_IMODE(ctx["f2_path"].stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(ctx["f1_path"]) == ctx["f1_sha"]
        assert WorkspaceGuard.compute_sha256(ctx["f2_path"]) == ctx["f2_sha"]
        assert not (upload_dir / ".deleting").exists()

        # SQLite rows 100% preserved
        assert test_db.query(Project).filter(Project.id == ctx["project_id"]).count() == 1
        assert test_db.query(Dataset).filter(Dataset.project_id == ctx["project_id"]).count() == 2
        assert test_db.query(Script).filter(Script.project_id == ctx["project_id"]).count() == 1

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_injection_b_sqlite_commit_operational_error_rolls_back_and_restores_raw_files(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        target_kind: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = self._seed_fault_project(s1_client, test_db)

        def boom_commit():
            raise OperationalError("COMMIT", {}, Exception("database is locked"))

        monkeypatch.setattr(test_db, "commit", boom_commit)

        endpoint = (
            f"/api/projects/{ctx['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx['ds1_id']}?project_id={ctx['project_id']}"
        )
        resp = s1_client.delete(endpoint)
        assert resp.status_code in (500, 503)
        assert resp.status_code != 204
        assert resp.json()["code"] == "DB_COMMIT_FAILED"

        # Staged folders were reverse-moved back to original paths with 0o444/0o555 + exact SHA-256
        assert ctx["d1_path"].is_dir() and ctx["d2_path"].is_dir()
        assert stat.S_IMODE(ctx["d1_path"].stat().st_mode) == 0o555
        assert stat.S_IMODE(ctx["d2_path"].stat().st_mode) == 0o555
        assert stat.S_IMODE(ctx["f1_path"].stat().st_mode) == 0o444
        assert stat.S_IMODE(ctx["f2_path"].stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(ctx["f1_path"]) == ctx["f1_sha"]
        assert WorkspaceGuard.compute_sha256(ctx["f2_path"]) == ctx["f2_sha"]
        assert not (upload_dir / ".deleting").exists()

        # SQLite transaction rolled back cleanly; all records intact
        test_db.expire_all()
        assert test_db.query(Project).filter(Project.id == ctx["project_id"]).count() == 1
        assert test_db.query(Dataset).filter(Dataset.project_id == ctx["project_id"]).count() == 2
        assert test_db.query(DatasetFile).count() == 2

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_injection_c1_post_commit_rmtree_failure_returns_500_and_reconciles_cleanly(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        target_kind: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = self._seed_fault_project(s1_client, test_db)

        real_rmtree = shutil.rmtree

        def failing_rmtree(_path, *args, **kwargs):
            raise PermissionError("Simulated transient post-commit rmtree failure")

        monkeypatch.setattr("app.services.deletion_coordinator.shutil.rmtree", failing_rmtree)

        endpoint = (
            f"/api/projects/{ctx['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx['ds1_id']}?project_id={ctx['project_id']}"
        )
        resp = s1_client.delete(endpoint)
        assert resp.status_code == 500
        body = resp.json()
        assert body["code"] == "POST_COMMIT_PURGE_FAILED"
        op_id = body["op_id"]
        assert body["reconciliation_status"] == "purge_pending"

        # Manifest and staged tombstone remain persisted on disk
        op_dir = upload_dir / ".deleting" / op_id
        manifest_file = op_dir / "manifest.json"
        assert manifest_file.is_file()
        persisted_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        assert persisted_manifest["state"] == "purge_pending"

        # Restore real rmtree and run crash reconciliation -> sees DB committed and finishes purge!
        monkeypatch.setattr("app.services.deletion_coordinator.shutil.rmtree", real_rmtree)
        rec_report = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
        assert rec_report["purged"] == [op_id]
        assert rec_report["quarantined"] == []
        assert not op_dir.exists()
        assert not (upload_dir / ".deleting").exists()

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_injection_c2_uncommitted_collision_and_permission_error_preserve_quarantined_tombstone(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        target_kind: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = self._seed_fault_project(s1_client, test_db)

        # --- Sub-case C2a: Uncommitted crash + original_path collision ---
        op_collision = "syn-op-collision-01"
        op_dir_col = upload_dir / ".deleting" / op_collision
        op_dir_col.mkdir(parents=True)

        target_ds_id = ctx["ds1_id"]
        orig_dir = ctx["d1_path"]
        staged_dir = op_dir_col / target_ds_id

        # Simulate crash after Phase 1 moved `orig_dir` -> `staged_dir` before DB commit
        os.chmod(orig_dir, 0o755)
        os.replace(orig_dir, staged_dir)
        os.chmod(staged_dir, 0o555)

        # Now create an occupying directory at `orig_dir` (path collision!)
        orig_dir.mkdir(parents=True)
        colliding_marker = orig_dir / "COLLISION_DO_NOT_OVERWRITE.txt"
        colliding_marker.write_text("occupied", encoding="utf-8")

        manifest_col = {
            "op_id": op_collision,
            "scope": target_kind,
            "target_id": ctx["project_id"] if target_kind == "project" else target_ds_id,
            "state": "db_committing",
            "created_at": "2026-12-08T00:00:00+00:00",
            "entries": [
                {
                    "dataset_id": target_ds_id,
                    "is_raw": True,
                    "folder_existed": True,
                    "original_path": str(orig_dir.resolve()),
                    "staged_path": str(staged_dir.resolve()),
                    "dir_mode": 0o555,
                    "subdir_modes": {},
                    "raw_file_hashes": {
                        ctx["f1_path"].name: {
                            "sha256": ctx["f1_sha"],
                            "size": (staged_dir / ctx["f1_path"].name).stat().st_size,
                            "mode": 0o444,
                        }
                    },
                }
            ],
        }
        manifest_col_path = op_dir_col / "manifest.json"
        manifest_col_path.write_text(json.dumps(manifest_col, indent=2), encoding="utf-8")

        caplog.set_level(logging.ERROR)
        report_col = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
        assert len(report_col["quarantined"]) == 1
        assert report_col["quarantined"][0]["op_id"] == op_collision
        assert report_col["quarantined"][0]["state"] == "quarantined_alert"
        assert "ORIGINAL_PATH_COLLISION" in report_col["quarantined"][0]["reason"]
        assert "QUARANTINED_ALERT" in caplog.text

        # Neither `original_path` nor `.deleting/<op_id>/` tombstone was overwritten or deleted!
        assert colliding_marker.read_text(encoding="utf-8") == "occupied"
        assert staged_dir.is_dir()
        assert WorkspaceGuard.compute_sha256(staged_dir / ctx["f1_path"].name) == ctx["f1_sha"]
        saved_col_manifest = json.loads(manifest_col_path.read_text(encoding="utf-8"))
        assert saved_col_manifest["state"] == "quarantined_alert"

        # --- Sub-case C2b: Uncommitted crash + persistent PermissionError/IO error during recovery ---
        op_perm = "syn-op-perm-02"
        op_dir_perm = upload_dir / ".deleting" / op_perm
        op_dir_perm.mkdir(parents=True)

        orig_dir_2 = ctx["d2_path"]
        staged_dir_2 = op_dir_perm / ctx["ds2_id"]
        os.chmod(orig_dir_2, 0o755)
        os.replace(orig_dir_2, staged_dir_2)
        os.chmod(staged_dir_2, 0o555)

        manifest_perm_path = op_dir_perm / "manifest.json"
        manifest_perm_path.write_text(
            json.dumps(
                {
                    "op_id": op_perm,
                    "scope": target_kind,
                    "target_id": ctx["project_id"] if target_kind == "project" else ctx["ds2_id"],
                    "state": "staging",
                    "created_at": "2026-12-08T00:00:00+00:00",
                    "entries": [
                        {
                            "dataset_id": ctx["ds2_id"],
                            "is_raw": True,
                            "folder_existed": True,
                            "original_path": str(orig_dir_2.resolve()),
                            "staged_path": str(staged_dir_2.resolve()),
                            "dir_mode": 0o555,
                            "subdir_modes": {},
                            "raw_file_hashes": {
                                ctx["f2_path"].name: {
                                    "sha256": ctx["f2_sha"],
                                    "size": (staged_dir_2 / ctx["f2_path"].name).stat().st_size,
                                    "mode": 0o444,
                                }
                            },
                        }
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        real_os_replace = os.replace

        def blocked_replace(_src, _dst):
            if str(_dst).endswith("manifest.json"):
                return real_os_replace(_src, _dst)
            raise PermissionError("Simulated persistent EACCES during uncommitted restore")

        monkeypatch.setattr("app.services.deletion_coordinator.os.replace", blocked_replace)

        caplog.clear()
        report_perm = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
        perm_item = next(q for q in report_perm["quarantined"] if q["op_id"] == op_perm)
        assert perm_item["state"] == "quarantined_alert"
        assert "RESTORE_RECOVERY_FAILED" in perm_item["reason"]
        assert "QUARANTINED_ALERT" in caplog.text

        # Staged directory, RAW file bytes, and manifest.json remain preserved verbatim
        assert staged_dir_2.is_dir()
        assert WorkspaceGuard.compute_sha256(staged_dir_2 / ctx["f2_path"].name) == ctx["f2_sha"]
        saved_perm_manifest = json.loads(manifest_perm_path.read_text(encoding="utf-8"))
        assert saved_perm_manifest["state"] == "quarantined_alert"

        # Unlock staged test fixtures in tmp_path so pytest tmp_path teardown succeeds cleanly
        WorkspaceGuard.unlock_for_deletion(staged_dir)
        WorkspaceGuard.unlock_for_deletion(staged_dir_2)

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_injection_d_cross_device_st_dev_mismatch_fails_closed_before_mutation(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        target_kind: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = self._seed_fault_project(s1_client, test_db)

        real_stat = os.stat
        d1_candidates = {
            os.path.normpath(str(ctx["d1_path"])),
            os.path.normpath(str(ctx["d1_path"].resolve())),
        }

        class _FakeCrossDevStat:
            def __init__(self, orig_stat):
                self._orig = orig_stat
                self.st_dev = orig_stat.st_dev + 9999

            def __getattr__(self, item):
                return getattr(self._orig, item)

        def fake_stat(path_arg, *args, **kwargs):
            st = real_stat(path_arg, *args, **kwargs)
            if isinstance(path_arg, (str, bytes, os.PathLike)):
                norm_arg = os.path.normpath(os.fsdecode(os.fspath(path_arg)))
                if norm_arg in d1_candidates:
                    return _FakeCrossDevStat(st)
            return st

        monkeypatch.setattr("app.services.deletion_coordinator.os.stat", fake_stat)

        endpoint = (
            f"/api/projects/{ctx['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx['ds1_id']}?project_id={ctx['project_id']}"
        )
        resp = s1_client.delete(endpoint)
        assert resp.status_code == 409
        assert resp.json()["code"] == "CROSS_DEVICE_STAGING_FORBIDDEN"

        # Zero `.deleting` created, zero filesystem or DB mutations
        assert not (upload_dir / ".deleting").exists()
        assert ctx["d1_path"].is_dir() and ctx["d2_path"].is_dir()
        assert WorkspaceGuard.compute_sha256(ctx["f1_path"]) == ctx["f1_sha"]
        assert WorkspaceGuard.compute_sha256(ctx["f2_path"]) == ctx["f2_sha"]
        assert test_db.query(Project).filter(Project.id == ctx["project_id"]).count() == 1
        assert test_db.query(Dataset).filter(Dataset.project_id == ctx["project_id"]).count() == 2


# ==============================================================================
# 4. Codex Review Regressions (P1-1..P1-5 + P2-1)
# ==============================================================================


class TestCodexReviewP1AndP2Regressions:
    """Dedicated synthetic regression tests for P1-1, P1-2, P1-3, P1-4, P1-5, and P2-1."""

    def test_p1_1_omitted_project_scope_fails_closed_across_api_chat_harness_mcp_and_llm_context(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        monkeypatch.delenv("ICDE_PROJECT_ID", raising=False)

        proj_a_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-A"}).json()["id"]
        proj_b_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-B"}).json()["id"]

        ds_a = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_A",
            filename="SYN_ADSL_A.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=proj_a_id,
        )
        sc_a = s1_client.post(
            "/api/scripts",
            json={
                "project_id": proj_a_id,
                "name": "syn_sc_a",
                "display_name": "SYN Script A",
                "description": "Scoped to Project A",
                "code": "def transform(df): return df.copy()\n",
            },
        ).json()
        ds_null = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_ADSL_NULL",
            filename="SYN_ADSL_NULL.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
        )
        sc_null = _seed_legacy_unassigned_script(test_db, name="syn_sc_null")

        conv_a = Conversation(title="SYN Conv A", project_id=proj_a_id)
        test_db.add(conv_a)
        test_db.commit()
        test_db.add(
            ChatMessage(
                conversation_id=conv_a.id,
                role="user",
                content="Confidential synthetic NSCLC prompt",
            )
        )
        test_db.commit()

        # 1. All project-scoped HTTP endpoints reject omitted project_id with PROJECT_SCOPE_REQUIRED
        unscoped_requests = [
            ("GET", "/api/datasets", {}),
            ("POST", "/api/datasets", {"json": {"name": "SYN_UNSCOPED_DS"}}),
            ("GET", f"/api/datasets/{ds_a['id']}", {}),
            ("DELETE", f"/api/datasets/{ds_a['id']}", {}),
            ("GET", f"/api/datasets/{ds_a['id']}/lineage", {}),
            ("GET", "/api/scripts", {}),
            ("GET", "/api/scripts/search?q=syn", {}),
            (
                "POST",
                "/api/scripts",
                {
                    "json": {
                        "name": "syn_unscoped_sc",
                        "display_name": "Unscoped",
                        "description": "Must fail closed",
                        "code": "def transform(df): return df",
                    }
                },
            ),
            ("GET", f"/api/scripts/{sc_a['id']}", {}),
            ("DELETE", f"/api/scripts/{sc_a['id']}", {}),
            ("GET", "/api/chat/conversations", {}),
            ("GET", f"/api/chat/conversations/{conv_a.id}", {}),
            ("DELETE", f"/api/chat/conversations/{conv_a.id}", {}),
            ("GET", "/api/chat/mentionables", {}),
            (
                "POST",
                "/api/chat/stream",
                {"json": {"message": "Unscoped stream", "provider": "openai", "mode": "chat"}},
            ),
            (
                "POST",
                "/api/chat/message",
                {"json": {"message": "Unscoped message", "provider": "openai"}},
            ),
            (
                "POST",
                "/api/harness/mcp",
                {
                    "json": {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "icde_list_datasets", "arguments": {}},
                    }
                },
            ),
        ]

        for method, url, kwargs in unscoped_requests:
            resp = getattr(s1_client, method.lower())(url, **kwargs)
            assert resp.status_code in (400, 422), f"{method} {url} -> {resp.status_code}: {resp.text}"
            assert "PROJECT_SCOPE_REQUIRED" in resp.json()["detail"], (
                f"Expected PROJECT_SCOPE_REQUIRED on {method} {url}, got {resp.text}"
            )

        # Verify Dataset A, Script A, and Conversation A were NOT deleted or mutated
        assert s1_client.get(f"/api/datasets/{ds_a['id']}?project_id={proj_a_id}").status_code == 200
        assert s1_client.get(f"/api/scripts/{sc_a['id']}?project_id={proj_a_id}").status_code == 200
        assert (
            s1_client.get(f"/api/chat/conversations/{conv_a.id}?project_id={proj_a_id}").status_code
            == 200
        )

        # Explicit unassigned_only=true remains accessible ONLY for legacy NULL pool
        unassigned_ds = s1_client.get("/api/datasets?unassigned_only=true").json()
        unassigned_sc = s1_client.get("/api/scripts?unassigned_only=true").json()
        assert [d["id"] for d in unassigned_ds] == [ds_null.id]
        assert [s["id"] for s in unassigned_sc] == [sc_null.id]

        # 2. Direct & JSON-RPC icde-mcp tools reject omitted project_id with PROJECT_SCOPE_REQUIRED
        unbound_tools = ICDEMCPTools(test_db, upload_dir=upload_dir, project_id=None)
        with pytest.raises(ProjectScopeRequiredError, match="PROJECT_SCOPE_REQUIRED"):
            unbound_tools.icde_list_datasets()
        with pytest.raises(ProjectScopeRequiredError, match="PROJECT_SCOPE_REQUIRED"):
            unbound_tools.icde_list_scripts()
        with pytest.raises(ProjectScopeRequiredError, match="PROJECT_SCOPE_REQUIRED"):
            unbound_tools.icde_inspect_dataset(ds_a["id"])

        unbound_rpc = ICDEMCPServer.from_session(
            test_db, upload_dir=upload_dir, project_id=None
        ).handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 77,
                "method": "tools/call",
                "params": {"name": "icde_list_datasets", "arguments": {}},
            }
        )
        assert unbound_rpc is not None
        assert unbound_rpc["result"]["isError"] is True
        assert unbound_rpc["result"]["structuredContent"]["code"] == "PROJECT_SCOPE_REQUIRED"

        # 3. LLMService.build_context rejects omitted project_id and excludes NULL / cross-project assets
        llm_svc = LLMService(test_db)
        with pytest.raises(ValueError, match="PROJECT_SCOPE_REQUIRED"):
            llm_svc.build_context(project_id=None)

        ctx_b = llm_svc.build_context(project_id=proj_b_id)
        assert ctx_b.available_datasets == []
        assert ctx_b.available_scripts == []

    def test_p1_2_manual_assignment_downstream_guard_and_strict_project_filtered_lineage(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

        proj_a_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-LINEAGE-A"}).json()["id"]
        proj_b_id = s1_client.post("/api/projects", json={"name": "SYN-PROJ-LINEAGE-B"}).json()["id"]

        # 1. Seed legacy unassigned parent + legacy unassigned derived child
        legacy_parent = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_LEGACY_PARENT",
            filename="SYN_LEGACY_PARENT.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
        )
        legacy_child = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_LEGACY_CHILD",
            filename="SYN_LEGACY_CHILD.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            source_dataset_id=legacy_parent.id,
        )
        test_db.add(
            DatasetLineage(
                id="syn-lin-legacy-1",
                parent_id=legacy_parent.id,
                child_id=legacy_child.id,
                relationship="DERIVED_FROM",
            )
        )
        test_db.commit()

        # Partial assignment of parent alone MUST fail closed (422) listing blocking downstream child ID
        partial_parent = s1_client.post(
            f"/api/datasets/{legacy_parent.id}/assign-project",
            json={"project_id": proj_b_id},
        )
        assert partial_parent.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in partial_parent.json()["detail"]
        assert "LINKED_DATASETS_SCOPE_MISMATCH" in partial_parent.json()["detail"]
        assert legacy_child.id in partial_parent.json()["detail"]

        # Partial assignment of child alone MUST also fail closed (422) listing blocking upstream parent ID
        partial_child = s1_client.post(
            f"/api/datasets/{legacy_child.id}/assign-project",
            json={"project_id": proj_b_id},
        )
        assert partial_child.status_code == 422
        assert legacy_parent.id in partial_child.json()["detail"]

        # Confirm zero silent mutation occurred
        test_db.expire_all()
        assert test_db.query(Dataset).filter(Dataset.id == legacy_parent.id).first().project_id is None
        assert test_db.query(Dataset).filter(Dataset.id == legacy_child.id).first().project_id is None

        # Explicit full-component assignment (naming linked dataset IDs explicitly) succeeds cleanly
        explicit_assign = s1_client.post(
            f"/api/datasets/{legacy_parent.id}/assign-project",
            json={
                "project_id": proj_b_id,
                "explicit_linked_dataset_ids": [legacy_child.id],
            },
        )
        assert explicit_assign.status_code == 200
        test_db.expire_all()
        assert (
            test_db.query(Dataset).filter(Dataset.id == legacy_parent.id).first().project_id
            == proj_b_id
        )
        assert (
            test_db.query(Dataset).filter(Dataset.id == legacy_child.id).first().project_id
            == proj_b_id
        )

        # 2. Plant stray cross-project & NULL lineage rows directly in SQLite and verify zero leakage
        ds_a_stray = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_SECRET_PROJ_A_ANCESTOR",
            filename="SYN_SECRET_A.csv",
            csv_text=_generate_syn_adsl_lung_csv(),
            project_id=proj_a_id,
        )
        ds_null_stray = _seed_legacy_unassigned_dataset(
            test_db,
            upload_dir,
            name="SYN_SECRET_NULL_DESCENDANT",
            filename="SYN_SECRET_NULL.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            source_dataset_id=legacy_parent.id,
        )
        parent_row = test_db.query(Dataset).filter(Dataset.id == legacy_parent.id).first()
        parent_row.parent_dataset_id = ds_a_stray["id"]
        test_db.add_all(
            [
                DatasetLineage(
                    id="syn-lin-stray-up",
                    parent_id=ds_a_stray["id"],
                    child_id=legacy_parent.id,
                    relationship="VERSION_OF",
                ),
                DatasetLineage(
                    id="syn-lin-stray-down",
                    parent_id=legacy_parent.id,
                    child_id=ds_null_stray.id,
                    relationship="DERIVED_FROM",
                ),
            ]
        )
        test_db.commit()

        # MCP `icde_inspect_dataset` bound to Project B returns ONLY same-project child, ZERO cross-project/NULL
        tools_b = ICDEMCPTools(test_db, upload_dir=upload_dir, project_id=proj_b_id)
        inspected = tools_b.icde_inspect_dataset(legacy_parent.id)
        assert inspected["lineage"]["ancestors"] == []
        assert [d["id"] for d in inspected["lineage"]["descendants"]] == [legacy_child.id]

        # REST `GET /api/datasets/{id}/lineage` bound to Project B also returns ZERO cross-project/NULL
        api_lineage = s1_client.get(
            f"/api/datasets/{legacy_parent.id}/lineage?project_id={proj_b_id}"
        )
        assert api_lineage.status_code == 200
        assert api_lineage.json()["ancestors"] == []
        assert [d["id"] for d in api_lineage.json()["descendants"]] == [legacy_child.id]

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_p1_3_and_p2_1_atomic_manifest_writes_dir_fsync_propagation_and_presnapshot_cleanup(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        target_kind: str,
    ):
        import errno

        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = TestF03FaultInjectionDeletion._seed_fault_project(s1_client, test_db)
        endpoint = (
            f"/api/projects/{ctx['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx['ds1_id']}?project_id={ctx['project_id']}"
        )

        # --- Sub-case P2-1: Read/hash error during snapshot leaves ZERO `.deleting/<op_id>/` directory ---
        def failing_sha256(_path):
            raise OSError(errno.EIO, "Simulated RAW file read error during pre-staging snapshot")

        with monkeypatch.context() as mp:
            mp.setattr("app.services.deletion_coordinator.WorkspaceGuard.compute_sha256", failing_sha256)
            snap_resp = s1_client.delete(endpoint)
            assert snap_resp.status_code == 500
            assert snap_resp.json()["code"] == "STAGING_IO_ERROR"
            assert not (upload_dir / ".deleting").exists()

        # --- Sub-case P1-3a: Verify atomic temp-file manifest replacement + pre-commit directory fsync failure ---
        observed_tmp_manifest_replaces: List[str] = []
        real_replace = os.replace
        real_fsync = os.fsync
        dir_fsync_calls = {"count": 0}

        def tracking_replace(src, dst):
            if "manifest.json.tmp." in str(src) and str(dst).endswith("manifest.json"):
                observed_tmp_manifest_replaces.append(str(src))
            return real_replace(src, dst)

        def failing_precommit_dir_fsync(fd: int):
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                dir_fsync_calls["count"] += 1
                # Fail on the 3rd directory fsync (during Phase 1/2 before SQLite commit)
                if dir_fsync_calls["count"] == 3:
                    raise OSError(errno.EIO, "Simulated directory fsync failure prior to DB commit")
            return real_fsync(fd)

        with monkeypatch.context() as mp:
            mp.setattr("app.services.deletion_coordinator.os.replace", tracking_replace)
            mp.setattr("app.services.deletion_coordinator.os.fsync", failing_precommit_dir_fsync)
            fsync_resp = s1_client.delete(endpoint)
            assert fsync_resp.status_code == 500
            assert fsync_resp.status_code != 204
            assert fsync_resp.json()["code"] in ("STAGING_IO_ERROR", "MANIFEST_FSYNC_ERROR")

        assert len(observed_tmp_manifest_replaces) >= 1
        # Rollback restored original directories, locks, hashes, and SQLite rows
        assert ctx["d1_path"].is_dir() and ctx["d2_path"].is_dir()
        assert WorkspaceGuard.compute_sha256(ctx["f1_path"]) == ctx["f1_sha"]
        assert WorkspaceGuard.compute_sha256(ctx["f2_path"]) == ctx["f2_sha"]
        assert not (upload_dir / ".deleting").exists()
        assert test_db.query(Project).filter(Project.id == ctx["project_id"]).count() == 1
        assert test_db.query(Dataset).filter(Dataset.project_id == ctx["project_id"]).count() == 2

        # --- Sub-case P1-3b: Post-commit directory fsync failure MUST NOT return HTTP 204 ---
        post_commit_state = {"purging_seen": False}
        real_write_manifest = __import__(
            "app.services.deletion_coordinator", fromlist=["_write_and_fsync_manifest"]
        )._write_and_fsync_manifest

        def spy_write_manifest(mpath, mdata):
            if mdata.get("state") == "purging":
                post_commit_state["purging_seen"] = True
            return real_write_manifest(mpath, mdata)

        def failing_postcommit_dir_fsync(fd: int):
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode) and post_commit_state["purging_seen"]:
                raise OSError(errno.EIO, "Simulated post-commit directory fsync failure")
            return real_fsync(fd)

        with monkeypatch.context() as mp:
            mp.setattr(
                "app.services.deletion_coordinator._write_and_fsync_manifest",
                spy_write_manifest,
            )
            mp.setattr("app.services.deletion_coordinator.os.fsync", failing_postcommit_dir_fsync)
            post_resp = s1_client.delete(endpoint)
            assert post_resp.status_code == 500
            assert post_resp.status_code != 204
            assert post_resp.json()["code"] == "POST_COMMIT_DURABILITY_FAILURE"
            assert post_resp.json()["manifest_persisted"] is False

    def test_p1_4_reconcile_prevalidates_all_staged_hashes_before_any_reverse_move(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        caplog: pytest.LogCaptureFixture,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        ctx = TestF03FaultInjectionDeletion._seed_fault_project(s1_client, test_db)

        op_id = "syn-op-p1-4-hash-tamper"
        op_dir = upload_dir / ".deleting" / op_id
        op_dir.mkdir(parents=True)

        staged_d1 = op_dir / ctx["ds1_id"]
        staged_d2 = op_dir / ctx["ds2_id"]

        # Move both RAW directories into `.deleting/<op_id>/` (simulating crash before Phase 2 DB commit)
        os.chmod(ctx["d1_path"], 0o755)
        os.replace(ctx["d1_path"], staged_d1)
        os.chmod(staged_d1, 0o555)

        os.chmod(ctx["d2_path"], 0o755)
        os.replace(ctx["d2_path"], staged_d2)
        os.chmod(staged_d2, 0o555)

        # Corrupt 1 byte inside staged_d2's RAW CSV while leaving staged_d1 untampered
        tampered_file = staged_d2 / ctx["f2_path"].name
        os.chmod(staged_d2, 0o755)
        os.chmod(tampered_file, 0o644)
        tampered_bytes = tampered_file.read_bytes() + b"#SYN-TAMPERED\n"
        tampered_file.write_bytes(tampered_bytes)
        os.chmod(tampered_file, 0o444)
        os.chmod(staged_d2, 0o555)
        tampered_sha = WorkspaceGuard.compute_sha256(tampered_file)
        assert tampered_sha != ctx["f2_sha"]

        manifest_path = op_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "op_id": op_id,
                    "scope": "project",
                    "target_id": ctx["project_id"],
                    "state": "db_committing",
                    "created_at": "2026-12-08T00:00:00+00:00",
                    "entries": [
                        {
                            "dataset_id": ctx["ds1_id"],
                            "is_raw": True,
                            "folder_existed": True,
                            "original_path": str(ctx["d1_path"]),
                            "staged_path": str(staged_d1),
                            "dir_mode": 0o555,
                            "subdir_modes": {},
                            "raw_file_hashes": {
                                ctx["f1_path"].name: {
                                    "sha256": ctx["f1_sha"],
                                    "size": (staged_d1 / ctx["f1_path"].name).stat().st_size,
                                    "mode": 0o444,
                                }
                            },
                        },
                        {
                            "dataset_id": ctx["ds2_id"],
                            "is_raw": True,
                            "folder_existed": True,
                            "original_path": str(ctx["d2_path"]),
                            "staged_path": str(staged_d2),
                            "dir_mode": 0o555,
                            "subdir_modes": {},
                            "raw_file_hashes": {
                                ctx["f2_path"].name: {
                                    "sha256": ctx["f2_sha"],
                                    "size": len(tampered_bytes),
                                    "mode": 0o444,
                                }
                            },
                        },
                    ],
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        caplog.set_level(logging.ERROR)
        report = reconcile_staged_deletions(test_db, upload_dir=upload_dir)

        assert report["restored"] == []
        assert report["purged"] == []
        assert len(report["quarantined"]) == 1
        assert report["quarantined"][0]["op_id"] == op_id
        assert report["quarantined"][0]["state"] == "quarantined_alert"
        assert "RAW_HASH_MISMATCH" in report["quarantined"][0]["reason"]
        assert "QUARANTINED_ALERT" in caplog.text

        # Crucial P1-4 invariant: ZERO reverse moves occurred — neither d1 nor tampered d2 moved to original_path!
        assert not ctx["d1_path"].exists()
        assert not ctx["d2_path"].exists()
        assert staged_d1.is_dir()
        assert staged_d2.is_dir()
        assert WorkspaceGuard.compute_sha256(staged_d1 / ctx["f1_path"].name) == ctx["f1_sha"]
        assert WorkspaceGuard.compute_sha256(tampered_file) == tampered_sha
        persisted = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert persisted["state"] == "quarantined_alert"
        assert "RAW_HASH_MISMATCH" in persisted["quarantine_reason"]

        WorkspaceGuard.unlock_for_deletion(staged_d1)
        WorkspaceGuard.unlock_for_deletion(staged_d2)

    @pytest.mark.parametrize("attack_mode", ["folder_symlink", "inner_symlink", "outside_upload_dir"])
    def test_p1_5_rejects_symlinks_and_unconfined_folder_paths_preserving_external_sentinel(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        attack_mode: str,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        external_dir = upload_dir.parent / f"syn_external_protected_{attack_mode}"
        external_dir.mkdir(parents=True, exist_ok=True)
        sentinel_file = external_dir / "SYN_SENTINEL_DO_NOT_TOUCH.csv"
        sentinel_file.write_text("SUBJID,ARM\nSYN-EXT-0001,PLACEBO\n", encoding="utf-8")
        sentinel_sha = WorkspaceGuard.compute_sha256(sentinel_file)

        proj = s1_client.post(
            "/api/projects",
            json={"name": f"SYN-PROJ-SYMLINK-{attack_mode}"},
        ).json()
        proj_id = proj["id"]

        ds = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_SYMLINK_TARGET",
            filename="SYN_TARGET.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=proj_id,
        )
        ds_row = test_db.query(Dataset).filter(Dataset.id == ds["id"]).first()
        legit_dir = Path(ds_row.folder_path)
        WorkspaceGuard.unlock_for_deletion(legit_dir)

        if attack_mode == "folder_symlink":
            shutil.rmtree(legit_dir)
            os.symlink(str(external_dir), str(legit_dir))
            expected_code = "SYMLINK_PATH_FORBIDDEN"
        elif attack_mode == "inner_symlink":
            os.symlink(str(external_dir), str(legit_dir / "nested_escape_link"))
            expected_code = "SYMLINK_PATH_FORBIDDEN"
        else:
            ds_row.folder_path = str(external_dir)
            test_db.commit()
            expected_code = "UNCONFINED_FOLDER_PATH_FORBIDDEN"

        # 1. Single-dataset DELETE fails closed (409, never 204)
        del_ds = s1_client.delete(f"/api/datasets/{ds['id']}?project_id={proj_id}")
        assert del_ds.status_code == 409
        assert del_ds.status_code != 204
        assert del_ds.json()["code"] == expected_code

        # 2. Project DELETE ALSO fails closed (409, never 204)
        del_proj = s1_client.delete(f"/api/projects/{proj_id}")
        assert del_proj.status_code == 409
        assert del_proj.status_code != 204
        assert del_proj.json()["code"] == expected_code

        # External directory & sentinel file are 100% untouched byte-for-byte, zero `.deleting` residue, DB preserved
        assert external_dir.is_dir()
        assert sentinel_file.is_file()
        assert WorkspaceGuard.compute_sha256(sentinel_file) == sentinel_sha
        assert not (upload_dir / ".deleting").exists()
        assert test_db.query(Project).filter(Project.id == proj_id).count() == 1
        assert test_db.query(Dataset).filter(Dataset.id == ds["id"]).count() == 1


class TestCodexRound2Regressions:
    """
    Dedicated regression suite for Codex Round 2 review blockers (`R2-P1-1` .. `R2-P1-3`):
    - R2-P1-1: Harness approval endpoints (`GET/POST /api/harness/approvals/{id}`),
      `OpenCodeHarnessAdapter.resolve_approval`, and `HarnessApprovalStore` require explicit
      `project_id` and block cross-project inspection/resolution with zero disclosure, zero DB
      mutation, and zero OpenCode permission forwarding (including legacy conversation-linked rows
      and idempotent pre-R2 `harness_approvals` schema migration).
    - R2-P1-2: `manifest.json` + directory `fsync` durability errors are never swallowed during
      quarantine transitions (`_mark_manifest_quarantined` in rollback & `reconcile_staged_deletions`)
      or post-commit `purge_pending` transitions.
    - R2-P1-3: `staged_path` is strictly confined inside `<UPLOAD_DIR>/.deleting/<op_id>/<leaf>`
      (`expected_op_id == op_dir.name`), protecting `.deleting/` root and sibling quarantined
      tombstones against tampered manifests.
    """

    def test_r2_p1_1_harness_approvals_require_project_scope_and_block_cross_project_read_or_resolve(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        tmp_path: Path,
    ):
        from app.harness.approval_store import (
            ApprovalProjectScopeRequiredError,
            ApprovalStore,
            CrossProjectApprovalAccessError,
            HarnessApprovalRecord,
        )
        from app.harness.events import utc_now_iso
        from app.harness.opencode_adapter import OpenCodeHarnessAdapter
        from app.routers.harness import get_harness_adapter

        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

        # 0. Verify idempotent SQLite migration on a pre-R2 `harness_approvals` table lacking `project_id`
        legacy_appr_db_path = tmp_path / "syn_legacy_pre_r2_approvals.db"
        raw_conn = sqlite3.connect(str(legacy_appr_db_path))
        raw_conn.execute(
            """
            CREATE TABLE harness_approvals (
                approval_id VARCHAR(64) PRIMARY KEY,
                action VARCHAR(120) NOT NULL,
                title VARCHAR(255) NOT NULL,
                summary TEXT NOT NULL,
                options_json TEXT NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'pending',
                selected_option VARCHAR(255),
                comment TEXT,
                conversation_id VARCHAR(36),
                session_id VARCHAR(128),
                permission_id VARCHAR(128),
                created_at VARCHAR(64) NOT NULL,
                resolved_at VARCHAR(64)
            )
            """
        )
        raw_conn.commit()
        raw_conn.close()

        mig_engine = create_engine(
            f"sqlite:///{legacy_appr_db_path}",
            connect_args={"check_same_thread": False},
        )
        MigSession = sessionmaker(autocommit=False, autoflush=False, bind=mig_engine)
        with MigSession() as mig_db:
            ApprovalStore(mig_db)
            cols = {
                row[1]
                for row in mig_db.execute(
                    text("PRAGMA table_info(harness_approvals)")
                ).fetchall()
            }
            assert "project_id" in cols
        mig_engine.dispose()

        # 1. Seed two isolated synthetic projects (`SYN-PROJ-APPR-A` and `SYN-PROJ-APPR-B`)
        proj_a = s1_client.post("/api/projects", json={"name": "SYN-PROJ-APPR-A"}).json()
        proj_b = s1_client.post("/api/projects", json={"name": "SYN-PROJ-APPR-B"}).json()
        proj_a_id = proj_a["id"]
        proj_b_id = proj_b["id"]

        conv_a = Conversation(
            id="syn-conv-appr-a",
            title="SYN NSCLC FAS Approval Turn",
            project_id=proj_a_id,
        )
        test_db.add(conv_a)
        test_db.commit()

        # Create a clinical approval checkpoint in Project A via `ICDEMCPTools`
        tools_a = ICDEMCPTools(
            test_db,
            upload_dir=upload_dir,
            conversation_id=conv_a.id,
            project_id=proj_a_id,
        )
        appr_payload = tools_a.icde_request_approval(
            action="confirm_syn_nsclc_fas",
            title="Confirm SYN-NSCLC-01 FAS Cohort (n=27)",
            summary="Sensitive Project A summary: exclude SYN-SUBJ-0007 protocol deviation.",
            options=["Confirm FAS (n=27)", "Reject"],
        )
        appr_a_id = appr_payload["approval"]["approval_id"]

        # Also create an OpenCode permission checkpoint in Project A
        store = ApprovalStore(test_db)
        store.create(
            approval_id="appr_syn_perm_a_01",
            action="bash",
            title="OpenCode Permission Required: bash",
            summary="Run SYN-NSCLC survival check",
            options=["Allow Once", "Reject"],
            project_id=proj_a_id,
            conversation_id=conv_a.id,
            session_id="ses_syn_proj_a",
            permission_id="perm_syn_proj_a",
        )

        # Also seed a legacy approval row with `project_id=None` linked to `conv_a.id`
        legacy_row = HarnessApprovalRecord(
            approval_id="appr_syn_legacy_conv_a",
            project_id=None,
            conversation_id=conv_a.id,
            action="legacy_fas_confirm",
            title="Legacy Conv-Scoped Project A Checkpoint",
            summary="Legacy Project A sensitive summary",
            options_json=json.dumps(["Approve", "Reject"]),
            status="pending",
            created_at=utc_now_iso(),
        )
        test_db.add(legacy_row)
        test_db.commit()

        # Store-level direct checks: omitted project_id & cross-project calls fail closed
        with pytest.raises(ApprovalProjectScopeRequiredError):
            store.get(appr_a_id)
        with pytest.raises(CrossProjectApprovalAccessError):
            store.get(appr_a_id, project_id=proj_b_id)
        with pytest.raises(CrossProjectApprovalAccessError):
            store.get("appr_syn_legacy_conv_a", project_id=proj_b_id)

        # Install a fresh adapter with a tracked mock OpenCode transport
        transport_calls: list[tuple] = []

        class _FakeOpenCodeTransport:
            async def check_health(self) -> bool:
                return True

            async def create_session(self, **_kwargs) -> str:
                return "ses_syn_proj_a"

            async def stream_prompt(self, **_kwargs):
                if False:
                    yield {}

            async def respond_permission(
                self,
                *,
                session_id: str,
                permission_id: str,
                response: str,
                remember: bool = False,
            ):
                transport_calls.append((session_id, permission_id, response, remember))
                return {"ok": True}

            async def aclose(self):
                return None

        adapter = OpenCodeHarnessAdapter(
            transport=_FakeOpenCodeTransport(),  # type: ignore[arg-type]
            upload_dir=upload_dir,
        )

        prev_override = app.dependency_overrides.get(get_harness_adapter)
        app.dependency_overrides[get_harness_adapter] = lambda: adapter
        try:
            # 2. Omitted `project_id` on GET and POST -> HTTP 422 PROJECT_SCOPE_REQUIRED
            get_no_proj = s1_client.get(f"/api/harness/approvals/{appr_a_id}")
            assert get_no_proj.status_code == 422
            assert "PROJECT_SCOPE_REQUIRED" in get_no_proj.json()["detail"]
            assert "SYN-SUBJ-0007" not in get_no_proj.text

            post_no_proj = s1_client.post(
                f"/api/harness/approvals/{appr_a_id}",
                json={"decision": "approved", "selected_option": "Confirm FAS (n=27)"},
            )
            assert post_no_proj.status_code == 422
            assert "PROJECT_SCOPE_REQUIRED" in post_no_proj.json()["detail"]

            # 3. Cross-project GET and POST from Project B -> HTTP 422 CROSS_PROJECT_APPROVAL_ACCESS_DENIED
            for target_id in (appr_a_id, "appr_syn_perm_a_01", "appr_syn_legacy_conv_a"):
                cross_get = s1_client.get(
                    f"/api/harness/approvals/{target_id}?project_id={proj_b_id}"
                )
                assert cross_get.status_code == 422
                assert "CROSS_PROJECT_APPROVAL_ACCESS_DENIED" in cross_get.json()["detail"]
                assert "CONVERSATION_PROJECT_MISMATCH" in cross_get.json()["detail"]
                assert "SYN-SUBJ-0007" not in cross_get.text
                assert "Legacy Project A" not in cross_get.text

                cross_post = s1_client.post(
                    f"/api/harness/approvals/{target_id}?project_id={proj_b_id}",
                    json={"decision": "approved", "selected_option": "Allow Once"},
                )
                assert cross_post.status_code == 422
                assert "CROSS_PROJECT_APPROVAL_ACCESS_DENIED" in cross_post.json()["detail"]
                assert "CONVERSATION_PROJECT_MISMATCH" in cross_post.json()["detail"]

            # Conflicting query vs body project_id also fails closed with 422
            conflict_post = s1_client.post(
                f"/api/harness/approvals/{appr_a_id}?project_id={proj_a_id}",
                json={
                    "decision": "approved",
                    "selected_option": "Confirm FAS (n=27)",
                    "project_id": proj_b_id,
                },
            )
            assert conflict_post.status_code == 422
            assert "CROSS_PROJECT_APPROVAL_ACCESS_DENIED" in conflict_post.json()["detail"]

            # Verify ZERO DB mutation and ZERO OpenCode permission forwarding occurred!
            test_db.expire_all()
            for target_id in (appr_a_id, "appr_syn_perm_a_01", "appr_syn_legacy_conv_a"):
                row = (
                    test_db.query(HarnessApprovalRecord)
                    .filter(HarnessApprovalRecord.approval_id == target_id)
                    .first()
                )
                assert row is not None
                assert row.status == "pending"
                assert row.resolved_at is None
            assert transport_calls == []

            # 4. Same-project GET and POST with Project A succeed cleanly (200)
            ok_get = s1_client.get(
                f"/api/harness/approvals/{appr_a_id}?project_id={proj_a_id}"
            )
            assert ok_get.status_code == 200
            assert ok_get.json()["project_id"] == proj_a_id
            assert ok_get.json()["status"] == "pending"

            ok_post_perm = s1_client.post(
                f"/api/harness/approvals/appr_syn_perm_a_01?project_id={proj_a_id}",
                json={"decision": "approved", "selected_option": "Allow Once"},
            )
            assert ok_post_perm.status_code == 200
            assert ok_post_perm.json()["status"] == "approved"
            assert len(transport_calls) == 1
            assert transport_calls[0][:3] == ("ses_syn_proj_a", "perm_syn_proj_a", "allow")

            ok_legacy = s1_client.post(
                f"/api/harness/approvals/appr_syn_legacy_conv_a",
                json={
                    "decision": "rejected",
                    "selected_option": "Reject",
                    "project_id": proj_a_id,
                },
            )
            assert ok_legacy.status_code == 200
            assert ok_legacy.json()["status"] == "rejected"

            # 5. Deleting Project A purges its `HarnessApprovalRecord` rows cleanly
            del_proj_a = s1_client.delete(f"/api/projects/{proj_a_id}")
            assert del_proj_a.status_code == 204
            test_db.expire_all()
            assert (
                test_db.query(HarnessApprovalRecord)
                .filter(HarnessApprovalRecord.project_id == proj_a_id)
                .count()
                == 0
            )
        finally:
            if prev_override is not None:
                app.dependency_overrides[get_harness_adapter] = prev_override
            else:
                app.dependency_overrides.pop(get_harness_adapter, None)

    @pytest.mark.parametrize("target_kind", ["project", "dataset"])
    def test_r2_p1_2_durability_fsync_errors_not_swallowed_in_quarantine_or_post_commit_purge_pending(
        self,
        s1_client: TestClient,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        target_kind: str,
    ):
        import errno
        from app.services import deletion_coordinator as dc
        from app.services.deletion_coordinator import ManifestDurabilityError

        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

        # --- Sub-case 1: Quarantine transition fails to persist/fsync manifest during rollback & reconciliation ---
        ctx1 = TestF03FaultInjectionDeletion._seed_fault_project(s1_client, test_db)
        endpoint1 = (
            f"/api/projects/{ctx1['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx1['ds1_id']}?project_id={ctx1['project_id']}"
        )
        real_write_manifest = dc._write_and_fsync_manifest
        real_replace = dc.os.replace
        stage_moves = {"count": 0}

        def collide_and_fail_quarantine_fsync_replace(src, dst):
            # Allow `manifest.json.tmp` -> `manifest.json`, and allow initial forward staging into `.deleting/`,
            # then simulate an original_path collision on reverse rollback!
            if str(src).endswith("manifest.json.tmp"):
                return real_write_manifest.__globals__["os"].replace(src, dst)
            src_str = str(src)
            dst_str = str(dst)
            if ".deleting" in dst_str and ".deleting" not in src_str:
                stage_moves["count"] += 1
                res = real_replace(src, dst)
                # Plant collision at original_path so rollback triggers `_mark_manifest_quarantined`
                Path(src_str).mkdir(parents=True, exist_ok=True)
                raise PermissionError(errno.EACCES, "Simulated staging abort after first dataset move")
            return real_replace(src, dst)

        def fail_quarantine_manifest_write(op_dir: Path, manifest: dict) -> None:
            if manifest.get("state") == "quarantined_alert":
                raise OSError(errno.EIO, "Simulated disk EIO while fsyncing quarantined_alert manifest")
            return real_write_manifest(op_dir, manifest)

        caplog.clear()
        with monkeypatch.context() as mp:
            mp.setattr("app.services.deletion_coordinator.os.replace", collide_and_fail_quarantine_fsync_replace)
            mp.setattr(
                "app.services.deletion_coordinator._write_and_fsync_manifest",
                fail_quarantine_manifest_write,
            )
            with caplog.at_level(logging.CRITICAL):
                resp_q = s1_client.delete(endpoint1)

        assert resp_q.status_code == 500
        assert resp_q.status_code != 204
        body_q = resp_q.json()
        assert body_q["code"] == "MANIFEST_DURABILITY_FAILURE"
        assert body_q["reconciliation_status"] == "quarantine_durability_failed"
        assert body_q["manifest_persisted"] is False
        assert "Simulated disk EIO" in body_q["durability_error"]
        assert any("CRITICAL_DURABILITY_ALERT" in rec.message for rec in caplog.records)

        # Reconciliation ALSO surfaces `manifest_persisted=False` & `durability_errors` (and raises when requested)
        with monkeypatch.context() as mp:
            mp.setattr(
                "app.services.deletion_coordinator._write_and_fsync_manifest",
                fail_quarantine_manifest_write,
            )
            rec_report = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
            assert len(rec_report["durability_errors"]) >= 1
            dur_op = next(
                op for op in rec_report["quarantined"] if op["op_id"] == body_q["op_id"]
            )
            assert dur_op["manifest_persisted"] is False
            assert dur_op["state"] == "quarantine_durability_failed"
            assert "Simulated disk EIO" in dur_op["durability_error"]

            with pytest.raises(ManifestDurabilityError):
                reconcile_staged_deletions(
                    test_db,
                    upload_dir=upload_dir,
                    raise_on_durability_error=True,
                )

        # Clean up sub-case 1 collision & tombstone so sub-case 2 starts clean
        for p in (upload_dir / ".deleting").iterdir():
            WorkspaceGuard.unlock_for_deletion(p)
            shutil.rmtree(p)

        # --- Sub-case 2: Post-commit Phase 3 `rmtree` fails AND `purge_pending` manifest fsync raises EIO ---
        ctx2 = TestF03FaultInjectionDeletion._seed_fault_project(s1_client, test_db)
        endpoint2 = (
            f"/api/projects/{ctx2['project_id']}"
            if target_kind == "project"
            else f"/api/datasets/{ctx2['ds1_id']}?project_id={ctx2['project_id']}"
        )

        def fail_rmtree(_path):
            raise PermissionError(errno.EACCES, "Simulated Phase 3 rmtree failure")

        def fail_purge_pending_manifest_write(op_dir: Path, manifest: dict) -> None:
            if manifest.get("state") == "purge_pending":
                raise OSError(errno.EIO, "Simulated disk EIO while fsyncing purge_pending manifest")
            return real_write_manifest(op_dir, manifest)

        caplog.clear()
        with monkeypatch.context() as mp:
            mp.setattr("app.services.deletion_coordinator.shutil.rmtree", fail_rmtree)
            mp.setattr(
                "app.services.deletion_coordinator._write_and_fsync_manifest",
                fail_purge_pending_manifest_write,
            )
            with caplog.at_level(logging.CRITICAL):
                resp_p = s1_client.delete(endpoint2)

        assert resp_p.status_code == 500
        assert resp_p.status_code != 204
        body_p = resp_p.json()
        assert body_p["code"] == "POST_COMMIT_DURABILITY_FAILURE"
        assert body_p["reconciliation_status"] == "purge_pending_durability_failed"
        assert body_p["manifest_persisted"] is False
        assert "Simulated disk EIO" in body_p["durability_error"]
        assert any("CRITICAL_DURABILITY_ALERT" in rec.message for rec in caplog.records)

        # Clean up staged files via normal reconciliation once disk EIO clears
        clean_rep = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
        assert clean_rep["durability_errors"] == []

    def test_r2_p1_3_staged_path_strictly_confined_to_own_op_dir_protecting_deleting_root_and_sibling_tombstones(
        self,
        test_db: Session,
        isolate_upload_and_secret_paths: dict,
    ):
        upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
        deleting_root = upload_dir / ".deleting"
        deleting_root.mkdir(parents=True, exist_ok=True)

        # 1. Create a legitimate sibling quarantined tombstone holding a `0o444` protected RAW clinical file
        sibling_op_dir = deleting_root / "syn-op-sibling-quarantined"
        sibling_ds_dir = sibling_op_dir / "ds-syn-sibling-01"
        (sibling_ds_dir / "raw").mkdir(parents=True, exist_ok=True)
        sibling_raw_file = sibling_ds_dir / "raw" / "SYN_PROTECTED_SIBLING_RAW.csv"
        sibling_raw_file.write_text(
            "STUDYID,SUBJID,ARM\nSYN-SIB-01,SYN-SUBJ-9001,EXPERIMENTAL\n",
            encoding="utf-8",
        )
        os.chmod(sibling_raw_file, 0o444)
        os.chmod(sibling_ds_dir / "raw", 0o555)
        sibling_sha = WorkspaceGuard.compute_sha256(sibling_raw_file)
        sibling_manifest_path = sibling_op_dir / "manifest.json"
        sibling_manifest_path.write_text(
            json.dumps(
                {
                    "op_id": "syn-op-sibling-quarantined",
                    "scope": "dataset",
                    "target_id": "ds-syn-sibling-01",
                    "state": "quarantined_alert",
                    "entries": [
                        {
                            "dataset_id": "ds-syn-sibling-01",
                            "original_path": str(upload_dir / "ds-syn-sibling-01"),
                            "staged_path": str(sibling_ds_dir),
                            "raw_files": [
                                {
                                    "rel_path": "raw/SYN_PROTECTED_SIBLING_RAW.csv",
                                    "sha256": sibling_sha,
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        # 2. Seed four tampered committed tombstones attempting to target:
        #    (a) `UPLOAD_DIR/.deleting` itself
        #    (b) `UPLOAD_DIR/.deleting/syn-op-sibling-quarantined` (sibling tombstone root)
        #    (c) `UPLOAD_DIR/.deleting/syn-op-sibling-quarantined/ds-syn-sibling-01` (leaf inside sibling tombstone)
        #    (d) `op_dir` itself (`UPLOAD_DIR/.deleting/syn-op-self-dir`) + an `op_id` spoofing case
        tampered_cases = [
            ("syn-op-attack-deleting-root", "syn-op-attack-deleting-root", str(deleting_root)),
            ("syn-op-attack-sibling-root", "syn-op-attack-sibling-root", str(sibling_op_dir)),
            ("syn-op-attack-sibling-leaf", "syn-op-attack-sibling-leaf", str(sibling_ds_dir)),
            (
                "syn-op-attack-self-opdir",
                "syn-op-attack-self-opdir",
                str(deleting_root / "syn-op-attack-self-opdir"),
            ),
            ("syn-op-attack-spoofed-id", "syn-op-sibling-quarantined", str(sibling_ds_dir)),
        ]

        for dir_name, claimed_op_id, malicious_staged_path in tampered_cases:
            bad_op_dir = deleting_root / dir_name
            bad_op_dir.mkdir(parents=True, exist_ok=True)
            (bad_op_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "op_id": claimed_op_id,
                        "scope": "dataset",
                        "target_id": f"ds-committed-nonexistent-{dir_name}",
                        "state": "purging",
                        "entries": [
                            {
                                "dataset_id": f"ds-committed-nonexistent-{dir_name}",
                                "original_path": str(upload_dir / f"ds-legit-{dir_name}"),
                                "staged_path": malicious_staged_path,
                                "raw_files": [],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

        # Also test uncommitted rollback branch with tampered staged_path pointing to sibling dataset
        live_ds = Dataset(
            id="ds-syn-uncommitted-tampered",
            name="SYN_UNCOMMITTED_TAMPERED",
            type=DatasetType.RAW,
            folder_path=str(upload_dir / "ds-syn-uncommitted-tampered"),
        )
        test_db.add(live_ds)
        test_db.commit()
        uncommitted_bad_dir = deleting_root / "syn-op-attack-uncommitted-sibling"
        uncommitted_bad_dir.mkdir(parents=True, exist_ok=True)
        (uncommitted_bad_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "op_id": "syn-op-attack-uncommitted-sibling",
                    "scope": "dataset",
                    "target_id": live_ds.id,
                    "state": "staging",
                    "entries": [
                        {
                            "dataset_id": live_ds.id,
                            "folder_existed": True,
                            "original_path": str(upload_dir / "ds-syn-uncommitted-tampered"),
                            "staged_path": str(sibling_ds_dir),
                            "raw_files": [],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        # 3. Run reconciliation and assert ZERO deletion/relocation of `.deleting/` or sibling tombstone!
        report = reconcile_staged_deletions(test_db, upload_dir=upload_dir)
        by_op = {op["op_id"]: op for op in report["quarantined"]}

        for dir_name, _, _ in tampered_cases:
            assert by_op[dir_name]["state"] == "quarantined_alert"
            if dir_name == "syn-op-attack-spoofed-id":
                assert "MANIFEST_OP_ID_MISMATCH" in by_op[dir_name]["reason"]
            else:
                assert "UNCONFINED_STAGED_PATH_FORBIDDEN" in by_op[dir_name]["reason"]

        assert by_op["syn-op-attack-uncommitted-sibling"]["state"] == "quarantined_alert"
        assert (
            "UNCONFINED_STAGED_PATH_FORBIDDEN"
            in by_op["syn-op-attack-uncommitted-sibling"]["reason"]
        )
        assert not (upload_dir / "ds-syn-uncommitted-tampered").exists()

        # `.deleting/` root and the sibling quarantined tombstone + `0o444` RAW file are 100% intact!
        assert deleting_root.is_dir()
        assert sibling_op_dir.is_dir()
        assert sibling_manifest_path.is_file()
        assert sibling_raw_file.is_file()
        assert WorkspaceGuard.compute_sha256(sibling_raw_file) == sibling_sha
        assert stat.S_IMODE(sibling_raw_file.stat().st_mode) == 0o444


def test_real_backend_uploads_directory_has_zero_test_residue():
    real_uploads = BASE_DIR / "uploads"
    residue = [p.name for p in real_uploads.iterdir() if p.name != ".gitkeep"]
    assert residue == [], f"Unexpected residue in backend/uploads: {residue}"
