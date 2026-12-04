# PRD: ICDE Remote GPU Synthetic Trial Readiness (`:8613`)

- **Branch**: `feat/remote-gpu-trial-8613`
- **Target Host**: `ymadmin@spark-e420` (isolated trial port `8613`, zero interference with `:8600` / `:8601`)
- **Data Classification**: **100% Synthetic (`SYN-*`) ONLY** — Zero Real Patient Data, Zero Mock Clinical Fabrication

## 1. Objective & Context

Enable Principal Investigators (PIs) and trial reviewers to access a self-contained, single-port (`:8613`) ICDE evaluation environment hosted on the remote GPU node (`spark-e420`) with defense-in-depth authentication, OS/subprocess execution isolation, truthful AI/Harness error reporting, deterministic `SYN-*` synthetic oncology datasets, and one-click containerized deployment, smoke verification, and rollback.

## 2. Hard Architectural & Security Boundaries

1. **Single-Port Same-Origin Hosting (`:8613`)**:
   - FastAPI serves both REST/SSE APIs (`/api/*`, `/health`, `/healthz`) and the compiled React SPA (`STATIC_DIR`, default `frontend/dist`) on a single origin (`:8613`).
   - Frontend `API_BASE_URL` defaults to `""` (same-origin relative URLs) when `VITE_API_BASE_URL` is unset or empty, while Vite dev proxies `/api`, `/health`, and `/healthz` to `http://127.0.0.1:8000` locally.
   - Path-traversal protection enforces `.resolve().is_relative_to(static_root)`; unmatched `/api/*` and missing static assets (`/assets/*` or file extensions) return `404`, while client-side SPA routes fall back to `index.html` on `GET`/`HEAD`.
   - `GET /healthz` and `HEAD /healthz` provide a zero-disclosure container liveness probe (`{"status": "ok"}`).

2. **Mandatory Fail-Closed Entry & API Authentication (`TrialAuthMiddleware`)**:
   - Implemented as a pure ASGI middleware (never `BaseHTTPMiddleware`) so SSE streams (`/api/chat/stream`, `/api/harness/stream`) stream unbuffered without task-group side effects.
   - Only `GET /healthz` and `HEAD /healthz` bypass authentication.
   - **Fail-closed**: When `ICDE_TRIAL_MODE` is truthy (`1`/`true`/`yes`) and neither `ICDE_AUTH_PASSWORD` nor `ICDE_AUTH_TOKEN` is configured, every non-`/healthz` route returns `503 Service Unavailable`.
   - When active, protects 100% of UI, static assets, OpenAPI docs, REST endpoints, SSE streams, and `POST /api/harness/mcp` via constant-time SHA-256 `hmac.compare_digest` verification of HTTP `Basic` (`ICDE_AUTH_USER:ICDE_AUTH_PASSWORD`) or `Bearer` (`ICDE_AUTH_TOKEN`).

3. **Isolated Child Subprocess `ScriptExecutor` & `DatasetFile` Persistence**:
   - **AST Safety Gate (`validate_safety`)**: Rejects imports outside `{pandas, numpy, math, statistics, datetime, re, decimal, collections, itertools, functools, typing}`, dangerous builtins (`eval`, `exec`, `compile`, `__import__`, `open`, `input`, `breakpoint`, `globals`, `locals`, `vars`, `getattr`, `setattr`, `delattr`), and dunder attribute access (`__*`).
   - **Subprocess Sandboxing**: Executes `transform(df)` in an isolated child Python process (`python -I ...`) inside an ephemeral `tempfile.TemporaryDirectory()` with restricted `__builtins__`, safe import allowlist, POSIX `RLIMIT_CPU` / `RLIMIT_FSIZE`, configurable wall-clock timeout (`ICDE_SCRIPT_TIMEOUT_SECONDS`, default `15s`), and a scrubbed minimal environment that never leaks `ICDE_AUTH_*`, `LLM_*`, `DATABASE_URL`, or `*KEY*`/`*SECRET*`/`*TOKEN*`/`*PASSWORD*` variables.
   - **Complete Derived Dataset Persistence & Interactive UI**: `execute_and_save` persists `Dataset` (`DERIVED`), parsed `DatasetFile` (`csv`), and `DatasetLineage` so file preview and SVG lineage work immediately; `ScriptView.tsx` provides interactive source dataset selection, auto-save, execution, and one-click navigation to the derived dataset.

