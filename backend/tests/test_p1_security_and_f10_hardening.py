"""Synthetic P1 security and F10-R1a governance regressions."""

import asyncio
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.harness.opencode_adapter import HttpOpenCodeTransport, OpenCodeHarnessAdapter
from app.harness.opencode_config import OpenCodeConfigBuilder
from app import config
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.schemas.subject_coverage import CoverageTableSelection
from app.schemas.table1_result import Table1Request
from app.services.cohort_engine import CohortEngine
from app.services.cohort_compiler import CohortValidationError
from app.services.event_timeline import _load_table
from app.services.llm_url_guard import validate_llm_base_url
from app.services.llm_providers.openai_provider import OpenAIProvider
from app.services.llm_providers.kimi_provider import KimiProvider
from app.services.llm_providers.claude_provider import ClaudeProvider
from app.services.report_sources import build_report_sources
from app.services.script_executor import ExecutionResult, ScriptExecutor
from app.services.storage_guard import resolve_confined_dataset_file
from app.services.subject_coverage import _load_keys
from app.services.table1_statistics import build_table1_result
from tests.test_c26_baseline_preview import make_table, rows60, sqlite_state, syn_env  # noqa: F401
from tests.test_f10_reports import _confirmed_chain, _create


@pytest.mark.parametrize("source", [
    "def transform(df):\n    return df.query('@__builtins__')",
    "def transform(df):\n    return '{0.__class__.__mro__}'.format(df)",
    "def transform(df):\n    return '{x.__class__}'.format_map({'x': df})",
    "def transform(df):\n    return format(df)",
])
def test_ast_rejects_query_and_format_escape(source):
    safe, reason = ScriptExecutor().validate_safety(source)
    assert not safe and reason.startswith("SecurityPolicyError:")


@pytest.mark.parametrize("attribute", ["__globals__", "__subclasses__", "format", "query"])
def test_ast_rejects_class_pattern_attribute_escape(attribute):
    source = ("def transform(df):\n"
              "    match df:\n"
              f"        case object({attribute}=captured):\n"
              "            return df\n"
              "    return df\n")
    safe, reason = ScriptExecutor().validate_safety(source)
    assert not safe and reason.startswith("SecurityPolicyError:")
    assert attribute in reason


def test_child_stdout_is_discarded_and_execution_succeeds(sample_csv_file):
    code = "def transform(df):\n    print('X' * 2000000)\n    return df"
    result = ScriptExecutor(timeout_seconds=30).execute(code, sample_csv_file)
    assert result.success, result.error
    assert len(result.output_df) == 5


@pytest.mark.asyncio
async def test_async_script_wait_does_not_block_event_loop_or_move_db(monkeypatch, tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("SUBJID\nSYN-001\n")
    executor = ScriptExecutor()
    main_thread = threading.get_ident()
    seen = []

    def execute(_code, _path):
        seen.append(("child", threading.get_ident()))
        time.sleep(0.05)
        return ExecutionResult(success=False, error="synthetic failure")

    original = executor.execute_and_save

    def save(*args, **kwargs):
        seen.append(("save", threading.get_ident()))
        return original(*args, **kwargs)

    monkeypatch.setattr(executor, "execute", execute)
    monkeypatch.setattr(executor, "execute_and_save", save)
    script = SimpleNamespace(code="def transform(df): return df")
    dataset = SimpleNamespace(type=DatasetType.DERIVED, files=[SimpleNamespace(file_path=str(source))])
    ticked = False

    async def tick():
        nonlocal ticked
        await asyncio.sleep(0.01)
        ticked = True

    result, _ = await asyncio.gather(
        executor.execute_and_save_async(script, dataset, "SYN", tmp_path, None), tick())
    assert not result.success and ticked
    assert seen == [("child", seen[0][1]), ("save", main_thread)]
    assert seen[0][1] != main_thread


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest", "https://10.0.0.2/v1", "https://192.168.1.1/v1",
    "https://172.16.0.1/v1", "https://100.64.0.1/v1", "https://[fd00::1]/v1",
    "https://[::1]/v1", "http://2130706433/v1", "http://127.0.0.1/v1",
    "https://[64:ff9b::169.254.169.254]/v1", "https://[64:ff9b::127.0.0.1]/v1",
    "https://[64:ff9b:1::1]/v1", "https://224.0.0.1/v1", "https://[ff0e::1]/v1",
    "https://[::ffff:10.0.0.1]/v1", "https://[2002:0a00:0001::]/v1",
    "https://[2001:0:0808:0808:0000:0000:f5ff:fffe]/v1",
    "https://@1.1.1.1/v1",
])
def test_llm_base_url_rejects_non_public_targets(monkeypatch, url):
    monkeypatch.delenv("ICDE_ALLOW_LOCAL_LLM_BASE_URL", raising=False)
    with pytest.raises(ValueError):
        validate_llm_base_url(url)


