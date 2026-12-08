# PRD: S1 (`qitong/ICDE#3`) — 多项目数据空间隔离、侧边栏实时搜索与历史分析对话找回

- **Tracking Issue**: [`qitong/ICDE#3`](https://github.com/qitong/ICDE/issues/3) (`PIS-F03`)
- **Step / Slice**: `S1` (Step 1 of approved Monday sequence `#3 → #17 → #6`; `#17` and `#6` remain strictly out of scope for this PR)
- **Branch Baseline**: `feat/icde-3-s1-project-isolation` branched cleanly from `origin/main` (`a5596214e7dbb3a58e853dadff63b8fb45021f23`)
- **Owner Authorization Record (2026-12-08)**:
  - Plannotator thread: `msg_01M977H7XJSNPN5VCRJ5CHW3SH`
  - Owner approval reply: `msg_01M99R0MAQ0TW5KBT960DPNGBW` (approved `Q-F03-1 = Option A` and `Q-S1-BUILD = Option A` against submission draft `ICDE-2026-12-07-S1-owner-submission-draft.md`)
  - Authorized Effort & Delivery Gate: **`7.5h – 10.5h`**, **Draft PR only** (`100% SYN-*` synthetic data verification + GitHub Actions CI green + same-HEAD heterogeneous review before human review; **NO merge, NO deployment, NO push to `main`**)

---

## 1. Explicit Delta Table vs. Legacy GitHub Issue `#3` Body & `2026-12-01` Comment (`#issuecomment-7299104628`)

| Dimension | Legacy GitHub Issue `#3` Body & `12/01` Comment (`#issuecomment-7299104628`) | 2026-12-08 Owner-Approved S1 Specification (`msg_01M99R0MAQ0TW5KBT960DPNGBW`) |
|---|---|---|
| **Authorization Status** | `ownerDecision="directionApproved"`, `readyToBuild=false` (direction approved on 2026-11-30, not yet released for build) | **S1 Draft PR build authorized only** (`Q-S1-BUILD = Option A`). Strictly Draft PR targeting `main`; **no merge, no remote deployment, no `#17`/`#6`/`#20` code**. |
| **Effort Estimate** | `6.0h – 9.0h` (central pool `low=6.0h`) | **`7.5h – 10.5h`** (+1.5–2.0h conservative uplift to cover unified single-dataset + project 3-phase crash-safe deletion, `scripts.project_id` SQLite migration, API/MCP/chat negative isolation suite, and dual-entry fault-injection verification). |
| **Isolation Scope Boundary** | Legacy section 3 phrasing said *"Web Service 多租户/项目过滤契约"* | Corrected strictly to **same-instance `project_id` clinical project workspace scope isolation** across REST APIs, `icde-mcp` tools, and conversation history. **Does NOT provide multi-user identity, multi-tenant isolation, RBAC, or public sharing** (those belong to unapproved gateway gate `T82`). |
| **Scripts & Legacy Unassigned Assets (`Q-F03-1 = Option A`)** | `scripts` had global `UNIQUE(name)` and no `project_id`; legacy `project_id IS NULL` wording only mentioned *"平滑归入可迁移视图"* | `scripts` adds nullable indexed `project_id` (`FK -> projects.id`) with **per-project name uniqueness** (same script name such as `syn_lung_fas.py` allowed in `SYN-PROJ-NSCLC` and `SYN-PROJ-HTN`; duplicate within the same project or within unassigned `NULL` pool rejected with **`HTTP 409`**). Legacy `project_id IS NULL` datasets and scripts are isolated in a separate collapsible **"未归属资产 (Unassigned)"** section and **MUST be manually assigned** by the researcher — **NEVER** silently mixed into any active project tree, `@` mention menu, or MCP tool list. |
| **Crash-Safe Deletion & Status Code Contract** | Legacy wording focused on unlocking `0o444/0o555` RAW locks and returning HTTP status codes | **Unified 3-Phase Crash-Safe `DeletionCoordinator`** applied identically to **BOTH** `DELETE /api/projects/{id}` **AND** `DELETE /api/datasets/{id}`: (1) same-filesystem `st_dev` check + `fsync` persisted `<UPLOAD_DIR>/.deleting/<op_id>/manifest.json` + atomic `os.replace` staging (reverse rollback on staging failure, 0 DB deletes); (2) SQLite commit (reverse restore + RAW `0o444/0o555` re-lock + SHA-256 verification on DB error); (3) post-commit `WorkspaceGuard` unlock + `shutil.rmtree` physical purge. Startup/manual `reconcile_staged_deletions` handles crash recovery and preserves tombstones (`state="quarantined_alert"`) on path collision, hash mismatch, or persistent permission/I/O errors — **NEVER** unconditionally promising `HTTP 204` or automatic recovery. |

---

## 2. Researcher Problem Statement & Scope Boundaries

### 2.1 Researcher Pain Points Solved in S1
1. **Cross-Project Asset Leakage & Static Mock Placeholders**: Switching projects in the top bar previously left datasets, transformation scripts, `@` mention candidates, and open workspace previews mixed across projects, while `AppContext.tsx` still contained static `mockFiles` (`ADSL.sas7bdat`, etc.).
2. **Non-Functional Sidebar Search**: Deep clinical hierarchies (`datasets → source → history / derived → files` and `scripts`) had an unbound search input in `Sidebar.tsx`, forcing manual folder expansion.
3. **Unrecoverable Saved Conversations in UI**: Although `conversations` and `chat_messages` were persisted in SQLite, refreshing the browser or switching projects provided no right-panel drawer to browse, restore, continue, or delete project-scoped multi-turn analysis conversations.
4. **Non-Atomic Filesystem vs. SQLite Deletion of Protected `0o444` RAW Files**: Deleting a dataset or an entire project spans POSIX directories (with `0o444`/`0o555` read-only locks on `RAW` clinical files) and SQLite tables, requiring a deterministic 3-phase protocol so neither DB commit failures nor filesystem permission faults silently destroy `RAW` source files or leave silent half-deleted state.

### 2.2 Explicit Non-Goals & Hard Prohibitions
- **NOT Multi-Tenant / Multi-User / RBAC / Public Sharing**: S1 isolates project workspaces by `project_id` inside a single ICDE application instance. It makes zero claims of user authentication, tenant boundary enforcement, or multi-user access control.
- **No `#17`, `#6`, or `#20` Scope**: Variable dictionary (`#17`), natural-language cohort inclusion/exclusion & CONSORT (`#6`), and any other backlog issues are excluded.
- **100% `SYN-*` Synthetic Data Only**: All automated tests, benchmarks, and verification fixtures operate strictly on `SYN-*` synthetic records in isolated `tmp_path` directories with zero real patient data and zero residue in `backend/uploads/`.

---

## 3. Functional & Engineering Specifications

### 3.1 `[用户可见功能]` (Researcher-Facing Capabilities: `F03-1 .. F03-4`)

1. **`F03-1` — Project Workspace Lifecycle & Clean Switching**:
   - Top-bar `ProjectSelector` supports creating projects, inline renaming (`PUT /api/projects/{id}`, rejecting blank/whitespace names with `HTTP 422`), and 2-step confirmation deletion displaying exact asset counts (`dataset_count`, `script_count`, `conversation_count`).
   - Clicking **Cancel** on deletion fires zero network requests and mutates zero UI state; non-204 / quarantine errors display an explicit error banner without removing the project from state.
   - Switching projects (or deleting the active project) immediately clears open preview/script/metadata workspace tabs, clears active `conversationId` and chat messages, clears residual static `mockFiles`, and loads strictly the newly active project's datasets, scripts, and conversations.
2. **`F03-2` — Strict Project Asset Scoping & Collapsible Unassigned Legacy Pool**:
   - `FileTree`, `ScriptView`, `DatasetRelationModal`, `ScriptCreateModal`, and `UploadModal` bind strictly to `currentProjectId` (`UploadModal` displays the active project badge and submits `project_id`).
   - Legacy assets with `project_id IS NULL` are fetched via `unassigned_only=true` / `GET /api/projects/unassigned` and rendered ONLY when non-empty in a dedicated collapsible **"未归属资产 (Unassigned)"** section at the bottom of the sidebar with per-item **"归入当前项目"** manual assignment buttons (`POST /api/datasets/{id}/assign-project` and `POST /api/scripts/{id}/assign-project`).
3. **`F03-3` — Real-Time Sidebar Keyword Search (`< 16ms` @ 1,000 Nodes)**:
   - Live keyword input in `Sidebar.tsx` with one-click `×` clear control.
   - Pure tree-pruning utility (`frontend/src/utils/treeFilter.ts`) performs case-insensitive substring matching across dataset names, original filenames, derived dataset names, historical version labels, and script names; prunes non-matching branches; auto-expands ancestor paths of matches; and restores the user's pre-search `expandedFolders` set when cleared.
4. **`F03-4` — Project-Scoped `@` Mention Menu & Right-Panel "历史会话 (History)" Drawer**:
   - `ChatInput` passes `currentProjectId` to `GET /api/chat/mentionables`, listing strictly current-project datasets, files, and scripts.
   - `ChatPanel` header adds a **历史会话 (History)** drawer toggle listing conversations for `currentProjectId` (title, message count, updated timestamp), supporting one-click full history restoration (`GET /api/chat/conversations/{id}?project_id=...`) for multi-turn continuation and 2-step confirmed deletion (`DELETE /api/chat/conversations/{id}?project_id=...`).

### 3.2 `[性能/服务工程]` (Service Contracts, Isolation Guards & Crash-Safe Deletion: `F03-5 .. F03-7`)

5. **`F03-5` — `scripts.project_id` Schema & Idempotent Pre-S1 SQLite Migration**:
   - `Script` adds nullable indexed `project_id` (`ForeignKey("projects.id", ondelete="CASCADE")`).
   - Replaces legacy table-wide `UNIQUE(name)` with partial unique indexes:
     - `uq_scripts_project_name ON scripts(project_id, name) WHERE project_id IS NOT NULL`
     - `uq_scripts_unassigned_name ON scripts(name) WHERE project_id IS NULL`
   - `init_db()` detects pre-S1 SQLite `scripts` tables (missing `project_id` or retaining legacy global unique constraint on `name`) and performs an atomic table rebuild migration preserving all legacy rows with `project_id = NULL`, re-creating both partial unique indexes idempotently.
6. **`F03-6` — Triple Cross-Project Boundary Enforcement (REST API + `icde-mcp` + Chat Conversations)**:
   - **Datasets API**:
     - `GET /api/datasets?project_id=<id>` returns strictly `Dataset.project_id == <id>` (never `NULL`); `unassigned_only=true` returns strictly `Dataset.project_id IS NULL`.
     - `POST /api/datasets` validates `project_id` exists **before** creating `<UPLOAD_DIR>/<dataset_id>` on disk (`HTTP 404`, zero orphan directory).
     - `PUT /api/datasets/{id}/relationship` (and `POST /api/datasets` with `parent_dataset_id`) enforces exact `project_id` equality, rejecting cross-project or unassigned-vs-assigned linking with **`HTTP 422`** (`CROSS_PROJECT_LINK_FORBIDDEN`).
     - Manual assignment `POST /api/datasets/{id}/assign-project` validates target project (`404`) and rejects silent cross-project hijacking of already-assigned datasets (`409`).
   - **Scripts API**:
     - `GET /api/scripts` supports `project_id` and `unassigned_only=true`; `POST /api/scripts` validates `project_id` (`404`) and returns **`HTTP 409`** on same-project (or unassigned-pool) duplicate `name`.
     - `GET/PUT/DELETE /api/scripts/{id}`, `POST /api/scripts/{id}/run`, and `POST /api/datasets/{id}/derive` reject cross-project access or `script.project_id != dataset.project_id` mismatch with **`HTTP 422`** (`CROSS_PROJECT_SCRIPT_ACCESS_DENIED`) and zero derived files created.
     - Manual assignment `POST /api/scripts/{id}/assign-project` validates target project (`404`), checks target project name collision (`409`), and moves `project_id IS NULL` scripts cleanly.
   - **Chat & Conversations API**:
     - `GET /api/chat/mentionables` scopes datasets, files, and scripts strictly to `project_id` when provided.
     - `GET /api/chat/conversations/{id}`, `DELETE /api/chat/conversations/{id}`, `POST /api/chat/message`, and `POST /api/chat/stream` validate `conversation.project_id == project_id` (and validate mentioned `dataset`/`file`/`script` project ownership) **before** streaming or persisting messages, failing closed with **`HTTP 422` / `HTTP 404`** containing **`CONVERSATION_PROJECT_MISMATCH`**.
   - **MCP (`icde-mcp`) Scope Guard**:
     - `ICDEMCPTools` and `ICDEMCPServer` accept bound `project_id` (from constructor/session or `ICDE_PROJECT_ID` runtime env wired by `OpenCodeConfigBuilder`).
     - Under a bound `project_id`, `icde_list_datasets` and `icde_list_scripts` return strictly bound-project assets (0 cross-project or `NULL` items); `icde_inspect_dataset`, `icde_save_script`, and `icde_derive_dataset` fail closed with **`CROSS_PROJECT_TOOL_ACCESS_DENIED`** on any cross-project target ID without reading RAW files or writing derived datasets.
7. **`F03-7` — Unified 3-Phase Crash-Safe `DeletionCoordinator` & Tombstone Reconciliation**:
   - Shared service `backend/app/services/deletion_coordinator.py` invoked by **both** `DELETE /api/projects/{project_id}` and `DELETE /api/datasets/{dataset_id}`:
     - **Pre-Check**: Verifies `os.stat(src_dir).st_dev == os.stat(staging_root).st_dev` for all existing target dataset folders under `<UPLOAD_DIR>/.deleting/<op_id>/`; fails closed (`HTTP 409`) with zero DB/disk changes on cross-device mismatch.
     - **Phase 1 (Manifest `fsync` + Atomic Staging)**: Computes SHA-256 of every `RAW` file, writes `manifest.json` (`state="staging"`), `fsync`s file + op directory, and atomically moves folders via `os.replace` (preserving `0o444` RAW file permissions). Any `PermissionError`/`OSError` immediately rolls back already staged folders, restores `0o444`/`0o555` locks, verifies SHA-256 digests, performs zero SQLite deletes, and returns `HTTP 409/500` (never `204`).
     - **Phase 2 (SQLite Commit + Reverse Restore on Failure)**: Persists `state="db_committing"` + `fsync`, deletes target DB rows, and executes `db.commit()`. On `db.commit()` error, rolls back SQLite and reverse-moves staged folders back to `original_path`, re-applying `0o444/0o555` RAW locks and verifying SHA-256 against `manifest.json` (or marks `state="quarantined_alert"` if restore itself hits collision/I/O failure), returning `HTTP 500/503` (never `204`).
     - **Phase 3 (Post-Commit Physical Purge)**: Persists `state="purging"` + `fsync`, unlocks staged trees, removes staged directories and `.deleting/<op_id>/`, and returns **`HTTP 204` ONLY when all 3 phases succeed**. Post-commit purge failure retains `manifest.json` (`state="purge_pending"` / `"quarantined_alert"`) and returns **`HTTP 500`** with `op_id` and reconciliation status.
     - **Reconciliation (`reconcile_staged_deletions`)**: Runs on FastAPI startup and is directly callable in tests/ops: purges residual staged dirs when DB rows were already committed, or restores uncommitted dirs with RAW SHA-256 verification when DB rows still exist — strictly preserving `.deleting/<op_id>/` and `manifest.json` with `state="quarantined_alert"` whenever path collision, hash mismatch, or permission/I/O error prevents safe automatic recovery.

---

## 4. Acceptance Criteria Summary

- [x] **AC-S1-1**: PRD and Feature List committed under `docs/prd/` recording the 2026-12-08 Owner approval and explicit delta table vs. legacy Issue `#3`.
- [x] **AC-S1-2**: `F03-POS-1` full positive `SYN-*` multi-project isolation, same-name per-project scripts, unassigned manual assignment, multi-turn conversation restore, and clean `HTTP 204` deletion pass with zero `.deleting/` residue.
- [x] **AC-S1-3**: `F03-NEG-1` cross-project API (`CROSS_PROJECT_LINK_FORBIDDEN`, `CROSS_PROJECT_SCRIPT_ACCESS_DENIED`, nonexistent project `404` zero-dir), MCP (`CROSS_PROJECT_TOOL_ACCESS_DENIED`), chat (`CONVERSATION_PROJECT_MISMATCH`), and pre-S1 SQLite migration negative/edge checks pass.
- [x] **AC-S1-4**: `F03-NEG-2` fault injections A (staging error), B (SQLite `OperationalError`), C1 (post-commit purge failure + reconciliation), C2 (uncommitted path collision & permission failure -> `quarantined_alert` tombstone preserved), and D (`st_dev` cross-device check) pass for **both** `DELETE /api/projects/{id}` and `DELETE /api/datasets/{id}` with byte-for-byte `0o444` RAW SHA-256 preservation.
- [x] **AC-S1-5**: Frontend zero-mock check, `treeFilter` unit tests + 1,000-node synthetic benchmark `< 16ms`, `npm ci && npm run lint && npm run build`, `backend/uploads/` zero-residue check, and GitHub Actions CI checks all pass on Draft PR targeting `main`.
