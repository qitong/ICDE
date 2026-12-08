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

1. **`F03-1` — Project Workspace Lifecycle, Epoch-Guarded Switching & Stale Async Cancellation**:
   - Top-bar `ProjectSelector` supports creating projects, inline renaming (`PUT /api/projects/{id}`, rejecting blank/whitespace names with `HTTP 422`), and 2-step confirmation deletion displaying exact asset counts (`dataset_count`, `script_count`, `conversation_count`).
   - Clicking **Cancel** on deletion fires zero network requests and mutates zero UI state; non-204 / quarantine / durability errors display an explicit error banner without removing the project from state.
   - Switching projects (or deleting the active project) advances `ProjectEpochCoordinator`, aborts in-flight project-scoped requests/SSE streams/uploads via `AbortController`, immediately closes `UploadModal`/`ScriptCreateModal` and `History` drawer, clears open preview/script/metadata workspace tabs, clears active `conversationId` and chat messages (`isProcessing: false`), removes static `mockFiles`, and loads strictly the newly active project's datasets, scripts, and conversations.
2. **`F03-2` — Strict Project Asset Scoping, Epoch-Guarded Upload/Script Modal Flows & Collapsible Unassigned Legacy Pool**:
   - `FileTree`, `ScriptView`, `DatasetRelationModal`, `ScriptCreateModal`, and `UploadModal` bind strictly to `currentProjectId` (`UploadModal` displays the active project badge, submits `project_id`, aborts in-flight `runDatasetUploadFlow` requests and resets local draft/preview state on project switch, and never opens `DatasetRelationModal` across projects; `ScriptCreateModal` guards local `FileReader` reads via `startGuardedScriptFileRead` / `abortAndInvalidateScriptFileRead` and submits via `runScriptCreateSubmitFlow` so stale Project A file reads or submits never overwrite Project B fields).
   - Legacy assets with `project_id IS NULL` are fetched explicitly via `unassigned_only=true` / `GET /api/projects/unassigned` and rendered ONLY when non-empty in a dedicated collapsible **"未归属资产 (Unassigned)"** section at the bottom of the sidebar with per-item **"归入当前项目"** manual assignment buttons (`POST /api/datasets/{id}/assign-project` and `POST /api/scripts/{id}/assign-project`).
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
6. **`F03-6` — Fail-Closed Same-Instance `project_id` Boundary Enforcement (REST API + Chat + Harness/Approvals + `icde-mcp`)**:
   - **Mandatory Fail-Closed `PROJECT_SCOPE_REQUIRED` Contract**:
     - Omitting `project_id` (unless `unassigned_only=true` is explicitly requested on `GET /api/datasets` or `GET /api/scripts`) is rejected fail-closed with **`HTTP 422` (`PROJECT_SCOPE_REQUIRED`)** across Datasets, Scripts, Chat (`mentionables`, `conversations`, `message`, `stream`), Harness approvals, and with `PROJECT_SCOPE_REQUIRED` inside `OpenCodeHarnessAdapter`, `ApprovalStore`, and `ICDEMCPTools` — never falling back to unscoped listing or execution.
   - **Datasets API**:
     - `GET /api/datasets?project_id=<id>` returns strictly `Dataset.project_id == <id>` (never `NULL`); `unassigned_only=true` returns strictly `Dataset.project_id IS NULL` (`project_id` + `unassigned_only=true` together rejected with `422`).
     - `POST /api/datasets` requires `project_id` (`422` when omitted) and validates the project exists **before** creating `<UPLOAD_DIR>/<dataset_id>` on disk (`HTTP 404`, zero orphan directory).
     - Every single-dataset endpoint (`GET/DELETE /api/datasets/{id}`, `/files`, `/preview`, `/reparse`, `/reparse-all`, `/versions`, `/derived`, `/lineage`, `/relationship`, `/derive`) requires `project_id` and enforces exact ownership (`CROSS_PROJECT_DATASET_ACCESS_DENIED` / `CROSS_PROJECT_LINK_FORBIDDEN`, `HTTP 422`).
     - Manual assignment `POST /api/datasets/{id}/assign-project` validates target project (`404`) and rejects silent cross-project hijacking of already-assigned datasets (`409`).
   - **Scripts API**:
     - `GET /api/scripts` requires either `project_id` or `unassigned_only=true` (`422 PROJECT_SCOPE_REQUIRED` when both omitted); `POST /api/scripts` requires `project_id` (`422` when omitted), validates existence (`404`), and returns **`HTTP 409`** on same-project (or unassigned-pool) duplicate `name`.
     - `GET /api/scripts/search`, `GET/PUT/DELETE /api/scripts/{id}`, `POST /api/scripts/{id}/generate-metadata`, `POST /api/scripts/{id}/run`, and `POST /api/datasets/{id}/derive` require `project_id` and reject cross-project access or `script.project_id != dataset.project_id` mismatch with **`HTTP 422`** (`CROSS_PROJECT_SCRIPT_ACCESS_DENIED`) and zero derived files created.
     - Manual assignment `POST /api/scripts/{id}/assign-project` validates target project (`404`), checks target project name collision (`409`), and moves `project_id IS NULL` scripts cleanly.
   - **Chat, Conversations & Harness Approvals API**:
     - `GET /api/chat/mentionables`, `GET /api/chat/conversations`, `GET /api/chat/conversations/{id}`, `DELETE /api/chat/conversations/{id}`, `POST /api/chat/message`, and `POST /api/chat/stream` all require explicit `project_id` (`HTTP 422 PROJECT_SCOPE_REQUIRED` when omitted, `HTTP 404` when project does not exist) and validate `conversation.project_id == project_id` plus mentioned `dataset`/`file`/`script` ownership **before** streaming or persisting messages, failing closed with **`HTTP 422`** (`CONVERSATION_PROJECT_MISMATCH`).
     - `HarnessApprovalRecord` stores indexed `project_id` (with idempotent SQLite `ALTER TABLE harness_approvals ADD COLUMN project_id VARCHAR(36)` migration in `ApprovalStore._ensure_table()` and conversation-linked fallback for legacy rows). `GET /api/harness/approvals/{approval_id}`, `POST /api/harness/approvals/{approval_id}`, `OpenCodeHarnessAdapter.resolve_approval`, and `ApprovalStore.{create,get,resolve}` require `project_id` (`HTTP 422 PROJECT_SCOPE_REQUIRED` when omitted) and fail closed with **`HTTP 422` (`CROSS_PROJECT_APPROVAL_ACCESS_DENIED` / `CONVERSATION_PROJECT_MISMATCH`)** with zero checkpoint disclosure, zero DB mutation, and zero OpenCode permission forwarding on cross-project calls.
   - **MCP (`icde-mcp`) & Harness Scope Guard**:
     - `OpenCodeHarnessAdapter.run_turn` refuses execution without a valid `request.project_id` (`PROJECT_SCOPE_REQUIRED` / `Project not found`) and bounds system context strictly to that project's datasets and scripts.
     - `ICDEMCPTools` and `ICDEMCPServer` require bound `project_id` (from constructor/session or `ICDE_PROJECT_ID` runtime env wired by `OpenCodeConfigBuilder`), returning `PROJECT_SCOPE_REQUIRED` if unbound and `CROSS_PROJECT_TOOL_ACCESS_DENIED` on any cross-project target ID across `icde_list_datasets`, `icde_inspect_dataset`, `icde_list_scripts`, `icde_save_script`, `icde_derive_dataset`, and `icde_request_approval`.
