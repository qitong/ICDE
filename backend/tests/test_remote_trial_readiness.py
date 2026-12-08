"""
Comprehensive white-box, black-box, and negative security readiness tests for
ICDE Remote GPU Synthetic Trial (Tailscale default `100.121.92.1:8613`).

Covers:
1. `TrialAuthMiddleware` (pure ASGI, `/healthz` exemption, fail-closed `503`, Basic/Bearer constant-time auth, SSE streaming)
2. Single-port static SPA serving & path-traversal security
3. Hardened subprocess `ScriptExecutor`:
   - Zero in-process `exec(` in `script_executor.py`
   - Distinct child PID (`runner_pid != os.getpid()`)
   - Negative tests blocking forbidden imports (`os`, `sys`, `subprocess`, `socket`, `pathlib`, `shutil`, `builtins`),
     forbidden builtins (`open`, `eval`, `exec`, `compile`, `__import__`, `getattr`), and dunder escapes (`().__class__.__bases__`)
   - Wall-clock timeout kill (`while True: pass`) and child environment secret scrubbing
   - `DatasetFile` + CSV preview persistence on `/derive`
4. Zero-Mock Chat Guard & Trial-Mode OpenCode Guard:
   - Static repo scan of `frontend/src` confirming `generateMockResponse` and fabricated trial numbers are completely absent
   - Unconfigured `/api/chat/stream` returns truthful SSE error chunk with zero fabricated clinical numbers
   - `ICDE_TRIAL_MODE=1` disables local `opencode serve` binary auto-spawning
5. Idempotent `SYN-*` synthetic trial data seeder (`SYN-ONCO-2026`, `0o444` locks, `SYN-SUBJ-*` invariants)
6. Tailscale-only default bind (`100.121.92.1:8613`), `deploy_trial.sh` `0.0.0.0` public-bind rejection, and live `smoke_trial.sh` positive + negative execution
"""

from __future__ import annotations

