# PRD: S2 (`qitong/ICDE#17`) — 数据集临床变量字典、字段类型人工纠偏与缺失分布画像

- **Tracking Issue**: [`qitong/ICDE#17`](https://github.com/qitong/ICDE/issues/17) (`PIS-F17`)
- **Step / Slice**: `S2` (Step 2 of approved progression `qitong/ICDE#3 → qitong/ICDE#17 → qitong/ICDE#6`; `#6`, `#5`, and `#20` remain strictly out of scope for this PR)
- **Branch Baseline**: `feat/icde-17-s2-clinical-codebook` branched cleanly from `origin/main` (`4ad0d2c21a88a4f71cd763a946e3c349258cedd7`, post-S1 [`qitong/ICDE#24`](https://github.com/qitong/ICDE/pull/24))
- **Owner Authorization Record (`2026-12-09 13:52 CST`)**:
  - Plannotator thread: [`msg_01M9CATR9B33H6700JFJMW8ASE`](http://localhost:65429/#thread=msg_01M9CATR9B33H6700JFJMW8ASE)
  - Owner approval reply: `msg_01M9CNSCESCSY907CYN2HPJZ5B` (`2026-12-09 13:52 CST` / `05:52Z`, `read_thread` `cursor=156`, 3/3 decisions explicitly locked against settled specification `PIS-F17-clinical-codebook-prd-feature-list-v1-2026-12-09.md`)
  - GitHub Issue Receipt: [`qitong/ICDE#17#issuecomment-7552653927`](https://github.com/qitong/ICDE/issues/17#issuecomment-7552653927) (prior direction approval retained: [`#issuecomment-7299109751`](https://github.com/qitong/ICDE/issues/17#issuecomment-7299109751))
  - Authorized Effort & Delivery Gate: **`6.0h – 9.0h`**, **isolated child worktree to Draft PR only** (`100% SYN-*` synthetic data verification + GitHub Actions CI green + same-HEAD heterogeneous review before human review; **NO merge, NO remote deployment, NO push to `main`**)

---

## 1. Explicit Delta Table vs. Legacy GitHub Issue `#17` Body & `2026-11-30` Direction Comment (`#issuecomment-7299109751`)

| Dimension | Legacy GitHub Issue `#17` Body & `11/30` Comment (`#issuecomment-7299109751`) | `2026-12-09 13:52 CST` Owner-Approved S2 Specification (`msg_01M9CNSCESCSY907CYN2HPJZ5B` / `#issuecomment-7552653927`) |
|---|---|---|
| **Authorization Status** | `ownerDecision="directionApproved"`, `readyToBuild=false` (direction-only approval on `2026-11-30`, pre-S1 baseline) | **S2 isolated Draft PR build authorized** (`Q3` locked). Branched from `main@4ad0d2c21a88a4f71cd763a946e3c349258cedd7` up to Draft PR only; **no merge, no deployment, no `#6`/`#5`/`#20` code**. |
| **S1 `project_id` Workspace Guard** | Pre-S1 Issue `#17` body predated `PROJECT_SCOPE_REQUIRED` project-isolation contracts | **Mandatory S1 `project_id` Fail-Closed Enforcement**: All `/api/datasets/{dataset_id}/variables*` endpoints require explicit `project_id` (`HTTP 422 PROJECT_SCOPE_REQUIRED` when missing/blank; `HTTP 404` fail-closed when dataset is missing, unassigned `project_id IS NULL`, or belongs to another project). `DeletionCoordinator` cascades `DatasetVariable` rows cleanly on both dataset and project deletion. |
| **Q1 — Custom Missing Sentinel Codes (`missing_codes`)** | Legacy body mentioned missing rate profiling without locking whether sentinel strings/numbers (`999`, `-99`, `UNK`) are guessed or declared | **Locked Q1**: Default **ONLY** null / empty cells (`NaN / null / ""`) count as missing — **NEVER heuristically guess `999`, `-99`, or `UNK` automatically**. Researchers may explicitly declare per-column `missing_codes: list[str]` (e.g., `["UNK", "NA", "999"]`); once declared, exact string matches and exact finite numeric value matches (`999` / `999.0`, never `999.5`, `"1999"`, or booleans) count toward `sentinel_missing_count` / `missing_count`, exclude matched cells from quantiles/frequencies, and persist for downstream `#6` CONSORT missing-branch alignment. |
| **Q2 — Dual-End Individual `sample_values` Redaction** | Legacy body mentioned codebook export and `@` mention / tool sync without locking individual-row `sample_values` exposure boundaries | **Locked Q2**: **BOTH** `codebook.csv/.json` exported files **AND** LLM tool / `@` mention context (`icde_inspect_dataset`, `LLMService.build_context`, and `OpenCodeConfigBuilder`) **MUST strip individual-row `sample_values`** for `primary_key`/`identifier`, `text`, `date`, and **any column without explicitly declared bounded `value_labels`**. Exported files omit `sample_values`, raw unlabelled frequencies, and `identifier/text/date` extrema; LLM/MCP context sets `sample_values = []` and `sample_values_redacted = True` (only bounded coded keys from explicitly declared `value_labels` on `categorical`/`ordinal` columns may appear). |
| **Non-Anonymization Governance Disclaimer** | Implicit synthetic-only testing boundary | **Explicit Truthful Clinical Governance Disclaimer** in PRD, API/docs, and `VariablesCodebookView.tsx` footnote: objective summary counts, category frequencies, and empirical quantile extrema (`min/max` or small-cell counts) are **NOT** real-patient anonymization/de-identification guarantees; the system and verification remain strictly `100% SYN-*` synthetic data only. |

---

## 2. Researcher Problem Statement, Baseline Gap Analysis & Scope Boundaries

### 2.1 Clinical Researcher Pain Points Solved in S2
When uploading clinical study tables (e.g., a 20-subject Phase I oncology cohort `SYN_PHASE1_COHORT.csv` with `SUBJID, AGE, SEX, ECOG, CNSR, OS_MONTHS`), researchers face three concrete workflow blockers on `main@4ad0d2c2`:
1. **Small-Sample & Integer-Coded Categorical Columns Are Misclassified Without Override Controls**:
   - `FileParser.infer_data_type` (`backend/app/services/file_parser.py`) marks every numeric dtype column as `"numeric"`, misclassifying binary/graded clinical encodings such as `CNSR (0/1)` or `ECOG (0/1/2)` as continuous numbers.
   - `FileParser.infer_data_type` requires `unique_ratio < 0.1` for `"categorical"`, causing `SEX=['M','F']` in an `N=20` trial (`2/20 = 0.10`) to be misclassified as `"text"` with no UI override mechanism.
2. **No Variable Completeness or Empirical Distribution Profile**:
   - Workspace `TabBar.tsx` previously offered only `Content` (sample row preview) and `Metadata` (dataset lineage). Researchers could not inspect per-column missing counts/rates (including declared sentinel codes like `"UNK"`), 5-number empirical quantiles (`min / P25 / median / P75 / max`) for continuous variables, or category frequency bars for categorical/ordinal variables.
3. **No Clinical Codebook Overlay or Context Sync**:
   - Researchers could not attach Chinese clinical labels (e.g., `"总生存删失标志"`), measurement units (`"岁"`, `"月"`), closed-enum clinical roles (`primary_key`, `treatment_arm`, `baseline_covariate`, `endpoint`, `censoring`, `visit_time`, `general`), or coded value labels (`{"0": "死亡事件", "1": "删失"}`), nor round-trip reusable codebooks across study database locks (`CSV / JSON`) or sync them safely to `@` mentions and `icde_inspect_dataset`.

### 2.2 Explicit Non-Goals & Hard Prohibitions
- **Descriptive Statistics Only — Zero Hypothesis Testing or Imputation**: S2 computes deterministic non-null/missing counts, empirical 5-number quantiles, and category frequencies only. It **never** performs hypothesis tests ($p$-values), **never** imputes missing values, **never** drops outliers automatically, and **never** mutates `RAW` files on disk (`0o444` mode and SHA-256 remain 100% unchanged).
- **Not a Real-Patient Anonymization Guarantee**: Aggregate counts, small-cell frequencies, and empirical `min/max` extrema do not constitute real-patient de-identification; all testing and usage remain strictly `100% SYN-*` synthetic data.
- **No `#6`, `#5`, or `#20` Scope**: Natural-language inclusion/exclusion & CONSORT waterfalls (`#6`) and downstream statistical modeling remain out of scope for S2.

---

## 3. Functional & Engineering Specifications

### 3.1 `[用户可见功能]` (Researcher-Facing Capabilities: `F17-1 .. F17-3`)

1. **`F17-1` — Workspace `Variables (Codebook)` Tab & Deterministic Completeness / Distribution Profiles**:
   - `TabBar.tsx` and `Canvas.tsx` add the **`Variables`** (`临床变量字典`) tab alongside `Content` and `Metadata` whenever a dataset or tabular dataset file is active.
   - `VariablesCodebookView.tsx` renders a file selector (when a dataset contains multiple tabular files), real-time search box (matching column name, Chinese label, or clinical role), dataset/file summary header, and per-column completeness + distribution profiles:
     - **Completeness bar**: `missing_count / total_count (missing_rate%)` with tooltip breakdown (`null_missing_count` vs. `sentinel_missing_count`) and amber `unparseable_count` badge when a numeric-overridden column contains non-numeric non-missing cells.
     - **Numeric distribution**: compact empirical 5-number summary (`min / P25 / median / P75 / max`) computed strictly over finite parseable non-missing values (`None` when 0 valid values; never `NaN`/`Infinity`).
     - **Categorical / Ordinal distribution**: horizontal frequency bars mapping declared `value_labels` (e.g., `0: 死亡事件 (8, 40.0%)`, normalizing integer-like `0`/`0.0` keys cleanly to `"0"`), capped at top 20 categories with `other_count`.
     - **Identifier / Text / Date**: distinct count (`Unique: N`) only, without exposing raw free-text or subject ID lists.
   - Bottom clinical governance footnote explicitly states objective descriptive boundaries, `RAW 0o444` immutability, and the `SYN-*` non-anonymization notice.

2. **`F17-2` — Manual Type Override, Inline Clinical Codebook Editing & One-Click Reset**:
   - Researchers can edit per-column:
     - `label` (Chinese/clinical display label, e.g., `"总生存删失标志"`),
     - `effective_data_type` (`numeric | categorical | ordinal | date | text | identifier`),
     - `clinical_role` (`primary_key | treatment_arm | baseline_covariate | endpoint | censoring | visit_time | general`),
     - `unit` (e.g., `"岁"`, `"月"`),
     - `value_labels` (`code -> meaning` modal/popover editor),
     - `missing_codes` (explicit sentinel tag editor per **Q1**, e.g., `UNK`, `999`),
     - `description` (optional clinical derivation/CRF note).
   - Overridden types display an explicit **`已纠偏`** badge (`is_type_overridden = (effective_data_type != inferred_data_type)`) with a one-click reset control (`POST /api/datasets/{dataset_id}/variables/reset`) restoring `inferred_data_type`.
   - Assigning a single column `clinical_role = "primary_key"` deterministically reconciles `dataset.patient_id_column` across all tabular files of the dataset in canonical `CodebookService` file order (`_reconcile_dataset_patient_id_column` after `db.flush()` on every `PATCH`, `reset`, and `import`), setting `dataset.patient_id_column = None` only when zero tabular files in the dataset have an active `primary_key`.

3. **`F17-3` — Lossless `JSON / CSV` Codebook Import/Export & Q2-Redacted `@` / MCP Context Sync**:
   - One-click **Export JSON** (`format=json`) and **Export CSV** (`format=csv`) via `GET /api/datasets/{dataset_id}/variables/export`, and **Import Codebook (`.json` / `.csv`)** via `POST /api/datasets/{dataset_id}/variables/import`.
   - Lossless round-trip (`export -> import`) across both JSON and CSV preserves 100% of dictionary fields (`column_name`, `label`, `effective_data_type`, `clinical_role`, `unit`, `value_labels`, `missing_codes`, `description`), using a bijective spreadsheet-safe CSV cell codec (`_escape_csv_cell` / `_unescape_csv_cell`, CWE-1236) that neutralizes leading formula triggers (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, and leading-whitespace triggers) without corrupting leading apostrophes or multiline strings.
   - Saving or importing a codebook immediately updates `icde_inspect_dataset`, `LLMService.build_context` (`@` dataset/file mentions), and `OpenCodeConfigBuilder` (`AGENTS.md`) with Chinese labels, effective types, units, clinical roles, `value_labels`, `missing_codes`, and completeness metrics while strictly enforcing **Q2** `sample_values` stripping.

### 3.2 `[性能/服务工程]` (Overlay Persistence, Atomic Validation, Isolation & Q2 Redaction: `F17-4 .. F17-6`)

4. **`F17-4` — Relational `DatasetVariable` Overlay, S1 `project_id` Scope Guard, Cascade Deletion & `RAW 0o444` Immutability**:
   - SQLAlchemy `DatasetVariable` (`dataset_variables`) table with `UniqueConstraint("dataset_id", "file_id", "column_name", name="uq_dataset_file_column")`, indexed FKs to `datasets.id` and `dataset_files.id` (`ondelete="CASCADE"`), idempotently created in `init_db()` and explicitly purged in `DeletionCoordinator` for both single-dataset and project deletions.
   - All variable endpoints enforce S1 `project_id` scope (`HTTP 422 PROJECT_SCOPE_REQUIRED` when missing/blank; `HTTP 404` when dataset is missing, `project_id IS NULL`, or owned by another project; `HTTP 404` when `file_id` does not belong to `dataset_id`).
   - All profiling, updates, resets, imports, and exports wrap `RAW` datasets with `WorkspaceGuard.snapshot_raw_files` / `verify_raw_files_unchanged`, guaranteeing zero modification of `0o444` `RAW` files on disk.
   - Frontend `VariablesCodebookView` async loads, saves, resets, exports, and local `FileReader` imports are guarded by `ProjectEpochCoordinator` / `AbortController` + `(projectId, datasetId, fileId)` request epochs (canonicalizing default `fileId: undefined` loads to the backend's resolved `file_id` so default-selection JSON/CSV exports commit cleanly while mid-flight project, dataset, or file switches never leak stale state).

5. **`F17-5` — All-or-Nothing `HTTP 422` Atomic Validation, Single Primary Key Invariant & Dirty-Numeric Degradation**:
   - `PATCH /api/datasets/{dataset_id}/variables` and `POST /api/datasets/{dataset_id}/variables/import` validate the entire batch before committing a single row:
     - Empty payload or duplicate `column_name` in batch -> `HTTP 422` (`DUPLICATE_COLUMN_NAMES` / `EMPTY_VARIABLE_UPDATES`).
     - Any `column_name` absent from target file -> `HTTP 422` (`UNKNOWN_COLUMNS`, returning structured `unknown_columns: [...]`) with **zero partial writes**.
     - Invalid `effective_data_type` or `clinical_role` enum, empty `value_labels` keys, or blank/whitespace/non-string `missing_codes` -> `HTTP 422` with **zero partial writes**.
     - Resulting file schema having `>= 2` columns with `clinical_role == "primary_key"` -> `HTTP 422` (`MULTIPLE_PRIMARY_KEYS_NOT_SUPPORTED`) with **zero partial writes**.
   - Overriding a column containing unparseable text (e.g., `"PENDING"`) to `effective_data_type = "numeric"` never raises `HTTP 500`: non-missing cells failing `pd.to_numeric(..., errors="coerce")` increment `unparseable_count`, while exact empirical quantiles are computed over the valid finite numeric subset. Non-UTF8 or malformed CSV files/imports fail closed with structured `HTTP 422` (`INVALID_CSV_ENCODING` / `MALFORMED_TABULAR_FILE` / `INVALID_IMPORT_FORMAT`) with zero unhandled `500 UnicodeDecodeError`.

6. **`F17-6` — Locked Q1 Sentinel Matching, Locked Q2 Dual-End `sample_values` Stripping & `100% SYN-*` CI Regression Suite**:
   - **Q1 Sentinel Engine**: Default `missing_codes = []` counts strictly `pd.isna(v)` and `""` as `null_missing_count`. Declared `missing_codes` match exact strings and exact finite numbers (excluding booleans and partial/substring numbers like `999.5` or `1999`), recording `sentinel_missing_count`.
   - **Q2 Dual-End Redaction Engine**:
     - `export (json/csv)` outputs strictly dictionary fields + objective completeness counts (`total_count, non_null_count, missing_count, null_missing_count, sentinel_missing_count, missing_rate, unique_count`) — **never** `sample_values`, raw unlabelled cell frequencies, or `min/max` extrema.
     - `icde_inspect_dataset` and `@` mention context set `sample_values = []` and `sample_values_redacted = True` for every `primary_key`/`patient_id_column`, `identifier`, `text`, `date`, and every column without explicitly declared non-empty `value_labels` on a `categorical`/`ordinal` column (when `value_labels` is declared on `categorical`/`ordinal`, `sample_values` contains strictly bounded declared keys from `value_labels`, never unlabelled raw cell values).
   - Verified by `S2-POS-1`, `S2-POS-2`, `S2-NEG-1`, and `S2-NEG-2` (canary string/ID/date/number zero-occurrence scan across JSON export, CSV export, `icde_inspect_dataset`, and chat `@` mention context) plus frontend unit & race-guard tests.

---

## 4. Acceptance Criteria Summary

- [x] **AC-S2-1**: Formal PRD and Feature List committed under `docs/prd/` recording `2026-12-09 13:52 CST` Plannotator approval (`msg_01M9CATR9B33H6700JFJMW8ASE` / `msg_01M9CNSCESCSY907CYN2HPJZ5B`, `#issuecomment-7552653927`), baseline `main@4ad0d2c21a88a4f71cd763a946e3c349258cedd7`, and explicit delta vs. legacy Issue `#17`.
- [x] **AC-S2-2 (`S2-POS-1`)**: 20-subject synthetic `SYN_PHASE1_COHORT.csv` small-sample type override (`SEX`, `CNSR` -> `categorical`), Chinese labels, units, `primary_key` -> `dataset.patient_id_column` sync, Q1 explicit `missing_codes` (`"UNK"` + numeric `999` exact sentinel matching), exact 5-number quantiles & frequency bars, one-click reset, and `icde_inspect_dataset` + `@` mention sync pass.
- [x] **AC-S2-3 (`S2-POS-2`)**: Lossless `JSON` (`export -> import`) and `CSV` (`export -> import`) codebook round-trips into `SYN_PHASE1_COHORT_V2.csv` pass 100%.
- [x] **AC-S2-4 (`S2-NEG-1`)**: Unknown column `NON_EXISTENT_BIOMARKER` atomic `HTTP 422` rollback (0 partial writes), multi-`primary_key` `HTTP 422` rollback, missing `project_id` `HTTP 422 (PROJECT_SCOPE_REQUIRED)`, cross-project & `project_id IS NULL` `HTTP 404` fail-closed isolation, `"PENDING"` -> `numeric` `unparseable_count=1` degradation, `RAW 0o444` + SHA-256 invariance, and `DeletionCoordinator` cascade cleanup all pass.
- [x] **AC-S2-5 (`S2-NEG-2`)**: Canary subject ID `"SYN-CANARY-ID-9999"`, free text `"SYN_CANARY_NOTE_TEXT"`, date `"2026-11-19"`, and unlabelled numeric value `739182.45` appear **`0` times** across exported `codebook.json`, exported `codebook.csv`, `icde_inspect_dataset` output, and chat `@` dataset/file context.
- [x] **AC-S2-6**: Frontend `Variables` tab, `VariablesCodebookView`, epoch/AbortController stale-request & FileReader race tests, existing 187 backend tests + 11 frontend tests + `< 16ms` benchmark, `npm run lint`, `npm run build`, and `backend/uploads/` zero-residue gate all pass in GitHub Actions CI.