7. **`F03-7` — Unified 3-Phase Crash-Safe `DeletionCoordinator`, Path/Symlink Confinement & Unswallowed Tombstone Durability**:
   - Shared service `backend/app/services/deletion_coordinator.py` invoked by **both** `DELETE /api/projects/{project_id}` and `DELETE /api/datasets/{dataset_id}`:
     - **Path & Symlink Confinement + `st_dev` Pre-Check**: Confines every dataset directory strictly inside `<UPLOAD_DIR>/<leaf>` and every staged path strictly inside its own operation tombstone `<UPLOAD_DIR>/.deleting/<op_id>/<leaf>` (`expected_op_id == op_dir.name`, rejecting `<UPLOAD_DIR>`, `<UPLOAD_DIR>/.deleting`, `<UPLOAD_DIR>/.deleting/<op_id>`, and sibling tombstones `<UPLOAD_DIR>/.deleting/<other_op_id>` with `UNCONFINED_FOLDER_PATH_FORBIDDEN` / `UNCONFINED_STAGED_PATH_FORBIDDEN` / `MANIFEST_OP_ID_MISMATCH`). Walks target and staged trees with `os.lstat`, failing closed with `SYMLINK_PATH_FORBIDDEN` before any `chmod` or `rmtree` if any symlink exists, and verifies `os.stat(src_dir).st_dev == os.stat(staging_root).st_dev` (`HTTP 409` on mismatch with zero DB/disk changes).
     - **Phase 1 (Manifest `fsync` + Atomic Staging)**: Computes SHA-256 of every `RAW` file, writes `manifest.json` (`state="staging"`), `fsync`s file + op directory, and atomically moves folders via `os.replace` (preserving `0o444` RAW file permissions). Any `PermissionError`/`OSError` immediately rolls back already staged folders, restores `0o444`/`0o555` locks, verifies SHA-256 digests, performs zero SQLite deletes, and returns `HTTP 409/500` (never `204`).
     - **Phase 2 (SQLite Commit + Reverse Restore on Failure)**: Persists `state="db_committing"` + `fsync`, deletes target DB rows (including project-scoped `HarnessApprovalRecord` rows on project delete), and executes `db.commit()`. On `db.commit()` error, rolls back SQLite and reverse-moves staged folders back to `original_path`, re-applying `0o444/0o555` RAW locks and verifying SHA-256 against `manifest.json` (or persists `state="quarantined_alert"` if restore itself hits collision/I/O failure), returning `HTTP 500/503` (never `204`).
     - **Phase 3 (Post-Commit Physical Purge) & Unswallowed Durability Contract**: Persists `state="purging"` + `fsync`, unlocks symlink-free confined staged trees via `WorkspaceGuard.unlock_for_deletion`, removes staged directories and `.deleting/<op_id>/` (with parent `.deleting/` directory `fsync`), and returns **`HTTP 204` ONLY when all 3 phases and durability syncs succeed**. Neither quarantine transitions (`_mark_manifest_quarantined`) nor post-commit `purge_pending` transitions ever swallow `manifest.json` or directory `fsync` `OSError`s: durability failures emit `CRITICAL_DURABILITY_ALERT`, report `manifest_persisted=False` and `durability_error`, and fail closed with **`HTTP 500`** (`MANIFEST_DURABILITY_FAILURE` / `POST_COMMIT_DURABILITY_FAILURE`).
     - **Reconciliation (`reconcile_staged_deletions`)**: Pre-validates `manifest["op_id"] == op_dir.name` and all `original_path` / `staged_path` entries against `expected_op_id=op_dir.name` **before** any filesystem mutation; purges committed staged dirs or restores uncommitted dirs with RAW SHA-256 verification; preserves `.deleting/<op_id>/` with `state="quarantined_alert"` (or `state="quarantine_durability_failed"` + `manifest_persisted=False` in `report["durability_errors"]` if `fsync` fails, raising `ManifestDurabilityError` when `raise_on_durability_error=True`) whenever tampered manifests, unconfined paths, symlinks, path collisions, hash mismatches, or permission/I/O errors occur.

