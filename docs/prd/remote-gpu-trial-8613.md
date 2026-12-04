# PRD: ICDE Remote GPU Synthetic Trial Readiness (`100.121.92.1:8613`)

- **Branch**: `feat/remote-gpu-trial-8613`
- **Target Host**: `ymadmin@spark-e420` (Tailscale-only default `100.121.92.1:8613`, zero interference with `:8600` / `:8601`)
- **Data Classification**: **100% Synthetic (`SYN-*`) ONLY** — Zero Real Patient Data, Zero Mock Clinical Fabrication

## 1. Objective & Context

Enable Principal Investigators (PIs) and trial reviewers to access a self-contained, single-port (`:8613`) ICDE evaluation environment hosted on the remote GPU node (`spark-e420`) over the private Tailscale network (`100.121.92.1:8613`) with defense-in-depth mandatory authentication, OS/subprocess execution isolation, truthful AI/Harness error reporting, deterministic `SYN-*` synthetic oncology datasets, and one-click containerized deployment, negative/positive smoke verification, and rollback.

## 2. Network Exposure Governance (`100.121.92.1:8613` Default vs Public `60.205.249.103`)

On `ymadmin@spark-e420`, binding a Docker host port to `0.0.0.0:8613` exposes the container directly on the host's public IPv4 interface (`60.205.249.103:8613`). To prevent accidental public internet exposure:

| Option | Host Bind (`ICDE_BIND_IP`) | Default Status | Reachability & Security Posture |
|--------|----------------------------|----------------|---------------------------------|
| **Option A (Mandatory Default)** | `100.121.92.1:8613` (Tailscale IP) | **ENABLED BY DEFAULT** | Reachable exclusively on the private Tailnet (`http://100.121.92.1:8613`). Inside the container `uvicorn` binds `0.0.0.0:8613` for Docker host-IP DNAT, while on the host OS `ss -tlnH '( sport = :8613 )'` listens **only** on `100.121.92.1:8613` (never `0.0.0.0:8613` or `[::]:8613`). Full-route `TrialAuthMiddleware` remains **strictly mandatory** even on Tailscale. |
| **Option B (Blocked Non-Tailscale / Public Bind)** | `60.205.249.103`, `192.168.*`, `0.0.0.0`, `::`, `*`, or empty | **REJECTED BY DEFAULT** | `deploy_trial.sh` enforces an explicit host-IP allowlist permitting **only** Tailscale CGNAT (`100.64.0.0/10`, including `100.121.92.1`) or loopback (`127.0.0.1`), immediately aborting (exit non-zero) on `60.205.249.103`, LAN IPs, or wildcards unless `ICDE_ALLOW_PUBLIC_BIND=1` is explicitly passed after owner approval. |

## 3. Hard Architectural & Security Boundaries

1. **Single-Port Same-Origin Hosting (`:8613`)**:
   - FastAPI serves both REST/SSE APIs (`/api/*`, `/health`, `/healthz`) and the compiled React SPA (`STATIC_DIR`, default `frontend/dist`) on a single origin (`:8613`).
   - Frontend `API_BASE_URL` defaults to `""` (same-origin relative URLs) when `VITE_API_BASE_URL` is unset or empty, while Vite dev proxies `/api`, `/health`, and `/healthz` to `http://127.0.0.1:8000` locally.
   - Path-traversal protection enforces `.resolve().is_relative_to(static_root)`; unmatched `/api/*` and missing static assets (`/assets/*` or file extensions) return `404`, while client-side SPA routes fall back to `index.html` on `GET`/`HEAD`.
   - `GET /healthz` and `HEAD /healthz` provide a zero-disclosure container liveness probe (`{"status": "ok"}`).