def test_llm_dns_and_explicit_loopback_policy(monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))])
    with pytest.raises(ValueError):
        validate_llm_base_url("https://synthetic.example/v1")
    monkeypatch.setenv("ICDE_ALLOW_LOCAL_LLM_BASE_URL", "1")
    assert validate_llm_base_url("http://127.0.0.1:1234/v1") == "http://127.0.0.1:1234/v1"
    with pytest.raises(ValueError):
        validate_llm_base_url("http://192.168.1.1/v1")
    assert validate_llm_base_url("https://1.1.1.1/v1") == "https://1.1.1.1/v1"


def test_opencode_config_revalidates_persisted_base_url(syn_env, monkeypatch):
    client, upload, db_path = syn_env
    project_id = client.post("/api/projects", json={"name": "SYN-CONFIG"}).json()["id"]
    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    try:
        for url, initially_local in (("http://127.0.0.1:1234/v1", True),
                                     ("https://192.168.1.1/v1", False)):
            with Session() as db:
                from app.models.chat import LLMSetting
                setting = db.query(LLMSetting).filter(LLMSetting.provider == "openai").first()
                if setting is None:
                    setting = LLMSetting(provider="openai", display_name="OpenAI", model="gpt-4o", enabled=True)
                    db.add(setting)
                setting.api_base_url = url
                db.commit()
                if initially_local:
                    monkeypatch.setenv("ICDE_ALLOW_LOCAL_LLM_BASE_URL", "1")
                    bundle = OpenCodeConfigBuilder(db, upload_dir=upload).build(
                        provider_name="openai", project_id=project_id, require_api_key=False)
                    bundle.cleanup()
                monkeypatch.delenv("ICDE_ALLOW_LOCAL_LLM_BASE_URL", raising=False)
                with pytest.raises(ValueError, match="LLM base URL"):
                    OpenCodeConfigBuilder(db, upload_dir=upload).build(
                        provider_name="openai", project_id=project_id, require_api_key=False)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_custom_provider_clients_do_not_follow_redirects():
    for provider in (OpenAIProvider, KimiProvider, ClaudeProvider):
        client = provider("synthetic-key", api_base_url="https://public.example/v1")._get_client()
        assert client._client.follow_redirects is False
        await client.close()


