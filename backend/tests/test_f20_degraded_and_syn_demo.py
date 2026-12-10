"""
Automated 100% Synthetic (`SYN-*`) verification suite for PIS-F20 (`qitong/ICDE#20`):
- P1: `/api/chat/stream` (`mode="harness"`) emits `execution_mode="opencode_harness"` (`degraded_reason=None`) first frame when OpenCode is available, preserving backward compatibility.
- P2: `/api/chat/stream` (`mode="harness"`) emits `execution_mode="direct_llm_fallback"` + sanitized `degraded_reason` first frame when OpenCode is unavailable (e.g. `ICDE_TRIAL_MODE=1`) and streams plain-LLM fallback.
- P3: `GET /api/harness/status` exposes all 6 MCP tools + optional `?project_id=` RAW count; `POST /api/projects/seed-synthetic-demo` idempotently seeds `[SYNTHETIC DEMO]` `SYN-ONCO-2026` (`SYN-SUBJ-0001..0100` in `SYN_ADSL_v1`, `0o444` RAW locks) across repeated Calls.
- N1: Missing API key / disabled provider / upstream runtime errors emit structured `code` (`API_KEY_NOT_CONFIGURED`, `PROVIDER_DISABLED`, `LLM_STREAM_ERROR`), mark `ChatMessage.status == "error"`, redact secret tokens, and produce zero fabricated clinical statistics.
- N2: `TrialAuthMiddleware` rejects unauthenticated requests (`HTTP 401`) to `POST /api/projects/seed-synthetic-demo` and `POST /api/chat/stream` with zero DB/disk side effects.
- N3: `RAW` `0o444` files reject writes/unlinks; project isolation prevents cross-project leakage; missing `project_id` on `/api/chat/stream` fails closed with `HTTP 422 PROJECT_SCOPE_REQUIRED`.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.config as app_config
import app.routers.datasets as datasets_router
from app.database import get_db
from app.harness.events import sanitize_diagnostic_message
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.base import Base
from app.models.chat import ChatMessage, LLMSetting
from app.models.dataset import Dataset, DatasetType
from app.models.project import Project
from app.routers.chat import get_llm_service
from app.routers.harness import get_harness_adapter
from app.services.llm_service import LLMService
from app.services.synthetic_demo_seeder import SYN_DEMO_BADGE, SYN_STUDY_ID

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


class TestF20ExecutionModeAndZeroMockErrors:
    """Covers P1, P2, and N1 on `/api/chat/stream`."""

    def test_p1_harness_available_emits_opencode_harness_first_frame(self, f20_env):
        app = f20_env["app"]
        db = f20_env["db"]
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
        assert len(frames) >= 4
        assert frames[0] == {
            "type": "execution_mode",
            "execution_mode": "opencode_harness",
            "degraded_reason": None,
        }
        assert any(f["type"] == "tool_call" and f["tool_name"] == "icde_list_datasets" for f in frames)
        assert any(f["type"] == "content" for f in frames)
        assert frames[-1]["type"] == "done"

        db.expire_all()
        assert db.query(ChatMessage).count() == 2

    def test_p2_harness_unavailable_emits_direct_llm_fallback_frame_and_sanitizes_reason(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        app = f20_env["app"]
        db = f20_env["db"]

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.delenv("ICDE_ALLOW_TRIAL_OPENCODE", raising=False)
        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
        # Keep auth inactive for this unit test by explicitly unsetting trial credentials & using custom adapter
        unavailable_adapter = OpenCodeHarnessAdapter(upload_dir=f20_env["upload_dir"])

        # Switch off ICDE_TRIAL_MODE at HTTP layer or monkeypatch adapter check so TrialAuthMiddleware stays open here
        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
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
        assert isinstance(frames[0]["degraded_reason"], str)
        assert "ICDE_TRIAL_MODE" in frames[0]["degraded_reason"]

        content_text = "".join(f.get("content", "") for f in frames if f["type"] == "content")
        assert "SYN-SUBJ-0001..SYN-SUBJ-0100" in content_text
        assert frames[-1]["type"] == "done"

    def test_n1_missing_key_disabled_provider_and_secret_redaction_with_zero_fake_stats(
        self, f20_env, monkeypatch: pytest.MonkeyPatch
    ):
        app = f20_env["app"]
        db = f20_env["db"]

        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
        monkeypatch.delenv("OPENCODE_BINARY", raising=False)
        monkeypatch.setattr("shutil.which", lambda _: None)

        unavailable_adapter = OpenCodeHarnessAdapter(upload_dir=f20_env["upload_dir"])
        llm_svc = LLMService(db, secret_key_file=f20_env["secret_file"])
        app.dependency_overrides[get_harness_adapter] = lambda: unavailable_adapter
        app.dependency_overrides[get_llm_service] = lambda: llm_svc

        client = TestClient(app)
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-N1"}).json()

        # 1) Unconfigured API key -> structured code API_KEY_NOT_CONFIGURED & zero fake stats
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
        frames_no_key = _parse_sse_frames(resp_no_key.text)
        assert frames_no_key[0]["type"] == "execution_mode"
        assert frames_no_key[0]["execution_mode"] == "direct_llm_fallback"
        err_frame = next(f for f in frames_no_key if f["type"] == "error")
        assert err_frame["code"] == "API_KEY_NOT_CONFIGURED"
        for forbidden in FORBIDDEN_FAKE_STATS:
            assert forbidden not in resp_no_key.text

        # Verify assistant message in SQLite was marked status == "error"
        latest_assistant = (
            db.query(ChatMessage)
            .filter(ChatMessage.role == "assistant")
            .order_by(ChatMessage.created_at.desc())
            .first()
        )
        assert latest_assistant is not None
        assert latest_assistant.status == "error"

        # 2) Disabled provider -> PROVIDER_DISABLED
        llm_svc.update_setting(
            provider="openai",
            api_key="sk-syn-dummy-key-value-12345678",
            enabled=False,
        )
        resp_disabled = client.post(
            "/api/chat/stream",
            json={
                "message": "analyze baseline demographics and efficacy endpoint",
                "provider": "openai",
                "project_id": proj["id"],
                "mode": "harness",
            },
        )
        frames_disabled = _parse_sse_frames(resp_disabled.text)
        err_disabled = next(f for f in frames_disabled if f["type"] == "error")
        assert err_disabled["code"] == "PROVIDER_DISABLED"
        assert "sk-syn-dummy-key-value-12345678" not in resp_disabled.text

        # 3) Upstream runtime failure containing raw bearer/sk secret -> redacted + LLM_STREAM_ERROR
        monkeypatch.setattr(
            llm_svc,
            "get_provider",
            lambda provider_name=None: _FakeSyntheticLLMProvider(
                error=RuntimeError(
                    "Upstream gateway 502 with key sk-SYNSECRET9876543210 and Authorization: Bearer tok_syn_secret_999"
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
        frames_upstream = _parse_sse_frames(resp_upstream.text)
        err_upstream = next(f for f in frames_upstream if f["type"] == "error")
        assert err_upstream["code"] == "LLM_STREAM_ERROR"
        assert "sk-SYNSECRET9876543210" not in resp_upstream.text
        assert "tok_syn_secret_999" not in resp_upstream.text
        assert "[REDACTED" in err_upstream["error"]

        # Direct unit check on sanitize_diagnostic_message
        redacted = sanitize_diagnostic_message("Failed api_key=my_raw_secret_value")
        assert "my_raw_secret_value" not in redacted


class TestF20SyntheticDemoSeedEndpointAndGuards:
    """Covers P3, N2, and N3 on `POST /api/projects/seed-synthetic-demo` and `/api/harness/status`."""

    def test_p3_and_n3_seed_synthetic_demo_idempotency_locks_and_project_isolation(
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

        # First click: seeds SYN-ONCO-2026 with [SYNTHETIC DEMO] badge and 0o444 RAW locks
        r1 = client.post("/api/projects/seed-synthetic-demo")
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "seeded"
        assert b1["synthetic_badge"] == SYN_DEMO_BADGE
        assert b1["project"]["name"] == SYN_STUDY_ID
        assert SYN_DEMO_BADGE in (b1["project"]["description"] or "")
        assert b1["project"]["dataset_count"] == 5
        assert b1["project"]["script_count"] == 3
        assert set(b1["raw_datasets"]) == {
            "SYN_ADSL_v1",
            "SYN_ADSL_v2",
            "SYN_ADAE_v1",
            "SYN_ADLB_v1",
        }
        assert b1["derived_datasets"] == ["SYN_ADSL_FAS_v2"]
        seeded_project_id = b1["project"]["id"]

        # Second click (even if caller passes rogue ?reset=true query param): strictly non-destructive & idempotent
        r2 = client.post("/api/projects/seed-synthetic-demo?reset=true")
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "already_seeded"
        assert b2["project"]["id"] == seeded_project_id
        assert db.query(Project).filter(Project.name == SYN_STUDY_ID).count() == 1
        assert db.query(Dataset).filter(Dataset.project_id == seeded_project_id).count() == 5

        # Verify 100% SYN-SUBJ-0001..0100 (v1) / 0120 (v2) subject invariants and POSIX 0o444 / 0o555 locks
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
            assert set(df["STUDYID"].unique()) == {SYN_STUDY_ID}
            for sid in df["SUBJID"].astype(str):
                assert subjid_re.match(sid)
            if ds.type == DatasetType.RAW:
                assert stat.S_IMODE(csv_file.stat().st_mode) == 0o444
                assert stat.S_IMODE(Path(ds.folder_path).stat().st_mode) == 0o555
                if os.geteuid() != 0:
                    with pytest.raises(PermissionError):
                        csv_file.write_text("tamper", encoding="utf-8")

        # N3: Create an empty sibling project SYN-PROJ-EMPTY and verify zero cross-project leakage + scoped status
        empty_proj = client.post("/api/projects", json={"name": "SYN-PROJ-EMPTY"}).json()
        empty_ds = client.get(f"/api/datasets?project_id={empty_proj['id']}").json()
        empty_sc = client.get(f"/api/scripts?project_id={empty_proj['id']}").json()
        empty_cv = client.get(f"/api/chat/conversations?project_id={empty_proj['id']}").json()
        assert empty_ds == []
        assert empty_sc == []
        assert empty_cv == []

        status_syn = client.get(f"/api/harness/status?project_id={seeded_project_id}").json()
        assert len(status_syn["mcp_tools"]) == 6
        assert status_syn["raw_guard_enabled"] is True
        assert status_syn["protected_raw_datasets"] == 4
        assert status_syn["scoped_project_id"] == seeded_project_id

        status_empty = client.get(f"/api/harness/status?project_id={empty_proj['id']}").json()
        assert status_empty["protected_raw_datasets"] == 0

        # N3: Missing project_id on /api/chat/stream fails closed with HTTP 422 PROJECT_SCOPE_REQUIRED
        unscoped_chat = client.post(
            "/api/chat/stream",
            json={"message": "Unscoped harness turn", "provider": "openai", "mode": "harness"},
        )
        assert unscoped_chat.status_code == 422
        assert "PROJECT_SCOPE_REQUIRED" in unscoped_chat.json()["detail"]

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

        # Unauthenticated requests fail closed with HTTP 401 and zero DB/disk writes
        unauth_seed = client.post("/api/projects/seed-synthetic-demo")
        assert unauth_seed.status_code == 401
        assert db.query(Project).count() == 0
        assert list(upload_dir.iterdir()) == []

        unauth_stream = client.post(
            "/api/chat/stream",
            json={
                "message": "Attempt unauthenticated chat",
                "provider": "openai",
                "project_id": "syn-proj-unauth",
                "mode": "harness",
            },
        )
        assert unauth_stream.status_code == 401

        # Authenticated request succeeds cleanly
        auth_seed = client.post(
            "/api/projects/seed-synthetic-demo",
            headers={"Authorization": "Bearer syn-trial-bearer-2026"},
        )
        assert auth_seed.status_code == 200
        assert auth_seed.json()["status"] == "seeded"
        assert auth_seed.json()["project"]["name"] == SYN_STUDY_ID
