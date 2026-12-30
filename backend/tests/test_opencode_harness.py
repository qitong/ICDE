"""
End-to-end whitebox & blackbox tests for `OpenCodeHarnessAdapter` and FastAPI
`/api/harness/*` + `/api/chat/stream` endpoints using mocked `opencode serve`
HTTP/SSE transports (`httpx.MockTransport` and `OpenCodeTransport`).

Zero external API keys or patient files required.
"""

from __future__ import annotations

import io
import json
import os
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Tuple
import httpx
import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.harness.opencode_adapter import HttpOpenCodeTransport, OpenCodeHarnessAdapter
from app.harness.opencode_config import OpenCodeConfigBuilder
from app.harness.protocol import ApprovalDecisionRequest, HarnessTurnRequest
from app.harness.workspace_guard import ReadOnlyDatasetViolationError, WorkspaceGuard
from app.main import app
from app.mcp.icde_mcp_server import ICDEMCPServer
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.project import Project
from app.routers.harness import get_harness_adapter
from app.schemas.chat import MentionRef
from app.services.file_parser import FileParser
from app.services.llm_service import LLMService


def _parse_sse_events(raw_body: str) -> List[Dict[str, Any]]:
    """Parse SSE `data: {...}` frames emitted by FastAPI StreamingResponse."""
    events: List[Dict[str, Any]] = []
    for line in raw_body.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


@pytest.fixture
def harness_fixture(test_db, test_upload_dir, sample_csv_content, monkeypatch):
    """Set up synthetic project, RAW dataset, and configured multi-LLM providers."""
    import socket

    real_getaddrinfo = socket.getaddrinfo

    def synthetic_dns(host, *args, **kwargs):
        if host == "api.moonshot.cn":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", synthetic_dns)
    llm_service = LLMService(test_db)
    llm_service.update_setting("openai", api_key="sk-test-openai", model="gpt-4o", enabled=True, is_default=True)
    llm_service.update_setting("claude", api_key="sk-test-claude", model="claude-sonnet-4-20250514", enabled=True)
    llm_service.update_setting("gemini", api_key="AIzaTestGemini", model="gemini-2.0-flash", enabled=True)
    llm_service.update_setting(
        "kimi",
        api_key="sk-test-kimi",
        model="moonshot-v1-32k",
        api_base_url="https://api.moonshot.cn/v1",
        enabled=True,
    )

    project = Project(name="Trial R1 Harness", description="Synthetic clinical project")
    test_db.add(project)
    test_db.commit()

    raw_dir = test_upload_dir / "raw_adsl"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_csv = raw_dir / "adsl.csv"
    raw_csv.write_text(sample_csv_content, encoding="utf-8")

    row_count, col_count, _, col_info_json = FileParser.parse_file(raw_csv)

    raw_ds = Dataset(
        name="ADSL",
        type=DatasetType.RAW,
        project_id=project.id,
        study_name="STUDY-R1",
        version_name="v1.0",
        patient_id_column="SUBJID",
        folder_path=str(raw_dir),
        row_count=row_count,
        column_count=col_count,
        file_count=1,
        total_size=raw_csv.stat().st_size,
    )
    test_db.add(raw_ds)
    test_db.commit()

    raw_file = DatasetFile(
        dataset_id=raw_ds.id,
        file_name="adsl.csv",
        original_name="ADSL.csv",
        file_path=str(raw_csv),
        file_type="csv",
        file_size=raw_csv.stat().st_size,
        row_count=row_count,
        column_count=col_count,
        column_info=col_info_json,
        parse_status="parsed",
    )
    test_db.add(raw_file)
    test_db.commit()
    WorkspaceGuard(test_db, workspace_root=test_upload_dir).lock_raw_dataset_files(
        dataset_id=raw_ds.id
    )

    try:
        yield {
            "db": test_db,
            "upload_dir": test_upload_dir,
            "project": project,
            "dataset": raw_ds,
            "raw_csv": raw_csv,
        }
    finally:
        WorkspaceGuard.unlock_for_deletion(raw_ds)


