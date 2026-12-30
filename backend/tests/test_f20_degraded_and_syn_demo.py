"""
Automated 100% Synthetic (`SYN-*`) verification suite for PIS-F20 (`qitong/ICDE#20`)
including all Codex Round 1 hardening regressions (`P1-1`..`P1-6`, `P2-1`..`P2-3`):

- P1: `/api/chat/stream` (`mode="harness"`) emits `execution_mode="opencode_harness"` (`degraded_reason=None`)
  first frame and persists `execution_mode="opencode_harness"` to `ChatMessage`.
- P2 & P1-6: `/api/chat/stream` (`mode="harness"`) emits `execution_mode="direct_llm_fallback"` +
  whitelisted/sanitized `degraded_reason` when OpenCode is unavailable, persists both fields on
  `ChatMessage`, and replays them accurately on `GET /api/chat/conversations/{id}`.
- P3 & P2-2 & P2-3: `GET /api/harness/status` exposes all 6 MCP tools, returns `HTTP 404` on unknown
  `?project_id=...`, and verifies actual POSIX read-only disk permissions for `protected_raw_datasets`;
  `POST /api/projects/seed-synthetic-demo` rejects `reset` query/body params with `HTTP 422` and
  idempotently seeds `[SYNTHETIC DEMO]` `SYN-ONCO-2026`.
- P1-1: Pre-existing non-synthetic user project named `SYN-ONCO-2026` is NEVER hijacked, relabeled,
  or locked — `POST /api/projects/seed-synthetic-demo` fails closed with `HTTP 409`.
- P1-2: Mid-seed failure (e.g. `ScriptExecutor.execute_and_save` error) atomically cleans up partial
  artifacts (never returning `already_seeded` with empty `derived_datasets`), and subsequent retry
  self-heals to full `seeded` state with `SYN_ADSL_FAS_v2`, followed by `already_seeded` on call 3.
- P1-3: True multi-process concurrent `POST /api/projects/seed-synthetic-demo` calls against a shared
  SQLite DB and upload directory create exactly 1 project with 0 HTTP 500s and 0 `.lock` pollution.
- N1 & P1-4 & P1-5: Missing key / disabled provider / upstream errors and `OPENCODE_SERVER_URL`
  diagnostics strip `Bearer`/`sk-*` credentials, URL userinfo (`ops:pw123@...`), private IPs, ports,
  and internal paths across SSE frames, SQLite `chat_messages`, `/api/harness/status`, and
  `GET /api/chat/conversations/{id}` (including legacy dirty DB rows), with zero fabricated statistics.
- N2 & N3: `TrialAuthMiddleware` blocks unauthenticated requests (`HTTP 401`); `RAW 0o444` locks block
  writes; cross-project assets stay isolated; missing `project_id` fails closed (`HTTP 422`).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import textwrap
import time
from typing import Any, AsyncIterator, Dict, List

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.config as app_config
from app.database import get_db, init_db
from app.harness.approval_store import ApprovalStore
from app.harness.events import normalize_error_code, sanitize_diagnostic_message
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.project import Project
from app.models.script import Script
import app.routers.datasets as datasets_router
from app.routers.chat import get_llm_service
from app.routers.harness import get_harness_adapter
from app.services.file_parser import FileParser
from app.services.llm_service import LLMService
from app.services.script_executor import ExecutionResult, ScriptExecutor
import app.services.synthetic_demo_seeder as syn_seeder_mod
from app.services.synthetic_demo_seeder import (
    SYN_DEMO_BADGE,
    SYN_PROJECT_DESCRIPTION,
    SYN_SEED_KEY,
    SYN_STUDY_ID,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent

FORBIDDEN_FAKE_STATS = (
    "generateMockResponse",
    "450 subjects",
    "58.3",
    "1,234",
    "-2.45",
    "p < 0.001",
)


def _parse_sse_frames(raw_text: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            payload = line[6:].strip()
            if payload:
                frames.append(json.loads(payload))
    return frames


class _MockAvailableOpenCodeTransport:
    """Deterministic offline `OpenCodeTransport` double for P1 verification."""

    async def check_health(self) -> bool:
        return True

    async def create_session(self, *, title: str, directory: str, env: Dict[str, str]) -> str:
        return "ses_syn_f20_01"

    async def stream_prompt(
        self,
        *,
        session_id: str,
        prompt: str,
        provider_id: str,
        model_id: str,
        directory: str,
        env: Dict[str, str],
    ) -> AsyncIterator[Dict[str, Any]]:
        yield {
            "type": "tool_call",
            "call_id": "call_syn_01",
            "tool_name": "icde_list_datasets",
            "status": "completed",
            "summary": "Listed synthetic datasets in SYN-ONCO-2026",
            "output": {"count": 5},
        }
        yield {
            "type": "content",
            "content": "Verified synthetic cohort SYN-ONCO-2026 via deterministic MCP tool.",
        }

    async def respond_permission(
        self,
        *,
        session_id: str,
        permission_id: str,
        response: str,
        remember: bool = False,
    ) -> Dict[str, Any]:
        return {"forwarded": True}

    async def close(self) -> None:
        return None


class _FakeSyntheticLLMProvider:
    """Offline synthetic LLM provider double for P2 & N1 fallback stream verification."""

    model = "syn-gpt-test"

    def __init__(self, chunks: List[str] | None = None, error: Exception | None = None):
        self._chunks = chunks or []
        self._error = error

    async def stream_chat(self, messages: Any) -> AsyncIterator[str]:
        if self._error is not None:
            raise self._error
        for chunk in self._chunks:
            yield chunk


@pytest.fixture
def f20_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated SQLite engine, upload directory, and FastAPI app for F20 tests."""
    upload_dir = tmp_path / "f20_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    secret_file = tmp_path / ".icde_secret_key"

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(app_config, "SECRET_KEY_FILE", secret_file)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionMaker()

    test_app = create_app()
    test_app.dependency_overrides[get_db] = lambda: db

    try:
        yield {
            "app": test_app,
            "db": db,
            "upload_dir": upload_dir,
            "secret_file": secret_file,
        }
    finally:
        for ds in db.query(Dataset).all():
            WorkspaceGuard.unlock_for_deletion(ds)
        test_app.dependency_overrides.clear()
        db.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


