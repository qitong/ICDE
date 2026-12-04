"""
Comprehensive white-box and black-box readiness tests for ICDE Remote GPU Synthetic Trial (:8613).

Covers:
1. `TrialAuthMiddleware` (pure ASGI, `/healthz` exemption, fail-closed `503`, Basic/Bearer constant-time auth, SSE streaming)
2. Single-port static SPA serving & path-traversal security
3. Hardened subprocess `ScriptExecutor` (AST allowlist/dunder gate, timeout kill, env scrubbing, `DatasetFile` + preview persistence)
4. Idempotent `SYN-*` synthetic trial data seeder (`SYN-ONCO-2026`, `0o444` locks, `SYN-SUBJ-*` invariants)
5. Trial-mode OpenCode local daemon guard (`ICDE_TRIAL_MODE=1`)
6. End-to-end execution of `deploy/spark-e420/smoke_trial.sh` + deployment artifact validation
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pandas as pd
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.harness.protocol import HarnessTurnRequest
from app.harness.workspace_guard import WorkspaceGuard
from app.main import app, create_app
from app.models.base import Base
from app.models.dataset import Dataset, DatasetType
from app.services.script_executor import ScriptExecutor
from scripts.seed_syn_trial_data import SYN_STUDY_ID, seed_synthetic_trial_data

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture
def trial_client(test_db):
    """TestClient wired to `test_db`."""

    def override_get_db():
        yield test_db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


# ==============================================================================
# 1. T-02: Mandatory Entry & API Authentication (`TrialAuthMiddleware`)
# ==============================================================================


class TestTrialAuthMiddleware:
    """Verify fail-closed behavior, `/healthz` exemption, Basic/Bearer auth, and SSE streaming."""

    def test_healthz_unauthenticated_when_trial_mode_unconfigured_and_configured(
        self, trial_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        # Even when trial mode lacks credentials (fail-closed 503 on other routes), /healthz stays 200
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        get_resp = trial_client.get("/healthz")
        assert get_resp.status_code == 200
        assert get_resp.json() == {"status": "ok"}

        head_resp = trial_client.head("/healthz")
        assert head_resp.status_code == 200

        # Also 200 without credentials when auth credentials are set
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "s3cr3t-trial-pass")
        assert trial_client.get("/healthz").status_code == 200
        assert trial_client.head("/healthz").status_code == 200

    def test_fail_closed_503_when_trial_mode_enabled_without_credentials(
        self, trial_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_TRIAL_MODE", "true")
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        for method, path in [
            ("GET", "/"),
            ("GET", "/health"),
            ("GET", "/api/projects"),
            ("POST", "/api/harness/mcp"),
        ]:
            resp = trial_client.request(
                method,
                path,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                if method == "POST"
                else None,
            )
            assert resp.status_code == 503, f"Expected 503 on {method} {path}, got {resp.status_code}"
            assert "Trial mode requires authentication credentials" in resp.json()["detail"]

    def test_protects_all_ui_api_sse_and_mcp_routes_with_401_and_www_authenticate(
        self, trial_client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        static_dir = tmp_path / "dist"
        (static_dir / "assets").mkdir(parents=True)
        (static_dir / "index.html").write_text("<!doctype html><html><body>ICDE</body></html>")
        (static_dir / "assets" / "app.js").write_text("console.log('icde');")

        monkeypatch.setenv("ICDE_STATIC_DIR", str(static_dir))
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_USER", "trial-pi")
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "correct-horse-battery-staple")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "bearer-trial-token-999")

        protected_targets = [
            ("GET", "/"),
            ("GET", "/assets/app.js"),
            ("GET", "/health"),
            ("GET", "/docs"),
            ("GET", "/openapi.json"),
            ("GET", "/api/projects"),
            ("GET", "/api/datasets"),
            ("GET", "/api/scripts"),
            ("GET", "/api/settings/llm"),
            ("GET", "/api/harness/status"),
            ("POST", "/api/chat/stream"),
            ("POST", "/api/harness/mcp"),
        ]

        # Missing credentials -> 401 + WWW-Authenticate
        for method, path in protected_targets:
            body = {"message": "hello"} if path == "/api/chat/stream" else (
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"} if path == "/api/harness/mcp" else None
            )
            resp = trial_client.request(method, path, json=body)
            assert resp.status_code == 401, f"Expected 401 without auth on {method} {path}"
            assert "Basic realm=" in resp.headers.get("www-authenticate", "")
            assert resp.json() == {"detail": "Authentication required"}

        # Wrong credentials -> 401
        assert (
            trial_client.get("/api/projects", auth=("trial-pi", "wrong-password")).status_code
            == 401
        )
        assert (
            trial_client.get("/api/projects", auth=("wrong-user", "correct-horse-battery-staple")).status_code
            == 401
        )
        assert (
            trial_client.get(
                "/api/projects", headers={"Authorization": "Basic !!!not_base64!!!"}
            ).status_code
            == 401
        )
        assert (
            trial_client.get(
                "/api/projects", headers={"Authorization": "Bearer wrong-token"}
            ).status_code
            == 401
        )

        # Valid Basic auth -> 200
        html_resp = trial_client.get("/", auth=("trial-pi", "correct-horse-battery-staple"))
        assert html_resp.status_code == 200
        assert "ICDE" in html_resp.text

        proj_resp = trial_client.get(
            "/api/projects", auth=("trial-pi", "correct-horse-battery-staple")
        )
        assert proj_resp.status_code == 200

        # Valid Bearer token -> 200 on REST and MCP JSON-RPC
        bearer_headers = {"Authorization": "Bearer bearer-trial-token-999"}
        assert trial_client.get("/api/projects", headers=bearer_headers).status_code == 200
        mcp_resp = trial_client.post(
            "/api/harness/mcp",
            headers=bearer_headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert mcp_resp.status_code == 200
        assert "tools" in mcp_resp.json()["result"]

    def test_sse_chat_stream_works_under_pure_asgi_auth(
        self, trial_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "sse-pass-12345")
        # Default username when ICDE_AUTH_USER is unset is "icde-trial"
        monkeypatch.delenv("ICDE_AUTH_USER", raising=False)

        with trial_client.stream(
            "POST",
            "/api/chat/stream",
            auth=("icde-trial", "sse-pass-12345"),
            json={"message": "Summarize cohort", "mode": "chat"},
        ) as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers.get("content-type", "")
            lines = [line for line in response.iter_lines() if line.startswith("data: ")]
            assert len(lines) >= 1
            first_event = json.loads(lines[0][6:])
            # Without configured LLM key, stream yields structured error frame cleanly without crashing ASGI
            assert first_event["type"] in {"content", "error", "done"}


# ==============================================================================
# 2. T-01: Static SPA Hosting & Path Traversal Security
# ==============================================================================


class TestStaticSpaAndHealthz:
    """Verify SPA fallback, static asset serving, API 404 separation, and traversal blocking."""

    def test_static_spa_serving_and_traversal_protection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        outside_secret = tmp_path / "outside_secret.txt"
        outside_secret.write_text("TOP_SECRET_OUTSIDE_STATIC_ROOT")

        static_dir = tmp_path / "frontend_dist"
        (static_dir / "assets").mkdir(parents=True)
        (static_dir / "index.html").write_text(
            '<!doctype html><html><body><div id="root">SPA_INDEX</div>'
            '<script type="module" src="/assets/app.js"></script></body></html>'
        )
        (static_dir / "assets" / "app.js").write_text("window.__ICDE_APP__ = true;")

        # Symlink inside static_dir pointing outside static_root
        escape_symlink = static_dir / "assets" / "escape.js"
        escape_symlink.symlink_to(outside_secret)

        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        custom_app = create_app(static_dir=static_dir)
        with TestClient(custom_app) as client:
            # 1. Root & SPA deep links serve index.html
            root_resp = client.get("/")
            assert root_resp.status_code == 200
            assert "SPA_INDEX" in root_resp.text

            deep_resp = client.get("/projects/syn-onco-2026/lineage")
            assert deep_resp.status_code == 200
            assert "SPA_INDEX" in deep_resp.text

            # 2. Existing static asset serves JS
            js_resp = client.get("/assets/app.js")
            assert js_resp.status_code == 200
            assert "window.__ICDE_APP__ = true;" in js_resp.text

            # 3. Missing asset & unknown API routes return 404 (never SPA HTML)
            missing_js = client.get("/assets/missing.js")
            assert missing_js.status_code == 404
            assert "SPA_INDEX" not in missing_js.text

            missing_api = client.get("/api/nonexistent")
            assert missing_api.status_code == 404
            assert missing_api.json() == {"detail": "Not Found"}

            # 4. Path traversal & symlink escapes blocked with 404 and zero secret disclosure
            for attack_path in [
                "/%2e%2e/outside_secret.txt",
                "/assets/%2e%2e/%2e%2e/outside_secret.txt",
                "/assets/escape.js",
            ]:
                traversal_resp = client.get(attack_path)
                assert traversal_resp.status_code == 404, f"Expected 404 for {attack_path}"
                assert "TOP_SECRET_OUTSIDE_STATIC_ROOT" not in traversal_resp.text


# ==============================================================================
# 3. T-03: Hardened Subprocess `ScriptExecutor` & `DatasetFile` Persistence
# ==============================================================================


class TestHardenedSubprocessScriptExecutor:
    """Verify child subprocess isolation, AST gate, timeout, env scrubbing, and DatasetFile creation."""

    def test_valid_transform_executes_in_isolated_subprocess(self, sample_csv_file: Path):
        code = """