2. **Mandatory Fail-Closed Entry & API Authentication (`TrialAuthMiddleware`)**:
   - Required across all deployments **including Tailscale `100.121.92.1:8613`**.
   - Implemented as a pure ASGI middleware (never `BaseHTTPMiddleware`) so SSE streams (`/api/chat/stream`, `/api/harness/stream`) stream unbuffered without task-group side effects.
   - Only `GET /healthz` and `HEAD /healthz` bypass authentication.
   - **Fail-closed**: When `ICDE_TRIAL_MODE` is truthy (`1`/`true`/`yes`) and neither `ICDE_AUTH_PASSWORD` nor `ICDE_AUTH_TOKEN` is configured, every non-`/healthz` route returns `503 Service Unavailable`.
   - When active, protects 100% of UI (`/`), static assets (`/assets/*`), OpenAPI docs (`/docs`, `/redoc`, `/openapi.json`), REST endpoints (`/api/*`), SSE streams (`/api/chat/stream`, `/api/harness/stream`), and `POST /api/harness/mcp` via constant-time SHA-256 `hmac.compare_digest` verification of HTTP `Basic` (`ICDE_AUTH_USER:ICDE_AUTH_PASSWORD`) or `Bearer` (`ICDE_AUTH_TOKEN`).

3. **Isolated Child Subprocess `ScriptExecutor` & `DatasetFile` Persistence**:
   - Zero in-process `exec()` inside `ScriptExecutor` (`backend/app/services/script_executor.py`).
   - **AST Safety Gate (`validate_safety`)**: Enforces an exact full-module allowlist (`pandas`, `numpy`, `math`, `statistics`, `datetime`, `re`, `decimal`, `collections`, `collections.abc`, `itertools`, `functools`, `typing` — blocking `numpy.ctypeslib`, `pandas.io`, `os`, `sys`, `subprocess`, `socket`, `pathlib`, `shutil`, `builtins`), blocks dangerous builtins (`eval`, `exec`, `compile`, `__import__`, `open`, `input`, `breakpoint`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`), blocks **all leading-underscore private and dunder attributes (`_*`, including `_core`, `_libs`, `_getframe`, `__class__`)**, and blocks escape/file-I/O attributes (`ctypeslib`, `ctypes`, `read_csv`, `to_csv`, `load`, `save`, etc.).
   - **Kernel `RLIMIT_NOFILE=(0, 0)` + PEP 578 Audit Hook + PyArrow-Free Subprocess Sandboxing**: Executes `transform(df)` in an isolated child Python process (`python -I ...`, distinct child PID != web worker PID) inside an ephemeral `tempfile.TemporaryDirectory()`. `_script_runner.py` blocks `pyarrow` completely via `sys.meta_path` (`"pyarrow" not in sys.modules`), pre-opens only `out_fd` inside `main()`, locks `resource.setrlimit(resource.RLIMIT_NOFILE, (0, 0))` so the OS kernel rejects **every** subsequent `open`/`socket`/`pipe`/`dup` syscall (even from native C/C++ code) with `EMFILE`, permanently arms `sys.addaudithook` blocking `open`, `sys._getframe` / frame introspection, `ctypes.*`, `subprocess.*`, `socket.*`, `os.*`, `mmap.*`, and `fcntl.*`, and runs `transform(df)` in a standalone `_execute_isolated_transform` frame holding zero FD or write closures.
   - **Complete Derived Dataset Persistence & Interactive UI**: `execute_and_save` persists `Dataset` (`DERIVED`), parsed `DatasetFile` (`csv`), and `DatasetLineage` so file preview and SVG lineage work immediately; `ScriptView.tsx` provides interactive source dataset selection, auto-save, execution, and one-click navigation to the derived dataset.

4. **Zero-Mock Chat Guard & Trial Harness Safety**:
   - Removes `generateMockResponse` completely from `AppContext.tsx` so chat failures or unconfigured LLM keys never display fabricated clinical numbers; surfaces truthful diagnostics directing users to Settings or deterministic Python `Scripts`.
   - Displays a top synthetic-data notice badge when viewing `SYN-*` projects.
   - In `ICDE_TRIAL_MODE=1` (unless `ICDE_ALLOW_TRIAL_OPENCODE=1`), `OpenCodeHarnessAdapter` disables local `opencode serve` binary auto-spawning.

5. **Idempotent 100% Synthetic `SYN-*` Seeder (`backend/scripts/seed_syn_trial_data.py`)**:
   - Deterministically seeds (`np.random.default_rng(20261204)`) project `SYN-ONCO-2026` with subjects `SYN-SUBJ-0001`..`SYN-SUBJ-0120`, `RAW` datasets (`SYN_ADSL_v1`, `SYN_ADSL_v2`, `SYN_ADAE_v1`, `SYN_ADLB_v1`) locked read-only (`0o444` files / `0o555` directories) via `WorkspaceGuard`, three `SYN_*` transformation scripts, and pre-derived `SYN_ADSL_FAS_v2`.

6. **Containerized Packaging, Positive/Negative Smoke Verification & Rollback (`deploy/spark-e420/`)**:
   - Multi-stage `Dockerfile` (Node 20 build + non-root `uid=10001` Python 3.11 runtime), hardened `docker-compose.trial.yml` (`100.121.92.1:8613:8613` default host bind, `no-new-privileges`, `cap_drop: ALL`, `pids_limit: 256`, `mem_limit: 8g`, `cpus: 4.0`, isolated volume `icde_trial_8613_data`), `deploy_trial.sh` (rejects `0.0.0.0` public exposure by default and verifies `ss -tlnH` bind post-start), `smoke_trial.sh` (positive + negative auth, bind, malicious `import os` derive block, and chat zero-mock checks), and `rollback_trial.sh` preserving adjacent `:8600`/`:8601` services.

## 4. Acceptance Criteria

- [x] **AC-1 (`T-01`)**: Same-origin relative `API_BASE_URL`, Vite dev proxy, `GET/HEAD /healthz`, and path-traversal-safe SPA static hosting pass white-box and black-box tests.
- [x] **AC-2 (`T-02`)**: `TrialAuthMiddleware` fails closed (`503`) without credentials in trial mode, enforces `401` + `WWW-Authenticate` across UI/API/MCP/SSE routes even on Tailscale `100.121.92.1:8613`, and authenticates Basic/Bearer credentials in constant time without breaking SSE streaming.
- [x] **AC-3 (`T-03`)**: `ScriptExecutor` contains zero in-process `exec()`, blocks forbidden AST constructs (`os`, `sys`, `subprocess`, `socket`, `pathlib`, `shutil`, `builtins`, `open`, `eval`, `exec`, `compile`, `__import__`, `getattr`, dunders), isolates `transform(df)` in a separate child PID with scrubbed env and timeout enforcement, persists `DatasetFile`, and enables interactive `Run` in `ScriptView.tsx`.
- [x] **AC-4 (`T-04`)**: `generateMockResponse` and fabricated clinical strings are completely absent from `frontend/src`, `/api/chat/stream` without LLM keys emits truthful error frames with zero fake numbers, `SYN-*` notice banner renders in header, and trial mode prevents local `opencode serve` auto-spawning.
- [x] **AC-5 (`T-05`)**: `python -m scripts.seed_syn_trial_data` idempotently populates `SYN-ONCO-2026` (`SYN-SUBJ-0001`..`SYN-SUBJ-0120`), locks `RAW` files `0o444`, and pre-derives `SYN_ADSL_FAS_v2`.
- [x] **AC-6 (`T-06` & `T-07`)**: `docker-compose.trial.yml` and `deploy_trial.sh` default strictly to `100.121.92.1:8613` and block `0.0.0.0` public exposure unless `ICDE_ALLOW_PUBLIC_BIND=1`; `smoke_trial.sh` validates positive & negative security boundaries; full `pytest` and `npm run lint && npm run build` pass with green GitHub Actions CI.