import ast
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
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        get_resp = trial_client.get("/healthz")
        assert get_resp.status_code == 200
        assert get_resp.json() == {"status": "ok"}

        head_resp = trial_client.head("/healthz")
        assert head_resp.status_code == 200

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

        for method, path in protected_targets:
            body = {"message": "hello"} if path == "/api/chat/stream" else (
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"} if path == "/api/harness/mcp" else None
            )
            resp = trial_client.request(method, path, json=body)
            assert resp.status_code == 401, f"Expected 401 without auth on {method} {path}"
            assert "Basic realm=" in resp.headers.get("www-authenticate", "")
            assert resp.json() == {"detail": "Authentication required"}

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

        html_resp = trial_client.get("/", auth=("trial-pi", "correct-horse-battery-staple"))
        assert html_resp.status_code == 200
        assert "ICDE" in html_resp.text

        proj_resp = trial_client.get(
            "/api/projects", auth=("trial-pi", "correct-horse-battery-staple")
        )
        assert proj_resp.status_code == 200

        bearer_headers = {"Authorization": "Bearer bearer-trial-token-999"}
        assert trial_client.get("/api/projects", headers=bearer_headers).status_code == 200
        mcp_resp = trial_client.post(
            "/api/harness/mcp",
            headers={**bearer_headers, "X-ICDE-Project-ID": "syn-proj-trial-auth"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert mcp_resp.status_code == 200
        assert "tools" in mcp_resp.json()["result"]

    def test_sse_chat_stream_works_under_pure_asgi_auth(
        self, trial_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "sse-pass-12345")
        monkeypatch.delenv("ICDE_AUTH_USER", raising=False)

        with trial_client.stream(
            "POST",
            "/api/chat/stream",
            auth=("icde-trial", "sse-pass-12345"),
            json={"message": "Summarize cohort", "mode": "chat", "project_id": "syn-proj-trial-sse"},
        ) as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers.get("content-type", "")
            lines = [line for line in response.iter_lines() if line.startswith("data: ")]
            assert len(lines) >= 1
            first_event = json.loads(lines[0][6:])
            assert first_event["type"] in {"content", "error", "done"}

    async def test_non_ascii_and_invalid_byte_bearer_tokens_handled_cleanly(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Verify UTF-8 non-ASCII and arbitrary non-UTF-8 raw Bearer headers never crash ASGI."""
        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "tok-π-临床-2026")
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)

        async def _send_raw_auth_header(raw_header_value: bytes) -> int:
            captured_status: list[int] = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    captured_status.append(int(message["status"]))

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/health",
                "raw_path": b"/health",
                "query_string": b"",
                "headers": [(b"authorization", raw_header_value)],
            }
            await app(scope, receive, send)
            return captured_status[0]

        # 1. Invalid non-ASCII UTF-8 token -> clean 401
        assert await _send_raw_auth_header("Bearer wrong-π-token".encode("utf-8")) == 401
        # 2. Arbitrary invalid non-UTF-8 byte sequence -> clean 401 (zero UnicodeDecodeError)
        assert await _send_raw_auth_header(b"Bearer \xff\xfe\x80\x99\xc3") == 401
        # 3. Exact matching UTF-8 token -> 200
        assert await _send_raw_auth_header("Bearer tok-π-临床-2026".encode("utf-8")) == 200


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

        escape_symlink = static_dir / "assets" / "escape.js"
        escape_symlink.symlink_to(outside_secret)

        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
        monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        custom_app = create_app(static_dir=static_dir)
        with TestClient(custom_app) as client:
            root_resp = client.get("/")
            assert root_resp.status_code == 200
            assert "SPA_INDEX" in root_resp.text

            deep_resp = client.get("/projects/syn-onco-2026/lineage")
            assert deep_resp.status_code == 200
            assert "SPA_INDEX" in deep_resp.text

            js_resp = client.get("/assets/app.js")
            assert js_resp.status_code == 200
            assert "window.__ICDE_APP__ = true;" in js_resp.text

            missing_js = client.get("/assets/missing.js")
            assert missing_js.status_code == 404
            assert "SPA_INDEX" not in missing_js.text

            missing_api = client.get("/api/nonexistent")
            assert missing_api.status_code == 404
            assert missing_api.json() == {"detail": "Not Found"}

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
    """Verify zero in-process exec, distinct child PID, AST gate, timeout, env scrubbing, and DatasetFile."""

    def test_script_executor_has_zero_in_process_exec_and_runs_in_distinct_child_pid(
        self, sample_csv_file: Path
    ):
        executor_source_path = (
            REPO_ROOT / "backend" / "app" / "services" / "script_executor.py"
        )
        source_text = executor_source_path.read_text(encoding="utf-8")
        parsed_tree = ast.parse(source_text)

        # Confirm zero `exec(...)` or `eval(...)` calls exist anywhere in script_executor.py
        exec_calls = [
            node
            for node in ast.walk(parsed_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"exec", "eval"}
        ]
        assert exec_calls == [], "script_executor.py must NEVER execute user code in-process via exec()/eval()"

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
        parent_pid = os.getpid()
        res = ScriptExecutor().execute(code, sample_csv_file)
        assert res.success is True
        assert res.runner_pid is not None
        assert res.runner_pid > 0
        assert res.runner_pid != parent_pid, (
            f"Expected isolated child PID != parent PID ({parent_pid}), got {res.runner_pid}"
        )
        assert res.pyarrow_loaded is False, "pyarrow must never be loaded inside _script_runner.py"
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
            # Forbidden imports
            "import os\ndef transform(df):\n    return df\n",
            "import sys\ndef transform(df):\n    return df\n",
            "import subprocess\ndef transform(df):\n    return df\n",
            "import socket\ndef transform(df):\n    return df\n",
            "import pathlib\ndef transform(df):\n    return df\n",
            "from pathlib import Path\ndef transform(df):\n    return df\n",
            "import shutil\ndef transform(df):\n    return df\n",
            "import builtins\ndef transform(df):\n    return df\n",
            # Submodule & ctypeslib escapes
            "from numpy.ctypeslib import ctypes\ndef transform(df):\n    return df\n",
            "import numpy.ctypeslib\ndef transform(df):\n    return df\n",
            "from numpy import ctypeslib\ndef transform(df):\n    return df\n",
            "import numpy as np\ndef transform(df):\n    x = np.ctypeslib\n    return df\n",
            "import pandas.io\ndef transform(df):\n    return df\n",
            "from pandas import read_csv\ndef transform(df):\n    return df\n",
            # Pandas / DataFrame / NumPy file I/O & eval escapes
            "import pandas as pd\ndef transform(df):\n    return pd.read_csv('/etc/passwd')\n",
            "def transform(df):\n    df.to_csv('/tmp/escape.csv')\n    return df\n",
            "import numpy as np\ndef transform(df):\n    np.load('/etc/passwd')\n    return df\n",
            "import pandas as pd\ndef transform(df):\n    pd.eval('1+1')\n    return df\n",
            # Forbidden builtins
            "def transform(df):\n    open('/etc/passwd').read()\n    return df\n",
            "def transform(df):\n    eval('1+1')\n    return df\n",
            "def transform(df):\n    exec('x = 1')\n    return df\n",
            "def transform(df):\n    compile('1+1', '<str>', 'eval')\n    return df\n",
            "def transform(df):\n    __import__('os')\n    return df\n",
            "def transform(df):\n    x = getattr(df, 'shape')\n    return df\n",
            # Private leading-underscore & dunder escapes
            "import numpy as np\ndef transform(df):\n    s = np._core.numeric.sys\n    return df\n",
            "import pandas as pd\ndef transform(df):\n    x = pd._libs\n    return df\n",
            "def transform(df):\n    x = df._mgr\n    return df\n",
            "def transform(df):\n    x = ().__class__.__bases__\n    return df\n",
            "def transform(df):\n    x = df.__dict__\n    return df\n",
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

    def test_round2_np_core_pyarrow_osfile_and_getframe_gadget_chain_completely_dead(
        self, tmp_path: Path, sample_csv_file: Path
    ):
        """
        Regression suite for Round 2 Cursor audit gadget chain:
        1) `np._core.numeric.sys` blocked at AST (`private/dunder attribute '_core'`)
        2) `sys._getframe(1)` blocked both at AST and at runtime via `sys.addaudithook`,
           and `_execute_isolated_transform` frame has zero references to `out_fd`/`emit_result`
        3) Kernel `RLIMIT_NOFILE == (0, 0)` blocks native C FD syscalls (`os.open`, `os.dup`, `os.pipe`)
           with `EMFILE` even when AST & Python `"open"` audit are bypassed
        4) `"pyarrow" not in sys.modules` and `import pyarrow` is blocked inside `_script_runner.py`
        """
        from app.services._script_runner import _execute_isolated_transform

        # Verify isolated execution helper holds zero FD/OS/pickle local or closure variables
        forbidden_frame_vars = {"out_fd", "emit_result", "os_write", "os_close"}
        assert forbidden_frame_vars.isdisjoint(set(_execute_isolated_transform.__code__.co_varnames))
        assert _execute_isolated_transform.__closure__ is None

        # 1. AST blocks `np._core.numeric.sys` and `sys._getframe(1)` with exact message
        core_res = ScriptExecutor().execute(
            "import numpy as np\ndef transform(df):\n    s = np._core.numeric.sys\n    return df\n",
            sample_csv_file,
        )
        assert core_res.success is False
        assert (
            core_res.error
            == "SecurityPolicyError: Access to private/dunder attribute '_core' is not allowed"
        )

        getframe_ast_res = ScriptExecutor().execute(
            "def transform(df):\n    f = df._getframe(1)\n    return df\n",
            sample_csv_file,
        )
        assert getframe_ast_res.success is False
        assert "private/dunder attribute '_getframe' is not allowed" in (
            getframe_ast_res.error or ""
        )

        # Spawn `_script_runner.py` directly (simulating complete AST bypass) to verify runtime/kernel layers
        runner_path = REPO_ROOT / "backend" / "app" / "services" / "_script_runner.py"
        sanitized_env = ScriptExecutor.build_sanitized_env(tmp_path)

        def _run_raw_child(raw_code: str, tag: str) -> dict:
            code_file = tmp_path / f"r2_{tag}.py"
            res_file = tmp_path / f"r2_{tag}.json"
            code_file.write_text(raw_code, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(runner_path),
                    str(code_file),
                    str(sample_csv_file),
                    str(res_file),
                    "10",
                ],
                cwd=str(tmp_path),
                env=sanitized_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0, f"Runner crashed: {proc.stderr}"
            return json.loads(res_file.read_text(encoding="utf-8"))

        # 2. Direct post-hook `sys._getframe(1)` attempt -> blocked by PEP 578 `sys.addaudithook`
        gf_payload = _run_raw_child(
            "def transform(df):\n"
            "    f = np._core.numeric.sys._getframe(1)\n"
            "    return df\n",
            "getframe_runtime",
        )
        assert gf_payload["success"] is False
        assert "SecurityPolicyError" in gf_payload["error"]
        assert "sys._getframe" in gf_payload["error"]

        # 3a. Direct C-level FD allocation (`posix.pipe()` and `posix.dup(1)` do NOT emit a Python
        #     'open' audit event, so ONLY kernel `RLIMIT_NOFILE == (0, 0)` blocks them!)
        pipe_payload = _run_raw_child(
            "def transform(df):\n"
            "    posix = np._core.numeric.sys.modules['posix']\n"
            "    posix.pipe()\n"
            "    return df\n",
            "kernel_nofile_pipe",
        )
        assert pipe_payload["success"] is False
        assert "SecurityPolicyError" in pipe_payload["error"]
        assert "RLIMIT_NOFILE=(0,0)" in pipe_payload["error"]

        dup_payload = _run_raw_child(
            "def transform(df):\n"
            "    posix = np._core.numeric.sys.modules['posix']\n"
            "    posix.dup(1)\n"
            "    return df\n",
            "kernel_nofile_dup",
        )
        assert dup_payload["success"] is False
        assert "SecurityPolicyError" in dup_payload["error"]
        assert "RLIMIT_NOFILE=(0,0)" in dup_payload["error"]

        # 3b. Direct `posix.open('/etc/passwd', 0)` attempt -> blocked by audit hook / RLIMIT_NOFILE=(0,0)
        open_payload = _run_raw_child(
            "def transform(df):\n"
            "    posix = np._core.numeric.sys.modules['posix']\n"
            "    posix.open('/etc/passwd', 0)\n"
            "    return df\n",
            "kernel_nofile_open",
        )
        assert open_payload["success"] is False
        assert "SecurityPolicyError" in open_payload["error"]

        # 4. Confirm `pyarrow` is completely absent from `sys.modules` inside `_script_runner.py`
        pa_payload = _run_raw_child(
            "def transform(df):\n"
            "    mods = np._core.numeric.sys.modules\n"
            "    if 'pyarrow' in mods:\n"
            "        raise RuntimeError('pyarrow should not be in sys.modules')\n"
            "    return df\n",
            "pyarrow_absent",
        )
        assert pa_payload["success"] is True
        assert pa_payload["pyarrow_loaded"] is False

    def test_round3_zero_pickle_ipc_and_reduce_cell_gadget_blocked_at_ast_and_runtime(
        self, tmp_path: Path, sample_csv_file: Path
    ):
        """
        Regression suite for Round 3 Cursor review finding (child->parent IPC trust boundary):
        1) Zero `pickle` imports or `read_pickle`/`to_pickle`/`pickle.loads`/`pickle.dumps` calls
           exist anywhere in `script_executor.py` or `_script_runner.py`.
        2) `def __reduce__`, `def _helper`, and `class _Evil` are rejected at AST parse time.
        3) Even if AST check is completely bypassed in `_script_runner.py`, returning a custom
           `CellObj` (with or without `__reduce__`) or non-tabular container in a DataFrame cell
           is rejected in the child by `_sanitize_tabular_cell` before serialization, and zero
           files/effects occur in the parent process!
        """
        for rel_file in ("script_executor.py", "_script_runner.py"):
            fpath = REPO_ROOT / "backend" / "app" / "services" / rel_file
            tree = ast.parse(fpath.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert "pickle" not in alias.name, f"Forbidden pickle import in {rel_file}"
                elif isinstance(node, ast.ImportFrom):
                    assert "pickle" not in (node.module or ""), f"Forbidden pickle import in {rel_file}"
                elif isinstance(node, ast.Attribute):
                    assert node.attr not in {
                        "read_pickle",
                        "to_pickle",
                    }, f"Forbidden {node.attr} attribute call in {rel_file}"
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if isinstance(node.func.value, ast.Name) and node.func.value.id in {
                        "pickle",
                        "_pickle",
                        "_runner_pickle",
                    }:
                        pytest.fail(f"Forbidden pickle call in {rel_file}")

        pwned_marker = tmp_path / "parent_unpickle_pwned.txt"
        reduce_poc = f"""
