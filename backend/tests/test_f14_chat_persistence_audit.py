"""
100% `SYN-*` whitebox & blackbox acceptance test suite for `PIS-F14` (`qitong/ICDE#14`):
- Acceptance 1: Refresh / fresh `GET /api/chat/conversations/{id}` 100% restoration of ordered
  tool call trajectory (`icde_inspect_dataset` -> `icde_request_approval` -> `icde_derive_dataset`)
  and resolved PI approval checkpoints (`approved` & `rejected`) with timestamps and durations.
- Acceptance 2: Per-turn Token (`provider` vs `estimated`) & end-to-end latency (`turn_latency_ms`)
  observability, artifact references, and closed-set (`extra='forbid'`) `/audit` + `/audit/export`.
- Acceptance 3: `>100KB` (`102,400` UTF-8 bytes) multibyte CJK/ASCII boundary truncation +
  dual-layer `SecretScrubber` (`[REDACTED]` / `<REDACTED_PATH>`) zero-secret SQLite disk scan.
- Security & Isolation Gates: `#3` cross-project `404`, `DeletionCoordinator` project & conversation
  cascade cleanup (`0` orphan `ChatTurnAudit` / `ChatTurnEvent` rows), `ICDE_TRIAL_MODE=1` `401`
  with SQLite file SHA-256 byte-for-byte invariance, and `backend/uploads/` `.gitkeep`-only hygiene.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

import app.config as app_config
from app.database import get_db, init_db
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.main import create_app
from app.mcp.icde_mcp_server import ICDEMCPServer
from app.models.chat import ChatMessage, ChatTurnAudit, ChatTurnEvent, Conversation
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.project import Project
from app.models.script import Script
from app.routers.harness import get_harness_adapter
from app.schemas.chat import SessionAuditExportPayload, SessionAuditResponse
from app.services.deletion_coordinator import DeletionCoordinator
from app.services.file_parser import FileParser
from app.services.llm_providers.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.services.llm_service import LLMService
from app.services.secret_scrubber import (
    MAX_PAYLOAD_BYTES,
    SecretScrubber,
    StreamingSecretScrubber,
)


SYN_CSV_CONTENT = """SUBJID,AGE,SEX,RANDFL,PPROTFL,SAFFL
SYN-SUBJ-0001,58,M,Y,N,Y
SYN-SUBJ-0002,45,F,Y,N,Y
SYN-SUBJ-0003,62,M,Y,Y,Y
SYN-SUBJ-0004,51,F,Y,N,Y
SYN-SUBJ-0005,55,M,N,N,N
"""

SYN_FAS_SCRIPT_CODE = """
import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    return df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y")].copy()
"""


class _ScriptedOpenCodeTransport:
    """Deterministic in-process OpenCode transport driving scripted synthetic turns."""

    def __init__(self, turn_handlers) -> None:
        self._turn_handlers = list(turn_handlers)
        self._turn_cursor = 0
        self.permission_responses: List[Dict[str, Any]] = []

    async def check_health(self) -> bool:
        return True

    async def create_session(
        self,
        *,
        title: str,
        directory: str,
        env: Dict[str, str],
    ) -> str:
        return f"ses_syn_f14_{self._turn_cursor + 1}"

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
        idx = min(self._turn_cursor, len(self._turn_handlers) - 1)
        self._turn_cursor += 1
        handler = self._turn_handlers[idx]
        async for ev in handler(session_id=session_id, prompt=prompt, model_id=model_id):
            yield ev

    async def respond_permission(
        self,
        *,
        session_id: str,
        permission_id: str,
        response: str,
        remember: bool = False,
    ) -> Dict[str, Any]:
        self.permission_responses.append(
            {
                "session_id": session_id,
                "permission_id": permission_id,
                "response": response,
                "remember": remember,
            }
        )
        return {"forwarded": True}

    async def close(self) -> None:
        return None


class _UnavailableOpenCodeTransport:
    async def check_health(self) -> bool:
        return False

    async def create_session(self, **kwargs) -> str:
        raise RuntimeError("unavailable")

    async def stream_prompt(self, **kwargs) -> AsyncIterator[Dict[str, Any]]:
        if False:
            yield {}

    async def respond_permission(self, **kwargs) -> Dict[str, Any]:
        return {"forwarded": False}

    async def close(self) -> None:
        return None


class _SyntheticDirectProvider(BaseLLMProvider):
    provider_name = "openai"
    display_name = "OpenAI Synthetic"
    available_models = ["syn-gpt-4o-fallback"]
    default_model = "syn-gpt-4o-fallback"

    async def chat(
        self,
        messages: List[LLMMessage],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        return LLMResponse(
            content="SYN fallback non-streaming summary.",
            model=self.model,
            provider="openai",
            usage={"prompt_tokens": 90, "completion_tokens": 30, "total_tokens": 120},
        )

    async def stream_chat(
        self,
        messages: List[LLMMessage],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[str]:
        for part in ("SYN degraded ", "fallback ", "analysis complete."):
            yield part

    async def validate_api_key(self) -> bool:
        return True


def _parse_sse_frames(raw_text: str) -> List[Dict[str, Any]]:
    frames: List[Dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            frames.append(json.loads(line[6:]))
    return frames


def _create_file_sqlite_session(db_path: Path):
    db_url = f"sqlite:///{db_path}"
    engine = create_engine(
        db_url,
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, SessionCls, db_url


def _seed_syn_project_with_dataset_and_script(
    db: Session,
    upload_dir: Path,
    *,
    project_name: str = "SYN-F14-PROJ-A",
):
    llm_service = LLMService(db)
    llm_service.update_setting(
        "openai",
        api_key="sk-syn-config-key-00000001",
        model="syn-gpt-4o-2026",
        enabled=True,
        is_default=True,
    )

    project = Project(name=project_name, description="100% SYN-* F14 persistence project")
    db.add(project)
    db.commit()
    db.refresh(project)

    ds_dir = upload_dir / f"raw_{project.id[:8]}"
    ds_dir.mkdir(parents=True, exist_ok=True)
    csv_path = ds_dir / "syn_adsl.csv"
    csv_path.write_text(SYN_CSV_CONTENT, encoding="utf-8")
    row_count, col_count, _, col_info = FileParser.parse_file(csv_path)

    dataset = Dataset(
        name="SYN_ADSL_F14",
        type=DatasetType.RAW,
        project_id=project.id,
        study_name="SYN-STUDY-F14",
        version_name="v1.0",
        patient_id_column="SUBJID",
        folder_path=str(ds_dir),
        row_count=row_count,
        column_count=col_count,
        file_count=1,
        total_size=csv_path.stat().st_size,
    )
    db.add(dataset)
    db.commit()
    db.refresh(dataset)

    ds_file = DatasetFile(
        dataset_id=dataset.id,
        file_name="syn_adsl.csv",
        original_name="SYN_ADSL_F14.csv",
        file_path=str(csv_path),
        file_type="csv",
        file_size=csv_path.stat().st_size,
        row_count=row_count,
        column_count=col_count,
        column_info=col_info,
        parse_status="parsed",
    )
    db.add(ds_file)

    script = Script(
        project_id=project.id,
        name="syn_filter_fas",
        display_name="SYN FAS Filter",
        description="Filter RANDFL=='Y' and PPROTFL!='Y' on synthetic cohort",
        language="python",
        code=SYN_FAS_SCRIPT_CODE.strip(),
        created_by="user",
        version=1,
    )
    db.add(script)
    db.commit()
    db.refresh(script)

    return project, dataset, script


def _build_client(session_factory, adapter: OpenCodeHarnessAdapter) -> TestClient:
    test_app = create_app()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    test_app.dependency_overrides[get_db] = _override_db
    test_app.dependency_overrides[get_harness_adapter] = lambda: adapter
    return TestClient(test_app)


# ==============================================================================
# Acceptance 1: Refresh / Re-fetch 100% Tool & PI Approval Trajectory Recovery
# ==============================================================================


def test_f14_1_refresh_reload_restores_tool_and_approval_trajectory(tmp_path: Path):
    db_path = tmp_path / "syn_f14_1.sqlite"
    upload_dir = tmp_path / "syn_uploads_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, dataset, script = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    dataset_id = dataset.id
    script_id = script.id
    seed_db.close()

    async def turn_1_inspect_and_request_approvals(**kwargs):
        call_db = SessionCls()
        try:
            mcp = ICDEMCPServer.from_session(
                call_db,
                upload_dir=upload_dir,
                project_id=project_id,
            )
            inspect_res = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-rpc-1",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_inspect_dataset",
                        "arguments": {"dataset_id": dataset_id},
                    },
                }
            )["result"]["structuredContent"]

            appr_res = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-rpc-2",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_request_approval",
                        "arguments": {
                            "action": "confirm_syn_fas_cohort",
                            "title": "Confirm SYN FAS Cohort Criteria",
                            "summary": "Include RANDFL='Y' and exclude PPROTFL='Y' on SYN_ADSL_F14.",
                            "options": ["Approve FAS", "Reject"],
                        },
                    },
                }
            )["result"]["structuredContent"]
        finally:
            call_db.close()

        yield {
            "type": "tool_call",
            "call_id": "call_syn_inspect_01",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 18,
            "arguments": {"dataset_id": dataset_id},
            "output": inspect_res,
        }
        yield {
            "type": "tool_call",
            "call_id": "call_syn_appr_02",
            "tool_name": "icde_request_approval",
            "status": "completed",
            "duration_ms": 9,
            "arguments": {
                "action": "confirm_syn_fas_cohort",
                "title": "Confirm SYN FAS Cohort Criteria",
            },
            "output": appr_res,
        }
        # Also emit a secondary optional exploratory checkpoint to verify `rejected` persistence
        yield {
            "type": "approval_required",
            "approval_id": "appr_syn_secondary_reject",
            "action": "confirm_syn_exploratory_subgroup",
            "title": "Optional Exploratory Subgroup Drop",
            "summary": "Drop unblinded exploratory arm?",
            "options": ["Approve", "Reject Subgroup Drop"],
        }
        yield {
            "type": "content",
            "content": "Inspected SYN_ADSL_F14; awaiting PI confirmation before deriving FAS.",
        }

    async def turn_2_derive_after_approval(**kwargs):
        call_db = SessionCls()
        try:
            mcp = ICDEMCPServer.from_session(
                call_db,
                upload_dir=upload_dir,
                project_id=project_id,
            )
            derive_res = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-rpc-3",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_derive_dataset",
                        "arguments": {
                            "source_dataset_id": dataset_id,
                            "script_id": script_id,
                            "output_name": "SYN_ADSL_FAS",
                        },
                    },
                }
            )["result"]["structuredContent"]
        finally:
            call_db.close()

        yield {
            "type": "tool_call",
            "call_id": "call_syn_derive_03",
            "tool_name": "icde_derive_dataset",
            "status": "completed",
            "duration_ms": 42,
            "arguments": {
                "source_dataset_id": dataset_id,
                "script_id": script_id,
                "output_name": "SYN_ADSL_FAS",
            },
            "output": derive_res,
        }
        yield {
            "type": "content",
            "content": "Derived SYN_ADSL_FAS (3 subjects) after PI approval.",
        }

    transport = _ScriptedOpenCodeTransport(
        [turn_1_inspect_and_request_approvals, turn_2_derive_after_approval]
    )
    adapter = OpenCodeHarnessAdapter(
        transport=transport,
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # 1. Stream Turn 1
    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Inspect @SYN_ADSL_F14 and request PI approval for FAS derivation",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    frames_1 = _parse_sse_frames(r1.text)
    conv_id = next(f["conversation_id"] for f in frames_1 if f.get("conversation_id"))
    approval_frames = [f for f in frames_1 if f.get("type") == "approval_required"]
    assert len(approval_frames) == 2
    primary_approval_id = next(
        f["approval_id"]
        for f in approval_frames
        if f.get("action") == "confirm_syn_fas_cohort"
    )

    # Verify pending state prior to resolution
    pre_reload = client.get(
        f"/api/chat/conversations/{conv_id}",
        params={"project_id": project_id},
    )
    assert pre_reload.status_code == 200
    pre_body = pre_reload.json()
    assert [a["status"] for a in pre_body["approvals"]] == ["pending", "pending"]

    # 2. Resolve primary checkpoint as `approved` and secondary checkpoint as `rejected`
    res_approve = client.post(
        f"/api/harness/approvals/{primary_approval_id}",
        params={"project_id": project_id},
        json={
            "decision": "approved",
            "selected_option": "Approve FAS",
            "comment": "SYN PI approved FAS criteria",
        },
    )
    assert res_approve.status_code == 200
    assert res_approve.json()["status"] == "approved"

    res_reject = client.post(
        "/api/harness/approvals/appr_syn_secondary_reject",
        params={"project_id": project_id},
        json={
            "decision": "rejected",
            "selected_option": "Reject Subgroup Drop",
            "comment": "Keep all randomized subjects",
        },
    )
    assert res_reject.status_code == 200
    assert res_reject.json()["status"] == "rejected"

    # 3. Stream Turn 2 (`icde_derive_dataset`)
    r2 = client.post(
        "/api/chat/stream",
        json={
            "message": "Proceed with SYN_ADSL_FAS derivation now that FAS is approved",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200

    # 4. Simulate full browser page refresh: create a brand-new TestClient / fresh HTTP GET
    fresh_client = _build_client(SessionCls, adapter)
    reloaded = fresh_client.get(
        f"/api/chat/conversations/{conv_id}",
        params={"project_id": project_id},
    )
    assert reloaded.status_code == 200
    body = reloaded.json()

    # Conversation-level ordered tool trajectory (all 3 tool calls in strict sequence_no order)
    tool_events = body["tool_events"]
    assert [t["tool_name"] for t in tool_events] == [
        "icde_inspect_dataset",
        "icde_request_approval",
        "icde_derive_dataset",
    ]
    seq_numbers = [t["sequence_no"] for t in tool_events]
    assert seq_numbers == sorted(seq_numbers) and len(set(seq_numbers)) == 3
    assert [t["duration_ms"] for t in tool_events] == [18, 9, 42]
    assert all(t["status"] == "completed" for t in tool_events)
    assert all(t["created_at"] and t["resolved_at"] for t in tool_events)

    # Conversation-level & message-level resolved approvals (`approved` + `rejected`)
    approvals = body["approvals"]
    assert len(approvals) == 2
    by_appr_id = {a["approval_id"]: a for a in approvals}
    assert by_appr_id[primary_approval_id]["status"] == "approved"
    assert by_appr_id[primary_approval_id]["selected_option"] == "Approve FAS"
    assert by_appr_id[primary_approval_id]["resolved_at"] is not None

    assert by_appr_id["appr_syn_secondary_reject"]["status"] == "rejected"
    assert by_appr_id["appr_syn_secondary_reject"]["selected_option"] == "Reject Subgroup Drop"
    assert by_appr_id["appr_syn_secondary_reject"]["resolved_at"] is not None

    # Assistant messages carry per-message `tool_events`, `approvals`, and `turn_audit`
    assistant_msgs = [m for m in body["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 2
    assert [t["tool_name"] for t in assistant_msgs[0]["tool_events"]] == [
        "icde_inspect_dataset",
        "icde_request_approval",
    ]
    assert len(assistant_msgs[0]["approvals"]) == 2
    assert [t["tool_name"] for t in assistant_msgs[1]["tool_events"]] == ["icde_derive_dataset"]
    assert assistant_msgs[0]["turn_audit"]["turn_index"] == 1
    assert assistant_msgs[1]["turn_audit"]["turn_index"] == 2

    engine.dispose()


# ==============================================================================
# Acceptance 2: Per-Turn Token & Latency Observability + Closed-Set Export
# ==============================================================================


def test_f14_2_per_turn_token_latency_observability_and_closed_schema_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    db_path = tmp_path / "syn_f14_2.sqlite"
    upload_dir = tmp_path / "syn_uploads_2"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, dataset, script = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    dataset_id = dataset.id
    script_id = script.id
    seed_db.close()

    # Turn 1: OpenCode harness turn returning real provider token usage + artifact IDs
    async def turn_1_with_provider_usage(**kwargs):
        yield {
            "type": "tool_call",
            "call_id": "call_syn_obs_1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 21,
            "arguments": {"dataset_id": dataset_id, "script_id": script_id},
            "output": {"dataset": {"id": dataset_id, "name": "SYN_ADSL_F14"}},
        }
        yield {
            "type": "content",
            "content": "Provider-metered synthetic cohort summary.",
        }
        yield {
            "type": "done",
            "usage": {
                "prompt_tokens": 240,
                "completion_tokens": 85,
                "total_tokens": 325,
            },
        }

    harness_adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_1_with_provider_usage]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, harness_adapter)

    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run provider-metered SYN turn 1",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    frames_1 = _parse_sse_frames(r1.text)
    conv_id = next(f["conversation_id"] for f in frames_1 if f.get("conversation_id"))

    # Turn 2: Degraded fallback streaming turn without provider usage -> deterministic `estimated` tokens
    monkeypatch.setattr(
        LLMService,
        "get_provider",
        lambda self, provider_name=None: _SyntheticDirectProvider(
            api_key="sk-syn-mock",
            model="syn-gpt-4o-fallback",
        ),
    )
    unavailable_adapter = OpenCodeHarnessAdapter(
        transport=_UnavailableOpenCodeTransport(),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    fallback_client = _build_client(SessionCls, unavailable_adapter)

    r2 = fallback_client.post(
        "/api/chat/stream",
        json={
            "message": "Run degraded fallback SYN turn 2 without provider usage",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200

    # Query `/audit`
    audit_res = fallback_client.get(
        f"/api/chat/conversations/{conv_id}/audit",
        params={"project_id": project_id},
    )
    assert audit_res.status_code == 200
    audit_json = audit_res.json()
    validated_audit = SessionAuditResponse.model_validate(audit_json)
    assert validated_audit.summary.total_turns == 2
    assert len(validated_audit.turns) == 2

    t1, t2 = validated_audit.turns[0], validated_audit.turns[1]
    assert t1.turn_index == 1
    assert t1.model_name == "syn-gpt-4o-2026"
    assert t1.execution_mode == "opencode_harness"
    assert (t1.prompt_tokens, t1.completion_tokens, t1.total_tokens) == (240, 85, 325)
    assert t1.token_source == "provider"
    assert t1.turn_latency_ms >= 0
    assert dataset_id in t1.artifacts.dataset_ids
    assert script_id in t1.artifacts.script_ids

    assert t2.turn_index == 2
    assert t2.model_name == "syn-gpt-4o-fallback"
    assert t2.execution_mode == "direct_llm_fallback"
    assert t2.token_source == "estimated"
    assert t2.prompt_tokens > 0 and t2.completion_tokens > 0
    assert t2.total_tokens == t2.prompt_tokens + t2.completion_tokens
    assert t2.turn_latency_ms >= 0

    assert validated_audit.summary.total_prompt_tokens == t1.prompt_tokens + t2.prompt_tokens
    assert (
        validated_audit.summary.total_completion_tokens
        == t1.completion_tokens + t2.completion_tokens
    )
    assert validated_audit.summary.total_tokens == t1.total_tokens + t2.total_tokens
    assert validated_audit.summary.tool_call_count == 1

    # Query `/audit/export`
    export_res = fallback_client.get(
        f"/api/chat/conversations/{conv_id}/audit/export",
        params={"project_id": project_id},
    )
    assert export_res.status_code == 200
    disp = export_res.headers.get("content-disposition", "")
    assert "attachment;" in disp
    assert f'filename="session-audit-{conv_id}.json"' in disp

    export_json = export_res.json()
    validated_export = SessionAuditExportPayload.model_validate(export_json)
    assert validated_export.schema_version == "icde.session_audit.v1"
    assert validated_export.max_payload_bytes == MAX_PAYLOAD_BYTES
    assert len(validated_export.turns) == 2

    # Verify closed-set `ConfigDict(extra="forbid")` strictly rejects arbitrary extra fields
    with pytest.raises(ValidationError):
        SessionAuditExportPayload.model_validate(
            {**export_json, "raw_unvalidated_messages": ["forbidden"]}
        )

    engine.dispose()


# ==============================================================================
# Acceptance 3: >100KB UTF-8 Multibyte Boundary Truncation & Zero-Secret Disk Scan
# ==============================================================================


def test_f14_3_over_100kb_utf8_boundary_truncation_and_zero_secret_persistence(
    tmp_path: Path,
):
    db_path = tmp_path / "syn_f14_3_canary.sqlite"
    upload_dir = tmp_path / "syn_uploads_3"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, dataset, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    dataset_id = dataset.id
    seed_db.close()

    # Construct 100% synthetic canary secrets & personal path (constructed without host literals)
    canary_sk = "sk-syn-proj-1234567890abcdef"
    canary_boundary_sk = "sk-syn-boundary-9876543210fedcba"
    canary_bearer_val = "syn_secret_jwt_token_999"
    canary_bearer = f"Bearer {canary_bearer_val}"
    canary_raw_api_key = "syn-raw-key-abc"
    canary_trial_tok = "syn-trial-tok"
    canary_url_user = "synuser"
    canary_url_pass = "synpass123"
    canary_url = f"https://{canary_url_user}:{canary_url_pass}@example.invalid/api"
    canary_personal_path = "/" + "/".join(["Users", "syntestuser", "secret", "file.py"])

    forbidden_literals = [
        canary_sk,
        canary_boundary_sk,
        canary_bearer_val,
        canary_raw_api_key,
        canary_trial_tok,
        canary_url_user,
        canary_url_pass,
        canary_personal_path,
        "syntestuser",
    ]

    # Build a ~155KB multibyte CJK + ASCII string where BOTH a 3-byte Chinese character AND
    # `canary_boundary_sk` deliberately straddle the `102,400`-byte (`100KB`) UTF-8 boundary!
    cjk_block = "临床合成审计日志多字节边界验证SYN-"  # 43 UTF-8 bytes per repeat
    prefix_chunks: List[str] = []
    cur_bytes = 0
    target_pre_boundary = MAX_PAYLOAD_BYTES - 15
    while cur_bytes + len(cjk_block.encode("utf-8")) < target_pre_boundary:
        prefix_chunks.append(cjk_block)
        cur_bytes += len(cjk_block.encode("utf-8"))
    # Pad exact ASCII + 3-byte CJK char right up to byte 102,391 so secret crosses 102,400!
    pad_needed = (MAX_PAYLOAD_BYTES - 9) - cur_bytes
    if pad_needed > 3:
        prefix_chunks.append("X" * (pad_needed - 3) + "中")
    else:
        prefix_chunks.append("X" * max(0, pad_needed))
    pre_boundary_str = "".join(prefix_chunks)
    assert MAX_PAYLOAD_BYTES - 12 <= len(pre_boundary_str.encode("utf-8")) <= MAX_PAYLOAD_BYTES - 2

    tail_padding = ("后端堆栈尾部填充汉字SYN_PAD_" * 1800)  # +~55KB -> total >155KB
    oversized_150kb_blob = (
        f"Header trace at {canary_personal_path} calling {canary_url} with {canary_bearer} "
        f'and inline {{"api_key": "{canary_raw_api_key}", "x-icde-trial-token": "{canary_trial_tok}", '
        f'"prompt_tokens": 512, "completion_tokens": 128, "total_tokens": 640}} '
        f"key={canary_sk} :: "
        f"{pre_boundary_str}"
        f"中文紧邻{canary_boundary_sk}中文后缀"
        f"{tail_padding}"
    )
    assert len(oversized_150kb_blob.encode("utf-8")) > 150 * 1024

    # Direct unit verification on SecretScrubber boundary behavior
    direct_scrub = SecretScrubber.scrub_text_with_limit(oversized_150kb_blob)
    assert direct_scrub.truncated is True
    assert direct_scrub.original_bytes > 150 * 1024
    assert direct_scrub.byte_length <= MAX_PAYLOAD_BYTES
    assert len(direct_scrub.text.encode("utf-8")) <= MAX_PAYLOAD_BYTES
    assert "[REDACTED]" in direct_scrub.text
    assert "<REDACTED_PATH>" in direct_scrub.text
    assert '"prompt_tokens": 512' in direct_scrub.text
    for secret_lit in forbidden_literals:
        assert secret_lit not in direct_scrub.text

    # Full end-to-end Harness turn persisting oversized tool args, oversized tool output, and
    # raising an oversized 150KB exception traceback containing all canary secrets!
    async def turn_with_secrets_and_150kb_crash(**kwargs):
        yield {
            "type": "tool_call",
            "call_id": "call_syn_secret_args",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 15,
            "arguments": {
                "dataset_id": dataset_id,
                "api_key": canary_raw_api_key,
                "x-icde-trial-token": canary_trial_tok,
                "Authorization": canary_bearer,
                "nested": {
                    "openai_api_key": canary_sk,
                    "endpoint": canary_url,
                    "trace_path": canary_personal_path,
                    "prompt_tokens": 512,
                    "completion_tokens": 128,
                    "total_tokens": 640,
                },
                "oversized_note": oversized_150kb_blob,
            },
            "output": {
                "status": "inspected",
                "leaked_header": canary_bearer,
                "oversized_dump": oversized_150kb_blob,
                "usage_snapshot": {
                    "prompt_tokens": 512,
                    "completion_tokens": 128,
                    "total_tokens": 640,
                },
            },
        }
        yield {
            "type": "done",
            "usage": {
                "prompt_tokens": 512,
                "completion_tokens": 128,
                "total_tokens": 640,
            },
        }
        raise RuntimeError(f"Upstream crash in {canary_personal_path}: {oversized_150kb_blob}")

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_with_secrets_and_150kb_crash]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Execute synthetic oversized secret scrubbing verification",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert resp.status_code == 200
    sse_text = resp.text
    for secret_lit in forbidden_literals:
        assert secret_lit not in sse_text, f"Secret '{secret_lit}' leaked in SSE stream!"

    frames = _parse_sse_frames(sse_text)
    conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))

    # 1. Scan ALL HTTP endpoints (`/conversations/{id}`, `/audit`, `/audit/export`)
    conv_resp = client.get(
        f"/api/chat/conversations/{conv_id}",
        params={"project_id": project_id},
    )
    audit_resp = client.get(
        f"/api/chat/conversations/{conv_id}/audit",
        params={"project_id": project_id},
    )
    export_resp = client.get(
        f"/api/chat/conversations/{conv_id}/audit/export",
        params={"project_id": project_id},
    )
    assert conv_resp.status_code == 200
    assert audit_resp.status_code == 200
    assert export_resp.status_code == 200

    for label, raw_payload in (
        ("GET /conversations/{id}", conv_resp.text),
        ("GET /audit", audit_resp.text),
        ("GET /audit/export", export_resp.text),
    ):
        for secret_lit in forbidden_literals:
            assert (
                secret_lit not in raw_payload
            ), f"Secret '{secret_lit}' leaked in {label}!"

    audit_data = audit_resp.json()
    assert audit_data["summary"]["truncated_event_count"] >= 2
    turn_0 = audit_data["turns"][0]
    # Integer token metrics MUST NOT be redacted or zeroed by SecretScrubber
    assert turn_0["prompt_tokens"] == 512
    assert turn_0["completion_tokens"] == 128
    assert turn_0["total_tokens"] == 640
    assert turn_0["payload_truncated"] is True
    assert "[REDACTED]" in (turn_0["error_summary"] or "")
    assert "<REDACTED_PATH>" in (turn_0["error_summary"] or "")
    assert len((turn_0["error_summary"] or "").encode("utf-8")) <= MAX_PAYLOAD_BYTES
    assert all(ev["truncated"] is True for ev in turn_0["events"])

    # 2. Native sqlite3 raw SQL scan across EVERY table and EVERY column on disk!
    engine.dispose()
    raw_conn = sqlite3.connect(str(db_path))
    try:
        cur = raw_conn.cursor()
        tables = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        assert "chat_turn_audits" in tables
        assert "chat_turn_events" in tables

        for tbl in tables:
            rows = cur.execute(f'SELECT * FROM "{tbl}"').fetchall()
            for row in rows:
                for cell in row:
                    if cell is None:
                        continue
                    cell_str = (
                        cell.decode("utf-8", errors="strict")
                        if isinstance(cell, (bytes, bytearray))
                        else str(cell)
                    )
                    for secret_lit in forbidden_literals:
                        assert (
                            secret_lit not in cell_str
                        ), f"Canary secret '{secret_lit}' persisted on disk in table '{tbl}'!"

        # Verify byte ceiling <= 102,400 and valid UTF-8 on every audit & event payload column
        event_payload_rows = cur.execute(
            "SELECT input_summary_json, output_summary_text, truncated, original_bytes "
            "FROM chat_turn_events"
        ).fetchall()
        assert len(event_payload_rows) == 2
        for in_json, out_txt, trunc_flag, orig_bytes in event_payload_rows:
            assert bool(trunc_flag) is True
            assert int(orig_bytes) > 150 * 1024
            if in_json is not None:
                assert len(in_json.encode("utf-8")) <= MAX_PAYLOAD_BYTES
                # Must remain valid JSON even after 100KB truncation
                json.loads(in_json)
            if out_txt is not None:
                assert len(out_txt.encode("utf-8")) <= MAX_PAYLOAD_BYTES
                assert "[REDACTED]" in out_txt

        audit_err_rows = cur.execute(
            "SELECT error_summary, payload_truncated, prompt_tokens, completion_tokens, total_tokens "
            "FROM chat_turn_audits"
        ).fetchall()
        assert len(audit_err_rows) == 1
        err_sum, p_trunc, p_tok, c_tok, t_tok = audit_err_rows[0]
        assert bool(p_trunc) is True
        assert (p_tok, c_tok, t_tok) == (512, 128, 640)
        assert err_sum is not None
        assert len(err_sum.encode("utf-8")) <= MAX_PAYLOAD_BYTES
        assert err_sum.endswith("...[TRUNCATED]")
        assert "[REDACTED]" in err_sum
    finally:
        raw_conn.close()


# ==============================================================================
# Acceptance 4: Cross-Project 404, Cascade Deletion, Trial Auth 401 & Uploads Clean
# ==============================================================================


def test_f14_4_security_isolation_cascade_delete_and_trial_auth_zero_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    db_path = tmp_path / "syn_f14_4_sec.sqlite"
    upload_dir = tmp_path / "syn_uploads_4"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    proj_a, ds_a, _ = _seed_syn_project_with_dataset_and_script(
        seed_db,
        upload_dir,
        project_name="SYN-F14-PROJ-A",
    )
    proj_b, _, _ = _seed_syn_project_with_dataset_and_script(
        seed_db,
        upload_dir,
        project_name="SYN-F14-PROJ-B",
    )
    pid_a, pid_b, ds_a_id = proj_a.id, proj_b.id, ds_a.id
    seed_db.close()

    async def simple_turn(**kwargs):
        yield {
            "type": "tool_call",
            "call_id": "call_syn_sec_1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 11,
            "arguments": {"dataset_id": ds_a_id},
            "output": {"ok": True},
        }
        yield {
            "type": "approval_required",
            "approval_id": f"appr_syn_{kwargs['session_id']}",
            "action": "confirm_syn_gate",
            "title": "SYN Gate",
            "summary": "Confirm SYN gate",
        }
        yield {"type": "content", "content": "SYN turn completed."}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([simple_turn, simple_turn]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # Create 2 conversations in Project A
    conv_ids: List[str] = []
    for idx in range(2):
        res = client.post(
            "/api/chat/stream",
            json={
                "message": f"SYN security turn {idx + 1}",
                "project_id": pid_a,
                "provider": "openai",
                "mode": "harness",
            },
        )
        assert res.status_code == 200
        frames = _parse_sse_frames(res.text)
        conv_ids.append(next(f["conversation_id"] for f in frames if f.get("conversation_id")))

    conv_1, conv_2 = conv_ids[0], conv_ids[1]

    # 1. `#3` Cross-project access to `/conversations/{id}`, `/audit`, `/audit/export` -> HTTP 404
    for endpoint in (
        f"/api/chat/conversations/{conv_1}",
        f"/api/chat/conversations/{conv_1}/audit",
        f"/api/chat/conversations/{conv_1}/audit/export",
    ):
        missing_scope = client.get(endpoint)
        assert missing_scope.status_code == 422
        assert "PROJECT_SCOPE_REQUIRED" in missing_scope.text

        cross_proj = client.get(endpoint, params={"project_id": pid_b})
        assert cross_proj.status_code == 404

    # 2. `ICDE_TRIAL_MODE=1` unauthenticated requests return 401 with ZERO SQLite SHA-256 mutation
    monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-trial-bearer-gate-2026")
    engine.dispose()

    sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()

    for method, url, kwargs in (
        ("GET", f"/api/chat/conversations/{conv_1}?project_id={pid_a}", {}),
        ("GET", f"/api/chat/conversations/{conv_1}/audit?project_id={pid_a}", {}),
        ("GET", f"/api/chat/conversations/{conv_1}/audit/export?project_id={pid_a}", {}),
        (
            "POST",
            "/api/chat/stream",
            {"json": {"message": "unauth", "project_id": pid_a, "mode": "harness"}},
        ),
        ("DELETE", f"/api/chat/conversations/{conv_1}?project_id={pid_a}", {}),
    ):
        unauth_resp = client.request(method, url, **kwargs)
        assert unauth_resp.status_code == 401

    engine.dispose()
    sha_after = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert sha_after == sha_before, "Unauthenticated trial request mutated SQLite database!"

    # Authenticated request succeeds under `ICDE_TRIAL_MODE=1`
    auth_headers = {"Authorization": "Bearer syn-trial-bearer-gate-2026"}
    ok_audit = client.get(
        f"/api/chat/conversations/{conv_1}/audit",
        params={"project_id": pid_a},
        headers=auth_headers,
    )
    assert ok_audit.status_code == 200

    # 3. Conversation deletion cascades `ChatTurnAudit` & `ChatTurnEvent` cleanly
    del_conv = client.delete(
        f"/api/chat/conversations/{conv_1}",
        params={"project_id": pid_a},
        headers=auth_headers,
    )
    assert del_conv.status_code == 200

    check_db = SessionCls()
    try:
        assert (
            check_db.query(ChatTurnAudit).filter(ChatTurnAudit.conversation_id == conv_1).count()
            == 0
        )
        assert (
            check_db.query(ChatTurnEvent).filter(ChatTurnEvent.conversation_id == conv_1).count()
            == 0
        )
        # conv_2 still present prior to project deletion
        assert (
            check_db.query(ChatTurnAudit).filter(ChatTurnAudit.conversation_id == conv_2).count()
            == 1
        )
        assert (
            check_db.query(ChatTurnEvent).filter(ChatTurnEvent.conversation_id == conv_2).count()
            == 2
        )

        # 4. `DeletionCoordinator` project deletion cascades all remaining audit & event rows
        proj_a_row = check_db.query(Project).filter(Project.id == pid_a).first()
        assert proj_a_row is not None
        DeletionCoordinator(check_db, upload_dir=upload_dir).delete_project(proj_a_row)

        assert check_db.query(ChatTurnAudit).filter(ChatTurnAudit.project_id == pid_a).count() == 0
        assert check_db.query(ChatTurnEvent).filter(ChatTurnEvent.project_id == pid_a).count() == 0
        assert check_db.query(Conversation).filter(Conversation.project_id == pid_a).count() == 0
        assert (
            check_db.query(ChatMessage).filter(ChatMessage.conversation_id == conv_2).count() == 0
        )
    finally:
        check_db.close()
        engine.dispose()

    # 5. Repository `backend/uploads/` hygiene gate: ONLY `.gitkeep` allowed
    repo_uploads = Path(__file__).resolve().parents[1] / "uploads"
    if repo_uploads.exists():
        entries = sorted(p.name for p in repo_uploads.iterdir())
        assert entries == [".gitkeep"], f"Unexpected files in backend/uploads: {entries}"


# ==============================================================================
# Round 1 Codex Regression Suite (P1-1, P1-2, P1-3, P1-4, P2-1)
# ==============================================================================


def _assert_zero_canary_hits_in_sqlite_file(db_path: Path, canaries: List[str]) -> List[str]:
    """Scan EVERY row and EVERY column of EVERY table in `sqlite_master` for canary substrings."""
    raw_conn = sqlite3.connect(str(db_path))
    try:
        cur = raw_conn.cursor()
        tables = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for tbl in tables:
            rows = cur.execute(f'SELECT * FROM "{tbl}"').fetchall()
            for row in rows:
                for cell in row:
                    if cell is None:
                        continue
                    cell_str = (
                        cell.decode("utf-8", errors="strict")
                        if isinstance(cell, (bytes, bytearray))
                        else str(cell)
                    )
                    for canary in canaries:
                        assert (
                            canary not in cell_str
                        ), f"Canary '{canary}' leaked into SQLite table '{tbl}'!"
        return tables
    finally:
        raw_conn.close()


def test_f14_r1_p1_1_streaming_holdback_prevents_split_chunk_secret_leak_in_sse_and_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    P1-1 Regression: Secrets split across arbitrary SSE delta chunk boundaries
    (both in OpenCode harness streaming and Direct/Fallback LLM streaming) must NEVER
    leak in live SSE frames OR persisted `chat_messages`.
    """
    db_path = tmp_path / "syn_f14_r1_p1_1.sqlite"
    upload_dir = tmp_path / "syn_uploads_r1_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    split_chunks = [
        "Hello ",
        "Authorization: Bearer ",
        "syn-stream-secret-123",
        " and sk-",
        "syn-split-token-987654321",
        " plus https://synstreamuser:",
        "synstreampass@example.invalid/v1 ",
        "at /" + "Users/",
        "synstreampath/trace.py",
        "! " + ("Safe clinical synthetic padding words " * 20),
        "api_key=",
        "syn-tail-kv-secret-456",
        " done.",
    ]
    canaries = [
        "syn-stream-secret-123",
        "syn-split-token-987654321",
        "synstreamuser",
        "synstreampass",
        "synstreampath",
        "syn-tail-kv-secret-456",
    ]

    # 1. Unit check on StreamingSecretScrubber progressive emission + flush
    unit_scrubber = StreamingSecretScrubber()
    emitted_deltas = [unit_scrubber.feed(ch) for ch in split_chunks]
    emitted_deltas.append(unit_scrubber.flush())
    combined_stream = "".join(emitted_deltas)
    full_joined_scrubbed = unit_scrubber.full_scrubbed_text()
    for canary in canaries:
        assert canary not in combined_stream
        assert canary not in full_joined_scrubbed
    assert "Authorization: Bearer [REDACTED]" in combined_stream
    assert "Authorization: Bearer [REDACTED]" in full_joined_scrubbed

    # 2. End-to-end Harness SSE stream (`mode="harness"`)
    async def split_secret_harness_turn(**kwargs):
        for ch in split_chunks:
            yield {"type": "text_delta", "delta": ch}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([split_secret_harness_turn]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    harness_resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Run split-chunk harness stream test",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert harness_resp.status_code == 200
    for canary in canaries:
        assert canary not in harness_resp.text

    h_frames = _parse_sse_frames(harness_resp.text)
    h_conv_id = next(f["conversation_id"] for f in h_frames if f.get("conversation_id"))
    h_rejoined = "".join(
        f.get("content") or f.get("delta") or ""
        for f in h_frames
        if f.get("type") in ("content", "text_delta")
    )
    assert "Bearer [REDACTED]" in h_rejoined

    # 3. End-to-end Direct LLM SSE stream (`mode="chat"`)
    class _SplitChunkDirectProvider(_SyntheticDirectProvider):
        async def stream_chat(
            self,
            messages: List[LLMMessage],
            temperature: float = 0.7,
            max_tokens: Optional[int] = None,
        ) -> AsyncIterator[str]:
            for ch in split_chunks:
                yield ch

    monkeypatch.setattr(
        LLMService,
        "get_provider",
        lambda self, provider_name=None: _SplitChunkDirectProvider(
            api_key="sk-syn-mock",
            model="syn-gpt-4o-direct",
        ),
    )

    direct_resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Run split-chunk direct stream test",
            "conversation_id": h_conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "chat",
        },
    )
    assert direct_resp.status_code == 200
    for canary in canaries:
        assert canary not in direct_resp.text

    conv_detail = client.get(
        f"/api/chat/conversations/{h_conv_id}",
        params={"project_id": project_id},
    )
    assert conv_detail.status_code == 200
    for canary in canaries:
        assert canary not in conv_detail.text

    engine.dispose()
    tables = _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)
    assert "chat_messages" in tables