@pytest.fixture
def synthetic_raw_scope(test_db, test_upload_dir):
    """Two owned RAW datasets and one orphan, all under the normal upload root."""
    project_a = Project(id="SYN-PROJ-A", name="Synthetic Project A")
    project_b = Project(id="SYN-PROJ-B", name="Synthetic Project B")
    test_db.add_all([project_a, project_b])

    datasets = {}
    for name, dataset_id, project_id in (
        ("SYN_RAW_A", "00000000-0000-4000-8000-00000000000a", project_a.id),
        ("SYN_RAW_B", "00000000-0000-4000-8000-00000000000b", project_b.id),
        ("SYN_RAW_ORPHAN", "00000000-0000-4000-8000-00000000000c", None),
    ):
        folder = test_upload_dir / f"{name}-{dataset_id}"
        folder.mkdir()
        raw_file = folder / "synthetic.csv"
        raw_file.write_text("SYN_ID\nSYN001\n", encoding="utf-8")
        dataset = Dataset(
            id=dataset_id,
            name=name,
            type=DatasetType.RAW,
            project_id=project_id,
            folder_path=str(folder),
            file_count=1,
        )
        dataset.files.append(
            DatasetFile(
                file_name="synthetic.csv",
                original_name="synthetic.csv",
                file_path=str(raw_file),
                file_type="csv",
                file_size=raw_file.stat().st_size,
            )
        )
        test_db.add(dataset)
        datasets[name] = (dataset, folder, raw_file)
    test_db.commit()
    return project_a, datasets


def test_syn_p0_3_scoped_raw_agents_lists_exact_project_paths(
    test_db, test_upload_dir, tmp_path, synthetic_raw_scope
):
    """SYN-P0-3-SCOPED-RAW: an owned RAW folder and file must appear in AGENTS.md."""
    project_a, datasets = synthetic_raw_scope
    builder = OpenCodeConfigBuilder(test_db, upload_dir=test_upload_dir)
    bundle = builder.build(
        provider_name="openai",
        project_id=project_a.id,
        target_dir=tmp_path / "opencode-a",
        require_api_key=False,
    )

    agents = bundle.agents_md_path.read_text(encoding="utf-8")
    protected_section = agents.split("## Protected Read-Only Paths (`DatasetType.RAW`)", 1)[1]
    listed_paths = {
        line.removeprefix("- `").removesuffix("`")
        for line in protected_section.splitlines()
        if line.startswith("- `")
    }
    own_dataset, own_folder, own_file = datasets["SYN_RAW_A"]
    assert listed_paths == {str(own_folder.resolve()), str(own_file.resolve())}
    assert bundle.raw_protected_paths == sorted(listed_paths)

    scoped_roots = WorkspaceGuard(test_db).get_protected_raw_roots(project_id=project_a.id)
    assert set(scoped_roots) == {
        (own_dataset.id, own_folder.resolve()),
        (own_dataset.id, own_file.resolve()),
    }


def test_syn_p0_3_zero_leak_keeps_foreign_raw_denied(
    test_db, test_upload_dir, tmp_path, synthetic_raw_scope
):
    """SYN-P0-3-ZERO-LEAK: foreign and orphan RAW identifiers stay off both artifacts."""
    project_a, datasets = synthetic_raw_scope
    bundle = OpenCodeConfigBuilder(test_db, upload_dir=test_upload_dir).build(
        provider_name="openai",
        project_id=project_a.id,
        target_dir=tmp_path / "opencode-a",
        require_api_key=False,
    )
    agents = bundle.agents_md_path.read_text(encoding="utf-8")
    config_raw = bundle.config_path.read_text(encoding="utf-8")
    for name in ("SYN_RAW_B", "SYN_RAW_ORPHAN"):
        dataset, folder, _ = datasets[name]
        for artifact in (agents, config_raw):
            assert dataset.id not in artifact
            assert folder.name not in artifact
            assert str(folder.resolve()) not in artifact

    permissions = json.loads(config_raw)["permission"]
    upload_root = str(test_upload_dir.resolve())
    assert permissions["edit"][f"{upload_root}/**"] == "deny"
    assert permissions["bash"][f"*{upload_root}*"] == "deny"
    guard = WorkspaceGuard(test_db, workspace_root=test_upload_dir)
    for name in ("SYN_RAW_B", "SYN_RAW_ORPHAN"):
        dataset, folder, raw_file = datasets[name]
        with pytest.raises(ReadOnlyDatasetViolationError) as denied:
            guard.assert_writable(raw_file)
        assert denied.value.dataset_id == dataset.id
        with pytest.raises(ReadOnlyDatasetViolationError):
            guard.assert_writable(folder / "new.csv")