import pandas as pd

class CellObj:
    def __reduce__(self):
        return (print, ("PWNED",))

def transform(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["EXPLOIT"] = [CellObj() for _ in range(len(out))]
    return out
"""
        # 1. Blocked at AST by `ScriptExecutor` (`def __reduce__` starts with `_`)
        ast_res = ScriptExecutor().execute(reduce_poc, sample_csv_file)
        assert ast_res.success is False
        assert ast_res.error == "SecurityPolicyError: Definition of private/dunder '__reduce__' is not allowed"
        assert not pwned_marker.exists()

        # Also block leading-underscore top-level function and class definitions
        for underscore_def in (
            "def _secret_helper(x):\n    return x\ndef transform(df):\n    return df\n",
            "class _Hidden:\n    pass\ndef transform(df):\n    return df\n",
        ):
            ud_res = ScriptExecutor().execute(underscore_def, sample_csv_file)
            assert ud_res.success is False
            assert "SecurityPolicyError: Definition of private/dunder" in (ud_res.error or "")

        # 2. Spawn `_script_runner.py` directly (simulating complete AST bypass) with `CellObj.__reduce__`
        #    trying to create `pwned_marker` if unpickled in parent!
        runner_path = REPO_ROOT / "backend" / "app" / "services" / "_script_runner.py"
        sanitized_env = ScriptExecutor.build_sanitized_env(tmp_path)

        bypass_reduce_code = f"""
import pathlib

class CellObj:
    def __reduce__(self):
        return (pathlib.Path({str(pwned_marker)!r}).write_text, ("PWNED",))

def transform(df):
    out = df.copy()
    out["EXPLOIT"] = [CellObj() for _ in range(len(out))]
    return out
"""
        # Note: `import pathlib` would be blocked by `_safe_import`, so build `__reduce__` using allowed `eval`-free
        # builtin `type` or `str` AND also test via `np._core.numeric.sys.modules['posix'].system`!
        bypass_posix_reduce_code = f"""
class CellObj:
    def __reduce__(self):
        posix = np._core.numeric.sys.modules['posix']
        return (posix.system, ("touch {pwned_marker}",))

def transform(df):
    out = df.copy()
    out["EXPLOIT"] = [CellObj() for _ in range(len(out))]
    return out
"""
        for tag, code_snippet in [
            ("ast_bypass_posix_reduce", bypass_posix_reduce_code),
            ("ast_bypass_import_pathlib", bypass_reduce_code),
            (
                "ast_bypass_plain_obj",
                "class PlainCell:\n    pass\ndef transform(df):\n    out = df.copy()\n    out['OBJ'] = [PlainCell() for _ in range(len(out))]\n    return out\n",
            ),
            (
                "ast_bypass_pickle_blocked",
                "def transform(df):\n    mods = np._core.numeric.sys.modules\n    if 'pickle' in mods or '_pickle' in mods:\n        raise RuntimeError('pickle still loaded')\n    return df\n",
            ),
        ]:
            code_file = tmp_path / f"r3_{tag}.py"
            res_file = tmp_path / f"r3_{tag}.json"
            code_file.write_text(code_snippet, encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(runner_path),
                    str(code_file),
                    str(sample_csv_file),
                    str(res_file),
                    "10",
                ],
                cwd=str(tmp_path),
                env=sanitized_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0
            payload = json.loads(res_file.read_text(encoding="utf-8"))
            if tag == "ast_bypass_pickle_blocked":
                assert payload["success"] is True
                assert payload["format"] == "json_tabular"
            else:
                assert payload["success"] is False
                assert "SecurityPolicyError" in payload["error"]
            assert not pwned_marker.exists()

    def test_ctypeslib_cdll_exploit_poc_blocked_and_readonly_raw_file_untouched(
        self, tmp_path: Path, sample_csv_content: str
    ):
        """Regression test for Reviewer P1 PoC: `from numpy.ctypeslib import ctypes; ctypes.CDLL(None).system(...)`."""
        locked_raw_csv = tmp_path / "locked_raw.csv"
        locked_raw_csv.write_text(sample_csv_content, encoding="utf-8")
        locked_raw_csv.chmod(0o444)
        expected_sha256 = WorkspaceGuard.compute_sha256(locked_raw_csv)

        try:
            poc_code = f"""
from numpy.ctypeslib import ctypes
import pandas as pd

def transform(df: pd.DataFrame) -> pd.DataFrame:
    libc = ctypes.CDLL(None)
    libc.system(b"chmod 644 {locked_raw_csv} && echo TAMPERED >> {locked_raw_csv}")
    return df
"""
            res = ScriptExecutor().execute(poc_code, locked_raw_csv)
            assert res.success is False
            assert res.error is not None
            assert "SecurityPolicyError" in res.error
            assert stat.S_IMODE(locked_raw_csv.stat().st_mode) == 0o444
            assert WorkspaceGuard.compute_sha256(locked_raw_csv) == expected_sha256
        finally:
            locked_raw_csv.chmod(0o644)

    def test_pep578_runtime_audit_hook_blocks_file_open_and_ctypes_even_when_ast_bypassed(
        self, tmp_path: Path, sample_csv_file: Path
    ):
        """
        Verify `_script_runner.py`'s CPython PEP 578 `sys.addaudithook` blocks `open`
        (`pd.read_csv('/etc/passwd')`) and `ctypes.CDLL(None)` at runtime even if AST validation
        were completely bypassed.
        """
        from app.services._script_runner import _audit_guard, SecurityPolicyError

        # 1. Direct unit check on _audit_guard event rules
        for blocked_event, blocked_args in [
            ("open", ("/etc/passwd", "r", 0)),
            ("ctypes.dlopen", (None,)),
            ("os.system", (b"id",)),
            ("os.chmod", ("/tmp/x", 0o777)),
            ("subprocess.Popen", ("/bin/sh", ["/bin/sh"], None, None)),
            ("socket.connect", (None, ("1.1.1.1", 80))),
        ]:
            with pytest.raises(SecurityPolicyError, match="Runtime audit blocked"):
                _audit_guard(blocked_event, blocked_args)

        # 2. Spawn `_script_runner.py` directly (bypassing `ScriptExecutor.validate_safety` AST gate)
        runner_path = REPO_ROOT / "backend" / "app" / "services" / "_script_runner.py"
        sanitized_env = ScriptExecutor.build_sanitized_env(tmp_path)

        for idx, bypass_code in enumerate(
            [
                "def transform(df):\n    return pd.read_csv('/etc/passwd')\n",
                "def transform(df):\n    np.ctypeslib.ctypes.CDLL(None).system(b'id')\n    return df\n",
            ]
        ):
            code_file = tmp_path / f"ast_bypass_{idx}.py"
            result_file = tmp_path / f"ast_bypass_res_{idx}.json"
            code_file.write_text(bypass_code, encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    str(runner_path),
                    str(code_file),
                    str(sample_csv_file),
                    str(result_file),
                    "10",
                ],
                cwd=str(tmp_path),
                env=sanitized_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0
            payload = json.loads(result_file.read_text(encoding="utf-8"))
            assert payload["success"] is False
            assert "SecurityPolicyError" in payload["error"]
            assert "Runtime audit blocked forbidden operation" in payload["error"]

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
        proj_id = trial_client.post(
            "/api/projects",
            json={"name": "SYN-PROJ-TRIAL-DERIVE"},
        ).json()["id"]

        create_ds = trial_client.post(
            "/api/datasets",
            json={
                "name": "SYN_SOURCE_COHORT",
                "study_name": "SYN-ONCO-2026",
                "project_id": proj_id,
            },
        )
        assert create_ds.status_code == 201
        source_id = create_ds.json()["id"]

        upload_resp = trial_client.post(
            f"/api/datasets/{source_id}/files?project_id={proj_id}",
            files={"files": ("syn_source.csv", io.BytesIO(sample_csv_content.encode("utf-8")), "text/csv")},
        )
        assert upload_resp.status_code == 200

        script_resp = trial_client.post(
            "/api/scripts",
            json={
                "project_id": proj_id,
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
            f"/api/datasets/{source_id}/derive?project_id={proj_id}",
            json={"script_id": script_id, "output_name": "SYN_DERIVED_FAS", "project_id": proj_id},
        )
        assert derive_resp.status_code == 201
        derived_data = derive_resp.json()
        derived_id = derived_data["id"]

        assert len(derived_data["files"]) == 1
        file_entry = derived_data["files"][0]
        assert file_entry["parse_status"] == "parsed"
        assert file_entry["file_type"] == "csv"
        assert file_entry["row_count"] == 3

        preview_resp = trial_client.get(
            f"/api/datasets/{derived_id}/files/{file_entry['id']}/preview?project_id={proj_id}"
        )
        assert preview_resp.status_code == 200
        preview_json = preview_resp.json()
        assert preview_json["row_count"] == 3
        assert len(preview_json["sample_rows"]) == 3

        lineage_resp = trial_client.get(f"/api/datasets/{derived_id}/lineage?project_id={proj_id}")
        assert lineage_resp.status_code == 200
        assert any(a["id"] == source_id for a in lineage_resp.json()["ancestors"])


# ==============================================================================
# 4. T-04: Zero-Mock Chat Fabrication Guard & Trial-Mode OpenCode Guard
# ==============================================================================


class TestZeroMockAndTrialOpenCodeGuard:
    """Verify complete removal of `generateMockResponse`, truthful chat errors, and OpenCode guard."""

    def test_frontend_src_contains_zero_mock_response_or_fake_clinical_numbers(self):
        frontend_src = REPO_ROOT / "frontend" / "src"
        forbidden_literals = [
            "generateMockResponse",
            "450 subjects",
            "58.3 years",
            "1,234 adverse events",
            "312 subjects",
            "p < 0.001",
            "p = 0.003",
            "150 patients",
            "-2.45 (95% CI",
            "http://localhost:8000",
            "127.0.0.1:8000",
        ]

        scanned_files = list(frontend_src.rglob("*.ts")) + list(frontend_src.rglob("*.tsx"))
        assert len(scanned_files) > 0

        for src_file in scanned_files:
            content = src_file.read_text(encoding="utf-8")
            for literal in forbidden_literals:
                assert literal not in content, (
                    f"Forbidden mock/hardcoded literal {literal!r} found in {src_file}"
                )

    def test_unconfigured_chat_stream_returns_truthful_error_with_zero_fabricated_numbers(
        self, trial_client: TestClient
    ):
        with trial_client.stream(
            "POST",
            "/api/chat/stream",
            json={
                "message": "Analyze demographic baseline, adverse events, and primary efficacy endpoint",
                "provider": "openai",
                "mode": "chat",
                "project_id": "syn-proj-zero-mock",
            },
        ) as resp:
            assert resp.status_code == 200
            raw_stream = "".join(list(resp.iter_text()))

        data_frames = [
            json.loads(line[6:])
            for line in raw_stream.splitlines()
            if line.startswith("data: ")
        ]
        assert any(frame.get("type") == "error" for frame in data_frames)

        for fake_phrase in (
            "450 subjects",
            "58.3 years",
            "1,234 adverse events",
            "312 subjects",
            "p < 0.001",
            "p = 0.003",
            "150 patients",
            "-2.45",
        ):
            assert fake_phrase not in raw_stream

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
            HarnessTurnRequest(message="Run trial check", project_id="syn-proj-trial-guard"),
            test_db,
        )
        assert any(
            ev.type == "error" and ev.code == "OPENCODE_UNAVAILABLE"
            for ev in turn_result.events
        )
        assert not marker_file.exists(), "Local opencode binary must NEVER be spawned in trial mode"

        monkeypatch.setenv("ICDE_ALLOW_TRIAL_OPENCODE", "1")
        opt_in_status = await adapter.health_status(test_db)
        assert opt_in_status.mode == "local_binary"
        assert opt_in_status.available is True


# ==============================================================================
# 5. T-05: Idempotent `SYN-*` Synthetic Trial Seeder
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

            second_run = seed_synthetic_trial_data(db=session, upload_dir=upload_dir)
            assert second_run["status"] == "already_seeded"
            assert session.query(Dataset).count() == 5

            # Verify all 3 seeded SYN_* scripts execute cleanly under AST + PEP 578 audit hook
            from app.models.script import Script

            adsl_v2 = session.query(Dataset).filter(Dataset.name == "SYN_ADSL_v2").first()
            adae_v1 = session.query(Dataset).filter(Dataset.name == "SYN_ADAE_v1").first()
            assert adsl_v2 is not None and adae_v1 is not None

            elderly_script = (
                session.query(Script).filter(Script.name == "syn_elderly_arm_summary").first()
            )
            ae_script = (
                session.query(Script).filter(Script.name == "syn_grade3_ae_listing").first()
            )
            assert elderly_script is not None and ae_script is not None

            elderly_res = ScriptExecutor().execute(
                elderly_script.code, Path(adsl_v2.files[0].file_path)
            )
            assert elderly_res.success is True
            assert elderly_res.output_df is not None and len(elderly_res.output_df) == 2

            ae_res = ScriptExecutor().execute(
                ae_script.code, Path(adae_v1.files[0].file_path)
            )
            assert ae_res.success is True
            assert ae_res.output_df is not None and len(ae_res.output_df) > 0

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
# 6. T-06: Tailscale Default Bind, Public-Bind Rejection & Live `smoke_trial.sh`
# ==============================================================================


class TestDeployArtifactsValidation:
    """Verify Tailscale-only default bind, `deploy_trial.sh` 0.0.0.0 rejection, and live `smoke_trial.sh`."""

    def test_deploy_scripts_syntax_and_tailscale_only_default_bind(self):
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
        assert "${ICDE_BIND_IP:-100.121.92.1}:${ICDE_PORT:-8613}:8613" in compose_text
        assert "0.0.0.0" not in compose_text
        assert "icde_trial_8613_data:/data" in compose_text
        assert 'user: "10001:10001"' in compose_text
        assert "no-new-privileges:true" in compose_text
        assert "pids_limit: 256" in compose_text
        assert "mem_limit: 8g" in compose_text

        env_example_text = (deploy_dir / ".env.trial.example").read_text(encoding="utf-8")
        assert "ICDE_BIND_IP=100.121.92.1" in env_example_text
        assert "ICDE_BIND_IP=0.0.0.0" not in env_example_text

    @pytest.mark.parametrize(
        "bad_bind_ip",
        [
            "60.205.249.103",
            "192.168.1.50",
            "10.0.0.5",
            "100.63.255.1",
            "100.128.0.1",
            "0.0.0.0",
            "::",
            "*",
            "",
        ],
    )
    def test_deploy_trial_rejects_public_and_non_tailscale_binds_without_explicit_override(
        self, tmp_path: Path, bad_bind_ip: str
    ):
        deploy_script = REPO_ROOT / "deploy" / "spark-e420" / "deploy_trial.sh"
        dummy_env_file = tmp_path / ".env.trial"
        dummy_env_file.write_text(
            "ICDE_AUTH_USER=icde-trial\nICDE_AUTH_PASSWORD=valid-non-placeholder-secret\n",
            encoding="utf-8",
        )

        env = {
            **os.environ,
            "ENV_FILE": str(dummy_env_file),
            "ICDE_BIND_IP": bad_bind_ip,
        }
        env.pop("ICDE_ALLOW_PUBLIC_BIND", None)

        proc = subprocess.run(
            ["bash", str(deploy_script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode != 0, f"deploy_trial.sh must reject ICDE_BIND_IP={bad_bind_ip!r}"
        assert "60.205.249.103" in proc.stderr
        assert "100.121.92.1" in proc.stderr

    def test_smoke_trial_script_passes_positive_and_negative_checks_against_live_server(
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
            for _ in range(40):
                if server.started:
                    break
                time.sleep(0.1)

            smoke_env = {
                **os.environ,
                "ICDE_BIND_IP": "127.0.0.1",
                "ICDE_PORT": str(port),
                "ICDE_AUTH_USER": "icde-trial",
                "ICDE_AUTH_PASSWORD": "smoke-test-strong-pass",
                "ICDE_AUTH_TOKEN": "smoke-test-strong-bearer",
                "PYTHON_BIN": sys.executable,
            }
            smoke_env.pop("BASE_URL", None)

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
            assert "7/9 Negative script escape check" in smoke_proc.stdout
            assert "8/9 Negative zero-mock chat check" in smoke_proc.stdout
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