def test_settings_provider_and_auth_preflight(syn_env, monkeypatch):
    client, _, _ = syn_env
    assert client.put("/api/settings/llm/unknown", json={"model": "SYN"}).status_code == 422
    bad = client.put("/api/settings/llm/openai", json={"api_base_url": "https://169.254.169.254"})
    assert bad.status_code == 400
    monkeypatch.setenv("ICDE_AUTH_ENABLED", "1")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", "synthetic-token")
    response = client.options("/api/settings/llm", headers={
        "Origin": "http://localhost:5173", "Access-Control-Request-Method": "PUT",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert client.options("/api/settings/llm", headers={
        "Access-Control-Request-Method": "PUT",
    }).status_code == 401
    unsupported = client.put("/api/settings/llm", json={
        "default_provider": "unknown", "providers": {},
    })
    assert unsupported.status_code == 401  # Auth still applies to non-preflight requests.
    monkeypatch.delenv("ICDE_AUTH_ENABLED")
    monkeypatch.delenv("ICDE_AUTH_TOKEN")
    unsupported = client.put("/api/settings/llm", json={
        "default_provider": "unknown", "providers": {},
    })
    assert unsupported.status_code == 422
    assert unsupported.json()["detail"] == "UNSUPPORTED_LLM_PROVIDER"


def test_opencode_non_loopback_is_rejected():
    for url in ("http://192.168.1.7:4096", "http://100.64.0.1:4096",
                "http://127.0.0.2:4096", "https://example.com"):
        with pytest.raises(ValueError, match="loopback"):
            HttpOpenCodeTransport(base_url=url)
    HttpOpenCodeTransport(base_url="http://[::1]:4096")
    HttpOpenCodeTransport(base_url="http://localhost:4096")
    blocked = OpenCodeHarnessAdapter(server_url="http://192.168.1.7:4096")
    assert blocked._resolve_runtime_target() == ("unavailable", None, None, None)


@pytest.mark.parametrize("url", [
    "http://@127.0.0.1:4096", " http://127.0.0.1:4096",
    "http://127.0.0.1:4096 ", "http://127.0.0.1\\@evil:4096",
    "http://127.0.0.1:0",
])
def test_opencode_rejects_malformed_loopback_url(url):
    with pytest.raises(ValueError):
        HttpOpenCodeTransport(base_url=url)


def test_opencode_http_client_rejects_redirects_and_environment_proxies(monkeypatch):
    import app.harness.opencode_adapter as adapter
    captured = {}
    monkeypatch.setattr(adapter.httpx, "AsyncClient", lambda **kwargs: captured.update(kwargs))
    HttpOpenCodeTransport()._make_client("http://127.0.0.1:4096")
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False


def test_harness_message_reference_cannot_cross_project(syn_env):
    client, _, _ = syn_env
    owner = client.post("/api/projects", json={"name": "SYN-REF-OWNER"}).json()["id"]
    other = client.post("/api/projects", json={"name": "SYN-REF-OTHER"}).json()["id"]
    uploaded = client.post("/api/references/upload", data={"project_id": owner},
                           files={"file": ("SYN-only.md", b"# Synthetic reference\n", "text/markdown")})
    assert uploaded.status_code == 201, uploaded.text
    for endpoint in ("turn", "stream"):
        response = client.post(f"/api/harness/{endpoint}", json={
            "project_id": other, "message": "Read @references/SYN-only.md", "mentions": [],
        })
        assert response.status_code == 404


def test_five_analysis_services_reject_external_symlink(syn_env, tmp_path):
    client, upload, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    with sqlite3.connect(db_path) as sql:
        source_id, source_file_id = sql.execute(
            "SELECT dataset_id, file_id FROM cohort_drafts WHERE id=?", (draft_id,)).fetchone()
        original = Path(sql.execute("SELECT file_path FROM dataset_files WHERE id=?",
                                    (source_file_id,)).fetchone()[0])
        outside = tmp_path / "outside.csv"
        outside.write_bytes(original.read_bytes())
        link = upload / "escape.csv"
        link.symlink_to(outside)
        sql.execute("UPDATE dataset_files SET file_path=? WHERE id=?", (str(link), source_file_id))
        sql.commit()
    with pytest.raises(HTTPException, match="DATASET_FILE_OUTSIDE_UPLOAD_DIR"):
        resolve_confined_dataset_file(link)
    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    with Session() as db:
        source = db.query(Dataset).filter(Dataset.id == source_id).one()
        derived = db.query(Dataset).filter(Dataset.id == request["dataset_id"]).one()
        selection = CoverageTableSelection(dataset_id=source_id, file_id=source_file_id,
                                           key_column="SUBJID")
        calls = (
            lambda: CohortEngine.load_context(db, source, file_id=source_file_id),
            lambda: _load_table(db, source, source_file_id),
            lambda: build_table1_result(db, source, Table1Request.model_validate({
                **request, "dataset_id": source_id, "file_id": source_file_id})),
            lambda: build_report_sources(db, pid, draft_id, Table1Request.model_validate(request), "zh"),
        )
        for call in calls:
            with pytest.raises(HTTPException, match="DATASET_FILE_OUTSIDE_UPLOAD_DIR"):
                call()
        with pytest.raises(CohortValidationError, match="READ_FAILED"):
            _load_keys(db, pid, source.study_name, source.version_name, selection)
    engine.dispose()


def test_storage_guard_fails_closed_for_missing_upload_root(monkeypatch, tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("SUBJID\nSYN-001\n")
    monkeypatch.setattr(config, "UPLOAD_DIR", str(tmp_path))
    assert resolve_confined_dataset_file(source) == source
    monkeypatch.setattr(config, "UPLOAD_DIR", str(tmp_path / "missing"))
    with pytest.raises(HTTPException) as exc:
        resolve_confined_dataset_file(source)
    assert exc.value.status_code == 422
    assert exc.value.detail == "DATASET_FILE_OUTSIDE_UPLOAD_DIR"


def test_dynamic_datasets_upload_dir_keeps_draft_reads_confined(syn_env, monkeypatch, tmp_path):
    import app.routers.datasets as datasets_router

    client, upload, db_path = syn_env
    pid, ds_id, file_id, filename = make_table(client, rows60()[:2], "SYN_P1_DYNAMIC")
    draft = client.post(f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": file_id, "subject_key": "SUBJID",
        "name": "SYN P1 dynamic root", "criteria": [],
    })
    assert draft.status_code == 201, draft.text
    draft_url = f"/api/cohorts/drafts/{draft.json()['id']}?project_id={pid}"
    source = upload / ds_id / filename

    # Keep only datasets.UPLOAD_DIR overridden, matching the router's active-root rule.
    monkeypatch.setattr(config, "UPLOAD_DIR", config.BASE_DIR / "uploads")
    assert Path(datasets_router.UPLOAD_DIR) == upload
    assert resolve_confined_dataset_file(source) == source.resolve()
    valid = client.get(draft_url)
    assert valid.status_code == 200, valid.text

    outside = tmp_path / "outside.csv"
    outside.write_bytes(source.read_bytes())
    escape_link = upload / "escape.csv"
    escape_link.symlink_to(outside)
    traversal = Path(os.path.relpath(outside, Path.cwd()))
    assert ".." in traversal.parts
    for invalid in (outside, traversal, escape_link):
        with pytest.raises(HTTPException) as exc:
            resolve_confined_dataset_file(invalid)
        assert exc.value.status_code == 422
        assert exc.value.detail == "DATASET_FILE_OUTSIDE_UPLOAD_DIR"
        with sqlite3.connect(db_path) as sql:
            sql.execute("UPDATE dataset_files SET file_path=? WHERE id=?", (str(invalid), file_id))
            sql.commit()
        rejected = client.get(draft_url)
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"] == "DATASET_FILE_OUTSIDE_UPLOAD_DIR"


def test_explicit_cohort_upload_dir_keeps_custom_root_confined(syn_env, monkeypatch, tmp_path):
    import app.routers.datasets as datasets_router

    client, custom_dir, db_path = syn_env
    _, ds_id, file_id, filename = make_table(client, rows60()[:2], "SYN_P1_EXPLICIT")
    source = custom_dir / ds_id / filename
    default_dir = config.BASE_DIR / "uploads"
    monkeypatch.setattr(config, "UPLOAD_DIR", default_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", default_dir)

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    try:
        with Session() as db:
            dataset = db.query(Dataset).filter(Dataset.id == ds_id).one()
            assert resolve_confined_dataset_file(source, upload_dir=custom_dir) == source.resolve()
            ctx = CohortEngine.load_context(db, dataset, file_id=file_id, upload_dir=custom_dir)
            assert ctx.subject_ids == ["SYN-001", "SYN-002"]

            outside = tmp_path / "outside.csv"
            outside.write_bytes(source.read_bytes())
            escape_link = custom_dir / "escape.csv"
            escape_link.symlink_to(outside)
            traversal = Path(os.path.relpath(outside, Path.cwd()))
            assert ".." in traversal.parts
            for invalid in (outside, traversal, escape_link):
                with pytest.raises(HTTPException) as exc:
                    resolve_confined_dataset_file(invalid, upload_dir=custom_dir)
                assert exc.value.status_code == 422
                assert exc.value.detail == "DATASET_FILE_OUTSIDE_UPLOAD_DIR"
                db.query(DatasetFile).filter(DatasetFile.id == file_id).update(
                    {DatasetFile.file_path: str(invalid)}, synchronize_session=False)
                db.flush()
                db.expire_all()
                with pytest.raises(HTTPException) as exc:
                    CohortEngine.load_context(db, dataset, file_id=file_id, upload_dir=custom_dir)
                assert exc.value.status_code == 422
                assert exc.value.detail == "DATASET_FILE_OUTSIDE_UPLOAD_DIR"
    finally:
        engine.dispose()


def test_report_list_is_read_only_and_never_replays(syn_env, monkeypatch):
    import app.routers.reports as reports_router

    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request)
    assert created.status_code == 201, created.text
    before = sqlite_state(db_path)
    monkeypatch.setattr(reports_router, "_replay", lambda *args: pytest.fail("list replayed sources"))
    listed = client.get(f"/api/projects/{pid}/reports")
    assert listed.status_code == 200 and listed.json()[0]["status"] == "draft"
    assert sqlite_state(db_path) == before


def test_report_list_fingerprint_tracks_names_and_criteria_without_writes(syn_env):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request)
    assert created.status_code == 201, created.text
    with sqlite3.connect(db_path) as sql:
        source_id = sql.execute("SELECT dataset_id FROM cohort_drafts WHERE id=?", (draft_id,)).fetchone()[0]
    cases = (
        ("projects", pid, "name", "REAL-RENAMED"),
        ("datasets", source_id, "name", "REAL-SOURCE"),
        ("datasets", request["dataset_id"], "name", "REAL-DERIVED"),
        ("cohort_drafts", draft_id, "criteria_json", json.dumps([{"synthetic": True}])),
    )
    for table, row_id, column, changed in cases:
        with sqlite3.connect(db_path) as sql:
            original = sql.execute(f"SELECT {column} FROM {table} WHERE id=?", (row_id,)).fetchone()[0]
            sql.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (changed, row_id))
            sql.commit()
        before = sqlite_state(db_path)
        listed = client.get(f"/api/projects/{pid}/reports")
        assert listed.status_code == 200 and listed.json()[0]["status"] == "stale"
        assert sqlite_state(db_path) == before
        with sqlite3.connect(db_path) as sql:
            sql.execute(f"UPDATE {table} SET {column}=? WHERE id=?", (original, row_id))
            sql.commit()
        listed = client.get(f"/api/projects/{pid}/reports")
        assert listed.status_code == 200 and listed.json()[0]["status"] == "draft"


def test_non_syn_report_rejected_and_project_scoped_delete(syn_env):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request)
    assert created.status_code == 201, created.text
    rid = created.json()["id"]
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert client.delete(f"/api/projects/{other}/reports/{rid}").status_code == 404
    assert client.delete(f"/api/projects/{pid}/reports/{rid}").status_code == 204
    assert client.get(f"/api/projects/{pid}/reports/{rid}").status_code == 404
    with sqlite3.connect(db_path) as sql:
        sql.execute("UPDATE datasets SET name='REAL-DERIVED' WHERE id=?", (request["dataset_id"],))
        sql.commit()
    dataset_rejected = _create(client, pid, draft_id, request)
    assert dataset_rejected.status_code == 422 and dataset_rejected.json()["detail"] == "SYN_ONLY_REPORT"
    with sqlite3.connect(db_path) as sql:
        sql.execute("UPDATE projects SET name='REAL-TRIAL' WHERE id=?", (pid,))
        sql.commit()
    rejected = _create(client, pid, draft_id, request)
    assert rejected.status_code == 422 and rejected.json()["detail"] == "SYN_ONLY_REPORT"