def _build_mock_opencode_http_transport(
    db,
    upload_dir: Path,
    dataset_id: str,
    recorded_requests: List[Dict[str, Any]],
    project_id: str,
) -> HttpOpenCodeTransport:
    """
    Create an `HttpOpenCodeTransport` wired to an `httpx.MockTransport` that simulates
    `opencode serve` REST + SSE endpoints and invokes the real `ICDEMCPServer` tools!
    """
    mcp_server = ICDEMCPServer.from_session(db, upload_dir=upload_dir, project_id=project_id)

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body_json = json.loads(request.content.decode("utf-8")) if request.content else None
        recorded_requests.append(
            {
                "method": method,
                "path": path,
                "headers": dict(request.headers),
                "body": body_json,
            }
        )

        if method == "GET" and path == "/session":
            return httpx.Response(200, json=[])

        if method == "POST" and path == "/session":
            return httpx.Response(200, json={"id": "ses_mock_001", "title": body_json.get("title")})

        if method == "POST" and path == "/session/ses_mock_001/message":
            # Execute real MCP calls just as OpenCode would over icde-mcp
            inspect_rpc = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "c1",
                    "method": "tools/call",
                    "params": {"name": "icde_inspect_dataset", "arguments": {"dataset_id": dataset_id}},
                }
            )
            inspect_out = inspect_rpc["result"]["structuredContent"]

            save_rpc = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "c2",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_save_script",
                        "arguments": {
                            "name": "fas_derivation_r1",
                            "display_name": "FAS Derivation Script",
                            "description": "Filter RANDFL == 'Y' and PPROTFL != 'Y'",
                            "code": (
                                "import pandas as pd\n"
                                "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                                "    return df[(df['RANDFL'] == 'Y') & (df['PPROTFL'] != 'Y')].copy()\n"
                            ),
                        },
                    },
                }
            )
            save_out = save_rpc["result"]["structuredContent"]
            script_id = save_out["script"]["id"]

            derive_rpc = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "c3",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_derive_dataset",
                        "arguments": {
                            "source_dataset_id": dataset_id,
                            "script_id": script_id,
                            "output_name": "ADSL_FAS",
                        },
                    },
                }
            )
            derive_out = derive_rpc["result"]["structuredContent"]

            approval_rpc = mcp_server.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": "c4",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_request_approval",
                        "arguments": {
                            "action": "confirm_fas_cohort",
                            "title": "Confirm FAS Cohort Criteria",
                            "summary": "Retained 3/5 randomized subjects without protocol deviations.",
                            "options": ["Confirm FAS (n=3)", "Switch to Safety Set", "Reject"],
                        },
                    },
                }
            )
            approval_out = approval_rpc["result"]["structuredContent"]

            sse_frames = [
                {"type": "server.connected", "properties": {}},
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": "prt_tool_1",
                            "sessionID": "ses_mock_001",
                            "type": "tool",
                            "callID": "call_inspect_1",
                            "tool": "icde-mcp_icde_inspect_dataset",
                            "state": {
                                "status": "running",
                                "title": "Inspecting @STUDY-R1/ADSL columns",
                                "input": {"dataset_id": dataset_id},
                            },
                        }
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": "prt_tool_1",
                            "sessionID": "ses_mock_001",
                            "type": "tool",
                            "callID": "call_inspect_1",
                            "tool": "icde-mcp_icde_inspect_dataset",
                            "state": {
                                "status": "completed",
                                "title": "Inspected ADSL (5 rows, 6 cols)",
                                "input": {"dataset_id": dataset_id},
                                "output": json.dumps(inspect_out),
                                "time": {"start": 1000, "end": 1018},
                            },
                        }
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": "prt_tool_2",
                            "sessionID": "ses_mock_001",
                            "type": "tool",
                            "callID": "call_save_2",
                            "tool": "icde-mcp_icde_save_script",
                            "state": {
                                "status": "completed",
                                "title": "Saved FAS Derivation Script",
                                "output": json.dumps(save_out),
                            },
                        }
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": "prt_tool_3",
                            "sessionID": "ses_mock_001",
                            "type": "tool",
                            "callID": "call_derive_3",
                            "tool": "icde-mcp_icde_derive_dataset",
                            "state": {
                                "status": "completed",
                                "title": "Derived ADSL_FAS (3 rows)",
                                "output": json.dumps(derive_out),
                            },
                        }
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {
                            "id": "prt_tool_4",
                            "sessionID": "ses_mock_001",
                            "type": "tool",
                            "callID": "call_appr_4",
                            "tool": "icde-mcp_icde_request_approval",
                            "state": {
                                "status": "completed",
                                "title": "Requested PI cohort confirmation",
                                "output": json.dumps(approval_out),
                            },
                        }
                    },
                },
                {
                    "type": "permission.asked",
                    "properties": {
                        "id": "perm_shell_01",
                        "sessionID": "ses_mock_001",
                        "permission": "bash",
                        "title": "Run R verification summary",
                        "patterns": ["Rscript summary.R"],
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {"id": "prt_txt_1", "sessionID": "ses_mock_001", "type": "text"},
                        "delta": "Inspected @ADSL (5 subjects), derived ADSL_FAS (3 subjects), ",
                    },
                },
                {
                    "type": "message.part.updated",
                    "properties": {
                        "part": {"id": "prt_txt_1", "sessionID": "ses_mock_001", "type": "text"},
                        "delta": "and queued cohort criteria for PI confirmation.",
                    },
                },
                {"type": "session.idle", "properties": {"sessionID": "ses_mock_001"}},
            ]
            sse_text = "".join(f"data: {json.dumps(frame)}\n\n" for frame in sse_frames)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_text.encode("utf-8"),
            )

        if method == "POST" and path.startswith("/session/ses_mock_001/permissions/"):
            return httpx.Response(200, json={"ok": True})

        return httpx.Response(404, json={"detail": f"Unhandled mock route {method} {path}"})

    return HttpOpenCodeTransport(
        base_url="http://127.0.0.1",
        httpx_transport=httpx.MockTransport(handler),
        use_global_event_stream=False,
    )


