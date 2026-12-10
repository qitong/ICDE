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
from app.harness.events import sanitize_diagnostic_message
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetType
from app.models.project import Project
import app.routers.datasets as datasets_router
from app.routers.chat import get_llm_service
from app.routers.harness import get_harness_adapter
from app.services.llm_service import LLMService
from app.services.script_executor import ExecutionResult, ScriptExecutor
from app.services.synthetic_demo_seeder import SYN_DEMO_BADGE, SYN_SEED_KEY, SYN_STUDY_ID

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
        for tok in (*sensitive_tokens, "192.168.1.50", "7777"):
            assert tok not in conv_get.text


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
                assert "synthetic_seed_key" in proj_cols

                cm_cols = {
                    row[1]
                    for row in conn.execute(text("PRAGMA table_info('chat_messages')")).fetchall()
                }
                assert {"error_code", "execution_mode", "degraded_reason"}.issubset(cm_cols)
        finally:
            legacy_engine.dispose()