---

## 4. Acceptance Criteria Summary

- [x] **AC-S1-1**: PRD and Feature List committed under `docs/prd/` recording the 2026-12-08 Owner approval and explicit delta table vs. legacy Issue `#3`.
- [x] **AC-S1-2**: `F03-POS-1` full positive `SYN-*` multi-project isolation, same-name per-project scripts, unassigned manual assignment, multi-turn conversation restore, and clean `HTTP 204` deletion pass with zero `.deleting/` residue.
- [x] **AC-S1-3**: `F03-NEG-1` cross-project API (`CROSS_PROJECT_LINK_FORBIDDEN`, `CROSS_PROJECT_SCRIPT_ACCESS_DENIED`, nonexistent project `404` zero-dir), MCP (`CROSS_PROJECT_TOOL_ACCESS_DENIED`), chat (`CONVERSATION_PROJECT_MISMATCH`), and pre-S1 SQLite migration negative/edge checks pass.
- [x] **AC-S1-4**: `F03-NEG-2` fault injections A (staging error), B (SQLite `OperationalError`), C1 (post-commit purge failure + reconciliation), C2 (uncommitted path collision & permission failure -> `quarantined_alert` tombstone preserved), and D (`st_dev` cross-device check) pass for **both** `DELETE /api/projects/{id}` and `DELETE /api/datasets/{id}` with byte-for-byte `0o444` RAW SHA-256 preservation.
- [x] **AC-S1-5**: Frontend zero-mock check, `treeFilter` unit tests + 1,000-node synthetic benchmark `< 16ms`, `npm ci && npm run lint && npm run build`, `backend/uploads/` zero-residue check, and GitHub Actions CI checks all pass on Draft PR targeting `main`.