class TestOpenCodeAdapterMultiProvider:
    """Verify multi-provider execution over mocked `opencode serve` HTTP/SSE wire protocol."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("provider", "expected_oc_provider", "expected_model"),
        [
            ("openai", "openai", "gpt-4o"),
            ("claude", "anthropic", "claude-sonnet-4-20250514"),
            ("gemini", "google", "gemini-2.0-flash"),
            ("kimi", "kimi", "moonshot-v1-32k"),
        ],
    )
    async def test_run_turn_across_all_providers(
        self,
        harness_fixture,
        provider,
        expected_oc_provider,
        expected_model,
    ):
        recorded: List[Dict[str, Any]] = []
        transport = _build_mock_opencode_http_transport(
            harness_fixture["db"],
            harness_fixture["upload_dir"],
            harness_fixture["dataset"].id,
            recorded,
            project_id=harness_fixture["project"].id,
        )
        adapter = OpenCodeHarnessAdapter(
            transport=transport,
            database_url="sqlite:///:memory:",
            upload_dir=harness_fixture["upload_dir"],
        )

        sha_before = WorkspaceGuard.compute_sha256(harness_fixture["raw_csv"])
        result = await adapter.run_turn(
            HarnessTurnRequest(
                message="Inspect @STUDY-R1/ADSL and build FAS cohort",
                provider=provider,
                project_id=harness_fixture["project"].id,
                mentions=[
                    MentionRef(
                        type="dataset",
                        id=harness_fixture["dataset"].id,
                        path="@STUDY-R1/ADSL",
                        name="ADSL",
                    )
                ],
            ),
            harness_fixture["db"],
        )

        assert result.provider == provider
        assert result.model == expected_model
        assert "ADSL_FAS (3 subjects)" in result.content
        assert len(result.pending_approvals) == 2  # MCP clinical checkpoint + OpenCode permission.asked
        assert WorkspaceGuard.compute_sha256(harness_fixture["raw_csv"]) == sha_before

        msg_posts = [r for r in recorded if r["path"].endswith("/message")]
        assert len(msg_posts) == 1
        assert msg_posts[0]["body"]["model"] == {
            "providerID": expected_oc_provider,
            "modelID": expected_model,
        }


class TestHarnessFastAPIEndToEnd:
    """Blackbox FastAPI tests for `/api/harness/*` and `/api/chat/stream`."""

    def test_status_when_opencode_binary_unavailable(self, harness_fixture, monkeypatch):
        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
        monkeypatch.delenv("OPENCODE_BINARY", raising=False)
        monkeypatch.setattr("shutil.which", lambda _: None)

        unavailable_adapter = OpenCodeHarnessAdapter(upload_dir=harness_fixture["upload_dir"])
        app.dependency_overrides[get_db] = lambda: harness_fixture["db"]
        app.dependency_overrides[get_harness_adapter] = lambda: unavailable_adapter
        try:
            client = TestClient(app)
            resp = client.get("/api/harness/status")
            assert resp.status_code == 200
            data = resp.json()
            assert data["harness"] == "opencode"
            assert data["available"] is False
            assert data["mode"] == "unavailable"
            assert data["raw_guard_enabled"] is True
            assert data["protected_raw_datasets"] == 1
            assert "icde_derive_dataset" in data["mcp_tools"]
            assert data["diagnostic"]

            # Stream returns structured diagnostic error event instead of crashing
            stream_resp = client.post(
                "/api/harness/stream",
                json={
                    "message": "Inspect ADSL",
                    "provider": "openai",
                    "project_id": harness_fixture["project"].id,
                },
            )
            assert stream_resp.status_code == 200
            sse_events = _parse_sse_events(stream_resp.text)
            assert sse_events[0]["type"] == "error"
            assert sse_events[0]["code"] == "OPENCODE_UNAVAILABLE"
        finally:
            app.dependency_overrides.clear()

    def test_full_sse_stream_and_approval_resolution_end_to_end(self, harness_fixture):
        recorded: List[Dict[str, Any]] = []
        transport = _build_mock_opencode_http_transport(
            harness_fixture["db"],
            harness_fixture["upload_dir"],
            harness_fixture["dataset"].id,
            recorded,
            project_id=harness_fixture["project"].id,
        )
        adapter = OpenCodeHarnessAdapter(
            transport=transport,
            database_url="sqlite:///:memory:",
            upload_dir=harness_fixture["upload_dir"],
        )

        app.dependency_overrides[get_db] = lambda: harness_fixture["db"]
        app.dependency_overrides[get_harness_adapter] = lambda: adapter
        sha_before = WorkspaceGuard.compute_sha256(harness_fixture["raw_csv"])

        try:
            client = TestClient(app)

            # 1. Check /api/harness/status with active transport
            status_resp = client.get("/api/harness/status")
            assert status_resp.status_code == 200
            status_json = status_resp.json()
            assert status_json["available"] is True
            assert set(status_json["configured_providers"]) == {"openai", "claude", "gemini", "kimi"}

            # 2. Stream full closed-loop turn over /api/harness/stream
            stream_resp = client.post(
                "/api/harness/stream",
                json={
                    "message": "Read @STUDY-R1/ADSL, derive FAS dataset, and request PI confirmation",
                    "provider": "kimi",
                    "project_id": harness_fixture["project"].id,
                    "mentions": [
                        {
                            "type": "dataset",
                            "id": harness_fixture["dataset"].id,
                            "path": "@STUDY-R1/ADSL",
                            "name": "ADSL",
                        }
                    ],
                },
            )
            assert stream_resp.status_code == 200
            events = _parse_sse_events(stream_resp.text)
            event_types = [e["type"] for e in events]

            assert "tool_call" in event_types
            assert "workspace_event" in event_types
            assert "approval_required" in event_types
            assert "content" in event_types
            assert event_types[-1] == "done"

            ws_names = [e["event_name"] for e in events if e["type"] == "workspace_event"]
            assert "script_saved" in ws_names
            assert "dataset_derived" in ws_names
            assert "lineage_updated" in ws_names

            approvals = [e for e in events if e["type"] == "approval_required"]
            assert len(approvals) == 2

            # 3. Resolve both MCP clinical approval and OpenCode permission approval via API
            clinical_appr = next(a for a in approvals if a["action"] == "confirm_fas_cohort")
            perm_appr = next(a for a in approvals if a["action"] == "bash")

            resolve_clinical = client.post(
                f"/api/harness/approvals/{clinical_appr['approval_id']}?project_id={harness_fixture['project'].id}",
                json={
                    "decision": "approved",
                    "selected_option": "Confirm FAS (n=3)",
                    "comment": "Approved by PI",
                },
            )
            assert resolve_clinical.status_code == 200
            assert resolve_clinical.json()["status"] == "approved"
            assert resolve_clinical.json()["selected_option"] == "Confirm FAS (n=3)"

            resolve_perm = client.post(
                f"/api/harness/approvals/{perm_appr['approval_id']}?project_id={harness_fixture['project'].id}",
                json={
                    "decision": "approved",
                    "selected_option": "Always Allow",
                },
            )
            assert resolve_perm.status_code == 200
            assert resolve_perm.json()["status"] == "approved"
            assert any(
                r["path"] == "/session/ses_mock_001/permissions/perm_shell_01"
                and r["body"] == {"response": "always", "remember": True}
                for r in recorded
            )

            # 4. Also verify `/api/chat/stream` with `mode="harness"` routes through adapter
            chat_harness_resp = client.post(
                "/api/chat/stream",
                json={
                    "message": "Run follow-up check on @STUDY-R1/ADSL",
                    "provider": "openai",
                    "project_id": harness_fixture["project"].id,
                    "mode": "harness",
                },
            )
            assert chat_harness_resp.status_code == 200
            chat_events = _parse_sse_events(chat_harness_resp.text)
            assert any(e["type"] == "tool_call" for e in chat_events)
            assert chat_events[-1]["type"] == "done"

            # 5. Verify HTTP MCP endpoint (`/api/harness/mcp`)
            mcp_http_resp = client.post(
                "/api/harness/mcp",
                headers={"X-ICDE-Project-ID": harness_fixture["project"].id},
                json={"jsonrpc": "2.0", "id": 99, "method": "tools/list"},
            )
            assert mcp_http_resp.status_code == 200
            assert len(mcp_http_resp.json()["result"]["tools"]) == 7

            # 6. Verify RAW source file remained byte-for-byte untouched AND locked 0o444 / 0o555
            assert WorkspaceGuard.compute_sha256(harness_fixture["raw_csv"]) == sha_before
            assert (harness_fixture["raw_csv"].stat().st_mode & 0o777) == 0o444
            assert (harness_fixture["raw_csv"].parent.stat().st_mode & 0o777) == 0o555
        finally:
            app.dependency_overrides.clear()

    def test_upload_locks_raw_0o555_0o444_and_delete_dataset_succeeds(
        self, test_db, sample_csv_content
    ):
        """Verify RAW dataset upload enforces 0o555 dir + 0o444 file and DELETE unlocks cleanly."""
        app.dependency_overrides[get_db] = lambda: test_db
        try:
            client = TestClient(app)
            proj_id = client.post(
                "/api/projects",
                json={"name": "SYN-PROJ-LOCKED-RAW"},
            ).json()["id"]
            ds_resp = client.post(
                "/api/datasets",
                json={"name": "Locked_RAW_Study", "project_id": proj_id},
            )
            assert ds_resp.status_code == 201
            ds_id = ds_resp.json()["id"]

            upload_resp = client.post(
                f"/api/datasets/{ds_id}/files?project_id={proj_id}",
                files={"files": ("adsl.csv", io.BytesIO(sample_csv_content.encode()), "text/csv")},
            )
            assert upload_resp.status_code == 200

            ds_row = test_db.query(Dataset).filter(Dataset.id == ds_id).first()
            folder_path = Path(ds_row.folder_path)
            file_path = Path(ds_row.files[0].file_path)

            assert (folder_path.stat().st_mode & 0o777) == 0o555
            assert (file_path.stat().st_mode & 0o777) == 0o444
            if os.geteuid() != 0:
                with pytest.raises(PermissionError):
                    file_path.unlink()

            del_resp = client.delete(f"/api/datasets/{ds_id}?project_id={proj_id}")
            assert del_resp.status_code == 204
            assert not folder_path.exists()
        finally:
            app.dependency_overrides.clear()


def _pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _write_fake_opencode_binary(tmp_path: Path, behavior: str) -> Tuple[Path, Path, Path]:
    """
    Create a real executable mock `opencode` CLI script supporting `serve --hostname ... --port ...`
    to test `local_binary` subprocess lifecycle and permission forwarding without external deps.
    """
    bin_path = tmp_path / f"fake_opencode_{behavior}"
    meta_path = tmp_path / f"server_meta_{behavior}.json"
    perm_path = tmp_path / f"perm_receipts_{behavior}.json"

    script_source = f"""#!{sys.executable}
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BEHAVIOR = {behavior!r}
META_PATH = {str(meta_path)!r}
PERM_PATH = {str(perm_path)!r}