4. **Zero-Mock Chat Guard & Trial Harness Safety**:
   - Removes `generateMockResponse` from `AppContext.tsx` so chat failures or unconfigured LLM keys never display fabricated clinical numbers; surfaces truthful diagnostics directing users to Settings or deterministic Python `Scripts`.
   - Displays a top synthetic-data notice badge when viewing `SYN-*` projects.
   - In `ICDE_TRIAL_MODE=1` (unless `ICDE_ALLOW_TRIAL_OPENCODE=1`), `OpenCodeHarnessAdapter` disables local `opencode serve` binary auto-spawning.

5. **Idempotent 100% Synthetic `SYN-*` Seeder (`backend/scripts/seed_syn_trial_data.py`)**:
   - Deterministically seeds (`np.random.default_rng(20261204)`) project `SYN-ONCO-2026` with subjects `SYN-SUBJ-0001`..`SYN-SUBJ-0120`, `RAW` datasets (`SYN_ADSL_v1`, `SYN_ADSL_v2`, `SYN_ADAE_v1`, `SYN_ADLB_v1`) locked read-only (`0o444` files / `0o555` directories) via `WorkspaceGuard`, three `SYN_*` transformation scripts, and pre-derived `SYN_ADSL_FAS_v2`.

6. **Containerized Packaging, Smoke Verification & Rollback (`deploy/spark-e420/`)**:
   - Multi-stage `Dockerfile` (Node 20 build + non-root `uid=10001` Python 3.11 runtime), hardened `docker-compose.trial.yml` (`no-new-privileges`, `cap_drop: ALL`, `pids_limit: 256`, `mem_limit: 8g`, `cpus: 4.0`, isolated volume `icde_trial_8613_data`), automated `smoke_trial.sh`, `deploy_trial.sh`, and `rollback_trial.sh` preserving adjacent `:8600`/`:8601` services.

## 3. Acceptance Criteria

- [x] **AC-1 (`T-01`)**: Same-origin relative `API_BASE_URL`, Vite dev proxy, `GET/HEAD /healthz`, and path-traversal-safe SPA static hosting pass white-box and black-box tests.
- [x] **AC-2 (`T-02`)**: `TrialAuthMiddleware` fails closed (`503`) without credentials in trial mode, enforces `401` + `WWW-Authenticate` across UI/API/MCP/SSE routes, and authenticates Basic/Bearer credentials in constant time without breaking SSE streaming.
- [x] **AC-3 (`T-03`)**: `ScriptExecutor` blocks forbidden AST constructs, isolates `transform(df)` in a scrubbed subprocess with timeout enforcement, persists `DatasetFile` for derived datasets, and enables interactive `Run` in `ScriptView.tsx`.
- [x] **AC-4 (`T-04`)**: `generateMockResponse` is completely removed, `SYN-*` notice banner renders in header, and trial mode prevents local `opencode serve` auto-spawning.
- [x] **AC-5 (`T-05`)**: `python -m scripts.seed_syn_trial_data` idempotently populates `SYN-ONCO-2026` (`SYN-SUBJ-0001`..`SYN-SUBJ-0120`), locks `RAW` files `0o444`, and pre-derives `SYN_ADSL_FAS_v2`.
- [x] **AC-6 (`T-06` & `T-07`)**: `Dockerfile` and `deploy/spark-e420/*.sh` pass syntax checks; full `pytest` suite and `npm run lint && npm run build` pass with a clean working tree and green GitHub Actions CI.
