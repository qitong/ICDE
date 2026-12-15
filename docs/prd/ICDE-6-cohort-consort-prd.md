# PRD: `PIS-F06` (`qitong/ICDE#6`) — 自然语言结构化入排构建器、双轨 CONSORT 纳排瀑布流与不完整日期人工裁定

- **Tracking Issue**: [`qitong/ICDE#6`](https://github.com/qitong/ICDE/issues/6) (`PIS-F06`)
- **Step / Slice**: `S3` (Step 3 of approved progression `qitong/ICDE#3 → qitong/ICDE#17 → qitong/ICDE#6`)
- **Branch Baseline**: `feat/icde-6-cohort-consort` branched cleanly from `origin/main` (`5cef0501def2ed01f2c4eeb549ad8f0264d4c7f2`)
- **Owner Authorization & Settled Specification (`2026-12-04` + `2026-12-14`)**:
  - `2026-12-04 17:50 CST` Plannotator thread `msg_01M902SPCPB5M75NVKNMT1EYDG` (Owner reply `msg_01M907DMA6FZ7GHGR3V5EGN8Y2`, GitHub Issue receipt [`#6#issuecomment-7409791687`](https://github.com/qitong/ICDE/issues/6#issuecomment-7409791687)) — locked first 4 rules (`Q1..Q4`).
  - `2026-12-14 13:17 CST` Plannotator thread `msg_01M977H7XJSNPN5VCRJ5CHW3SH` (Owner reply `msg_01M9SFQSBP4YG6FQTW86QJX4ET`) + `2026-12-14` Chat batch authorization (`reviewVersion = 2026-12-14-4c6adcdc61ac`) — locked final 4 rules (`Q1..Q4`) and authorized isolated child-worktree build to **Draft PR only** (`8.5h – 12.0h`).
  - **Hard Delivery Boundary**: Deliver strictly to a review-ready **Draft PR** with `100% SYN-*` synthetic verification and green GitHub Actions CI. **NO merge to `main`, NO deployment to `spark-e420:8613`, NO real patient data.**

---

## 1. Complete 8 Owner-Locked Rules (Zero Deviation, Zero Implicit Clinical Assumptions)

| # | Source Decision | Locked Clinical, Statistical & Security Rule |
|---|---|---|
| **R1** | `12/04 Q1` | **Missing (`NaN` & `#17` Sentinel Codes) Branch**: When a subject's target cell is empty (`NaN` / `null` / `""`) or matches an explicit whole-cell sentinel declared in `#17` `DatasetVariable.missing_codes` (e.g., `"UNK"`, `"999"` — **zero heuristic guessing of undeclared codes**), the subject is routed into that step's dedicated **`因缺失未评估 (Missing)`** branch (`missing_excluded_count`) and **excluded from the final analysis cohort by default** (never conflated with rule failure `rule_excluded_count`). |
| **R2** | `12/04 Q2` + `12/14 Q4` | **Sequential Mutually-Exclusive Trunk + Full-Source `N0` Marginal Hit Count**: The CONSORT trunk applies sequential mutually-exclusive deductions (`N_in` of step $i+1$ equals `N_out` of step $i$). Alongside each step node, the engine computes and displays the single-criterion independent marginal hit count **`marginal_hit_count / N0`** against the **full source dataset denominator `N0`** (together with full-table `marginal_pass_count`, `marginal_rule_excluded_count`, `marginal_missing_count`, and `marginal_partial_date_count`). |
| **R3** | `12/04 Q3` | **Closed-Set JSON Operators & Zero Dynamic Code Execution**: Criteria compile strictly into closed-set operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `between`, `in`, `not_in`, `is_null`, `not_null`, plus explicit structured `AND` / `OR` condition groups). **`eval`, `exec`, `pd.DataFrame.query`, and dynamic AST execution are strictly forbidden**; 100% of filtering runs via deterministic boolean mask evaluation. |
| **R4** | `12/14 Q1` | **Structured Columns Only — Explicit Fail-Closed Rejection of Free Text**: v1 supports only verified structured columns (`numeric`, `categorical`, `ordinal`, `date`, `boolean`, plus equality/set lookup on `identifier`). Referencing any `#17` column with `effective_data_type == "text"` (or `"free_text"`) in `nl-parse`, `preview`, or `drafts` immediately fails closed with **`HTTP 422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG`** (or **`UNMAPPED_UNSTRUCTURED_CRITERION`** for unmapped free-text clinical concepts in `nl-parse`), instructing researchers in Chinese to first curate or derive a structured flag column. **Zero regex/keyword/LLM row-by-row text screening.** |
| **R5** | `12/14 Q2` | **Incomplete / Partial Clinical Dates → Dedicated `日期不完整未评估` in `待评估组` (`Pending Adjudication`)**: On `date` columns, complete valid calendar dates (`YYYY-MM-DD`, rejecting impossible dates like `2025-02-30` with `HTTP 422 INVALID_DATE_LITERAL`) evaluate deterministically; empty cells and `#17` whole-cell `missing_codes` route to `因缺失未评估 (Missing)`; recognizable partial clinical dates (e.g., `"2025"`, `"2025-06"`, `"2025/06"`, `"2025-UNK"`, `"2025-06-UNK"`, `"2025-UNK-15"`, `"2025-06-XX"`, `"2025--15"`) **MUST NEVER be auto-imputed (no `-01`/`-15`), silently included, or auto-excluded**. They enter that step's **`待评估组` (`partial_date_pending`)** for subject-by-subject manual adjudication (`decision ∈ {"pass_step", "exclude_at_step"}`) persisted in `cohort_date_adjudications` scoped by `project_id`. Subjects adjudicated `pass_step` continue through all downstream inclusion and exclusion steps; `exclude_at_step` subjects move to `日期不完整·人工判定筛除` (`partial_date_excluded`). Modifying a step's column, operator, or threshold (`step_signature_sha256`) or changing the underlying `raw_date_value` automatically invalidates prior adjudications back to `待评估组`. |
| **R6** | `12/14 Q2` (Confirm Guard) | **`Confirm Cohort` Hard Gate & Reproducible `.py` Script Materialization**: While `total_pending_adjudication_count > 0`, `preview` and multi-draft `compare` remain 100% functional, but `POST /api/cohorts/drafts/{draft_id}/confirm` **fails closed with `HTTP 422 UNRESOLVED_PARTIAL_DATE_ADJUDICATION`** (listing `pending_count` and `(step_id, subject_id, column_name, raw_date_value)` items) with **zero DB or disk writes**. When `total_pending_adjudication_count == 0`, `confirm` generates a standalone, zero-`eval/exec` Python `transform(df)` script embedding normalized rules and immutable `MANUAL_DATE_ADJUDICATIONS` (`(step_id, subject_id, raw_date_value) -> decision`), executes it through `ScriptExecutor`, persists `Script`, `Dataset(type=DERIVED)`, `DatasetFile`, and `DatasetLineage(relationship="DERIVED_FROM")`, and verifies `RAW` `0o444` permissions and SHA-256 invariance via `WorkspaceGuard`. |
| **R7** | `12/14 Q3` | **Fixed Overall Execution Order ("All Inclusions First → All Exclusions Second")**: Regardless of input order, the compiler normalizes and executes **all `inclusion` criteria first (preserving intra-group order) followed by all `exclusion` criteria (preserving intra-group order)**, returning explicit `step_order` (`1..m`). |
| **R8** | Conservation Law | **Exact Step-Wise & Global Conservation Identities**: At every step $i \in \{1..m\}$ ($N_{\text{in},1} = N_0$, $N_{\text{in}, i+1} = N_{\text{out}, i}$, $N_{\text{final}} = N_{\text{out}, m}$): $$N_{\text{in}, i} = N_{\text{out}, i} + K_{\text{rule}, i} + K_{\text{missing}, i} + K_{\text{partial\_pending}, i} + K_{\text{partial\_excluded}, i}$$ and globally across all $m$ steps: $$N_0 = N_{\text{final}} + \sum_{i=1}^m K_{\text{rule}, i} + \sum_{i=1}^m K_{\text{missing}, i} + \sum_{i=1}^m K_{\text{partial\_pending}, i} + \sum_{i=1}^m K_{\text{partial\_excluded}, i}$$ |

---

## 2. System Architecture & Minimal-Coupling Module Layout

To minimize shared-file overlap with concurrent workspace slices (such as `PIS-F05`), all `PIS-F06` domain logic is encapsulated in dedicated backend and frontend modules:

### 2.1 Backend Modules
- `backend/app/models/cohort.py`:
  - `CohortDraft` (`cohort_drafts`): `id`, `project_id`, `dataset_id`, `file_id`, `name`, `description`, `subject_key`, `criteria_json`, `nl_prompt`, `status` (`"draft" | "confirmed"`), `confirmed_dataset_id`, `confirmed_script_id`, `confirmed_at`, `created_at`, `updated_at`.
  - `CohortDateAdjudication` (`cohort_date_adjudications`, unique `(draft_id, step_id, subject_id)`): `id`, `draft_id`, `project_id`, `step_id`, `step_signature_sha256`, `subject_id`, `column_name`, `raw_date_value`, `decision` (`"pass_step" | "exclude_at_step"`), `note`, `adjudicated_at`, `updated_at`.
- `backend/app/schemas/cohort.py`:
  - Closed-set Pydantic schemas for atomic & composite criteria, `nl-parse`, `preview`, `CohortDraft` CRUD, `CohortDateAdjudication` upsert (exposing `adjudicated_at` and `updated_at`), `v1 ↔ v2` comparison, and `confirm` materialization.
- `backend/app/services/cohort_compiler.py`:
  - `CohortValidationError` (structured `HTTP 422` JSON payload with `code`, `message`, `detail`, and contextual fields).
  - Closed-set operator validation, `#17` `CodebookService` variable type/label/sentinel resolution, `FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG` gate, `Inclusion → Exclusion` canonicalizer, deterministic `step_signature_sha256` generator, clinical date literal classifier (`MISSING`, `VALID_DATE`, `PARTIAL_DATE`, `INVALID_DATE`), and codebook-grounded deterministic `nl-parse` compiler enforcing **100% complete clause segmentation & full-clause consumption** (failing closed with `UNMAPPED_UNSTRUCTURED_CRITERION` if any conjunction-separated clause or residual token is unmapped).
- `backend/app/services/cohort_engine.py`:
  - Exact lexical-string tabular loader (preserving leading-zero subject keys like `"001"` vs `"1"` and rejecting missing/duplicate primary keys with `MISSING_SUBJECT_KEY` / `MISSING_SUBJECT_KEY_VALUES` / `DUPLICATE_SUBJECT_KEY`).
  - Dual-track CONSORT evaluator enforcing **strict 3-tier step precedence (`PARTIAL_DATE` > `MISSING` > `BOOLEAN_RULE`)** across all single/compound `AND`/`OR` steps and all operators (including `is_null` and `not_null`) on both the sequential mutually-exclusive trunk and full-`N0` independent marginal evaluation (only complete non-missing rows count toward `marginal_hit_count`), plus conservation identity assertion.
  - Standalone deterministic Python script generator (`generate_cohort_python_script`) producing `ScriptExecutor`-safe code (`ICDE_READ_MODE = "lexical_strings"`, `MANUAL_DATE_ADJUDICATIONS` + `MANUAL_DATE_ADJUDICATION_RECORDS` + confirm-time `UPSTREAM_EXCLUDED_PARTIAL_DATES` verified **up-front** together with a full-source `N0` pre-filter scan across all referenced date/numeric columns before step 1 so any post-confirm partial-date or invalid-literal tamper on *any* row—including upstream-excluded rows—fails closed immediately with `UNADJUDICATED_PARTIAL_DATE_IN_SOURCE` / `UNRESOLVED_PARTIAL_DATE_ADJUDICATION`, identical 3-tier `PARTIAL_DATE > MISSING > BOOLEAN_RULE` step evaluation, zero `eval`/`exec`, zero leading-underscore private identifiers).
- `backend/app/routers/cohorts.py`:
  - `POST /api/datasets/{dataset_id}/cohorts/nl-parse`
  - `POST /api/datasets/{dataset_id}/cohorts/preview`
  - `POST /api/datasets/{dataset_id}/cohorts/drafts`
  - `GET /api/datasets/{dataset_id}/cohorts/drafts`
  - `GET /api/cohorts/drafts/{draft_id}`
  - `PATCH /api/cohorts/drafts/{draft_id}`
  - `DELETE /api/cohorts/drafts/{draft_id}`
  - `PUT /api/cohorts/drafts/{draft_id}/adjudications`
  - `GET /api/cohorts/drafts/{v1_id}/compare/{v2_id}`
  - `POST /api/cohorts/drafts/{draft_id}/confirm`
- **Minimal Shared Backend Mounts**:
  - `backend/app/models/__init__.py` & `backend/app/database.py`: register `CohortDraft` and `CohortDateAdjudication` in `init_db()` + idempotent SQLite indexes.
  - `backend/app/services/deletion_coordinator.py`: cascade-delete `CohortDateAdjudication` and `CohortDraft` rows on dataset and project 3-phase deletion.
  - `backend/app/services/script_executor.py` & `backend/app/services/_script_runner.py`: opt-in `ICDE_READ_MODE = "lexical_strings"` header detection so cohort scripts executed via `ScriptExecutor` preserve exact lexical strings (`"001"` vs `"1"`, partial dates `"2025"`, and undeclared `"NA"`).
  - `backend/app/routers/__init__.py` & `backend/app/main.py`: mount `cohorts_router` (automatically protected by outermost `TrialAuthMiddleware`).

### 2.2 Frontend Modules
- `frontend/src/utils/cohortConsort.ts`:
  - Pure state helpers, `isCohortTabAvailable`, `Inclusion → Exclusion` builder helpers, conservation identity verifier, operator options per `#17` `VariableDataType`, `CohortRequestGuard` (monotonic generation tokens + `targetEpoch` `(projectId, datasetId, fileId)` + `draftEpoch` `(draftId)` across all draft-scoped channels including `compare` + `syncComparePair(v1DraftId, v2DraftId)` + `AbortController` race protection and deterministic `shouldClearLoading` cleanup), and async flow runners (`runCohortBootstrapFlow`, `runCohortListDraftsFlow`, `runCohortSelectDraftFlow`, `runCohortPreviewFlow`, `runCohortAdjudicateFlow`, `runCohortCompareFlow`, `runCohortConfirmFlow`).
- `frontend/src/components/cohort/`:
  - `CohortConsortView.tsx`: Top-level `Cohort` workspace view integrating dataset/file selector, draft selector, optional NL-to-draft bar, structured inclusion/exclusion builder, live CONSORT waterfall, step drill-down & manual date adjudication drawer, `Draft v1 ↔ Draft v2` comparison panel, and `Confirm Cohort` modal.
  - `ConsortWaterfallCard.tsx`: Swiss-grid clinical CONSORT waterfall diagram rendering $N_0$, sequential trunk retention, rule deductions, `因缺失未评估 (Missing)` branch, highlighted `日期不完整·待评估组` badge, `日期不完整·人工判定筛除` branch, `独立边缘命中: k / N0` badge, and bottom conservation verification bar.
  - `CohortStepDrawer.tsx`: Slide-over drawer inspecting rule-excluded, missing, manual-excluded, and pending-adjudication subjects, with inline per-subject `通过本步 (pass_step)` / `本步筛除 (exclude_at_step)` controls and clinical note input.
  - `CohortComparePanel.tsx`: Side-by-side `Draft v1 ↔ Draft v2` diff view displaying $\Delta N_{\text{final}}$, $\Delta N_{\text{pending}}$, step-by-step count deltas, and added/removed `SUBJID` sets.
- **Minimal Shared Frontend Mounts**:
  - `frontend/src/types/index.ts`: extend `TabType` with `'cohort'` and add Cohort/CONSORT TypeScript interfaces.
  - `frontend/src/services/api.ts`: add `project_id`-scoped Cohort API client methods.
  - `frontend/src/components/workspace/TabBar.tsx` & `Canvas.tsx`: display and render the `Cohort` tab when a dataset or tabular file is active.

---

## 3. Structured Error Code Matrix (`Fail-Closed` HTTP Contracts)

| HTTP Status | Error Code | Trigger Condition |
|---|---|---|
| `401` | *(TrialAuthMiddleware)* | Unauthenticated request when `ICDE_TRIAL_MODE=1` or auth credentials are active (zero disk/DB side effects). |
| `404` | `CROSS_PROJECT_DATASET_ACCESS_DENIED` / `CROSS_PROJECT_DRAFT_ACCESS_DENIED` / Not Found | Missing dataset/draft/file, legacy unassigned (`project_id IS NULL`) dataset, or cross-project `project_id` access on dataset (`CROSS_PROJECT_DATASET_ACCESS_DENIED`) or draft (`CROSS_PROJECT_DRAFT_ACCESS_DENIED`). |
| `422` | `PROJECT_SCOPE_REQUIRED` | Missing/blank `project_id` or conflicting query vs. body `project_id`. |
| `422` | `FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG` | `nl-parse`, `preview`, or `drafts` references a column whose `#17` `effective_data_type` is `text` / `free_text`. |
| `422` | `UNMAPPED_UNSTRUCTURED_CRITERION` | `nl-parse` prompt contains any free-text clinical concept, unmapped conjunction clause, or residual trailing tokens that cannot map 100% deterministically to a structured column + closed-set operator. |
| `422` | `UNKNOWN_COLUMN` | Criterion or `subject_key` references a column absent from the live tabular file. |
| `422` | `UNSUPPORTED_TABULAR_FILE` / `INVALID_CSV_ENCODING` / `MALFORMED_TABULAR_FILE` | Dataset lacks a supported `.csv`/`.xlsx`/`.xls` file, CSV fails UTF-8/GB18030 decoding, or tabular file cannot be parsed. |
| `422` | `MISSING_SUBJECT_KEY` / `MISSING_SUBJECT_KEY_VALUES` | No primary key column can be resolved, or the subject key column contains empty/missing values. |
| `422` | `DUPLICATE_SUBJECT_KEY` | Subject key column contains duplicate lexical values (e.g., longitudinal `ADAE` table with repeated `SUBJID`). |
| `422` | `INVALID_CRITERION_FORMAT` / `INVALID_CRITERION_TYPE` / `DUPLICATE_STEP_ID` / `EMPTY_CRITERIA` | Malformed criterion JSON object/step ID, `criterion_type` outside `{"inclusion", "exclusion"}`, duplicate `step_id`, empty composite group, blank `nl-parse` prompt, or confirming 0 criteria. |
| `422` | `INVALID_DRAFT_NAME` / `INVALID_OUTPUT_DATASET_NAME` | Blank cohort draft name, or `confirm` output dataset name containing path separators (`/`, `\`) or `..`. |
| `422` | `INVALID_OPERATOR` | Operator outside closed set `{"eq", "neq", "gt", "gte", "lt", "lte", "between", "in", "not_in", "is_null", "not_null"}` or composite logic outside `{"AND", "OR"}` (blocks code/SQL injection strings). |
| `422` | `TYPE_MISMATCH` | Incompatible operator or literal type for column's `effective_data_type` (e.g., range operator on `categorical`/`identifier`, non-numeric value on `numeric`, or unparseable non-missing numeric cell). |
| `422` | `INVALID_DATE_LITERAL` | Impossible calendar date (e.g., `"2025-02-30"`, `"2025-13-01"`), partial date used as a criterion threshold, or dirty non-date cell (e.g., `"abc_not_date"`, undeclared `"UNK"`). |
| `422` | `EMPTY_ADJUDICATIONS` / `INVALID_ADJUDICATION_TARGET` / `INVALID_ADJUDICATION_DECISION` | Empty adjudication payload, submitting an adjudication for a `(step_id, subject_id, column_name, raw_date_value)` not currently pending at that step, or `decision ∉ {"pass_step", "exclude_at_step"}`. |
| `422` | `INCOMPATIBLE_DRAFT_COMPARISON` | Comparing two drafts bound to different source datasets, tabular files, or subject keys. |
| `422` | `UNRESOLVED_PARTIAL_DATE_ADJUDICATION` | Calling `POST /api/cohorts/drafts/{draft_id}/confirm` while `total_pending_adjudication_count > 0` (strictly zero DB writes and zero disk directory creation). |
| `422` | `COHORT_SCRIPT_EXECUTION_FAILED` / `COHORT_REPRODUCIBILITY_MISMATCH` | Controlled `ScriptExecutor` run fails or derived `SUBJID` set deviates from previewed `final_subject_ids` (aborts transaction, removes staged files, and removes any newly created `upload_root` / ancestor directories so zero directories remain on disk). |

---

## 4. Acceptance Criteria Summary (`100% SYN-*`)

- [x] **AC-F06-1 (100-Subject Conservation & Dual-Track Marginal Count)**: `SYN_ADSL_CONSORT_100` verifies exact step-wise and global conservation with `#17` custom missing code `"UNK"`, `NaN`, and overlapping exclusion rules (`-5` sequential trunk deduction vs. `8 / 100` independent marginal hit count).
- [x] **AC-F06-2 (Incomplete Date Adjudication, Confirm Block, Script Reproducibility & Invalidation)**: Partial dates (`"2025-06"`, `"2025-UNK"`, `"2025"`) separate cleanly from `NaN`/`"UNK"` into `待评估组`; unresolved `Confirm` fails closed with `HTTP 422 UNRESOLVED_PARTIAL_DATE_ADJUDICATION`; `pass_step` subjects still undergo downstream exclusions while `exclude_at_step` counts under manual partial-date exclusion; once all pending items are adjudicated, `Confirm` creates a `DERIVED` dataset + lineage edge + standalone `.py` script whose independent re-execution produces 100% identical `SUBJID`s; editing the date threshold invalidates prior adjudications back to `待评估组`.
- [x] **AC-F06-3 (Free-Text Hard Block)**: Referencing `#17` `text` column `MED_HIST_NOTE` in `nl-parse`, `preview`, or `drafts` returns `HTTP 422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG`.
- [x] **AC-F06-4 (Fixed Inclusion → Exclusion Order)**: Mixed input order normalizes deterministically to all inclusions first, then all exclusions.
- [x] **AC-F06-5 (Fail-Closed Validation & Lexical Subject Keys)**: `UNKNOWN_COLUMN`, `DUPLICATE_SUBJECT_KEY`, lexical leading-zero `"001"` vs. `"1"`, operator injection (`__import__('os')`), `TYPE_MISMATCH`, and `INVALID_DATE_LITERAL` (`"2025-02-30"`, `"abc_not_date"`) all fail closed with `HTTP 422` and zero `eval`/`exec`.
- [x] **AC-F06-6 (Multi-Draft Compare, `#3` Isolation, Cascade Deletion, Trial Auth & `RAW 0o444` Invariance)**: `v1 ↔ v2` subject set diffs, cross-project `404` isolation, `DeletionCoordinator` cascade cleanup, `ICDE_TRIAL_MODE=1` unauthenticated `401` zero-write gate, `RAW` `0o444` + SHA-256 invariance, `backend/uploads/` cleanliness, and frontend `node:test` + `vitest` suites pass 100%.