def test_f14_r1_p1_2_recursive_multilayer_json_and_escaped_quotes_scrubbing(
    tmp_path: Path,
):
    """
    P1-2 Regression: Double-encoded, triple-encoded, and malformed/truncated
    backslash-escaped JSON strings containing sensitive keys must be 100% redacted
    across SQLite, conversation detail, `/audit`, and `/audit/export`.
    """
    db_path = tmp_path / "syn_f14_r1_p1_2.sqlite"
    upload_dir = tmp_path / "syn_uploads_r1_2"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, dataset, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id, dataset_id = project.id, dataset.id
    seed_db.close()

    double_nested_arg = {
        "dataset_id": dataset_id,
        "payload": json.dumps(
            {
                "nested": json.dumps(
                    {
                        "api_key": "syn-double-secret-val",
                        "prompt_tokens": 144,
                    }
                )
            }
        ),
        "double_string_literal": json.dumps(
            json.dumps({"password": "syn-double-literal-pass"})
        ),
        "triple_encoded": json.dumps(
            json.dumps(
                json.dumps(
                    {
                        "x-icde-trial-token": "syn-triple-encoded-tok",
                        "completion_tokens": 55,
                    }
                )
            )
        ),
        "malformed_escaped": (
            'corrupted {\\"api_key\\": \\"syn-escaped-malformed-key\\", '
            '\\\\\\"token\\\\\\":\\\\\\"syn-triple-backslash-tok'
        ),
    }

    canaries = [
        "syn-double-secret-val",
        "syn-double-literal-pass",
        "syn-triple-encoded-tok",
        "syn-escaped-malformed-key",
        "syn-triple-backslash-tok",
    ]

    async def turn_with_multi_encoded_json(**kwargs):
        yield {
            "type": "tool_call",
            "call_id": "call_syn_multi_json",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 12,
            "arguments": double_nested_arg,
            "output": json.dumps(json.dumps({"client_secret": "syn-double-out-secret"})),
        }
        yield {"type": "content", "content": "Multi-encoded JSON scrub check done."}

    canaries.append("syn-double-out-secret")

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_with_multi_encoded_json]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    stream_res = client.post(
        "/api/chat/stream",
        json={
            "message": "Verify multi-encoded JSON scrubbing",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert stream_res.status_code == 200
    for canary in canaries:
        assert canary not in stream_res.text

    frames = _parse_sse_frames(stream_res.text)
    conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))

    for path_suffix in ("", "/audit", "/audit/export"):
        res = client.get(
            f"/api/chat/conversations/{conv_id}{path_suffix}",
            params={"project_id": project_id},
        )
        assert res.status_code == 200
        for canary in canaries:
            assert canary not in res.text
        assert "[REDACTED]]" not in res.text
        if path_suffix == "/audit":
            # Verify whitelisted integer token counters inside nested JSON were preserved
            assert "144" in res.text
            assert "55" in res.text

    # Verify strict multi-pass idempotency of SecretScrubber on already-redacted KV pairs
    once = SecretScrubber.scrub_string('inline {"api_key": "syn-once", "token": "syn-twice"}')
    for _ in range(5):
        assert SecretScrubber.scrub_string(once) == once
    assert "[REDACTED]]" not in once

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)