import math
import statistics
import numpy as np
import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    out = df[df["RANDFL"] == "Y"].copy()
    mean_age = statistics.mean(out["AGE"].tolist())
    out["AGE_CENTERED"] = np.round(out["AGE"] - math.floor(mean_age), 1)
    return out
"""
        executor = ScriptExecutor()
        res = executor.execute(code, sample_csv_file)
        assert res.success is True
        assert res.output_df is not None
        assert len(res.output_df) == 4
        assert "AGE_CENTERED" in res.output_df.columns
        assert res.stats == {"input_rows": 5, "output_rows": 4, "rows_excluded": 1}

    def test_timeout_kills_infinite_loop_cleanly(
        self, sample_csv_file: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_SCRIPT_TIMEOUT_SECONDS", "1.2")
        code = """
import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    while True:
        pass
    return df
"""
        start = time.monotonic()
        res = ScriptExecutor().execute(code, sample_csv_file)
        elapsed = time.monotonic() - start

        assert res.success is False
        assert res.error is not None
        assert "TimeoutError" in res.error
        assert elapsed < 8.0

    @pytest.mark.parametrize(
        "malicious_code",
        [
            "import os\ndef transform(df):\n    return df\n",
            "import subprocess\ndef transform(df):\n    return df\n",
            "import socket\ndef transform(df):\n    return df\n",
            "from pathlib import Path\ndef transform(df):\n    return df\n",
            "def transform(df):\n    open('/etc/passwd').read()\n    return df\n",
            "def transform(df):\n    eval('1+1')\n    return df\n",
            "def transform(df):\n    __import__('os')\n    return df\n",
            "def transform(df):\n    x = ().__class__.__bases__\n    return df\n",
            "def transform(df):\n    x = getattr(df, 'shape')\n    return df\n",
        ],
    )
    def test_blocks_forbidden_imports_builtins_and_dunder_escapes(
        self, sample_csv_file: Path, malicious_code: str
    ):
        executor = ScriptExecutor()
        res = executor.execute(malicious_code, sample_csv_file)
        assert res.success is False
        assert res.error is not None
        assert "SecurityPolicyError" in res.error

    def test_child_process_environment_scrubs_all_secrets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "super-secret-trial-pw")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "super-secret-trial-token")
        monkeypatch.setenv("LLM_ENCRYPTION_KEY", "super-secret-fernet-key")
        monkeypatch.setenv("DATABASE_URL", "sqlite:////secret/prod.db")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-openai-key")

        sanitized = ScriptExecutor.build_sanitized_env(tmp_path)
        for forbidden_key in (
            "ICDE_AUTH_PASSWORD",
            "ICDE_AUTH_TOKEN",
            "LLM_ENCRYPTION_KEY",
            "DATABASE_URL",
            "OPENAI_API_KEY",
        ):
            assert forbidden_key not in sanitized

        # Also verify actual child subprocess `os.environ` spawned with `sanitized`
        probe = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import json, os; print(json.dumps(dict(os.environ)))",
            ],
            env=sanitized,
            capture_output=True,
            text=True,
            check=True,
        )
        child_env = json.loads(probe.stdout)
        for key, val in child_env.items():
            assert "super-secret" not in val
            assert "sk-secret" not in val
            assert key not in {
                "ICDE_AUTH_PASSWORD",
                "ICDE_AUTH_TOKEN",
                "LLM_ENCRYPTION_KEY",
                "DATABASE_URL",
                "OPENAI_API_KEY",
            }

    def test_derive_endpoint_persists_dataset_file_and_preview_works(
        self, trial_client: TestClient, sample_csv_content: str
    ):
        create_ds = trial_client.post(
            "/api/datasets",
            json={"name": "SYN_SOURCE_COHORT", "study_name": "SYN-ONCO-2026"},
        )
        assert create_ds.status_code == 201
        source_id = create_ds.json()["id"]

        upload_resp = trial_client.post(
            f"/api/datasets/{source_id}/files",
            files={"files": ("syn_source.csv", io.BytesIO(sample_csv_content.encode("utf-8")), "text/csv")},
        )
        assert upload_resp.status_code == 200

        script_resp = trial_client.post(
            "/api/scripts",
            json={
                "name": "syn_filter_fas",
                "display_name": "SYN Filter FAS",
                "description": "Filter RANDFL == Y and PPROTFL != Y",
                "code": (
                    "import pandas as pd\n"
                    "def transform(df: pd.DataFrame) -> pd.DataFrame:\n"
                    "    return df[(df['RANDFL'] == 'Y') & (df['PPROTFL'] != 'Y')]\n"
                ),
            },
        )
        assert script_resp.status_code == 201
        script_id = script_resp.json()["id"]

        derive_resp = trial_client.post(
            f"/api/datasets/{source_id}/derive",
            json={"script_id": script_id, "output_name": "SYN_DERIVED_FAS"},
        )
        assert derive_resp.status_code == 201
        derived_data = derive_resp.json()
        derived_id = derived_data["id"]

        # Verify DatasetFile was created and attached immediately
        assert len(derived_data["files"]) == 1
        file_entry = derived_data["files"][0]
        assert file_entry["parse_status"] == "parsed"
        assert file_entry["file_type"] == "csv"
        assert file_entry["row_count"] == 3

        # Verify GET /api/datasets/{id}/files/{file_id}/preview works immediately
        preview_resp = trial_client.get(
            f"/api/datasets/{derived_id}/files/{file_entry['id']}/preview"
        )
        assert preview_resp.status_code == 200
        preview_json = preview_resp.json()
        assert preview_json["row_count"] == 3
        assert len(preview_json["sample_rows"]) == 3

        # Verify lineage endpoint includes derivation source
        lineage_resp = trial_client.get(f"/api/datasets/{derived_id}/lineage")
        assert lineage_resp.status_code == 200
        assert any(a["id"] == source_id for a in lineage_resp.json()["ancestors"])


# ==============================================================================
# 4. T-05: Idempotent `SYN-*` Synthetic Trial Seeder
# ==============================================================================


class TestSyntheticTrialSeeder:
    """Verify deterministic `SYN-ONCO-2026` seeding, `SYN-SUBJ-*` IDs, `0o444` locks, and idempotency."""

    def test_seed_syn_trial_data_and_idempotency(self, tmp_path: Path):
        db_file = tmp_path / "syn_seed_test.db"
        upload_dir = tmp_path / "syn_uploads"
        engine = create_engine(
            f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(bind=engine)
        SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        session = SessionMaker()

        try:
            first_run = seed_synthetic_trial_data(db=session, upload_dir=upload_dir)
            assert first_run["status"] == "seeded"
            assert first_run["project_name"] == SYN_STUDY_ID
            assert set(first_run["raw_datasets"]) == {
                "SYN_ADSL_v1",
                "SYN_ADSL_v2",
                "SYN_ADAE_v1",
                "SYN_ADLB_v1",
            }
            assert first_run["derived_datasets"] == ["SYN_ADSL_FAS_v2"]

            all_datasets = session.query(Dataset).all()
            assert len(all_datasets) == 5

            subjid_pattern = re.compile(r"^SYN-SUBJ-\d{4}$")
            for ds in all_datasets:
                assert len(ds.files) == 1
                csv_path = Path(ds.files[0].file_path)
                assert csv_path.is_file()
                df = pd.read_csv(csv_path)
                assert len(df) > 0
                assert set(df["STUDYID"].unique()) == {SYN_STUDY_ID}
                if "SUBJID" in df.columns:
                    for sid in df["SUBJID"].astype(str):
                        assert subjid_pattern.match(sid), f"Non-synthetic SUBJID in {ds.name}: {sid}"

                if ds.type == DatasetType.RAW:
                    file_perms = stat.S_IMODE(csv_path.stat().st_mode)
                    dir_perms = stat.S_IMODE(Path(ds.folder_path).stat().st_mode)
                    assert file_perms == 0o444
                    assert dir_perms == 0o555

            # Second run without reset must be idempotent
            second_run = seed_synthetic_trial_data(db=session, upload_dir=upload_dir)
            assert second_run["status"] == "already_seeded"
            assert session.query(Dataset).count() == 5

            # Reset run cleanly unlocks, recreates, and re-locks
            reset_run = seed_synthetic_trial_data(
                db=session, upload_dir=upload_dir, reset=True
            )
            assert reset_run["status"] == "seeded"
            assert session.query(Dataset).count() == 5
        finally:
            for ds in session.query(Dataset).all():
                WorkspaceGuard.unlock_for_deletion(ds)
            session.close()
            engine.dispose()


# ==============================================================================
# 5. T-04: Trial-Mode OpenCode Local Daemon Guard
# ==============================================================================


class TestTrialModeOpenCodeGuard:
    """Verify `ICDE_TRIAL_MODE=1` disables local `opencode serve` binary auto-spawning."""

    async def test_trial_mode_disables_local_opencode_binary_spawning(
        self, test_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        marker_file = tmp_path / "spawned_marker.txt"
        fake_opencode = tmp_path / "opencode"
        fake_opencode.write_text(
            f"#!/bin/sh\necho spawned > {marker_file}\nexit 1\n", encoding="utf-8"
        )
        fake_opencode.chmod(0o755)

        monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
        monkeypatch.setenv("OPENCODE_BINARY", str(fake_opencode))
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.delenv("ICDE_ALLOW_TRIAL_OPENCODE", raising=False)

        adapter = OpenCodeHarnessAdapter(upload_dir=tmp_path / "uploads")
        status = await adapter.health_status(test_db)
        assert status.available is False
        assert status.mode == "unavailable"
        assert "ICDE_TRIAL_MODE" in (status.diagnostic or "")

        turn_result = await adapter.run_turn(
            HarnessTurnRequest(message="Run trial check"), test_db
        )
        assert any(
            ev.type == "error" and ev.code == "OPENCODE_UNAVAILABLE"
            for ev in turn_result.events
        )
        assert not marker_file.exists(), "Local opencode binary must NEVER be spawned in trial mode"

        # Explicit opt-in re-enables binary detection
        monkeypatch.setenv("ICDE_ALLOW_TRIAL_OPENCODE", "1")
        opt_in_status = await adapter.health_status(test_db)
        assert opt_in_status.mode == "local_binary"
        assert opt_in_status.available is True


# ==============================================================================
# 6. T-06: Deploy Scripts Syntax & Live `smoke_trial.sh` End-to-End Verification
# ==============================================================================


class TestDeployArtifactsValidation:
    """Verify shell scripts, Dockerfile/Compose security settings, and live `smoke_trial.sh` execution."""

    def test_deploy_scripts_bash_syntax_and_container_hardening_invariants(self):
        deploy_dir = REPO_ROOT / "deploy" / "spark-e420"
        scripts = [
            deploy_dir / "entrypoint.sh",
            deploy_dir / "smoke_trial.sh",
            deploy_dir / "deploy_trial.sh",
            deploy_dir / "rollback_trial.sh",
        ]
        for script_path in scripts:
            assert script_path.is_file(), f"Missing {script_path}"
            assert os.access(script_path, os.X_OK), f"{script_path} must be executable"
            proc = subprocess.run(
                ["bash", "-n", str(script_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"bash -n failed for {script_path}: {proc.stderr}"

        dockerfile_text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert "node:20-bookworm-slim" in dockerfile_text
        assert "python:3.11-slim-bookworm" in dockerfile_text
        assert "10001" in dockerfile_text
        assert "EXPOSE 8613" in dockerfile_text
        assert "/healthz" in dockerfile_text

        compose_text = (deploy_dir / "docker-compose.trial.yml").read_text(encoding="utf-8")
        assert "container_name: icde-trial-8613" in compose_text
        assert "icde_trial_8613_data:/data" in compose_text
        assert 'user: "10001:10001"' in compose_text
        assert "no-new-privileges:true" in compose_text
        assert "pids_limit: 256" in compose_text
        assert "mem_limit: 8g" in compose_text

    def test_smoke_trial_script_passes_against_live_ephemeral_server(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        db_file = tmp_path / "live_smoke.db"
        upload_dir = tmp_path / "live_uploads"
        static_dir = tmp_path / "live_dist"
        (static_dir / "assets").mkdir(parents=True)
        (static_dir / "index.html").write_text(
            '<!doctype html><html><body><div id="root"></div>'
            '<script type="module" src="/assets/index-smoke.js"></script></body></html>',
            encoding="utf-8",
        )
        (static_dir / "assets" / "index-smoke.js").write_text(
            "console.log('icde-trial-8613');", encoding="utf-8"
        )

        engine = create_engine(
            f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(bind=engine)
        SessionMaker = sessionmaker(autocommit=False, autoflush=False, bind=engine)

        seed_session = SessionMaker()
        try:
            seed_synthetic_trial_data(db=seed_session, upload_dir=upload_dir)
        finally:
            seed_session.close()

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_ENABLED", "1")
        monkeypatch.setenv("ICDE_AUTH_USER", "icde-trial")
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "smoke-test-strong-pass")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "smoke-test-strong-bearer")

        import app.routers.datasets as datasets_router_mod

        monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)

        live_app = create_app(static_dir=static_dir)

        def override_live_db():
            db = SessionMaker()
            try:
                yield db
            finally:
                db.close()

        live_app.dependency_overrides[get_db] = override_live_db

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])

        config = uvicorn.Config(live_app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        try:
            # Wait until /healthz responds
            for _ in range(40):
                if server.started:
                    break
                time.sleep(0.1)

            smoke_env = {
                **os.environ,
                "BASE_URL": f"http://127.0.0.1:{port}",
                "ICDE_AUTH_USER": "icde-trial",
                "ICDE_AUTH_PASSWORD": "smoke-test-strong-pass",
                "ICDE_AUTH_TOKEN": "smoke-test-strong-bearer",
                "PYTHON_BIN": sys.executable,
            }
            smoke_proc = subprocess.run(
                ["bash", str(REPO_ROOT / "deploy" / "spark-e420" / "smoke_trial.sh")],
                env=smoke_env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert smoke_proc.returncode == 0, (
                f"smoke_trial.sh failed:\nSTDOUT:\n{smoke_proc.stdout}\nSTDERR:\n{smoke_proc.stderr}"
            )
            assert "SMOKE_TRIAL_PASS" in smoke_proc.stdout
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            cleanup_session = SessionMaker()
            try:
                for ds in cleanup_session.query(Dataset).all():
                    WorkspaceGuard.unlock_for_deletion(ds)
            finally:
                cleanup_session.close()
                engine.dispose()