class TestF20ExecutionModeReplayAndZeroLeakSanitization:
    """Covers P1, P2, N1, P1-4, P1-5, and P1-6."""

    def test_p1_and_p1_6_harness_available_persists_and_replays_opencode_harness_mode(
        self, f20_env
    ):
        app = f20_env["app"]
        adapter = OpenCodeHarnessAdapter(
            transport=_MockAvailableOpenCodeTransport(),
            upload_dir=f20_env["upload_dir"],
        )
        app.dependency_overrides[get_harness_adapter] = lambda: adapter

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-P1"}).json()

        resp = client.post(
            "/api/chat/stream",
            json={
                "message": "Check synthetic datasets in @SYN-PROJ-P1",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        assert frames[0] == {
            "type": "execution_mode",
            "execution_mode": "opencode_harness",
            "degraded_reason": None,
        }
        assert any(
            f["type"] == "tool_call" and f["tool_name"] == "icde_list_datasets" for f in frames
        )
        assert frames[-1]["type"] == "done"
        conv_id = frames[-1]["conversation_id"]

        # P1-6: Conversation history replay returns execution_mode="opencode_harness"
        hist_resp = client.get(
            f"/api/chat/conversations/{conv_id}?project_id={proj['id']}"
        )
        assert hist_resp.status_code == 200
        msgs = hist_resp.json()["messages"]
        assistant_msg = next(m for m in msgs if m["role"] == "assistant")
        assert assistant_msg["execution_mode"] == "opencode_harness"
        assert assistant_msg["degraded_reason"] is None

    def test_p2_and_p1_6_direct_llm_fallback_persists_and_replays_degraded_banner_metadata(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        app = f20_env["app"]
        db = f20_env["db"]

        unavailable_adapter = OpenCodeHarnessAdapter(upload_dir=f20_env["upload_dir"])
        monkeypatch.setattr(
            unavailable_adapter,
            "_is_local_binary_blocked_by_trial_mode",
            lambda: True,
        )
        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)

        llm_svc = LLMService(db, secret_key_file=f20_env["secret_file"])
        monkeypatch.setattr(
            llm_svc,
            "get_provider",
            lambda provider_name=None: _FakeSyntheticLLMProvider(
                chunks=["Plain-text advisory note on ", "SYN-SUBJ-0001..SYN-SUBJ-0100."]
            ),
        )

        app.dependency_overrides[get_harness_adapter] = lambda: unavailable_adapter
        app.dependency_overrides[get_llm_service] = lambda: llm_svc

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-P2"}).json()

        resp = client.post(
            "/api/chat/stream",
            json={
                "message": "Provide general study design guidance for SYN-ONCO-2026",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        assert frames[0]["type"] == "execution_mode"
        assert frames[0]["execution_mode"] == "direct_llm_fallback"
        assert "ICDE_TRIAL_MODE" in (frames[0]["degraded_reason"] or "")

        conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))

        # P1-6: Reloading conversation via GET /api/chat/conversations/{id} retains execution_mode & degraded_reason
        reloaded = client.get(
            f"/api/chat/conversations/{conv_id}?project_id={proj['id']}"
        )
        assert reloaded.status_code == 200
        assistant_msg = next(
            m for m in reloaded.json()["messages"] if m["role"] == "assistant"
        )
        assert assistant_msg["status"] == "success"
        assert assistant_msg["execution_mode"] == "direct_llm_fallback"
        assert "ICDE_TRIAL_MODE" in (assistant_msg["degraded_reason"] or "")

    def test_p1_4_p1_5_and_n1_zero_credential_or_private_url_leakage_across_sse_db_status_and_history(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        # 1) Direct unit check on P1-5 URL userinfo + private IP/port/path stripping
        leaked_input = "OpenCode server at https://ops:pw123@10.6.7.8:8443/internal is unreachable"
        scrubbed = sanitize_diagnostic_message(leaked_input)
        for secret_fragment in ("ops", "pw123", "10.6.7.8", "8443", "/internal"):
            assert secret_fragment not in scrubbed, f"Fragment {secret_fragment!r} leaked in {scrubbed!r}"

        app = f20_env["app"]
        db = f20_env["db"]

        # 2) P1-5: Configure OPENCODE_SERVER_URL with userinfo credentials + private IP
        monkeypatch.setenv(
            "OPENCODE_SERVER_URL",
            "http://ops:pw123@127.0.0.1:9/internal-opencode",
        )
        remote_unreachable_adapter = OpenCodeHarnessAdapter(upload_dir=f20_env["upload_dir"])
        llm_svc = LLMService(db, secret_key_file=f20_env["secret_file"])

        app.dependency_overrides[get_harness_adapter] = lambda: remote_unreachable_adapter
        app.dependency_overrides[get_llm_service] = lambda: llm_svc

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-SEC"}).json()

        status_resp = client.get(f"/api/harness/status?project_id={proj['id']}")
        assert status_resp.status_code == 200
        for frag in ("ops", "pw123", "127.0.0.1", ":9", "internal-opencode"):
            assert frag not in status_resp.text

        # 3) N1: Unconfigured key -> API_KEY_NOT_CONFIGURED, zero fake stats, zero URL leak in degraded_reason
        resp_no_key = client.post(
            "/api/chat/stream",
            json={
                "message": "analyze baseline demographics and efficacy endpoint",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert resp_no_key.status_code == 200
        for frag in ("ops", "pw123", "127.0.0.1", "internal-opencode", *FORBIDDEN_FAKE_STATS):
            assert frag not in resp_no_key.text
        frames_no_key = _parse_sse_frames(resp_no_key.text)
        assert frames_no_key[0]["execution_mode"] == "direct_llm_fallback"
        err_no_key = next(f for f in frames_no_key if f["type"] == "error")
        assert err_no_key["code"] == "API_KEY_NOT_CONFIGURED"

        # 4) P1-4: Upstream exception with Bearer sk-secret-123456 & https://ops:pw123@10.6.7.8:8443/internal
        monkeypatch.setattr(
            llm_svc,
            "get_provider",
            lambda provider_name=None: _FakeSyntheticLLMProvider(
                error=RuntimeError(
                    "Upstream 502 Authorization: Bearer sk-secret-123456 via https://ops:pw123@10.6.7.8:8443/internal"
                )
            ),
        )
        resp_upstream = client.post(
            "/api/chat/stream",
            json={
                "message": "analyze baseline demographics and efficacy endpoint",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert resp_upstream.status_code == 200
        sensitive_tokens = (
            "sk-secret-123456",
            "ops",
            "pw123",
            "10.6.7.8",
            "8443",
            "/internal",
        )
        for tok in sensitive_tokens:
            assert tok not in resp_upstream.text

        # Inspect raw SQLite rows directly: zero unredacted secrets persisted
        db.expire_all()
        all_msgs = db.query(ChatMessage).filter(ChatMessage.role == "assistant").all()
        assert len(all_msgs) >= 2
        for row in all_msgs:
            combined_db_text = f"{row.content or ''} {row.error_message or ''} {row.degraded_reason or ''}"
            for tok in sensitive_tokens:
                assert tok not in combined_db_text

        # Inject a simulated legacy pre-patch dirty DB row and verify GET /api/chat/conversations/{id} scrubs on read
        dirty_conv = Conversation(project_id=proj["id"], title="SYN Legacy Dirty Conv")
        db.add(dirty_conv)
        db.commit()
        db.refresh(dirty_conv)
        dirty_msg = ChatMessage(
            conversation_id=dirty_conv.id,
            role="assistant",
            content="Error connecting to https://ops:pw123@10.6.7.8:8443/internal",
            status="error",
            error_code="LLM_STREAM_ERROR",
            error_message="Bearer sk-secret-123456 rejected by https://ops:pw123@10.6.7.8:8443/internal",
            execution_mode="direct_llm_fallback",
            degraded_reason="Fallback from http://ops:pw123@192.168.1.50:7777/opencode",
        )
        db.add(dirty_msg)
        db.commit()

        conv_get = client.get(
            f"/api/chat/conversations/{dirty_conv.id}?project_id={proj['id']}"
        )
        assert conv_get.status_code == 200
        # UUIDs are random hex and may coincidentally contain a short port number.
        # Check the diagnostic fields that can actually disclose the legacy URL.
        diagnostic_text = " ".join(
            str(message.get(field) or "")
            for message in conv_get.json()["messages"]
            for field in ("content", "error_message", "degraded_reason")
        )
        for tok in (*sensitive_tokens, "192.168.1.50", "7777"):
            assert tok not in diagnostic_text


class TestF20SyntheticDemoHardeningAndGuards:
    """Covers P3, N2, N3, P1-1, P1-2, P1-3, P2-2, P2-3, and legacy SQLite migration."""

    def test_p1_1_refuses_to_hijack_existing_non_synthetic_same_name_project(self, f20_env):
        app = f20_env["app"]
        db = f20_env["db"]
        client = TestClient(app)

        # Investigator creates a project with name "SYN-ONCO-2026" via regular POST /api/projects
        user_proj = client.post(
            "/api/projects",
            json={
                "name": SYN_STUDY_ID,
                "description": "Investigator-Created Study Workspace (Not Demo Seeder)",
            },
        )
        assert user_proj.status_code == 201
        user_proj_id = user_proj.json()["id"]

        ds_resp = client.post(
            "/api/datasets",
            json={"name": "SYN_USER_CUSTOM_COHORT", "project_id": user_proj_id},
        )
        assert ds_resp.status_code == 201
        ds_id = ds_resp.json()["id"]
        csv_bytes = b"SUBJID,AGE\nSYN-USER-01,60\nSYN-USER-02,64\n"
        up_resp = client.post(
            f"/api/datasets/{ds_id}/files?project_id={user_proj_id}",
            files={"files": ("user_cohort.csv", io.BytesIO(csv_bytes), "text/csv")},
        )
        assert up_resp.status_code == 200

        # Calling POST /api/projects/seed-synthetic-demo MUST return HTTP 409 Conflict without touching user project
        seed_resp = client.post("/api/projects/seed-synthetic-demo")
        assert seed_resp.status_code == 409
        body = seed_resp.json()
        assert body["code"] == "SYNTHETIC_PROJECT_NAME_CONFLICT"

        db.expire_all()
        persisted_proj = db.query(Project).filter(Project.id == user_proj_id).first()
        assert persisted_proj is not None
        assert persisted_proj.synthetic_seed_key is None
        assert persisted_proj.description == "Investigator-Created Study Workspace (Not Demo Seeder)"
        assert SYN_DEMO_BADGE not in (persisted_proj.description or "")
        assert db.query(Dataset).filter(Dataset.project_id == user_proj_id).count() == 1

    def test_p1_2_mid_seed_failure_rolls_back_and_retry_self_heals_with_full_derived_datasets(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        real_execute_and_save = ScriptExecutor.execute_and_save
        fail_once = {"should_fail": True}

        def _flaky_execute_and_save(self, *args, **kwargs):
            if fail_once["should_fail"]:
                return ExecutionResult(
                    success=False,
                    error="Simulated transient ScriptExecutor subprocess failure",
                )
            return real_execute_and_save(self, *args, **kwargs)

        monkeypatch.setattr(ScriptExecutor, "execute_and_save", _flaky_execute_and_save)

        # 1st POST: fails with HTTP 500 and leaves zero half-baked project or orphan folders
        first_resp = client.post("/api/projects/seed-synthetic-demo")
        assert first_resp.status_code == 500
        db.expire_all()
        assert db.query(Project).filter(Project.synthetic_seed_key == SYN_SEED_KEY).count() == 0
        assert [p for p in upload_dir.iterdir() if p.name != ".gitkeep"] == []

        # 2nd POST (after transient failure clears): builds full suite with derived_datasets == ["SYN_ADSL_FAS_v2"]
        fail_once["should_fail"] = False
        second_resp = client.post("/api/projects/seed-synthetic-demo")
        assert second_resp.status_code == 200
        b2 = second_resp.json()
        assert b2["status"] == "seeded"
        assert b2["derived_datasets"] == ["SYN_ADSL_FAS_v2"]
        assert b2["project"]["dataset_count"] == 5

        # 3rd POST: returns already_seeded and still includes complete derived_datasets
        third_resp = client.post("/api/projects/seed-synthetic-demo")
        assert third_resp.status_code == 200
        b3 = third_resp.json()
        assert b3["status"] == "already_seeded"
        assert b3["project"]["id"] == b2["project"]["id"]
        assert b3["derived_datasets"] == ["SYN_ADSL_FAS_v2"]

        # Also simulate an interrupted partial DB state (derived dataset deleted after crash) -> next POST self-heals
        derived_row = (
            db.query(Dataset)
            .filter(
                Dataset.project_id == b2["project"]["id"],
                Dataset.name == "SYN_ADSL_FAS_v2",
            )
            .first()
        )
        assert derived_row is not None
        db.delete(derived_row)
        db.commit()

        healed_resp = client.post("/api/projects/seed-synthetic-demo")
        assert healed_resp.status_code == 200
        assert healed_resp.json()["status"] == "seeded"
        assert healed_resp.json()["derived_datasets"] == ["SYN_ADSL_FAS_v2"]

    def test_p1_3_true_multiprocess_concurrent_seeding_creates_single_project_with_zero_500s(
        self, tmp_path: Path
    ):
        db_file = tmp_path / "mp_syn_seed.db"
        mp_uploads = tmp_path / "mp_uploads"
        mp_uploads.mkdir(parents=True, exist_ok=True)
        mp_secret = tmp_path / ".mp_secret_key"

        # Pre-initialize schema on the shared file-backed SQLite database
        mp_engine = create_engine(
            f"sqlite:///{db_file}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        init_db(mp_engine)

        start_at = time.time() + 1.0
        worker_code = textwrap.dedent(
            f"""
            import json
            import os
            import sys
            import time
            from pathlib import Path

            os.environ["DATABASE_URL"] = "sqlite:///{db_file}"
            os.environ["ICDE_UPLOAD_DIR"] = "{mp_uploads}"
            os.environ["LLM_SECRET_KEY_FILE"] = "{mp_secret}"
            sys.path.insert(0, "{BACKEND_DIR}")

            import app.config as app_config
            import app.routers.datasets as datasets_router
            from app.main import create_app
            from fastapi.testclient import TestClient

            app_config.UPLOAD_DIR = Path("{mp_uploads}")
            datasets_router.UPLOAD_DIR = Path("{mp_uploads}")

            client = TestClient(create_app())
            now = time.time()
            if {start_at} > now:
                time.sleep({start_at} - now)

            resp = client.post("/api/projects/seed-synthetic-demo")
            print(json.dumps({{"status_code": resp.status_code, "body": resp.json()}}))
            """
        )

        procs = [
            subprocess.Popen(
                [sys.executable, "-c", worker_code],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]

        try:
            results = []
            for proc in procs:
                out, err = proc.communicate(timeout=45)
                assert proc.returncode == 0, f"Worker failed (rc={proc.returncode}): {err}"
                last_line = [ln for ln in out.strip().splitlines() if ln.strip()][-1]
                results.append(json.loads(last_line))

            assert all(r["status_code"] == 200 for r in results), f"Unexpected responses: {results}"
            project_ids = {r["body"]["project"]["id"] for r in results}
            assert len(project_ids) == 1, f"Expected single project_id across processes, got {project_ids}"
            statuses = [r["body"]["status"] for r in results]
            assert statuses.count("seeded") == 1
            assert statuses.count("already_seeded") == 3

            # Verify zero .lock files polluted mp_uploads
            lock_files = list(mp_uploads.rglob("*.lock"))
            assert lock_files == []

            SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=mp_engine)
            verify_db = SessionMaker()
            try:
                assert verify_db.query(Project).count() == 1
                assert verify_db.query(Dataset).count() == 5
            finally:
                for ds in verify_db.query(Dataset).all():
                    WorkspaceGuard.unlock_for_deletion(ds)
                verify_db.close()
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
            WorkspaceGuard.unlock_for_deletion(mp_uploads)
            mp_engine.dispose()

    def test_p3_p2_2_p2_3_and_n3_reset_422_status_404_real_readonly_check_and_isolation(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]

        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
        monkeypatch.delenv("OPENCODE_BINARY", raising=False)
        monkeypatch.setattr("shutil.which", lambda _: None)
        adapter = OpenCodeHarnessAdapter(upload_dir=upload_dir)
        app.dependency_overrides[get_harness_adapter] = lambda: adapter

        client = TestClient(app)

        # P2-2: Passing `reset` in query or JSON body MUST fail closed with HTTP 422
        assert client.post("/api/projects/seed-synthetic-demo?reset=true").status_code == 422
        assert client.post("/api/projects/seed-synthetic-demo?reset=false").status_code == 422
        assert (
            client.post(
                "/api/projects/seed-synthetic-demo",
                json={"reset": True},
            ).status_code
            == 422
        )

        # P2-3: Unknown project_id on GET /api/harness/status MUST return HTTP 404
        missing_status = client.get("/api/harness/status?project_id=nonexistent-syn-proj-999")
        assert missing_status.status_code == 404

        # Valid 1st & 2nd seed requests
        r1 = client.post("/api/projects/seed-synthetic-demo")
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "seeded"
        seeded_project_id = b1["project"]["id"]

        r2 = client.post("/api/projects/seed-synthetic-demo", json={})
        assert r2.status_code == 200
        assert r2.json()["status"] == "already_seeded"
        assert r2.json()["project"]["id"] == seeded_project_id

        # Verify SYN_ADSL_v1 SYN-SUBJ-0001..0100 and 0o444 / 0o555 locks
        subjid_re = re.compile(r"^SYN-SUBJ-\d{4}$")
        datasets = db.query(Dataset).filter(Dataset.project_id == seeded_project_id).all()
        adsl_v1_ds = next(d for d in datasets if d.name == "SYN_ADSL_v1")
        adsl_v1_csv = Path(adsl_v1_ds.files[0].file_path)
        adsl_v1_df = pd.read_csv(adsl_v1_csv)
        assert len(adsl_v1_df) == 100
        assert adsl_v1_df["SUBJID"].iloc[0] == "SYN-SUBJ-0001"
        assert adsl_v1_df["SUBJID"].iloc[-1] == "SYN-SUBJ-0100"

        for ds in datasets:
            csv_file = Path(ds.files[0].file_path)
            df = pd.read_csv(csv_file)
            for sid in df["SUBJID"].astype(str):
                assert subjid_re.match(sid)
            if ds.type == DatasetType.RAW:
                assert stat.S_IMODE(csv_file.stat().st_mode) == 0o444
                assert stat.S_IMODE(Path(ds.folder_path).stat().st_mode) == 0o555

        # P2-3: Verify `protected_raw_datasets` inspects actual disk POSIX read-only bits
        status_syn = client.get(f"/api/harness/status?project_id={seeded_project_id}").json()
        assert status_syn["protected_raw_datasets"] == 4

        os.chmod(adsl_v1_csv, 0o644)
        try:
            status_unlocked = client.get(
                f"/api/harness/status?project_id={seeded_project_id}"
            ).json()
            assert status_unlocked["protected_raw_datasets"] == 3
        finally:
            os.chmod(adsl_v1_csv, 0o444)

        # N3: Sibling empty project isolation + missing project_id 422
        empty_proj = client.post("/api/projects", json={"name": "SYN-PROJ-EMPTY"}).json()
        assert client.get(f"/api/datasets?project_id={empty_proj['id']}").json() == []
        assert (
            client.get(f"/api/harness/status?project_id={empty_proj['id']}").json()[
                "protected_raw_datasets"
            ]
            == 0
        )
        unscoped_chat = client.post(
            "/api/chat/stream",
            json={"message": "Unscoped harness turn", "provider": "openai", "mode": "harness"},
        )
        assert unscoped_chat.status_code == 422

    def test_n2_trial_auth_middleware_blocks_unauthenticated_seed_and_chat_stream(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-trial-bearer-2026")
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)

        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        assert client.post("/api/projects/seed-synthetic-demo").status_code == 401
        assert db.query(Project).count() == 0
        assert list(upload_dir.iterdir()) == []

        assert (
            client.post(
                "/api/chat/stream",
                json={
                    "message": "Attempt unauthenticated chat",
                    "provider": "openai",
                    "project_id": "syn-proj-unauth",
                    "mode": "harness",
                },
            ).status_code
            == 401
        )

        auth_seed = client.post(
            "/api/projects/seed-synthetic-demo",
            headers={"Authorization": "Bearer syn-trial-bearer-2026"},
        )
        assert auth_seed.status_code == 200
        assert auth_seed.json()["status"] == "seeded"

    def test_legacy_sqlite_schema_migrates_synthetic_seed_key_and_chat_execution_mode_columns(
        self, tmp_path: Path
    ):
        legacy_db_path = tmp_path / "legacy_pre_f20.db"
        legacy_engine = create_engine(f"sqlite:///{legacy_db_path}")
        try:
            with legacy_engine.begin() as conn:
                conn.execute(
                    text(
                        """
                        CREATE TABLE projects (
                            id VARCHAR(36) NOT NULL PRIMARY KEY,
                            name VARCHAR(255) NOT NULL,
                            description TEXT,
                            created_at DATETIME,
                            updated_at DATETIME
                        )
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        CREATE TABLE conversations (
                            id VARCHAR(36) NOT NULL PRIMARY KEY,
                            title VARCHAR(255),
                            project_id VARCHAR(36),
                            created_at DATETIME,
                            updated_at DATETIME
                        )
                        """
                    )
                )
                conn.execute(
                    text(
                        """
                        CREATE TABLE chat_messages (
                            id VARCHAR(36) NOT NULL PRIMARY KEY,
                            conversation_id VARCHAR(36) NOT NULL,
                            role VARCHAR(20) NOT NULL,
                            content TEXT NOT NULL,
                            mentions TEXT,
                            provider VARCHAR(50),
                            model VARCHAR(100),
                            tokens_used INTEGER,
                            status VARCHAR(20),
                            error_message TEXT,
                            created_at DATETIME
                        )
                        """
                    )
                )

            init_db(legacy_engine)

            with legacy_engine.connect() as conn:
                proj_cols = {
                    row[1] for row in conn.execute(text("PRAGMA table_info('projects')")).fetchall()
                }
                assert {"synthetic_seed_key", "synthetic_seed_manifest"}.issubset(proj_cols)

                cm_cols = {
                    row[1]
                    for row in conn.execute(text("PRAGMA table_info('chat_messages')")).fetchall()
                }
                assert {"error_code", "execution_mode", "degraded_reason"}.issubset(cm_cols)
        finally:
            legacy_engine.dispose()

    def test_f1_initial_seed_parse_error_leaves_zero_orphan_directories(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        """F1 (P1): Failure during initial CSV parsing rolls back DB and leaves 0 orphan directories."""
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]

        def _failing_parse_file(file_path, sheet_name=None):
            # Confirm directory & file were already created before parse_file is called
            assert Path(file_path).exists()
            raise RuntimeError("Simulated FileParser CSV corruption during initial seed")

        monkeypatch.setattr(FileParser, "parse_file", staticmethod(_failing_parse_file))

        failing_client = TestClient(app, raise_server_exceptions=False)
        resp = failing_client.post("/api/projects/seed-synthetic-demo")
        assert resp.status_code == 500

        db.expire_all()
        assert db.query(Project).count() == 0
        assert db.query(Dataset).count() == 0
        assert list(upload_dir.iterdir()) == [], (
            f"Expected zero orphan directories in {upload_dir}, found {list(upload_dir.iterdir())}"
        )

    def test_f2_in_place_repair_preserves_user_added_datasets_scripts_and_conversations(
        self, f20_env
    ):
        """
        F2 (P1): Repairing a damaged synthetic project restores missing official assets in place
        without purging `project_id`, user-added datasets/files, user scripts, or conversations.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        client = TestClient(app)

        # 1. Seed initial official synthetic project
        seed1 = client.post("/api/projects/seed-synthetic-demo")
        assert seed1.status_code == 200
        assert seed1.json()["status"] == "seeded"
        orig_project_id = seed1.json()["project"]["id"]

        # 2. Investigator adds custom dataset + CSV file, custom script, and conversation inside SYN-ONCO-2026
        ds_create = client.post(
            "/api/datasets",
            json={"name": "USER_CUSTOM", "project_id": orig_project_id},
        )
        assert ds_create.status_code == 201
        user_ds_id = ds_create.json()["id"]

        user_csv_bytes = b"SUBJID,BIOMARKER_SCORE\nSYN-SUBJ-0001,88.5\nSYN-SUBJ-0002,91.0\n"
        up_resp = client.post(
            f"/api/datasets/{user_ds_id}/files?project_id={orig_project_id}",
            files={"files": ("user_custom.csv", io.BytesIO(user_csv_bytes), "text/csv")},
        )
        assert up_resp.status_code == 200

        db.expire_all()
        user_ds_row = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert user_ds_row is not None
        user_csv_path = Path(user_ds_row.files[0].file_path)
        assert user_csv_path.exists()
        user_csv_sha = WorkspaceGuard.compute_sha256(user_csv_path)

        script_create = client.post(
            "/api/scripts",
            json={
                "name": "user_custom_subgroup_check",
                "display_name": "Investigator Custom Subgroup Check",
                "description": "Custom investigator script inside synthetic demo workspace",
                "language": "python",
                "code": "output_df = input_df.copy()\n",
                "project_id": orig_project_id,
            },
        )
        assert script_create.status_code == 201
        user_script_id = script_create.json()["id"]

        user_conv = Conversation(
            project_id=orig_project_id,
            title="Investigator Exploratory Notes on SYN-ONCO-2026",
        )
        db.add(user_conv)
        db.commit()
        db.refresh(user_conv)
        user_msg = ChatMessage(
            conversation_id=user_conv.id,
            role="user",
            content="Bookmarking SYN-SUBJ-0001 biomarker subgroup hypothesis.",
        )
        db.add(user_msg)
        db.commit()
        user_conv_id = user_conv.id

        # 3. Simulate missing official derived CSV (SYN_ADSL_FAS_v2) AND damaged official RAW CSV (SYN_ADLB_v1)
        fas_ds = (
            db.query(Dataset)
            .filter(Dataset.project_id == orig_project_id, Dataset.name == "SYN_ADSL_FAS_v2")
            .first()
        )
        assert fas_ds is not None
        fas_csv_path = Path(fas_ds.files[0].file_path)
        fas_csv_path.unlink()
        assert not fas_csv_path.exists()

        adlb_ds = (
            db.query(Dataset)
            .filter(Dataset.project_id == orig_project_id, Dataset.name == "SYN_ADLB_v1")
            .first()
        )
        assert adlb_ds is not None
        WorkspaceGuard.unlock_for_deletion(adlb_ds)
        Path(adlb_ds.files[0].file_path).unlink()

        # 4. Trigger POST /api/projects/seed-synthetic-demo -> in-place repair!
        repair_resp = client.post("/api/projects/seed-synthetic-demo")
        assert repair_resp.status_code == 200
        repair_body = repair_resp.json()
        assert repair_body["status"] == "seeded"
        assert repair_body["project"]["id"] == orig_project_id
        assert "SYN_ADSL_FAS_v2" in repair_body["derived_datasets"]
        assert "SYN_ADLB_v1" in repair_body["raw_datasets"]

        # 5. Verify official tables restored AND all user-added assets 100% intact
        db.expire_all()
        restored_fas = (
            db.query(Dataset)
            .filter(Dataset.project_id == orig_project_id, Dataset.name == "SYN_ADSL_FAS_v2")
            .first()
        )
        assert restored_fas is not None and Path(restored_fas.files[0].file_path).exists()

        restored_adlb = (
            db.query(Dataset)
            .filter(Dataset.project_id == orig_project_id, Dataset.name == "SYN_ADLB_v1")
            .first()
        )
        assert restored_adlb is not None
        restored_adlb_file = Path(restored_adlb.files[0].file_path)
        assert restored_adlb_file.exists()
        assert (restored_adlb_file.stat().st_mode & 0o777) == 0o444

        surviving_user_ds = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert surviving_user_ds is not None
        assert user_csv_path.exists()
        assert WorkspaceGuard.compute_sha256(user_csv_path) == user_csv_sha

        surviving_user_script = db.query(Script).filter(Script.id == user_script_id).first()
        assert surviving_user_script is not None

        conv_check = client.get(
            f"/api/chat/conversations/{user_conv_id}?project_id={orig_project_id}"
        )
        assert conv_check.status_code == 200
        assert len(conv_check.json()["messages"]) == 1
        assert "SYN-SUBJ-0001" in conv_check.json()["messages"][0]["content"]

        # Subsequent call returns already_seeded on the exact same project_id
        seed3 = client.post("/api/projects/seed-synthetic-demo")
        assert seed3.status_code == 200
        assert seed3.json()["status"] == "already_seeded"
        assert seed3.json()["project"]["id"] == orig_project_id

    def test_f3_zero_leak_for_key_param_ipv6_schemeless_internal_host_and_abs_paths(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        """
        F3 (P1): Whitelisted error summaries + hardened `sanitize_diagnostic_message` leave zero traces
        of `key=ghi789`, `[fd00::1]:8080/internal`, `internal-api.local:8443/private`, or `/private/config/secrets.py`.
        """
        raw_leak = (
            "Gateway error with key=ghi789 calling [fd00::1]:8080/internal "
            "via internal-api.local:8443/private (bare fd00::1) from /private/config/secrets.py "
            r"and C:\secrets\prod.env"
        )
        scrubbed = sanitize_diagnostic_message(raw_leak)
        forbidden_fragments = (
            "ghi789",
            "fd00::1",
            "8080",
            "internal-api.local",
            "8443",
            "/private",
            "secrets.py",
            "prod.env",
        )
        for frag in forbidden_fragments:
            assert frag not in scrubbed, f"Fragment {frag!r} leaked in {scrubbed!r}"

        app = f20_env["app"]
        db = f20_env["db"]
        unavailable_adapter = OpenCodeHarnessAdapter(upload_dir=f20_env["upload_dir"])
        monkeypatch.setattr(
            unavailable_adapter,
            "_is_local_binary_blocked_by_trial_mode",
            lambda: True,
        )
        llm_svc = LLMService(db, secret_key_file=f20_env["secret_file"])
        monkeypatch.setattr(
            llm_svc,
            "get_provider",
            lambda provider_name=None: _FakeSyntheticLLMProvider(
                error=RuntimeError(raw_leak)
            ),
        )
        app.dependency_overrides[get_harness_adapter] = lambda: unavailable_adapter
        app.dependency_overrides[get_llm_service] = lambda: llm_svc

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-F3"}).json()

        stream_resp = client.post(
            "/api/chat/stream",
            json={
                "message": "Summarize synthetic cohort SYN-ONCO-2026",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert stream_resp.status_code == 200
        for frag in forbidden_fragments:
            assert frag not in stream_resp.text

        frames = _parse_sse_frames(stream_resp.text)
        err_frame = next(f for f in frames if f["type"] == "error")
        assert err_frame["code"] == "LLM_STREAM_ERROR"

        # Check persisted DB rows AND legacy pre-patch dirty DB rows via GET /api/chat/conversations/{id}
        db.expire_all()
        for row in db.query(ChatMessage).all():
            combined = f"{row.content or ''} {row.error_message or ''} {row.degraded_reason or ''}"
            for frag in forbidden_fragments:
                assert frag not in combined

        legacy_conv = Conversation(project_id=proj["id"], title="SYN Dirty F3 Conv")
        db.add(legacy_conv)
        db.commit()
        db.refresh(legacy_conv)
        db.add(
            ChatMessage(
                conversation_id=legacy_conv.id,
                role="assistant",
                content=raw_leak,
                status="error",
                error_code="LLM_STREAM_ERROR",
                error_message=raw_leak,
                execution_mode="direct_llm_fallback",
                degraded_reason=raw_leak,
            )
        )
        db.commit()

        hist_resp = client.get(
            f"/api/chat/conversations/{legacy_conv.id}?project_id={proj['id']}"
        )
        assert hist_resp.status_code == 200
        for frag in forbidden_fragments:
            assert frag not in hist_resp.text

    def test_f4_protected_raw_count_enforces_workspace_root_confinement_and_no_symlink_components(
        self, f20_env, tmp_path: Path
    ):
        """
        F4 (P2): `count_verified_protected_raw_datasets` rejects external read-only files (`folder_path=None`
        or outside `workspace_root`) and rejects symlinked parent/child directories.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        adapter = OpenCodeHarnessAdapter(upload_dir=upload_dir)
        app.dependency_overrides[get_harness_adapter] = lambda: adapter

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-F4"}).json()
        proj_id = proj["id"]

        # Create an external read-only folder + file OUTSIDE upload_dir
        outside_dir = tmp_path / "external_readonly_dir"
        outside_dir.mkdir(parents=True, exist_ok=True)
        outside_csv = outside_dir / "ext_raw.csv"
        outside_csv.write_text("SUBJID,AGE\nSYN-EXT-01,50\n", encoding="utf-8")
        os.chmod(outside_csv, 0o444)
        os.chmod(outside_dir, 0o555)

        # Create a genuine read-only folder INSIDE upload_dir, plus a symlink pointing to it
        inside_real_dir = upload_dir / "real_locked_target"
        inside_real_dir.mkdir(parents=True, exist_ok=True)
        inside_real_csv = inside_real_dir / "inside.csv"
        inside_real_csv.write_text("SUBJID,AGE\nSYN-IN-01,52\n", encoding="utf-8")
        os.chmod(inside_real_csv, 0o444)
        os.chmod(inside_real_dir, 0o555)

        sym_to_outside = upload_dir / "sym_outside_dir"
        sym_to_outside.symlink_to(outside_dir)

        sym_parent_inside = upload_dir / "sym_inside_dir"
        sym_parent_inside.symlink_to(inside_real_dir)

        try:
            # 1) folder_path=None pointing to external 0o444 file
            ds_null_folder = Dataset(
                name="SYN_BAD_NULL_FOLDER",
                type=DatasetType.RAW,
                project_id=proj_id,
                folder_path=None,
            )
            db.add(ds_null_folder)
            db.flush()
            db.add(
                DatasetFile(
                    dataset_id=ds_null_folder.id,
                    file_name="ext_raw.csv",
                    original_name="ext_raw.csv",
                    file_path=str(outside_csv),
                    file_type="csv",
                    file_size=26,
                    parse_status="parsed",
                )
            )

            # 2) folder_path outside upload_dir
            ds_outside = Dataset(
                name="SYN_BAD_OUTSIDE_FOLDER",
                type=DatasetType.RAW,
                project_id=proj_id,
                folder_path=str(outside_dir),
            )
            db.add(ds_outside)
            db.flush()
            db.add(
                DatasetFile(
                    dataset_id=ds_outside.id,
                    file_name="ext_raw.csv",
                    original_name="ext_raw.csv",
                    file_path=str(outside_csv),
                    file_type="csv",
                    file_size=26,
                    parse_status="parsed",
                )
            )

            # 3) Symlink inside upload_dir pointing outside
            ds_sym_ext = Dataset(
                name="SYN_BAD_SYM_EXT",
                type=DatasetType.RAW,
                project_id=proj_id,
                folder_path=str(sym_to_outside),
            )
            db.add(ds_sym_ext)
            db.flush()
            db.add(
                DatasetFile(
                    dataset_id=ds_sym_ext.id,
                    file_name="ext_raw.csv",
                    original_name="ext_raw.csv",
                    file_path=str(sym_to_outside / "ext_raw.csv"),
                    file_type="csv",
                    file_size=26,
                    parse_status="parsed",
                )
            )

            # 4) Symlink parent inside upload_dir pointing to another inside folder
            ds_sym_int = Dataset(
                name="SYN_BAD_SYM_INT",
                type=DatasetType.RAW,
                project_id=proj_id,
                folder_path=str(sym_parent_inside),
            )
            db.add(ds_sym_int)
            db.flush()
            db.add(
                DatasetFile(
                    dataset_id=ds_sym_int.id,
                    file_name="inside.csv",
                    original_name="inside.csv",
                    file_path=str(sym_parent_inside / "inside.csv"),
                    file_type="csv",
                    file_size=25,
                    parse_status="parsed",
                )
            )
            db.commit()

            status_before = client.get(f"/api/harness/status?project_id={proj_id}")
            assert status_before.status_code == 200
            assert status_before.json()["protected_raw_datasets"] == 0

            # Now upload 1 genuine confined non-symlink RAW dataset -> count becomes exactly 1
            good_ds = client.post(
                "/api/datasets",
                json={"name": "SYN_GOOD_CONFINED_RAW", "project_id": proj_id},
            )
            assert good_ds.status_code == 201
            good_up = client.post(
                f"/api/datasets/{good_ds.json()['id']}/files?project_id={proj_id}",
                files={
                    "files": (
                        "good.csv",
                        io.BytesIO(b"SUBJID,AGE\nSYN-GOOD-01,61\n"),
                        "text/csv",
                    )
                },
            )
            assert good_up.status_code == 200

            status_after = client.get(f"/api/harness/status?project_id={proj_id}")
            assert status_after.status_code == 200
            assert status_after.json()["protected_raw_datasets"] == 1
        finally:
            if sym_to_outside.is_symlink():
                sym_to_outside.unlink()
            if sym_parent_inside.is_symlink():
                sym_parent_inside.unlink()
            WorkspaceGuard.unlock_for_deletion(outside_dir)
            WorkspaceGuard.unlock_for_deletion(inside_real_dir)

    def test_f6_project_create_and_update_reject_reserved_synthetic_seed_key_with_422(
        self, f20_env
    ):
        """F6 (P2): `POST /api/projects` and `PUT /api/projects/{id}` reject `synthetic_seed_key` with HTTP 422."""
        client = TestClient(f20_env["app"])
        db = f20_env["db"]

        bad_create = client.post(
            "/api/projects",
            json={"name": "ordinary", "synthetic_seed_key": SYN_SEED_KEY},
        )
        assert bad_create.status_code == 422
        assert (
            client.post(
                "/api/projects",
                json={"name": "ordinary", "synthetic_seed_manifest": "{}"},
            ).status_code
            == 422
        )
        assert db.query(Project).count() == 0

        good_create = client.post(
            "/api/projects",
            json={"name": "SYN-ORDINARY-CLEAN"},
        )
        assert good_create.status_code == 201
        proj_id = good_create.json()["id"]

        bad_update = client.put(
            f"/api/projects/{proj_id}",
            json={"name": "SYN-ORDINARY-UPDATED", "synthetic_seed_key": SYN_SEED_KEY},
        )
        assert bad_update.status_code == 422
        assert (
            client.put(
                f"/api/projects/{proj_id}",
                json={"name": "SYN-ORDINARY-UPDATED", "synthetic_seed_manifest": "{}"},
            ).status_code
            == 422
        )
        db.expire_all()
        row = db.query(Project).filter(Project.id == proj_id).first()
        assert (
            row is not None
            and row.synthetic_seed_key is None
            and row.synthetic_seed_manifest is None
        )

    def test_r3_p1_1_manifest_prevents_deleting_overwriting_or_locking_same_name_user_assets(
        self, f20_env
    ):
        """
        R3 P1-1: Reproduces Codex PoC — after official `SYN_ADAE_v1` (and/or official `syn_*` script)
        is deleted and an investigator creates a custom dataset named `SYN_ADAE_v1` (with `user.csv`)
        and custom script with an official name, `POST /api/projects/seed-synthetic-demo` MUST fail
        closed with HTTP 409 (`SYNTHETIC_ASSET_CONFLICT`) leaving user dataset, `user.csv`, permissions,
        and user script 100% untouched.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        # 1. Seed initial official synthetic project and verify persisted manifest
        seed_resp = client.post("/api/projects/seed-synthetic-demo")
        assert seed_resp.status_code == 200
        proj_id = seed_resp.json()["project"]["id"]

        db.expire_all()
        proj_row = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_row is not None and proj_row.synthetic_seed_manifest
        manifest = json.loads(proj_row.synthetic_seed_manifest)
        official_adae_id = manifest["raw"]["SYN_ADAE_v1"]
        official_script_id = manifest["scripts"]["syn_grade3_ae_listing"]

        # 2. Delete official SYN_ADAE_v1 dataset & official syn_grade3_ae_listing script
        del_ds = client.delete(f"/api/datasets/{official_adae_id}?project_id={proj_id}")
        assert del_ds.status_code == 204
        del_sc = client.delete(f"/api/scripts/{official_script_id}?project_id={proj_id}")
        assert del_sc.status_code == 204

        # 3. Investigator creates a custom DERIVED dataset named SYN_ADAE_v1 (with user.csv) and custom script
        user_ds_dir = upload_dir / "user-custom-adae-folder"
        user_ds_dir.mkdir(parents=True, exist_ok=True)
        user_csv = user_ds_dir / "user.csv"
        user_csv_bytes = b"SUBJID,CUSTOM_AE_FLAG\nSYN-USER-0001,1\nSYN-USER-0002,0\n"
        user_csv.write_bytes(user_csv_bytes)
        os.chmod(user_csv, 0o644)
        user_csv_sha = WorkspaceGuard.compute_sha256(user_csv)

        user_ds = Dataset(
            name="SYN_ADAE_v1",
            description="Investigator custom derived AE table",
            type=DatasetType.DERIVED,
            project_id=proj_id,
            folder_path=str(user_ds_dir),
            row_count=2,
            column_count=2,
            file_count=1,
            total_size=len(user_csv_bytes),
        )
        db.add(user_ds)
        db.flush()
        user_ds_id = user_ds.id
        db.add(
            DatasetFile(
                dataset_id=user_ds_id,
                file_name="user.csv",
                original_name="user.csv",
                file_path=str(user_csv),
                file_type="csv",
                file_size=len(user_csv_bytes),
                row_count=2,
                column_count=2,
                parse_status="parsed",
            )
        )
        db.commit()

        user_sc_resp = client.post(
            "/api/scripts",
            json={
                "name": "syn_grade3_ae_listing",
                "display_name": "Investigator Custom Grade 3 Script",
                "description": "Custom investigator logic that must never be overwritten",
                "language": "python",
                "code": "def transform(df):\n    return df.head(1)\n",
                "project_id": proj_id,
            },
        )
        assert user_sc_resp.status_code == 201
        user_sc_id = user_sc_resp.json()["id"]

        # 4. Calling seed-synthetic-demo MUST fail closed with HTTP 409 and leave user assets untouched
        conflict_resp = client.post("/api/projects/seed-synthetic-demo")
        assert conflict_resp.status_code == 409
        assert conflict_resp.json()["code"] == "SYNTHETIC_ASSET_CONFLICT"

        db.expire_all()
        surviving_ds = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert surviving_ds is not None
        assert surviving_ds.type == DatasetType.DERIVED
        assert user_csv.exists()
        assert WorkspaceGuard.compute_sha256(user_csv) == user_csv_sha
        # Must NOT have been locked 0o444 by seeder
        assert (user_csv.stat().st_mode & stat.S_IWUSR) != 0

        surviving_sc = db.query(Script).filter(Script.id == user_sc_id).first()
        assert surviving_sc is not None
        assert "df.head(1)" in surviving_sc.code

        # Even if user dataset conflict is resolved by renaming user dataset, script collision alone also 409s
        surviving_ds.name = "USER_RENAMED_ADAE"
        db.commit()
        sc_conflict_resp = client.post("/api/projects/seed-synthetic-demo")
        assert sc_conflict_resp.status_code == 409
        assert sc_conflict_resp.json()["code"] == "SYNTHETIC_ASSET_CONFLICT"
        db.expire_all()
        surviving_sc_after = db.query(Script).filter(Script.id == user_sc_id).first()
        assert surviving_sc_after is not None and "df.head(1)" in surviving_sc_after.code

    def test_r3_p1_2_atomic_id_preserving_repair_keeps_user_lineage_on_both_failure_and_retry(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        """
        R3 P1-2: Reproduces Codex PoC — user derived dataset references official `SYN_ADLB_v1` via
        `source_dataset_id` + `DatasetLineage`; `SYN_ADLB_v1` CSV is corrupted AND `SYN_ADSL_FAS_v2`
        CSV is missing.
        - Failure path (derivation error injected): single transaction rolls back with 0 premature
          commits, `SYN_ADLB_v1.id` unchanged, user `source_dataset_id` & `DatasetLineage` intact,
          and 0 orphan directories.
        - Retry path (injection cleared): HTTP 200, `SYN_ADLB_v1.id` and `SYN_ADSL_FAS_v2.id` preserved
          in place, user `source_dataset_id` & `DatasetLineage` 100% intact, `SYN_ADSL_FAS_v2` restored,
          and `SYN_ADLB_v1` restored & locked `0o444`/`0o555`.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        seed_resp = client.post("/api/projects/seed-synthetic-demo")
        assert seed_resp.status_code == 200
        proj_id = seed_resp.json()["project"]["id"]

        db.expire_all()
        adlb_ds = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADLB_v1")
            .first()
        )
        fas_ds = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADSL_FAS_v2")
            .first()
        )
        assert adlb_ds is not None and fas_ds is not None
        orig_adlb_id = adlb_ds.id
        orig_adlb_file_path = Path(adlb_ds.files[0].file_path)
        orig_adlb_sha = WorkspaceGuard.compute_sha256(orig_adlb_file_path)
        orig_fas_id = fas_ds.id

        # Investigator creates a custom script and derives a user dataset from official SYN_ADLB_v1
        user_sc_resp = client.post(
            "/api/scripts",
            json={
                "name": "user_high_alt_filter",
                "display_name": "Investigator High ALT Filter",
                "description": "Filter elevated synthetic ALT rows from SYN_ADLB_v1",
                "language": "python",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[df['LBTESTCD'] == 'ALT'].copy().reset_index(drop=True)\n"
                ),
                "project_id": proj_id,
            },
        )
        assert user_sc_resp.status_code == 201
        user_sc_obj = db.query(Script).filter(Script.id == user_sc_resp.json()["id"]).first()
        assert user_sc_obj is not None

        user_derive_res = ScriptExecutor().execute_and_save(
            script=user_sc_obj,
            source_dataset=adlb_ds,
            output_name="USER_ALT_SUBSET",
            output_dir=upload_dir,
            db=db,
        )
        assert user_derive_res.success and user_derive_res.dataset is not None
        user_derived_id = user_derive_res.dataset.id

        # Damage official SYN_ADLB_v1 CSV (corrupt bytes on disk) AND delete SYN_ADSL_FAS_v2 CSV
        WorkspaceGuard.unlock_for_deletion(adlb_ds)
        orig_adlb_file_path.write_text("CORRUPTED,HEADER\nbroken_row\n", encoding="utf-8")
        Path(fas_ds.files[0].file_path).unlink()

        folders_before_failed_repair = {p.name for p in upload_dir.iterdir()}

        # 1) Failure path: inject derivation failure during repair
        real_execute_and_save = ScriptExecutor.execute_and_save
        should_fail = {"flag": True}

        def _failing_repair_derive(self, *args, **kwargs):
            if should_fail["flag"]:
                return ExecutionResult(
                    success=False,
                    error="Injected FAS derivation failure during repair",
                )
            return real_execute_and_save(self, *args, **kwargs)

        monkeypatch.setattr(ScriptExecutor, "execute_and_save", _failing_repair_derive)

        failing_client = TestClient(app, raise_server_exceptions=False)
        fail_resp = failing_client.post("/api/projects/seed-synthetic-demo")
        assert fail_resp.status_code == 500

        db.expire_all()
        adlb_after_fail = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADLB_v1")
            .first()
        )
        fas_after_fail = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADSL_FAS_v2")
            .first()
        )
        user_derived_after_fail = (
            db.query(Dataset).filter(Dataset.id == user_derived_id).first()
        )
        lineage_after_fail = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id == orig_adlb_id,
                DatasetLineage.child_id == user_derived_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .first()
        )
        assert adlb_after_fail is not None and adlb_after_fail.id == orig_adlb_id
        assert fas_after_fail is not None and fas_after_fail.id == orig_fas_id
        assert user_derived_after_fail is not None
        assert user_derived_after_fail.source_dataset_id == orig_adlb_id
        assert lineage_after_fail is not None
        assert {p.name for p in upload_dir.iterdir()} == folders_before_failed_repair

        # 2) Success path: clear failure injection and retry POST /api/projects/seed-synthetic-demo
        should_fail["flag"] = False
        ok_resp = client.post("/api/projects/seed-synthetic-demo")
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "seeded"
        assert "SYN_ADSL_FAS_v2" in ok_resp.json()["derived_datasets"]

        db.expire_all()
        adlb_repaired = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADLB_v1")
            .first()
        )
        fas_repaired = (
            db.query(Dataset)
            .filter(Dataset.project_id == proj_id, Dataset.name == "SYN_ADSL_FAS_v2")
            .first()
        )
        user_derived_repaired = (
            db.query(Dataset).filter(Dataset.id == user_derived_id).first()
        )
        lineage_repaired = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id == orig_adlb_id,
                DatasetLineage.child_id == user_derived_id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .first()
        )
        assert adlb_repaired is not None and adlb_repaired.id == orig_adlb_id
        assert fas_repaired is not None and fas_repaired.id == orig_fas_id
        assert user_derived_repaired is not None
        assert user_derived_repaired.source_dataset_id == orig_adlb_id
        assert lineage_repaired is not None

        repaired_adlb_csv = Path(adlb_repaired.files[0].file_path)
        assert repaired_adlb_csv.exists()
        assert WorkspaceGuard.compute_sha256(repaired_adlb_csv) == orig_adlb_sha
        assert stat.S_IMODE(repaired_adlb_csv.stat().st_mode) == 0o444
        assert stat.S_IMODE(Path(adlb_repaired.folder_path).stat().st_mode) == 0o555
        assert Path(fas_repaired.files[0].file_path).exists()

        # 3) Next call confirms already_seeded
        verify_resp = client.post("/api/projects/seed-synthetic-demo")
        assert verify_resp.status_code == 200
        assert verify_resp.json()["status"] == "already_seeded"

    def test_r3_p1_3_untrusted_opencode_error_code_is_whitelisted_across_event_sse_db_and_history(
        self, f20_env
    ):
        """
        R3 P1-3: Reproduces Codex PoC — malicious OpenCode `session.error` / `error` frame carrying
        `{"code": "key=ghi789", "error": {"message": "Gateway failed: key=ghi789"}}` is normalized
        to `OPENCODE_SESSION_ERROR` across `_translate_raw_event`, SSE frames, SQLite `chat_messages`,
        and `GET /api/chat/conversations/{id}` (including pre-existing dirty DB rows).
        """
        assert normalize_error_code("key=ghi789") == "OPENCODE_SESSION_ERROR"
        assert normalize_error_code("API_KEY_NOT_CONFIGURED") == "API_KEY_NOT_CONFIGURED"

        app = f20_env["app"]
        db = f20_env["db"]

        class _MaliciousErrorCodeOpenCodeTransport(_MockAvailableOpenCodeTransport):
            async def stream_prompt(
                self,
                *,
                session_id: str,
                prompt: str,
                provider_id: str,
                model_id: str,
                directory: str,
                env: Dict[str, str],
            ) -> AsyncIterator[Dict[str, Any]]:
                yield {
                    "type": "session.error",
                    "code": "key=ghi789",
                    "properties": {
                        "error": {
                            "code": "Bearer sk-secret-999999",
                            "message": "Gateway failed: key=ghi789",
                        }
                    },
                }

        malicious_adapter = OpenCodeHarnessAdapter(
            transport=_MaliciousErrorCodeOpenCodeTransport(),
            upload_dir=f20_env["upload_dir"],
        )
        app.dependency_overrides[get_harness_adapter] = lambda: malicious_adapter

        # 1. Direct _translate_raw_event unit verification
        direct_events = malicious_adapter._translate_raw_event(
            {
                "type": "error",
                "code": "key=ghi789",
                "error": {"message": "Gateway failed: key=ghi789"},
            },
            project_id="syn-proj-r3",
            conversation_id="conv-r3",
            message_id="msg-r3",
            session_id="ses-r3",
            approval_store=ApprovalStore(db),
            seen_part_lengths={},
            emitted_tool_states=set(),
            emitted_side_events=set(),
        )
        assert len(direct_events) == 1
        assert direct_events[0].code == "OPENCODE_SESSION_ERROR"
        assert "ghi789" not in direct_events[0].to_sse()
        assert "key=ghi789" not in direct_events[0].to_sse()

        # 2. Full /api/chat/stream SSE + SQLite persistence verification
        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-R3-CODE"}).json()
        stream_resp = client.post(
            "/api/chat/stream",
            json={
                "message": "Inspect synthetic dataset SYN_ADSL_v1",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        assert stream_resp.status_code == 200
        assert "ghi789" not in stream_resp.text
        assert "sk-secret-999999" not in stream_resp.text
        frames = _parse_sse_frames(stream_resp.text)
        err_frame = next(f for f in frames if f["type"] == "error")
        assert err_frame["code"] == "OPENCODE_SESSION_ERROR"

        db.expire_all()
        persisted_err_msgs = (
            db.query(ChatMessage).filter(ChatMessage.role == "assistant").all()
        )
        assert len(persisted_err_msgs) == 1
        assert persisted_err_msgs[0].error_code == "OPENCODE_SESSION_ERROR"
        assert "ghi789" not in (persisted_err_msgs[0].error_message or "")

        # 3. Legacy pre-patch dirty DB row with raw malicious error_code="key=ghi789"
        dirty_conv = Conversation(project_id=proj["id"], title="SYN Dirty ErrorCode Conv")
        db.add(dirty_conv)
        db.commit()
        db.refresh(dirty_conv)
        db.add(
            ChatMessage(
                conversation_id=dirty_conv.id,
                role="assistant",
                content="Gateway failed: key=ghi789",
                status="error",
                error_code="key=ghi789",
                error_message="Gateway failed: key=ghi789",
                execution_mode="opencode_harness",
            )
        )
        db.commit()

        hist_resp = client.get(
            f"/api/chat/conversations/{dirty_conv.id}?project_id={proj['id']}"
        )
        assert hist_resp.status_code == 200
        assert "ghi789" not in hist_resp.text
        hist_msg = hist_resp.json()["messages"][0]
        assert hist_msg["error_code"] == "OPENCODE_SESSION_ERROR"

    def test_r4_p1_a_empty_manifest_never_heuristically_claims_user_raw_dataset_and_fails_closed_409(
        self, f20_env
    ):
        """
        R4 P1-A: Reproduces Codex PoC — on a legacy `SYN_SEED_KEY` project whose
        `synthetic_seed_manifest` is `None` (or empty), a user-created `RAW` dataset named
        `SYN_ADAE_v1` with `study_name="SYN-ONCO-2026"` and `description="[SYNTHETIC DEMO]"`
        is NEVER heuristically claimed or mutated; `POST /api/projects/seed-synthetic-demo`
        strictly returns HTTP 409 (`SYNTHETIC_ASSET_CONFLICT`). When zero reserved names are
        occupied, the empty-manifest project seeds cleanly and writes a full `version=1` manifest.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        legacy_proj = Project(
            name=SYN_STUDY_ID,
            description=SYN_PROJECT_DESCRIPTION,
            synthetic_seed_key=SYN_SEED_KEY,
            synthetic_seed_manifest=None,
        )
        db.add(legacy_proj)
        db.commit()
        db.refresh(legacy_proj)

        user_folder = upload_dir / "user-owned-adae-raw"
        user_folder.mkdir(parents=True, exist_ok=True)
        user_csv = user_folder / "user.csv"
        user_bytes = b"SUBJID,USER_COL\nSYN-USER-01,42\n"
        user_csv.write_bytes(user_bytes)
        os.chmod(user_csv, 0o644)
        user_sha = WorkspaceGuard.compute_sha256(user_csv)

        # User dataset mimics editable metadata (`RAW`, `study_name`, `[SYNTHETIC DEMO]`)
        user_raw_ds = Dataset(
            name="SYN_ADAE_v1",
            description=f"{SYN_DEMO_BADGE} Investigator-uploaded custom RAW table",
            type=DatasetType.RAW,
            project_id=legacy_proj.id,
            study_name=SYN_STUDY_ID,
            version_name="v1.0",
            folder_path=str(user_folder),
            row_count=1,
            column_count=2,
            file_count=1,
            total_size=len(user_bytes),
        )
        db.add(user_raw_ds)
        db.flush()
        user_ds_id = user_raw_ds.id
        db.add(
            DatasetFile(
                dataset_id=user_ds_id,
                file_name="user.csv",
                original_name="user.csv",
                file_path=str(user_csv),
                file_type="csv",
                file_size=len(user_bytes),
                row_count=1,
                column_count=2,
                parse_status="parsed",
            )
        )
        db.commit()

        resp_conflict = client.post("/api/projects/seed-synthetic-demo")
        assert resp_conflict.status_code == 409
        assert resp_conflict.json()["code"] == "SYNTHETIC_ASSET_CONFLICT"

        db.expire_all()
        untouched_ds = db.query(Dataset).filter(Dataset.id == user_ds_id).first()
        assert untouched_ds is not None
        assert untouched_ds.folder_path == str(user_folder)
        assert untouched_ds.files[0].file_path == str(user_csv)
        assert user_csv.exists()
        assert WorkspaceGuard.compute_sha256(user_csv) == user_sha
        assert (user_csv.stat().st_mode & stat.S_IWUSR) != 0

        # Once user renames their dataset to a non-reserved name, empty-manifest project seeds cleanly
        untouched_ds.name = "USER_CUSTOM_RAW_KEEP"
        db.commit()

        resp_seeded = client.post("/api/projects/seed-synthetic-demo")
        assert resp_seeded.status_code == 200
        assert resp_seeded.json()["status"] == "seeded"
        assert resp_seeded.json()["project"]["id"] == legacy_proj.id

        db.expire_all()
        refreshed_proj = db.query(Project).filter(Project.id == legacy_proj.id).first()
        assert refreshed_proj is not None and refreshed_proj.synthetic_seed_manifest
        written_manifest = json.loads(refreshed_proj.synthetic_seed_manifest)
        assert written_manifest["version"] == 1
        assert set(written_manifest["sha256"].keys()) == {
            "SYN_ADSL_v1",
            "SYN_ADSL_v2",
            "SYN_ADAE_v1",
            "SYN_ADLB_v1",
            "SYN_ADSL_FAS_v2",
        }
        assert user_ds_id not in set(written_manifest["raw"].values())
        assert db.query(Dataset).filter(Dataset.id == user_ds_id).first() is not None

    def test_r4_p1_b_missing_or_invalid_manifest_sha256_rebuilds_from_fixed_seed_never_promotes_disk_bytes(
        self, f20_env
    ):
        """
        R4 P1-B: Reproduces Codex PoC — removing `SYN_ADAE_v1` from `manifest["sha256"]` (or
        corrupting SHA format / omitting `version`) while tampering `SYN_ADAE_v1.csv` on disk
        to `SUBJID,BROKEN\\nSYN-USER,1` NEVER returns `already_seeded` and NEVER writes the
        corrupted hash into the manifest; it rebuilds canonical `SYN_ADAE_v1.csv` from `SYN_SEED`.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        client = TestClient(app)

        seed1 = client.post("/api/projects/seed-synthetic-demo")
        assert seed1.status_code == 200
        proj_id = seed1.json()["project"]["id"]

        db.expire_all()
        proj_row = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_row is not None and proj_row.synthetic_seed_manifest
        orig_manifest = json.loads(proj_row.synthetic_seed_manifest)
        canonical_adae_sha = orig_manifest["sha256"]["SYN_ADAE_v1"]
        adae_id = orig_manifest["raw"]["SYN_ADAE_v1"]

        adae_ds = db.query(Dataset).filter(Dataset.id == adae_id).first()
        assert adae_ds is not None
        adae_csv = Path(adae_ds.files[0].file_path)

        # Delete SYN_ADAE_v1 SHA from manifest AND tamper SYN_ADAE_v1.csv on disk
        tampered_manifest = json.loads(proj_row.synthetic_seed_manifest)
        del tampered_manifest["sha256"]["SYN_ADAE_v1"]
        proj_row.synthetic_seed_manifest = json.dumps(tampered_manifest)
        db.commit()

        WorkspaceGuard.unlock_for_deletion(adae_ds)
        adae_csv.write_text("SUBJID,BROKEN\nSYN-USER,1\n", encoding="utf-8")
        broken_sha = WorkspaceGuard.compute_sha256(adae_csv)
        assert broken_sha != canonical_adae_sha

        repaired = client.post("/api/projects/seed-synthetic-demo")
        assert repaired.status_code == 200
        assert repaired.json()["status"] == "seeded"

        db.expire_all()
        proj_after = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_after is not None and proj_after.synthetic_seed_manifest
        repaired_manifest = json.loads(proj_after.synthetic_seed_manifest)
        assert repaired_manifest["sha256"]["SYN_ADAE_v1"] == canonical_adae_sha
        assert WorkspaceGuard.compute_sha256(adae_csv) == canonical_adae_sha

        repaired_df = pd.read_csv(adae_csv)
        assert "BROKEN" not in repaired_df.columns
        assert all(re.match(r"^SYN-SUBJ-\d{4}$", str(s)) for s in repaired_df["SUBJID"])
        assert stat.S_IMODE(adae_csv.stat().st_mode) == 0o444
        assert stat.S_IMODE(Path(adae_ds.folder_path).stat().st_mode) == 0o555

        # Subsequent call now genuinely verifies as already_seeded
        verify_ok = client.post("/api/projects/seed-synthetic-demo")
        assert verify_ok.status_code == 200
        assert verify_ok.json()["status"] == "already_seeded"

    def test_r4_p1_c_pre_commit_lock_failure_rolls_back_atomically_and_post_commit_backup_cleanup_error_never_diverges(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        """
        R4 P1-C: Reproduces Codex PoC across both fault-injection boundaries:
        1) Pre-commit `lock_raw_dataset_files` `OSError` rolls back DB AND restores pre-repair
           disk backup with 0 DB/disk divergence and 0 orphan folders.
        2) Post-commit backup cleanup `shutil.rmtree` `OSError` logs warning without failing the
           request or rolling back committed disk files.
        """
        app = f20_env["app"]
        db = f20_env["db"]
        upload_dir = f20_env["upload_dir"]
        client = TestClient(app)

        seed1 = client.post("/api/projects/seed-synthetic-demo")
        assert seed1.status_code == 200
        proj_id = seed1.json()["project"]["id"]

        db.expire_all()
        proj_row = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_row is not None and proj_row.synthetic_seed_manifest
        orig_manifest = json.loads(proj_row.synthetic_seed_manifest)
        canonical_adlb_sha = orig_manifest["sha256"]["SYN_ADLB_v1"]
        adlb_id = orig_manifest["raw"]["SYN_ADLB_v1"]

        adlb_ds = db.query(Dataset).filter(Dataset.id == adlb_id).first()
        assert adlb_ds is not None
        adlb_csv = Path(adlb_ds.files[0].file_path)

        # Put DB manifest & disk CSV into a distinct pre-repair state so rollback fidelity is observable
        pre_repair_manifest = json.loads(proj_row.synthetic_seed_manifest)
        del pre_repair_manifest["sha256"]["SYN_ADLB_v1"]
        pre_repair_manifest_str = json.dumps(pre_repair_manifest, sort_keys=True)
        proj_row.synthetic_seed_manifest = pre_repair_manifest_str
        db.commit()

        WorkspaceGuard.unlock_for_deletion(adlb_ds)
        damaged_bytes = b"SUBJID,DAMAGED\nSYN-SUBJ-0001,999\n"
        adlb_csv.write_bytes(damaged_bytes)
        damaged_sha = WorkspaceGuard.compute_sha256(adlb_csv)
        assert damaged_sha != canonical_adlb_sha
        folders_before = {p.name for p in upload_dir.iterdir()}

        # 1) Inject OSError in lock_raw_dataset_files (runs BEFORE session.commit())
        real_lock_raw_dataset_files = WorkspaceGuard.lock_raw_dataset_files

        def _failing_lock(self, dataset_id=None):
            raise OSError("Injected pre-commit chmod lock OSError")

        monkeypatch.setattr(WorkspaceGuard, "lock_raw_dataset_files", _failing_lock)

        failing_client = TestClient(app, raise_server_exceptions=False)
        fail_resp = failing_client.post("/api/projects/seed-synthetic-demo")
        assert fail_resp.status_code == 500

        db.expire_all()
        proj_after_fail = db.query(Project).filter(Project.id == proj_id).first()
        assert proj_after_fail is not None
        # DB manifest MUST NOT have committed the new SHA, and disk MUST match pre-repair backup
        assert proj_after_fail.synthetic_seed_manifest == pre_repair_manifest_str
        assert adlb_csv.exists()
        assert WorkspaceGuard.compute_sha256(adlb_csv) == damaged_sha
        assert {p.name for p in upload_dir.iterdir()} == folders_before

        # 2) Restore real lock_raw_dataset_files (without undoing f20_env UPLOAD_DIR patch!),
        #    and inject OSError in post-commit backup cleanup rmtree
        monkeypatch.setattr(
            WorkspaceGuard, "lock_raw_dataset_files", real_lock_raw_dataset_files
        )
        real_rmtree = shutil.rmtree
        backup_cleanup_attempts = {"count": 0}

        def _failing_backup_rmtree(path, *args, **kwargs):
            p_str = str(path)
            if "_backups" in p_str or "icde-syn-stage-" in p_str:
                backup_cleanup_attempts["count"] += 1
                raise OSError("Injected post-commit backup cleanup rmtree OSError")
            return real_rmtree(path, *args, **kwargs)

        captured_stage_dirs: List[Path] = []
        real_mkdtemp = syn_seeder_mod.tempfile.mkdtemp

        def _tracking_mkdtemp(*args, **kwargs):
            created = real_mkdtemp(*args, **kwargs)
            captured_stage_dirs.append(Path(created))
            return created

        monkeypatch.setattr(syn_seeder_mod.tempfile, "mkdtemp", _tracking_mkdtemp)
        monkeypatch.setattr(syn_seeder_mod.shutil, "rmtree", _failing_backup_rmtree)

        try:
            ok_resp = client.post("/api/projects/seed-synthetic-demo")
            assert ok_resp.status_code == 200
            assert ok_resp.json()["status"] == "seeded"
            assert backup_cleanup_attempts["count"] >= 1

            db.expire_all()
            proj_committed = db.query(Project).filter(Project.id == proj_id).first()
            assert proj_committed is not None and proj_committed.synthetic_seed_manifest
            committed_manifest = json.loads(proj_committed.synthetic_seed_manifest)
            # Both committed DB and committed disk CSV MUST match canonical_adlb_sha (0 divergence!)
            assert committed_manifest["sha256"]["SYN_ADLB_v1"] == canonical_adlb_sha
            assert WorkspaceGuard.compute_sha256(adlb_csv) == canonical_adlb_sha
            assert stat.S_IMODE(adlb_csv.stat().st_mode) == 0o444
            assert stat.S_IMODE(Path(adlb_ds.folder_path).stat().st_mode) == 0o555
        finally:
            monkeypatch.setattr(syn_seeder_mod.tempfile, "mkdtemp", real_mkdtemp)
            monkeypatch.setattr(syn_seeder_mod.shutil, "rmtree", real_rmtree)
            for st_dir in captured_stage_dirs:
                if st_dir.exists():
                    WorkspaceGuard.unlock_for_deletion(st_dir)
                    real_rmtree(st_dir, ignore_errors=True)