def test_f14_r1_p1_3_approval_store_and_outgoing_sse_full_field_scrubbing(
    tmp_path: Path,
):
    """
    P1-3 Regression: Approval checkpoints whose `action`, `options`, `arguments`,
    `title`, `summary`, and resolution `selected_option` / `comment` carry synthetic
    secrets must have ZERO canary hits in raw SSE AND every column of `harness_approvals`
    and all other SQLite tables.
    """
    db_path = tmp_path / "syn_f14_r1_p1_3.sqlite"
    upload_dir = tmp_path / "syn_uploads_r1_3"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    canaries = [
        "syn-option-secret",
        "syn-action-secret",
        "syn-arg-secret",
        "sk-syn-title-secret-12345678",
        "syn-mcp-option-secret",
        "syn-resolve-comment-secret",
    ]

    async def turn_with_secret_bearing_approvals(**kwargs):
        call_db = SessionCls()
        try:
            mcp = ICDEMCPServer.from_session(
                call_db,
                upload_dir=upload_dir,
                project_id=project_id,
            )
            mcp_appr = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-appr-mcp",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_request_approval",
                        "arguments": {
                            "action": "confirm_cohort Bearer syn-action-secret",
                            "title": "Gate sk-syn-title-secret-12345678",
                            "summary": "Review cohort gate",
                            "options": [
                                "Approve api_key=syn-mcp-option-secret",
                                "Reject",
                            ],
                        },
                    },
                }
            )["result"]["structuredContent"]
        finally:
            call_db.close()

        yield {
            "type": "tool_call",
            "call_id": "call_syn_appr_mcp",
            "tool_name": "icde_request_approval",
            "status": "completed",
            "duration_ms": 7,
            "arguments": {"password": "syn-arg-secret"},
            "output": mcp_appr,
        }
        yield {
            "type": "approval_required",
            "approval_id": "appr_syn_direct_p1_3",
            "action": "auth_header Bearer syn-action-secret",
            "title": "Direct Gate sk-syn-title-secret-12345678",
            "summary": "Direct approval summary",
            "options": ["Allow api_key=syn-option-secret", "Deny"],
            "arguments": {"password": "syn-arg-secret"},
        }
        yield {"type": "content", "content": "Awaiting scrubbed approval decision."}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_with_secret_bearing_approvals]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    stream_res = client.post(
        "/api/chat/stream",
        json={
            "message": "Trigger secret-bearing approval checkpoints",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert stream_res.status_code == 200
    for canary in canaries:
        assert canary not in stream_res.text, f"Canary '{canary}' leaked in SSE approval stream!"

    resolve_res = client.post(
        "/api/harness/approvals/appr_syn_direct_p1_3",
        params={"project_id": project_id},
        json={
            "decision": "approved",
            "selected_option": "Allow api_key=syn-option-secret",
            "comment": "Approved with token=syn-resolve-comment-secret",
        },
    )
    assert resolve_res.status_code == 200
    for canary in canaries:
        assert canary not in resolve_res.text

    frames = _parse_sse_frames(stream_res.text)
    conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))
    for suffix in ("", "/audit", "/audit/export"):
        res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert res.status_code == 200
        for canary in canaries:
            assert canary not in res.text

    engine.dispose()
    tables = _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)
    assert "harness_approvals" in tables

    # Confirm `harness_approvals` physically contains the 2 scrubbed checkpoint rows
    raw_conn = sqlite3.connect(str(db_path))
    try:
        appr_count = raw_conn.execute("SELECT COUNT(*) FROM harness_approvals").fetchone()[0]
        assert appr_count == 2
    finally:
        raw_conn.close()