args = sys.argv[1:]
port = int(args[args.index("--port") + 1])

with open(META_PATH, "w", encoding="utf-8") as f:
    json.dump({{"pid": os.getpid(), "cwd": os.getcwd(), "port": port}}, f)

event_gate = threading.Event()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def _send_json(self, code, obj):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/session":
            self._send_json(200, [])
            return
        if self.path == "/event":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(b'data: {{"type": "server.connected", "properties": {{}}}}\\n\\n')
            self.wfile.flush()
            event_gate.wait(timeout=5.0)
            frames = []
            if BEHAVIOR == "ask_permission":
                frames.append({{
                    "type": "permission.asked",
                    "properties": {{
                        "id": "perm_live_42",
                        "sessionID": "ses_subproc_1",
                        "permission": "bash",
                        "title": "Execute R cohort check",
                        "patterns": ["Rscript check.R"],
                    }},
                }})
            frames.append({{
                "type": "message.part.updated",
                "properties": {{
                    "part": {{"id": "p1", "sessionID": "ses_subproc_1", "type": "text"}},
                    "delta": "Subprocess turn complete.",
                }},
            }})
            frames.append({{"type": "session.idle", "properties": {{"sessionID": "ses_subproc_1"}}}})
            for fr in frames:
                self.wfile.write(("data: " + json.dumps(fr) + "\\n\\n").encode("utf-8"))
                self.wfile.flush()
            return
        self._send_json(404, {{"error": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {{}}
        if self.path == "/session":
            self._send_json(200, {{"id": "ses_subproc_1"}})
            return
        if self.path.endswith("/prompt_async") or self.path.endswith("/message"):
            if BEHAVIOR == "fail_prompt":
                self._send_json(500, {{"error": "simulated prompt failure"}})
                return
            event_gate.set()
            self._send_json(200, {{"accepted": True}})
            return
        if "/permissions/" in self.path:
            receipts = []
            if os.path.exists(PERM_PATH):
                with open(PERM_PATH, "r", encoding="utf-8") as rf:
                    receipts = json.load(rf)
            receipts.append({{"path": self.path, "body": body}})
            with open(PERM_PATH, "w", encoding="utf-8") as wf:
                json.dump(receipts, wf)
            self._send_json(200, {{"forwarded": True}})
            return
        self._send_json(404, {{"error": "not found"}})

server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
server.serve_forever()
"""
    bin_path.write_text(textwrap.dedent(script_source), encoding="utf-8")
    bin_path.chmod(0o755)
    return bin_path, meta_path, perm_path


class TestLocalBinarySubprocessLifecycleAndPermissions:
    """Regression tests for [BLOCKING-2]: zero subprocess leaks & live `local_binary` permission forwarding."""

    @pytest.mark.asyncio
    async def test_local_binary_normal_turn_terminates_subprocess_and_cleans_workspace(
        self, harness_fixture, tmp_path: Path
    ):
        bin_path, meta_path, _ = _write_fake_opencode_binary(tmp_path, "normal")
        adapter = OpenCodeHarnessAdapter(
            binary_path=str(bin_path),
            database_url="sqlite:///:memory:",
            upload_dir=harness_fixture["upload_dir"],
        )

        result = await adapter.run_turn(
            HarnessTurnRequest(
                message="Check @STUDY-R1/ADSL",
                provider="openai",
                project_id=harness_fixture["project"].id,
            ),
            harness_fixture["db"],
        )

        assert "Subprocess turn complete." in result.content
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert not _pid_is_running(meta["pid"])
        assert not Path(meta["cwd"]).exists()
        assert adapter._active_leases == {}

    @pytest.mark.asyncio
    async def test_local_binary_stream_exception_terminates_subprocess_without_leak(
        self, harness_fixture, tmp_path: Path
    ):
        bin_path, meta_path, _ = _write_fake_opencode_binary(tmp_path, "fail_prompt")
        adapter = OpenCodeHarnessAdapter(
            binary_path=str(bin_path),
            database_url="sqlite:///:memory:",
            upload_dir=harness_fixture["upload_dir"],
        )

        result = await adapter.run_turn(
            HarnessTurnRequest(
                message="Trigger failure",
                provider="openai",
                project_id=harness_fixture["project"].id,
            ),
            harness_fixture["db"],
        )

        assert any(ev.type == "error" for ev in result.events)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert not _pid_is_running(meta["pid"])
        assert not Path(meta["cwd"]).exists()
        assert adapter._active_leases == {}

    @pytest.mark.asyncio
    async def test_local_binary_permission_asked_retains_lease_forwards_decision_then_cleans_up(
        self, harness_fixture, tmp_path: Path
    ):
        bin_path, meta_path, perm_path = _write_fake_opencode_binary(tmp_path, "ask_permission")
        adapter = OpenCodeHarnessAdapter(
            binary_path=str(bin_path),
            database_url="sqlite:///:memory:",
            upload_dir=harness_fixture["upload_dir"],
        )

        try:
            result = await adapter.run_turn(
                HarnessTurnRequest(
                    message="Run R script requiring permission",
                    provider="openai",
                    project_id=harness_fixture["project"].id,
                ),
                harness_fixture["db"],
            )

            assert len(result.pending_approvals) == 1
            checkpoint = result.pending_approvals[0]
            assert checkpoint.permission_id == "perm_live_42"

            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            # While permission is pending, daemon and workspace remain alive in bounded lease
            assert "ses_subproc_1" in adapter._active_leases
            assert _pid_is_running(meta["pid"])
            assert Path(meta["cwd"]).exists()

            resolved = await adapter.resolve_approval(
                checkpoint.approval_id,
                ApprovalDecisionRequest(decision="approved", selected_option="Approve"),
                harness_fixture["db"],
                project_id=harness_fixture["project"].id,
            )
            assert resolved.status == "approved"

            # Permission decision reached the live local_binary OpenCode HTTP server!
            receipts = json.loads(perm_path.read_text(encoding="utf-8"))
            assert receipts == [
                {
                    "path": "/session/ses_subproc_1/permissions/perm_live_42",
                    "body": {"response": "allow", "remember": False},
                }
            ]

            # Once resolved, lease is released, subprocess reaped, and workspace cleaned up!
            assert adapter._active_leases == {}
            assert not _pid_is_running(meta["pid"])
            assert not Path(meta["cwd"]).exists()
        finally:
            await adapter.close_all_leases()
