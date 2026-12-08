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
from app.mcp.tools import CrossProjectToolAccessError, ICDEMCPTools
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.project import Project
from app.models.script import Script
from app.services.deletion_coordinator import reconcile_staged_deletions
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
    project_id: str | None,
    study_name: str = "SYN-STUDY",
    version_name: str = "v1.0",
) -> Dict:
    payload: Dict = {
        "name": name,
        "study_name": study_name,
        "version_name": version_name,
    }
    if project_id is not None:
        payload["project_id"] = project_id

    create_resp = client.post("/api/datasets", json=payload)
    assert create_resp.status_code == 201, create_resp.text
    ds = create_resp.json()

    upload_resp = client.post(
        f"/api/datasets/{ds['id']}/files",
        files={"files": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert upload_resp.status_code == 200, upload_resp.text

    detail_resp = client.get(f"/api/datasets/{ds['id']}")
    assert detail_resp.status_code == 200
    return detail_resp.json()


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

        # 4. Create legacy unassigned (`project_id IS NULL`) dataset & script
        ds_legacy = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_LEGACY_UNASSIGNED",
            filename="SYN_ADSL_LEGACY.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=None,
            study_name="SYN-LEGACY",
        )
        sc_legacy_resp = s1_client.post(
            "/api/scripts",
            json={
                "name": "syn_legacy_helper",
                "display_name": "Legacy Unassigned Script",
                "description": "Pre-S1 unassigned script",
                "code": "def transform(df): return df.copy()\n",
            },
        )
        assert sc_legacy_resp.status_code == 201
        sc_legacy_id = sc_legacy_resp.json()["id"]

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
        ds_unassigned = _upload_syn_csv_dataset(
            s1_client,
            name="SYN_ADSL_UNASSIGNED",
            filename="SYN_UNASSIGNED.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=None,
        )

        cross_ver = s1_client.put(
            f"/api/datasets/{ds_htn['id']}/relationship",
            json={
                "relationship_type": "version",
                "parent_dataset_id": ds_nsclc["id"],
                "version_name": "v2.0",
            },
        )
        assert cross_ver.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in cross_ver.json()["detail"]

        cross_der = s1_client.put(
            f"/api/datasets/{ds_htn['id']}/relationship",
            json={
                "relationship_type": "derived",
                "source_dataset_id": ds_nsclc["id"],
                "is_manual": True,
            },
        )
        assert cross_der.status_code == 422
        assert "CROSS_PROJECT_LINK_FORBIDDEN" in cross_der.json()["detail"]

        unassigned_cross = s1_client.put(
            f"/api/datasets/{ds_unassigned['id']}/relationship",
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
                f"/api/datasets/{ds_htn['id']}/derive",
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
        _upload_syn_csv_dataset(
            s1_client,
            name="SYN_UNASSIGNED_DS",
            filename="SYN_UNASSIGNED.csv",
            csv_text=_generate_syn_adsl_bp_csv(),
            project_id=None,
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
        s1_client.post(
            "/api/scripts",
            json={
                "name": "syn_null_script",
                "display_name": "Unassigned Script",
                "description": "NULL project script",
                "code": "def transform(df): return df.copy()\n",
            },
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
            else f"/api/datasets/{ctx['ds1_id']}"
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
            else f"/api/datasets/{ctx['ds1_id']}"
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
            else f"/api/datasets/{ctx['ds1_id']}"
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

        def blocked_replace(_src, _dst):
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
            else f"/api/datasets/{ctx['ds1_id']}"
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

    def test_real_backend_uploads_directory_has_zero_test_residue(self):
        real_uploads = BASE_DIR / "uploads"
        residue = [p.name for p in real_uploads.iterdir() if p.name != ".gitkeep"]
        assert residue == [], f"Unexpected residue in backend/uploads: {residue}"