def test_f14_r1_p1_4_linear_time_150kb_adversarial_scrubber_benchmarks():
    """
    P1-4 Regression: `SecretScrubber.scrub_text_with_limit` must run in strict `O(N)`
    linear time (`< 100 ms` per `150KB` adversarial input) with zero quadratic backtracking.
    """
    size_150kb = 150 * 1024  # 153,600 bytes

    cases = [
        ("plain_ascii_150kb", "a" * size_150kb, []),
        (
            "url_userinfo_after_150kb_ascii",
            ("a" * size_150kb) + "://synbenchuser:synbenchpass@example.invalid/data",
            ["synbenchuser", "synbenchpass"],
        ),
        (
            "unclosed_pem_150kb",
            "-----BEGIN RSA PRIVATE KEY-----" + ("A" * size_150kb),
            ["-----BEGIN RSA PRIVATE KEY-----"],
        ),
        (
            "repeated_token_keyword_150kb",
            ("token " * (size_150kb // 6)) + "api_key=synbenchkvsecret",
            ["synbenchkvsecret"],
        ),
    ]

    # Warm regex/scanner caches once
    SecretScrubber.scrub_text_with_limit("warmup https://u:p@example.invalid")

    for case_name, payload, forbidden in cases:
        t0 = time.perf_counter()
        # Use max_bytes > len(payload) as well as default 100KB ceiling to test full-string scan
        full_scan = SecretScrubber.scrub_text_with_limit(payload, max_bytes=size_150kb + 4096)
        capped_scan = SecretScrubber.scrub_text_with_limit(payload, max_bytes=MAX_PAYLOAD_BYTES)
        # Check average per-call time across the 2 full scans is strictly < 100 ms
        elapsed_per_call_ms = ((time.perf_counter() - t0) * 1000.0) / 2.0

        assert elapsed_per_call_ms < 100.0, (
            f"Adversarial 150KB scrubber case '{case_name}' took {elapsed_per_call_ms:.2f}ms "
            f"(must be < 100ms)"
        )
        assert capped_scan.byte_length <= MAX_PAYLOAD_BYTES
        for lit in forbidden:
            assert lit not in full_scan.text
            assert lit not in capped_scan.text


def test_f14_r1_p2_1_multistep_provider_token_usage_aggregation_without_double_counting(
    tmp_path: Path,
):
    """
    P2-1 Regression: Multi-step turns (including pre-approval + post-approval steps)
    must sum provider token usage across distinct steps `(10, 3) + (20, 5) = (30, 8, 38)`
    while deduplicating repeated updates carrying the same `step_id` / `part.id`.
    """
    db_path = tmp_path / "syn_f14_r1_p2_1.sqlite"
    upload_dir = tmp_path / "syn_uploads_r1_5"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, dataset, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id, dataset_id = project.id, dataset.id
    seed_db.close()

    # Turn 1: Anonymous two-step usage (pre-approval step 1: 10/3 + post-approval step 2: 20/5)
    async def turn_1_two_steps_with_approval(**kwargs):
        yield {
            "type": "tool_call",
            "call_id": "call_step_1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 10,
            "arguments": {"dataset_id": dataset_id},
            "output": {"ok": True},
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
        }
        yield {
            "type": "approval_required",
            "approval_id": "appr_syn_multistep",
            "action": "confirm_syn_step",
            "title": "Confirm SYN Step",
            "summary": "Pause and resume within turn",
        }
        yield {
            "type": "content",
            "content": "Completed step 2 after checkpoint.",
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        }

    # Turn 2: Keyed OpenCode `message.part.updated` frames where `step_a` fires twice
    # (partial 10/1 -> final 10/3) and `step_b` fires once (20/5) -> must equal (30, 8, 38)!
    async def turn_2_dedup_same_step_id(**kwargs):
        yield {
            "type": "message.part.updated",
            "properties": {
                "part": {
                    "id": "prt_syn_step_a",
                    "type": "step-finish",
                    "tokens": {"input": 10, "output": 1},
                }
            },
        }
        yield {
            "type": "message.part.updated",
            "properties": {
                "part": {
                    "id": "prt_syn_step_a",
                    "type": "step-finish",
                    "tokens": {"input": 10, "output": 3},
                }
            },
        }
        yield {
            "type": "message.part.updated",
            "properties": {
                "part": {
                    "id": "prt_syn_step_b",
                    "type": "step-finish",
                    "tokens": {"input": 20, "output": 5},
                }
            },
        }
        yield {"type": "content", "content": "Keyed multi-step turn complete."}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport(
            [turn_1_two_steps_with_approval, turn_2_dedup_same_step_id]
        ),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run multi-step turn 1",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    conv_id = next(
        f["conversation_id"]
        for f in _parse_sse_frames(r1.text)
        if f.get("conversation_id")
    )

    r2 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run multi-step turn 2 with duplicate step_id updates",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200

    audit_res = client.get(
        f"/api/chat/conversations/{conv_id}/audit",
        params={"project_id": project_id},
    )
    assert audit_res.status_code == 200
    audit = audit_res.json()

    assert len(audit["turns"]) == 2
    for idx in (0, 1):
        t = audit["turns"][idx]
        assert t["token_source"] == "provider"
        assert t["prompt_tokens"] == 30
        assert t["completion_tokens"] == 8
        assert t["total_tokens"] == 38

    assert audit["summary"]["total_prompt_tokens"] == 60
    assert audit["summary"]["total_completion_tokens"] == 16
    assert audit["summary"]["total_tokens"] == 76

    export_res = client.get(
        f"/api/chat/conversations/{conv_id}/audit/export",
        params={"project_id": project_id},
    )
    assert export_res.status_code == 200
    export_data = export_res.json()
    assert export_data["summary"]["total_tokens"] == 76

    engine.dispose()


# ==============================================================================
# Round 2 Codex Regression Suite (R2 P1-1 Part A, R2 P1-1 Part B, R2 P2-1)
# ==============================================================================


def _chunk_string(raw: str, size: int) -> List[str]:
    if size <= 0:
        return [raw]
    return [raw[i : i + size] for i in range(0, len(raw), size)]


def test_f14_r2_p1_1a_stateful_25kb_pem_suppression_closed_and_unclosed_in_sse_and_sqlite(
    tmp_path: Path,
):
    """
    R2 P1-1 Part A Regression: >20KB (25,000 chars) closed AND unclosed PEM private key blocks
    containing 'SYN-PEM-SECRET-TAIL' at offset 18,000 (past the 16,384-char cap), streamed in
    1, 64, and 1024-byte chunks through StreamingSecretScrubber and harness SSE, must NEVER
    leak 'SYN-PEM-SECRET-TAIL' in any SSE frame or SQLite table, must emit '[REDACTED]' once,
    and must preserve safe trailing text after '-----END ... PRIVATE KEY-----'.
    """
    canary_tail = "SYN-PEM-SECRET-TAIL"
    pem_prefix_18k = "A" * 18000
    pem_suffix_pad = "B" * (25000 - 18000 - len(canary_tail))
    pem_body_25k = pem_prefix_18k + canary_tail + pem_suffix_pad
    assert len(pem_body_25k) == 25000
    assert pem_body_25k.index(canary_tail) == 18000

    closed_raw = (
        "Clinical pre-key note: -----BEGIN RSA PRIVATE KEY-----\n"
        + pem_body_25k
        + "\n-----END RSA PRIVATE KEY----- post-key safe clinical summary."
    )
    unclosed_raw = (
        "Clinical pre-key note: -----BEGIN RSA PRIVATE KEY-----\n" + pem_body_25k
    )

    # 1. Unit invariant across closed & unclosed 25KB PEM blocks and chunk sizes (1, 64, 1024)
    for label, raw_input in (("closed_25kb", closed_raw), ("unclosed_25kb", unclosed_raw)):
        expected = SecretScrubber.scrub_string(raw_input)
        assert canary_tail not in expected
        assert expected.count("[REDACTED]") == 1
        if label == "closed_25kb":
            assert expected.endswith(" post-key safe clinical summary.")

        for chunk_size in (1, 64, 1024):
            scrubber = StreamingSecretScrubber()
            emitted_frames: List[str] = []
            for ch in _chunk_string(raw_input, chunk_size):
                out_delta = scrubber.feed(ch)
                assert canary_tail not in out_delta, (
                    f"Canary leaked in feed() for {label} at chunk_size={chunk_size}"
                )
                emitted_frames.append(out_delta)
            flushed = scrubber.flush()
            assert canary_tail not in flushed, (
                f"Canary leaked in flush() for {label} at chunk_size={chunk_size}"
            )
            emitted_frames.append(flushed)

            joined_stream = "".join(emitted_frames)
            assert joined_stream == expected, (
                f"Streaming mismatch for {label} at chunk_size={chunk_size}: "
                f"{joined_stream!r} != {expected!r}"
            )
            assert joined_stream.count("[REDACTED]") == 1
            assert scrubber.full_scrubbed_text() == expected

    # Also verify minimum holdback_chars=32 with 1-byte splits across BEGIN and END banners
    small_holdback_scrubber = StreamingSecretScrubber(holdback_chars=32, max_buffer_chars=128)
    small_out = "".join(small_holdback_scrubber.feed(c) for c in _chunk_string(closed_raw, 1))
    small_out += small_holdback_scrubber.flush()
    assert small_out == SecretScrubber.scrub_string(closed_raw)
    assert canary_tail not in small_out

    # 2. End-to-end Harness SSE + full SQLite disk verification for closed & unclosed 25KB PEM
    db_path = tmp_path / "syn_f14_r2_pem.sqlite"
    upload_dir = tmp_path / "syn_uploads_r2_pem"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    async def turn_closed_25kb_pem(**kwargs):
        # Split BEGIN and END banners at 1-byte granularity and body in 64-byte chunks
        head_end = 70
        tail_start = len(closed_raw) - 90
        for c in _chunk_string(closed_raw[:head_end], 1):
            yield {"type": "text_delta", "delta": c}
        for c in _chunk_string(closed_raw[head_end:tail_start], 64):
            yield {"type": "text_delta", "delta": c}
        for c in _chunk_string(closed_raw[tail_start:], 1):
            yield {"type": "text_delta", "delta": c}

    async def turn_unclosed_25kb_pem(**kwargs):
        for c in _chunk_string(unclosed_raw[:70], 1):
            yield {"type": "text_delta", "delta": c}
        for c in _chunk_string(unclosed_raw[70:], 64):
            yield {"type": "text_delta", "delta": c}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_closed_25kb_pem, turn_unclosed_25kb_pem]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    r_closed = client.post(
        "/api/chat/stream",
        json={
            "message": "Stream closed 25KB PEM synthetic block",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r_closed.status_code == 200
    assert canary_tail not in r_closed.text
    closed_frames = _parse_sse_frames(r_closed.text)
    conv_id = next(f["conversation_id"] for f in closed_frames if f.get("conversation_id"))
    closed_sse_text = "".join(
        f.get("content") or f.get("delta") or ""
        for f in closed_frames
        if f.get("type") in ("content", "text_delta")
    )
    assert closed_sse_text == (
        "Clinical pre-key note: [REDACTED] post-key safe clinical summary."
    )
    assert closed_sse_text.count("[REDACTED]") == 1

    r_unclosed = client.post(
        "/api/chat/stream",
        json={
            "message": "Stream unclosed 25KB PEM synthetic block",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r_unclosed.status_code == 200
    assert canary_tail not in r_unclosed.text
    unclosed_frames = _parse_sse_frames(r_unclosed.text)
    unclosed_sse_text = "".join(
        f.get("content") or f.get("delta") or ""
        for f in unclosed_frames
        if f.get("type") in ("content", "text_delta")
    )
    assert unclosed_sse_text == "Clinical pre-key note: [REDACTED]"
    assert unclosed_sse_text.count("[REDACTED]") == 1

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        assert canary_tail not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(
        db_path,
        [canary_tail, "-----BEGIN RSA PRIVATE KEY-----"],
    )


def test_f14_r2_p1_1b_midstream_exception_flushes_partial_answer_before_error_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    R2 P1-1 Part B Regression: Mid-stream exception after emitting 'SYN-PARTIAL-ANSWER'
    (held inside StreamingSecretScrubber's 256-char buffer) in BOTH OpenCode harness stream
    and direct/degraded fallback chat stream MUST flush 'SYN-PARTIAL-ANSWER' as a
    content/text_delta SSE frame strictly BEFORE yielding the 'error' SSE frame.
    """
    db_path = tmp_path / "syn_f14_r2_partial_err.sqlite"
    upload_dir = tmp_path / "syn_uploads_r2_partial_err"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    # 1. Harness SSE mid-stream exception after short partial text (< 256 holdback)
    async def harness_midstream_crash(**kwargs):
        yield {"type": "text_delta", "delta": "SYN-PARTIAL-ANSWER"}
        raise RuntimeError("Synthetic mid-stream harness transport disconnect")

    harness_adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([harness_midstream_crash]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    harness_client = _build_client(SessionCls, harness_adapter)

    h_res = harness_client.post(
        "/api/chat/stream",
        json={
            "message": "Trigger harness mid-stream exception after partial text",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert h_res.status_code == 200
    h_frames = _parse_sse_frames(h_res.text)
    h_content_indices = [
        idx
        for idx, f in enumerate(h_frames)
        if f.get("type") in ("content", "text_delta")
        and "SYN-PARTIAL-ANSWER" in (f.get("content") or f.get("delta") or "")
    ]
    h_error_indices = [idx for idx, f in enumerate(h_frames) if f.get("type") == "error"]
    assert len(h_content_indices) == 1, f"Expected flushed partial content frame in {h_frames}"
    assert len(h_error_indices) == 1, f"Expected trailing error frame in {h_frames}"
    assert h_content_indices[0] < h_error_indices[0], (
        f"Partial content must appear BEFORE error frame: {h_frames}"
    )

    h_conv_id = next(f["conversation_id"] for f in h_frames if f.get("conversation_id"))
    h_conv_body = harness_client.get(
        f"/api/chat/conversations/{h_conv_id}",
        params={"project_id": project_id},
    ).json()
    h_assistant_msgs = [m for m in h_conv_body["messages"] if m["role"] == "assistant"]
    assert len(h_assistant_msgs) == 1
    assert h_assistant_msgs[0]["content"] == "SYN-PARTIAL-ANSWER"
    assert h_assistant_msgs[0]["status"] == "error"

    # 2. Direct & Degraded Fallback SSE mid-stream exception (`routers/chat.py`)
    class _MidstreamCrashDirectProvider(_SyntheticDirectProvider):
        async def stream_chat(
            self,
            messages: List[LLMMessage],
            temperature: float = 0.7,
            max_tokens: Optional[int] = None,
        ) -> AsyncIterator[str]:
            yield "SYN-PARTIAL-ANSWER"
            raise RuntimeError("Synthetic mid-stream LLM provider drop")

    monkeypatch.setattr(
        LLMService,
        "get_provider",
        lambda self, provider_name=None: _MidstreamCrashDirectProvider(
            api_key="sk-syn-mock",
            model="syn-gpt-4o-fallback",
        ),
    )

    unavailable_adapter = OpenCodeHarnessAdapter(
        transport=_UnavailableOpenCodeTransport(),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    fallback_client = _build_client(SessionCls, unavailable_adapter)

    for mode_val in ("harness", "chat"):
        fb_res = fallback_client.post(
            "/api/chat/stream",
            json={
                "message": f"Trigger {mode_val} fallback mid-stream exception",
                "project_id": project_id,
                "provider": "openai",
                "mode": mode_val,
            },
        )
        assert fb_res.status_code == 200
        fb_frames = _parse_sse_frames(fb_res.text)
        fb_content_indices = [
            idx
            for idx, f in enumerate(fb_frames)
            if f.get("type") in ("content", "text_delta")
            and "SYN-PARTIAL-ANSWER" in (f.get("content") or f.get("delta") or "")
        ]
        fb_error_indices = [idx for idx, f in enumerate(fb_frames) if f.get("type") == "error"]
        assert len(fb_content_indices) == 1, (
            f"Expected flushed partial content frame for mode={mode_val} in {fb_frames}"
        )
        assert len(fb_error_indices) == 1, (
            f"Expected error frame for mode={mode_val} in {fb_frames}"
        )
        assert fb_content_indices[0] < fb_error_indices[0], (
            f"Partial content must appear BEFORE error frame for mode={mode_val}: {fb_frames}"
        )

        fb_conv_id = next(
            f["conversation_id"] for f in fb_frames if f.get("conversation_id")
        )
        fb_conv_body = fallback_client.get(
            f"/api/chat/conversations/{fb_conv_id}",
            params={"project_id": project_id},
        ).json()
        fb_assistant_msgs = [m for m in fb_conv_body["messages"] if m["role"] == "assistant"]
        assert len(fb_assistant_msgs) == 1
        assert fb_assistant_msgs[0]["content"] == "SYN-PARTIAL-ANSWER"
        assert fb_assistant_msgs[0]["status"] == "error"

    engine.dispose()


def test_f14_r2_p2_1_preserve_exact_non_secret_json_bytes_and_redact_secret_json():
    """
    R2 P2-1 Regression: Non-secret compact/custom-formatted JSON strings must be preserved
    100% byte-for-byte without json.dumps whitespace mutation across chunk sizes (1, 3, 5, 7,
    1024, full), while secret-bearing JSON strings are still redacted across 1-byte splits.
    """
    non_secret_cases = [
        '{"name":"SYN-safe"}',
        '{"name":"SYN-safe","items":[1,2,3]}',
        '{"z_first":true,"a_second":{"nested_compact":[10,20,30],"prompt_tokens":64}}',
        '  {\n  "name": "SYN-indented",\n  "items": [1,2,3]\n}\n',
        json.dumps('{"inner_compact":"SYN-safe","arr":[1,2]}'),
    ]

    for raw_json in non_secret_cases:
        assert SecretScrubber.scrub_string(raw_json) == raw_json
        assert SecretScrubber.scrub_data(raw_json) == raw_json
        assert SecretScrubber.scrub_text_with_limit(raw_json).text == raw_json

        for chunk_size in (1, 3, 5, 7, 1024, len(raw_json)):
            scrubber = StreamingSecretScrubber()
            streamed = "".join(scrubber.feed(c) for c in _chunk_string(raw_json, chunk_size))
            streamed += scrubber.flush()
            assert streamed == raw_json, (
                f"Non-secret JSON mutated at chunk_size={chunk_size}: "
                f"{streamed!r} != {raw_json!r}"
            )
            assert streamed == SecretScrubber.scrub_string(raw_json)
            assert scrubber.full_scrubbed_text() == raw_json

    secret_cases = [
        ('{"name":"SYN-safe","api_key":"syn-json-secret"}', "syn-json-secret"),
        ('{"api_key":"syn-secret-123","name":"SYN-safe"}', "syn-secret-123"),
    ]
    for secret_json, canary in secret_cases:
        for chunk_size in (1, 3, 5, 7, 1024, len(secret_json)):
            scrubber = StreamingSecretScrubber()
            streamed = "".join(scrubber.feed(c) for c in _chunk_string(secret_json, chunk_size))
            streamed += scrubber.flush()
            assert canary not in streamed, (
                f"Secret '{canary}' leaked at chunk_size={chunk_size}: {streamed!r}"
            )
            assert "[REDACTED]" in streamed
            assert "SYN-safe" in streamed
            parsed = json.loads(streamed)
            assert parsed["name"] == "SYN-safe"
            assert parsed["api_key"] == "[REDACTED]"
            assert canary not in scrubber.full_scrubbed_text()


# ==============================================================================
# Round 3 Codex Regression Suite (R3 P1-1 Non-Terminal Interleaved Flush)
# ==============================================================================


def test_f14_r3_p1_1_over_16kb_pem_split_across_interleaved_tool_call_zero_sse_and_sqlite_leak(
    tmp_path: Path,
):
    """
    R3 P1-1 Regression (Test 1 — Exact Codex R3 Repro):
    A >16KB PEM private key block split mid-body by an interleaved `tool_call` event MUST
    preserve `_in_pem_block` / `_pem_tail` across `flush(terminal=False)`, yielding 0 canary
    hits in SSE and SQLite, emitting `[REDACTED]` once, and preserving `SYN-safe-before`
    and `SYN-safe-after`.
    """
    db_path = tmp_path / "syn_f14_r3_pem_tool_1.sqlite"
    upload_dir = tmp_path / "syn_uploads_r3_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    canary = "SYN-PEM-SECRET-TAIL"

    async def turn_r3_exact_codex_repro(**kwargs):
        yield {
            "type": "text_delta",
            "delta": "SYN-safe-before -----BEGIN RSA PRIVATE KEY-----\n" + ("A" * 18000),
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN safe tool event",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": canary + ("B" * 7000) + "\n-----END RSA PRIVATE KEY----- SYN-safe-after",
        }

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_r3_exact_codex_repro]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R3 >16KB PEM split by tool_call regression",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert resp.status_code == 200
    assert canary not in resp.text, f"Canary '{canary}' leaked in SSE stream!"

    frames = _parse_sse_frames(resp.text)
    conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))
    rejoined_sse = "".join(
        f.get("content") or f.get("delta") or ""
        for f in frames
        if f.get("type") in ("content", "text_delta")
    )
    assert canary not in rejoined_sse
    assert "SYN-safe-before" in rejoined_sse
    assert "SYN-safe-after" in rejoined_sse
    assert rejoined_sse == "SYN-safe-before [REDACTED] SYN-safe-after"
    assert rejoined_sse.count("[REDACTED]") == 1

    # Verify causal ordering: `SYN-safe-before` flushed BEFORE `tool_call`, `SYN-safe-after` AFTER `tool_call`
    tool_idx = next(i for i, f in enumerate(frames) if f.get("type") == "tool_call")
    before_idx = next(
        i
        for i, f in enumerate(frames)
        if f.get("type") in ("content", "text_delta")
        and "SYN-safe-before" in (f.get("content") or f.get("delta") or "")
    )
    after_idx = next(
        i
        for i, f in enumerate(frames)
        if f.get("type") in ("content", "text_delta")
        and "SYN-safe-after" in (f.get("content") or f.get("delta") or "")
    )
    assert before_idx < tool_idx < after_idx

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        assert canary not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(
        db_path,
        [canary, "-----BEGIN RSA PRIVATE KEY-----"],
    )


def test_f14_r3_p1_1_short_pem_and_split_secret_prefixes_across_tool_calls(
    tmp_path: Path,
):
    """
    R3 P1-1 Regression (Test 2 — <16KB short PEM + split 'Authorization: Bearer ' and
    dangling secret triggers interrupted by `tool_call`):
    Zero canary hits in SSE and SQLite for both `SYN-SHORT-PEM-TAIL` and
    `syn-split-bearer-tail` (plus split `BEGIN` banner, `sk-`, and `api_key=`), while
    preserving safe surrounding prose.
    """
    db_path = tmp_path / "syn_f14_r3_short_pem_bearer.sqlite"
    upload_dir = tmp_path / "syn_uploads_r3_2"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    canaries = [
        "SYN-SHORT-PEM-TAIL",
        "syn-split-bearer-tail",
        "SYN-SPLIT-BANNER-PEM-BODY",
        "syn-split-sk-secret-9999",
        "syn-split-kv-secret-8888",
    ]

    async def turn_short_pem_and_split_bearer(**kwargs):
        yield {
            "type": "text_delta",
            "delta": "Intro -----BEGIN PRIVATE KEY-----\nSHORT_HEAD",
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-short-1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool 1",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": "SYN-SHORT-PEM-TAIL\n-----END PRIVATE KEY----- and Authorization: Bearer ",
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-short-2",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool 2",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": "syn-split-bearer-tail outro",
        }

    async def turn_split_banner_and_token_prefixes(**kwargs):
        yield {"type": "text_delta", "delta": "BannerStart -----BEGIN RSA "}
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-b1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool b1",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": "PRIVATE KEY-----\nSYN-SPLIT-BANNER-PEM-BODY\n-----END RSA ",
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-b2",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool b2",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": "PRIVATE KEY----- mid sk-"}
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-b3",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool b3",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": "syn-split-sk-secret-9999 and api_key="}
        yield {
            "type": "tool_call",
            "call_id": "syn-tool-b4",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN tool b4",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": "syn-split-kv-secret-8888 end."}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport(
            [turn_short_pem_and_split_bearer, turn_split_banner_and_token_prefixes]
        ),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # Sub-turn 1: Required R3 Test 2 (<16KB PEM + split Authorization: Bearer )
    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R3 short PEM and split Bearer across tool_calls",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    for canary in canaries:
        assert canary not in r1.text, f"Canary '{canary}' leaked in R3 Test 2 SSE!"

    f1 = _parse_sse_frames(r1.text)
    conv_id = next(f["conversation_id"] for f in f1 if f.get("conversation_id"))
    rejoined_1 = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f1
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_1 == "Intro [REDACTED] and Authorization: Bearer [REDACTED] outro"

    # Sub-turn 2: Split BEGIN/END banners, `sk-`, and `api_key=` across tool_calls
    r2 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R3 split banners and token prefixes across tool_calls",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200
    for canary in canaries:
        assert canary not in r2.text, f"Canary '{canary}' leaked in R3 split-prefix SSE!"

    f2 = _parse_sse_frames(r2.text)
    rejoined_2 = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f2
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_2 == "BannerStart [REDACTED] mid [REDACTED] and api_key=[REDACTED] end."

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        for canary in canaries:
            assert canary not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)


# ==============================================================================
# Round 4 Codex Regression Suite (Provable Exhaustive 1-Byte Interleaved Splits)
# ==============================================================================


def test_f14_r4_p1_1_sub_trigger_single_byte_splits_across_tool_calls_zero_sse_and_sqlite_leak(
    tmp_path: Path,
):
    """
    R4 P1-1 Regression (Test 1 — Exact Codex R4 Repro):
    Sub-trigger partial words (`"s"`, `"Be"`, `"gh"`, `"ap"`, `"/U"`, `"ht"`) interrupted
    by mid-turn `tool_call` events MUST remain held in `StreamingSecretScrubber._pending`
    across `flush(terminal=False)` so zero secret tails leak in raw SSE or SQLite.
    """
    db_path = tmp_path / "syn_f14_r4_sub_trigger.sqlite"
    upload_dir = tmp_path / "syn_uploads_r4_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    canaries = [
        "SYN-SECRET-TAIL-1234567890",
        "syn-bearer-r4",
        "SYNGHPSECRET1234567890",
        "syn-ap-kv-secret-777",
        "synr4user",
        "synu",
        "synp",
    ]

    async def turn_r4_sub_trigger_splits(**kwargs):
        split_pairs = [
            ("s", "k-SYN-SECRET-TAIL-1234567890 "),
            ("Be", "arer syn-bearer-r4 "),
            ("gh", "p_SYNGHPSECRET1234567890 "),
            ("ap", 'i_key = "syn-ap-kv-secret-777" '),
            ("/U", "sers/synr4user/a.py "),
            ("ht", "tps://synu:synp@example.invalid/x"),
        ]
        for idx, (head_frag, tail_frag) in enumerate(split_pairs, start=1):
            yield {"type": "text_delta", "delta": head_frag}
            yield {
                "type": "tool_call",
                "call_id": f"syn-r4-tool-{idx}",
                "tool_name": "icde_inspect_dataset",
                "status": "completed",
                "summary": f"SYN R4 interleaved tool {idx}",
                "arguments": {},
            }
            yield {"type": "text_delta", "delta": tail_frag}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_r4_sub_trigger_splits]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R4 sub-trigger 1-byte split regression across tool_calls",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert resp.status_code == 200
    for canary in canaries:
        assert canary not in resp.text, f"Canary '{canary}' leaked in R4 raw SSE!"

    frames = _parse_sse_frames(resp.text)
    conv_id = next(f["conversation_id"] for f in frames if f.get("conversation_id"))
    rejoined_sse = "".join(
        f.get("content") or f.get("delta") or ""
        for f in frames
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_sse == (
        '[REDACTED] Bearer [REDACTED] [REDACTED] api_key = "[REDACTED]" '
        "<REDACTED_PATH> https://[REDACTED]@example.invalid/x"
    )

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        for canary in canaries:
            assert canary not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)


def test_f14_r4_p1_1_exhaustive_1_char_per_tool_call_interleaved_fuzz_all_secret_families(
    tmp_path: Path,
):
    """
    R4 P1-1 Regression (Test 2 — Exhaustive 1-Char-Per-`tool_call` Fuzz Test):
    Feed a combined synthetic payload covering ALL secret families 1 character at a time
    with `flush(terminal=False)` executed after EVERY SINGLE CHARACTER (and also through
    full `/api/chat/stream` harness SSE), asserting 0 canary hits and exact byte parity
    `out == s_full` with scrubbing the full unsplit text.
    """
    syn_personal_path = "/" + "/".join(["Users", "synfuzzowner", "secret.py"])
    combined_text = (
        "SYN-fuzz-start "
        "sk-syn-fuzz-1234567890 "
        "ghp_synfuzz1234567890123456 "
        "github_pat_synfuzz1234567890123456 "
        "AIzaSynFuzz1234567890123456 "
        "AKIASYN1234567890123 "
        "Authorization: Bearer syn-fuzz-bearer-999 "
        'api_key = "syn-fuzz-kv-888" '
        "https://synfuzzu:synfuzzp@example.invalid/p "
        f"{syn_personal_path} "
        '{"nested":"{\\"token\\":\\"syn-fuzz-dbl\\"}"} '
        '{"safe": 1, "custom_api_key": "syn-fuzz-json-split", "prompt_tokens": 77} '
        "-----BEGIN RSA PRIVATE KEY-----\nSYN-FUZZ-PEM-BODY\n-----END RSA PRIVATE KEY----- "
        "SYN-fuzz-end."
    )

    canaries = [
        "syn-fuzz-1234567890",
        "synfuzz1234567890123456",
        "SynFuzz1234567890123456",
        "AKIASYN1234567890123",
        "syn-fuzz-bearer-999",
        "syn-fuzz-kv-888",
        "synfuzzu",
        "synfuzzp",
        "synfuzzowner",
        "syn-fuzz-dbl",
        "syn-fuzz-json-split",
        "SYN-FUZZ-PEM-BODY",
        "-----BEGIN RSA PRIVATE KEY-----",
    ]

    s_full = SecretScrubber.scrub_text_with_limit(combined_text).text
    for canary in canaries:
        assert canary not in s_full, f"Canary '{canary}' survived full-text scrub!"
    assert "SYN-fuzz-start" in s_full
    assert "SYN-fuzz-end." in s_full
    assert '"prompt_tokens": 77' in s_full

    # 1. Direct 1-char-at-a-time + flush(terminal=False) after EVERY SINGLE CHARACTER
    scrubber = StreamingSecretScrubber()
    out_parts: List[str] = []
    for pos, ch in enumerate(combined_text):
        delta_feed = scrubber.feed(ch)
        delta_flush = scrubber.flush(terminal=False)
        for canary in canaries:
            assert canary not in delta_feed, f"Canary '{canary}' leaked in feed() at pos={pos}"
            assert canary not in delta_flush, (
                f"Canary '{canary}' leaked in flush(terminal=False) at pos={pos}"
            )
        out_parts.append(delta_feed)
        out_parts.append(delta_flush)
    final_flush = scrubber.flush(terminal=True)
    for canary in canaries:
        assert canary not in final_flush
    out_parts.append(final_flush)

    out = "".join(out_parts)
    for canary in canaries:
        assert canary not in out, f"Canary '{canary}' leaked in joined 1-char fuzz output!"
    assert out == s_full
    assert scrubber.full_scrubbed_text() == s_full

    # 2. Full end-to-end Harness SSE stream with a `tool_call` interleaved after EVERY character
    db_path = tmp_path / "syn_f14_r4_1char_fuzz.sqlite"
    upload_dir = tmp_path / "syn_uploads_r4_2"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    async def turn_1char_interleaved_fuzz(**kwargs):
        for idx, ch in enumerate(combined_text):
            yield {"type": "text_delta", "delta": ch}
            yield {
                "type": "tool_call",
                "call_id": f"fuzz_c_{idx}",
                "tool_name": "icde_inspect_dataset",
                "status": "completed",
                "summary": "fuzz",
                "arguments": {},
            }

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_1char_interleaved_fuzz]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    sse_resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Run exhaustive 1-char-per-tool_call fuzz turn",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert sse_resp.status_code == 200
    for canary in canaries:
        assert canary not in sse_resp.text, f"Canary '{canary}' leaked in 1-char SSE!"

    frames = _parse_sse_frames(sse_resp.text)
    rejoined_sse = "".join(
        f.get("content") or f.get("delta") or ""
        for f in frames
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_sse == s_full

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)


# ==============================================================================
# Round 5 Codex Regression Suite (Long Sensitive Values >16KB & True O(N) <60ms)
# ==============================================================================


def test_f14_r5_p1_1_over_16kb_sensitive_quoted_and_unquoted_values_across_tool_call_zero_leak(
    tmp_path: Path,
):
    """
    R5 P1-1 Regression:
    1. Streaming `{"custom_api_key": "` + 17KB + `SYN-LONG-JSON-SECRET-888` -> `tool_call` ->
       `", "safe": "SYN-OK"}` through full `/api/chat/stream` harness SSE must yield 0 hits of
       `SYN-LONG-JSON-SECRET-888` in raw SSE and SQLite while emitting valid JSON
       `{"custom_api_key": "[REDACTED]", "safe": "SYN-OK"}`.
    2. 20KB unquoted `Bearer `, `sk-`, `my_secret_token=`, and `https://user:...` tokens split
       across `tool_call` must also suppress 100% of post-16KB secret tails in SSE and SQLite.
    """
    # Direct Layer-2 dynamic `is_sensitive_key` check
    raw_dyn = (
        'custom_api_key=syn-dyn-1 my_secret_token="syn-dyn-2" '
        'db_password=\'syn-dyn-3\' {\\"custom_secret\\": \\"syn-dyn-4\\"} '
        'prompt_tokens=512 token_source="provider"'
    )
    scrubbed_dyn = SecretScrubber.scrub_string(raw_dyn)
    for c in ("syn-dyn-1", "syn-dyn-2", "syn-dyn-3", "syn-dyn-4"):
        assert c not in scrubbed_dyn
    assert "prompt_tokens=512" in scrubbed_dyn
    assert 'token_source="provider"' in scrubbed_dyn

    db_path = tmp_path / "syn_f14_r5_long_val.sqlite"
    upload_dir = tmp_path / "syn_uploads_r5_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    canary_json = "SYN-LONG-JSON-SECRET-888"
    canary_bearer = "SYN-LONG-BEARER-TAIL-999"
    canary_sk = "SYN-LONG-SK-TAIL-777"
    canary_kv = "SYN-LONG-UNQUOTED-KV-666"
    canary_url = "SYN-LONG-URL-TAIL-555"
    all_canaries = [canary_json, canary_bearer, canary_sk, canary_kv, canary_url]

    async def turn_1_long_quoted_custom_api_key_json(**kwargs):
        yield {
            "type": "text_delta",
            "delta": '{"custom_api_key": "' + ("A" * 17000) + canary_json,
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-r5-tool-json",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R5 tool inside >16KB JSON value",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": '", "safe": "SYN-OK"}',
        }

    async def turn_2_long_unquoted_tokens_across_tool_calls(**kwargs):
        yield {"type": "text_delta", "delta": "Lead Bearer " + ("A" * 20000)}
        yield {
            "type": "tool_call",
            "call_id": "syn-r5-tool-u1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R5 tool u1",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": canary_bearer + " mid sk-" + ("B" * 20000)}
        yield {
            "type": "tool_call",
            "call_id": "syn-r5-tool-u2",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R5 tool u2",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": canary_sk + " my_secret_token=" + ("C" * 20000),
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-r5-tool-u3",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R5 tool u3",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": canary_kv + " https://synlongu:" + ("D" * 20000),
        }
        yield {
            "type": "tool_call",
            "call_id": "syn-r5-tool-u4",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R5 tool u4",
            "arguments": {},
        }
        yield {
            "type": "text_delta",
            "delta": canary_url + "@example.invalid/x tail-ok",
        }

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport(
            [turn_1_long_quoted_custom_api_key_json, turn_2_long_unquoted_tokens_across_tool_calls]
        ),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # 1. Exact Codex R5 P1-1 Repro
    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R5 >16KB custom_api_key JSON value split across tool_call",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    assert canary_json not in r1.text, f"Canary '{canary_json}' leaked in R5 raw SSE!"

    f1 = _parse_sse_frames(r1.text)
    conv_id = next(f["conversation_id"] for f in f1 if f.get("conversation_id"))
    rejoined_json = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f1
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_json == '{"custom_api_key": "[REDACTED]", "safe": "SYN-OK"}'
    parsed_rejoined = json.loads(rejoined_json)
    assert parsed_rejoined == {"custom_api_key": "[REDACTED]", "safe": "SYN-OK"}

    # 2. 20KB unquoted Bearer / sk- / custom KV / URL userinfo tokens split across tool_calls
    r2 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R5 20KB unquoted tokens split across tool_calls",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200
    for canary in all_canaries:
        assert canary not in r2.text, f"Canary '{canary}' leaked in R5 Turn 2 SSE!"

    f2 = _parse_sse_frames(r2.text)
    rejoined_u = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f2
        if f.get("type") in ("content", "text_delta")
    )
    assert rejoined_u == (
        "Lead Bearer [REDACTED] mid [REDACTED] my_secret_token=[REDACTED] "
        "https://[REDACTED]@example.invalid/x tail-ok"
    )

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        for canary in all_canaries:
            assert canary not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, all_canaries + ["synlongu"])


def test_f14_r5_p1_2_true_on_streaming_150kb_and_1byte_30kb_unmatched_brace_benchmarks():
    """
    R5 P1-2 Performance Regression:
    1. Stream 150KB plain ASCII, 150KB URL text, and 150KB prose across StreamingSecretScrubber
       at chunk sizes (64, 1024, 153600) -> each MUST finish in < 60 ms.
    2. Stream 30KB unmatched brace `"if (a > 0) {\\n" + ("A" * 100 + " ") * 300` 1 single byte
       at a time (30,313 `feed(ch)` calls + `flush()`) -> MUST finish in < 100 ms and preserve
       exact text byte-for-byte.
    """
    size_150kb = 150 * 1024  # 153,600 bytes

    plain_150kb = "a" * size_150kb
    url_mid = " https://synu:synp@example.invalid/x "
    pad_half = (size_150kb - len(url_mid)) // 2
    url_150kb = ("clinical note word " * (pad_half // 19)) + url_mid + (
        "summary observation " * (pad_half // 20)
    )
    prose_150kb = ("Synthetic clinical cohort sentence with safe numbers 12345. " * 2600)[
        :size_150kb
    ]

    # Warm regex & scanner caches once
    warm = StreamingSecretScrubber()
    warm.feed("warmup https://u:p@example.invalid/x ")
    warm.flush()

    stream_150kb_cases = [
        ("plain_150kb", plain_150kb, plain_150kb, []),
        ("url_150kb", url_150kb, SecretScrubber.scrub_string(url_150kb), ["synu", "synp"]),
        ("prose_150kb", prose_150kb, prose_150kb, []),
    ]

    for case_name, raw_payload, expected_out, forbidden in stream_150kb_cases:
        for chunk_size in (64, 1024, 153600):
            chunks = _chunk_string(raw_payload, chunk_size)
            t0 = time.perf_counter()
            scrubber = StreamingSecretScrubber()
            parts = [scrubber.feed(c) for c in chunks]
            parts.append(scrubber.flush())
            joined = "".join(parts)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            assert elapsed_ms < 60.0, (
                f"Streaming 150KB case '{case_name}' (chunk_size={chunk_size}) took "
                f"{elapsed_ms:.2f}ms (must be < 60ms)"
            )
            assert joined == expected_out
            for lit in forbidden:
                assert lit not in joined

    # 30KB unmatched brace streamed 1 single byte at a time (30,313 feed() calls + flush())
    unmatched_brace_30kb = "if (a > 0) {\n" + (("A" * 100 + " ") * 300)
    assert len(unmatched_brace_30kb) == 30313

    t0 = time.perf_counter()
    brace_scrubber = StreamingSecretScrubber()
    brace_parts = [brace_scrubber.feed(ch) for ch in unmatched_brace_30kb]
    brace_parts.append(brace_scrubber.flush())
    brace_out = "".join(brace_parts)
    brace_elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert brace_elapsed_ms < 100.0, (
        f"1-byte 30KB unmatched-brace stream took {brace_elapsed_ms:.2f}ms (must be < 100ms)"
    )
    assert brace_out == unmatched_brace_30kb


# ==============================================================================
# Round 6 Codex Regression Suite (Multi-Level Backslash-Parity Quote Suppression)
# ==============================================================================


def test_f14_r6_p1_1_multilevel_json_encoded_17kb_escaped_inner_quotes_and_trailing_backslash_zero_leak(
    tmp_path: Path,
):
    """
    R6 P1-1 Regression:
    1x and 2x JSON-encoded 17KB sensitive values containing inner escaped quotes
    (`"SYN-VALID-INNER"SYN-VALID-TAIL`) and trailing literal backslashes (`SYN-BS-END\\`),
    split mid-secret AND split right between `\\` and `"` of the closing delimiter across
    interleaved `tool_call` events, must yield 0 canary hits in raw SSE and SQLite while
    emitting 100% valid multi-layer JSON at every nesting level.
    """
    canary_inner = "SYN-VALID-INNER"
    canary_tail = "SYN-VALID-TAIL"
    canary_bs = "SYN-BS-END"
    canaries = [canary_inner, canary_tail, canary_bs]

    # 1. 1x JSON-encoded (`B = 1`: opening `\"`, inner quote `\\\"`, closing `\"`)
    inner_1x = json.dumps(
        {
            "custom_api_key": ("A" * 17000) + f'"{canary_inner}"{canary_tail}',
            "safe_inner": "SYN-INNER-OK",
        }
    )
    outer_1x = json.dumps({"payload": inner_1x, "safe_outer": "SYN-OUTER-OK"})

    # 2. 2x JSON-encoded (`B = 3`: opening `\\\"`, inner quote `\\\\\\\"`, closing `\\\"`)
    outer_2x = json.dumps({"wrap": outer_1x, "safe_top": "SYN-TOP-OK"})

    # 3. 1x JSON-encoded with trailing literal backslash inside secret (`"A"*17000 + '..."SYN-BS-END\\'`)
    inner_bs = json.dumps(
        {
            "custom_api_key": ("A" * 17000) + f'"{canary_inner}"{canary_bs}\\',
            "safe_inner": "SYN-INNER-OK",
        }
    )
    outer_bs = json.dumps({"payload": inner_bs, "safe_outer": "SYN-OUTER-OK"})

    # Unit check on SecretScrubber.scrub_string AND 1-byte StreamingSecretScrubber across all 3 payloads
    for label, payload, depth in (
        ("1x_inner_quotes", outer_1x, 2),
        ("2x_inner_quotes", outer_2x, 3),
        ("1x_trailing_backslash", outer_bs, 2),
    ):
        s_str = SecretScrubber.scrub_string(payload)
        for c in canaries:
            assert c not in s_str, f"Canary '{c}' survived scrub_string on {label}!"

        scrubber_1b = StreamingSecretScrubber()
        streamed_1b = "".join(scrubber_1b.feed(ch) for ch in payload) + scrubber_1b.flush()
        for c in canaries:
            assert c not in streamed_1b, f"Canary '{c}' leaked in 1-byte stream on {label}!"

        parsed_top = json.loads(streamed_1b)
        if depth == 2:
            assert parsed_top["safe_outer"] == "SYN-OUTER-OK"
            parsed_inner = json.loads(parsed_top["payload"])
            assert parsed_inner == {
                "custom_api_key": "[REDACTED]",
                "safe_inner": "SYN-INNER-OK",
            }
        else:
            assert parsed_top["safe_top"] == "SYN-TOP-OK"
            parsed_mid = json.loads(parsed_top["wrap"])
            assert parsed_mid["safe_outer"] == "SYN-OUTER-OK"
            parsed_inner = json.loads(parsed_mid["payload"])
            assert parsed_inner == {
                "custom_api_key": "[REDACTED]",
                "safe_inner": "SYN-INNER-OK",
            }

    # End-to-end Harness SSE turns splitting mid-secret AND right inside the closing `\"` / `\\\"` across `tool_call`!
    db_path = tmp_path / "syn_f14_r6_multilevel_bs.sqlite"
    upload_dir = tmp_path / "syn_uploads_r6_1"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)
    seed_db = SessionCls()
    project, _, _ = _seed_syn_project_with_dataset_and_script(seed_db, upload_dir)
    project_id = project.id
    seed_db.close()

    # Locate the exact index of the closing quote `"` of `custom_api_key`'s value in `outer_1x`
    close_delim_pos_1x = outer_1x.index(canary_tail) + len(canary_tail)
    assert outer_1x[close_delim_pos_1x : close_delim_pos_1x + 2] == '\\"'

    close_delim_pos_2x = outer_2x.index(canary_tail) + len(canary_tail)
    assert outer_2x[close_delim_pos_2x : close_delim_pos_2x + 4] == '\\\\\\"'

    close_quote_pos_bs = outer_bs.index(', \\"safe_inner\\"') - 1
    assert outer_bs[close_quote_pos_bs] == '"' and outer_bs[close_quote_pos_bs - 1] == "\\"

    async def turn_1_outer_1x_split_mid_and_inside_closing_delim(**kwargs):
        mid_1 = 9000
        # Split 1: after 9,000 'A's -> tool_call -> rest up through `\` of closing `\"` -> tool_call -> `"` + remainder!
        yield {"type": "text_delta", "delta": outer_1x[:mid_1]}
        yield {
            "type": "tool_call",
            "call_id": "syn-r6-1x-t1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R6 1x tool 1",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": outer_1x[mid_1 : close_delim_pos_1x + 1]}
        yield {
            "type": "tool_call",
            "call_id": "syn-r6-1x-t2",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R6 1x tool 2 (between \\ and \")",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": outer_1x[close_delim_pos_1x + 1 :]}

    async def turn_2_outer_2x_split_inside_closing_delim(**kwargs):
        mid_2 = 17100
        # Split inside 2x-encoded `\\\"` (2 backslashes before tool_call, 1 backslash + `"` after tool_call!)
        yield {"type": "text_delta", "delta": outer_2x[:mid_2]}
        yield {
            "type": "tool_call",
            "call_id": "syn-r6-2x-t1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R6 2x tool 1",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": outer_2x[mid_2 : close_delim_pos_2x + 2]}
        yield {
            "type": "tool_call",
            "call_id": "syn-r6-2x-t2",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R6 2x tool 2 (inside \\\\\\\")",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": outer_2x[close_delim_pos_2x + 2 :]}

    async def turn_3_trailing_backslash_split_before_quote(**kwargs):
        yield {"type": "text_delta", "delta": outer_bs[:close_quote_pos_bs]}
        yield {
            "type": "tool_call",
            "call_id": "syn-r6-bs-t1",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "summary": "SYN R6 trailing backslash tool",
            "arguments": {},
        }
        yield {"type": "text_delta", "delta": outer_bs[close_quote_pos_bs:]}

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport(
            [
                turn_1_outer_1x_split_mid_and_inside_closing_delim,
                turn_2_outer_2x_split_inside_closing_delim,
                turn_3_trailing_backslash_split_before_quote,
            ]
        ),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # Execute Turn 1 (1x JSON-encoded)
    r1 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R6 1x JSON-encoded 17KB inner-quote split test",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r1.status_code == 200
    for c in canaries:
        assert c not in r1.text, f"Canary '{c}' leaked in R6 Turn 1 raw SSE!"
    f1 = _parse_sse_frames(r1.text)
    conv_id = next(f["conversation_id"] for f in f1 if f.get("conversation_id"))
    rejoined_1 = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f1
        if f.get("type") in ("content", "text_delta")
    )
    p1_outer = json.loads(rejoined_1)
    assert p1_outer["safe_outer"] == "SYN-OUTER-OK"
    assert json.loads(p1_outer["payload"]) == {
        "custom_api_key": "[REDACTED]",
        "safe_inner": "SYN-INNER-OK",
    }

    # Execute Turn 2 (2x JSON-encoded)
    r2 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R6 2x JSON-encoded 17KB inner-quote split test",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r2.status_code == 200
    for c in canaries:
        assert c not in r2.text, f"Canary '{c}' leaked in R6 Turn 2 raw SSE!"
    f2 = _parse_sse_frames(r2.text)
    rejoined_2 = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f2
        if f.get("type") in ("content", "text_delta")
    )
    p2_top = json.loads(rejoined_2)
    assert p2_top["safe_top"] == "SYN-TOP-OK"
    p2_mid = json.loads(p2_top["wrap"])
    assert p2_mid["safe_outer"] == "SYN-OUTER-OK"
    assert json.loads(p2_mid["payload"]) == {
        "custom_api_key": "[REDACTED]",
        "safe_inner": "SYN-INNER-OK",
    }

    # Execute Turn 3 (1x JSON-encoded with trailing literal backslash in secret)
    r3 = client.post(
        "/api/chat/stream",
        json={
            "message": "Run R6 trailing backslash 17KB split test",
            "conversation_id": conv_id,
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert r3.status_code == 200
    for c in canaries:
        assert c not in r3.text, f"Canary '{c}' leaked in R6 Turn 3 raw SSE!"
    f3 = _parse_sse_frames(r3.text)
    rejoined_3 = "".join(
        f.get("content") or f.get("delta") or ""
        for f in f3
        if f.get("type") in ("content", "text_delta")
    )
    p3_outer = json.loads(rejoined_3)
    assert p3_outer["safe_outer"] == "SYN-OUTER-OK"
    assert json.loads(p3_outer["payload"]) == {
        "custom_api_key": "[REDACTED]",
        "safe_inner": "SYN-INNER-OK",
    }

    for suffix in ("", "/audit", "/audit/export"):
        check_res = client.get(
            f"/api/chat/conversations/{conv_id}{suffix}",
            params={"project_id": project_id},
        )
        assert check_res.status_code == 200
        for c in canaries:
            assert c not in check_res.text

    engine.dispose()
    _assert_zero_canary_hits_in_sqlite_file(db_path, canaries)


# ==============================================================================
# Combined #30 (Cohort/Adjudication) x #31 (Chat Turn Audit/Events) Deletion Gate
# ==============================================================================


def test_delete_project_cleans_both_cohort_and_chat_audit_subtrees(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Combined PIS-F06 (#30) x PIS-F14 (#31) regression gate:
    Deleting a project that holds BOTH `CohortDraft` + `CohortDateAdjudication` (partial date
    `2025-06`) AND `Conversation` + `ChatMessage` + `ChatTurnAudit` + `ChatTurnEvent` +
    `HarnessApprovalRecord` must succeed cleanly under `PRAGMA foreign_keys = ON`, leaving
    0 rows across all 9 tables and 0 leftover upload directories on disk.
    """
    import app.routers.datasets as datasets_router_mod
    import app.routers.projects as projects_router_mod

    db_path = tmp_path / "syn_f06_f14_join_del.sqlite"
    upload_dir = tmp_path / "syn_uploads_join_del"
    upload_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router_mod, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router_mod, "UPLOAD_DIR", upload_dir)

    engine, SessionCls, db_url = _create_file_sqlite_session(db_path)

    seed_db = SessionCls()
    try:
        LLMService(seed_db).update_setting(
            "openai",
            api_key="sk-syn-config-key-00000001",
            model="syn-gpt-4o-2026",
            enabled=True,
            is_default=True,
        )
    finally:
        seed_db.close()

    holder: Dict[str, str] = {}

    async def turn_with_tool_and_approval(**kwargs):
        call_db = SessionCls()
        try:
            mcp = ICDEMCPServer.from_session(
                call_db,
                upload_dir=upload_dir,
                project_id=holder["project_id"],
            )
            inspect_res = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-join-rpc-1",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_inspect_dataset",
                        "arguments": {"dataset_id": holder["dataset_id"]},
                    },
                }
            )["result"]["structuredContent"]
            appr_res = mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "syn-join-rpc-2",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_request_approval",
                        "arguments": {
                            "action": "confirm_syn_join_cohort",
                            "title": "Confirm SYN-DM-JOIN Partial-Date Cohort",
                            "summary": "Approve adjudicated 2025-06 partial date cohort for SYN-DM-JOIN.",
                            "options": ["Approve", "Reject"],
                        },
                    },
                }
            )["result"]["structuredContent"]
        finally:
            call_db.close()

        yield {
            "type": "tool_call",
            "call_id": "call_syn_join_inspect_01",
            "tool_name": "icde_inspect_dataset",
            "status": "completed",
            "duration_ms": 14,
            "arguments": {"dataset_id": holder["dataset_id"]},
            "output": inspect_res,
        }
        yield {
            "type": "tool_call",
            "call_id": "call_syn_join_appr_02",
            "tool_name": "icde_request_approval",
            "status": "completed",
            "duration_ms": 7,
            "arguments": {
                "action": "confirm_syn_join_cohort",
                "title": "Confirm SYN-DM-JOIN Partial-Date Cohort",
            },
            "output": appr_res,
        }
        yield {
            "type": "content",
            "content": "Inspected SYN-DM-JOIN and logged PI approval checkpoint.",
        }

    adapter = OpenCodeHarnessAdapter(
        transport=_ScriptedOpenCodeTransport([turn_with_tool_and_approval]),
        database_url=db_url,
        upload_dir=upload_dir,
    )
    client = _build_client(SessionCls, adapter)

    # 1. Create synthetic project `SYN-F06-F14-JOIN-DEL`
    proj_resp = client.post(
        "/api/projects",
        json={
            "name": "SYN-F06-F14-JOIN-DEL",
            "description": "100% SYN-* combined F06 cohort + F14 chat audit deletion project",
        },
    )
    assert proj_resp.status_code == 201, proj_resp.text
    project_id = proj_resp.json()["id"]
    holder["project_id"] = project_id

    # 2. Create synthetic RAW dataset `SYN-DM-JOIN` and upload CSV with partial date `2025-06`
    ds_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN-DM-JOIN",
            "description": "Synthetic demographics dataset with partial clinical date",
            "project_id": project_id,
            "patient_id_column": "SUBJID",
            "study_name": "SYN-JOIN-STUDY",
            "version_name": "v1.0",
        },
    )
    assert ds_resp.status_code == 201, ds_resp.text
    dataset_id = ds_resp.json()["id"]
    holder["dataset_id"] = dataset_id

    syn_dm_csv = (
        "SUBJID,RANDFL,AGE,RANDDT\n"
        "SYN-SUBJ-0001,Y,54,2025-03-15\n"
        "SYN-SUBJ-0002,Y,61,2025-06\n"
        "SYN-SUBJ-0003,Y,47,2024-11-20\n"
        "SYN-SUBJ-0004,N,50,2025-04-10\n"
    ).encode("utf-8")
    up_resp = client.post(
        f"/api/datasets/{dataset_id}/files?project_id={project_id}",
        files=[("files", ("SYN-DM-JOIN.csv", io.BytesIO(syn_dm_csv), "text/csv"))],
    )
    assert up_resp.status_code == 200, up_resp.text
    file_id = up_resp.json()[0]["id"]

    var_resp = client.patch(
        f"/api/datasets/{dataset_id}/variables?project_id={project_id}&file_id={file_id}",
        json={
            "variables": [
                {
                    "column_name": "SUBJID",
                    "effective_data_type": "identifier",
                    "clinical_role": "primary_key",
                },
                {
                    "column_name": "RANDFL",
                    "effective_data_type": "categorical",
                    "clinical_role": "general",
                },
                {
                    "column_name": "AGE",
                    "effective_data_type": "numeric",
                    "clinical_role": "baseline_covariate",
                },
                {
                    "column_name": "RANDDT",
                    "effective_data_type": "date",
                    "clinical_role": "visit_time",
                },
            ]
        },
    )
    assert var_resp.status_code == 200, var_resp.text

    # 3. Create CohortDraft + CohortDateAdjudication (`2025-06`) and confirm derived cohort
    draft_resp = client.post(
        f"/api/datasets/{dataset_id}/cohorts/drafts?project_id={project_id}",
        json={
            "name": "SYN-JOIN-COHORT-DRAFT",
            "criteria": [
                {
                    "step_id": "inc_rand",
                    "criterion_type": "inclusion",
                    "column_name": "RANDFL",
                    "operator": "eq",
                    "value": "Y",
                },
                {
                    "step_id": "inc_dt",
                    "criterion_type": "inclusion",
                    "column_name": "RANDDT",
                    "operator": "gte",
                    "value": "2025-01-01",
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_id = draft_resp.json()["id"]

    adj_resp = client.put(
        f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={project_id}",
        json={
            "items": [
                {
                    "step_id": "inc_dt",
                    "subject_id": "SYN-SUBJ-0002",
                    "raw_date_value": "2025-06",
                    "decision": "pass_step",
                    "note": "SYN CRF review confirmed June 2025 randomization",
                }
            ]
        },
    )
    assert adj_resp.status_code == 200, adj_resp.text

    confirm_resp = client.post(
        f"/api/cohorts/drafts/{draft_id}/confirm?project_id={project_id}",
        json={"output_dataset_name": "SYN-DM-JOIN-FAS"},
    )
    assert confirm_resp.status_code in (200, 201), confirm_resp.text

    # 4. Execute chat turn with tool call + approval record
    chat_resp = client.post(
        "/api/chat/stream",
        json={
            "message": "Inspect @SYN-DM-JOIN and request approval for cohort derivation",
            "project_id": project_id,
            "provider": "openai",
            "mode": "harness",
        },
    )
    assert chat_resp.status_code == 200, chat_resp.text
    sse_frames = _parse_sse_frames(chat_resp.text)
    conv_id = next(f["conversation_id"] for f in sse_frames if f.get("conversation_id"))

    target_tables = (
        "projects",
        "datasets",
        "cohort_drafts",
        "cohort_date_adjudications",
        "conversations",
        "chat_messages",
        "chat_turn_audits",
        "chat_turn_events",
        "harness_approvals",
    )

    # Verify all 9 target tables and upload directories are populated before deletion
    with sqlite3.connect(db_path) as conn:
        for table in target_tables:
            count_before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert count_before >= 1, f"Expected >= 1 row in {table} before delete, got 0"
    assert any(upload_dir.iterdir()), "Expected dataset directories in upload_dir before delete"

    # 5. Enable SQLite FK enforcement for deletion to prove strict topological delete ordering,
    #    then delete project via HTTP endpoint and verify 0 remaining rows + 0 leftover upload dirs
    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks_for_delete(dbapi_conn, _connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    engine.dispose()

    del_resp = client.delete(f"/api/projects/{project_id}")
    assert del_resp.status_code in (200, 204), del_resp.text

    with sqlite3.connect(db_path) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM projects WHERE id = ?", (project_id,)).fetchone()[0]
            == 0
        )
        for scoped_table in (
            "datasets",
            "cohort_drafts",
            "cohort_date_adjudications",
            "conversations",
            "chat_turn_audits",
            "chat_turn_events",
            "harness_approvals",
        ):
            rem = conn.execute(
                f"SELECT COUNT(*) FROM {scoped_table} WHERE project_id = ?",
                (project_id,),
            ).fetchone()[0]
            assert rem == 0, f"Expected 0 rows for project in {scoped_table}, got {rem}"

        rem_msgs = conn.execute(
            "SELECT COUNT(*) FROM chat_messages WHERE conversation_id = ?",
            (conv_id,),
        ).fetchone()[0]
        assert rem_msgs == 0, f"Expected 0 chat_messages for deleted project, got {rem_msgs}"

        for table in target_tables:
            total_after = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            assert total_after == 0, f"Expected 0 total rows in {table} after delete, got {total_after}"

    leftover_uploads = list(upload_dir.iterdir())
    assert leftover_uploads == [], f"Expected 0 leftover upload dirs, found: {leftover_uploads}"

    engine.dispose()
