# Feature List & Verification Matrix: PIS-F05 (`qitong/ICDE#5`)

## F05-R2 增量（`main@ee8a077`，2026-12-22）

| ID | 类别 | 交付与边界 | 实现文件 | 100% 合成验收 |
|---|---|---|---|---|
| **F05-R2-1** | 功能 | 原 Compare Versions 弹窗显式选择有序 2–3 列唯一复合键；单列默认与 `key_column` 输入保留；复合模式展示完整组合标识与原 Diff 计数、筛选、分页。 | `frontend/src/components/modals/CompareVersionsModal.tsx`, `frontend/src/services/api.ts`, `frontend/src/types/index.ts` | `frontend/tests/f05VersionDiffStale.test.tsx` 的 `SYN-DIFF-COMP-01` |
| **F05-R2-2** | Web Service / 工程验收 | GET/POST `key_columns` 仅接受显式有序 2–3 列；词法保真、无碰撞元组对齐；两侧缺列、空分量、重复完整组合均 422，跨项目拒止、RAW/数据库零写入。旧 `key_column` 单列契约与旧式表达式拒止保留。 | `backend/app/services/diff_calculator.py`, `backend/app/routers/datasets.py`, `backend/app/schemas/dataset.py` | `backend/tests/test_f05_r2_composite_diff.py` 的 `SYN-DIFF-COMP-01/02` |
| **F05-R2-3** | 跨卡回归 | 同一 `datasets.py` 入口保留单列 Diff 与 C27 受试者覆盖预览，保持其既有计数与防泄露行为。 | 上述文件 | `backend/tests/test_f05_version_diff_stale.py`, `backend/tests/test_c27_subject_coverage.py`, `frontend/tests/f05VersionDiffStale.test.tsx` |

以下 v1 表格保留原实施时的历史范围说明；R2 增量以本节为准。

---

- **PRD**: [docs/prd/ICDE-5-version-diff-stale-prd.md](./ICDE-5-version-diff-stale-prd.md)
- **Tracking Issue**: [`qitong/ICDE#5`](https://github.com/qitong/ICDE/issues/5) (`PIS-F05`)
- **Branch & Baseline**: `feat/icde-5-version-diff-stale` branched from `origin/main` @ `5cef0501def2ed01f2c4eeb549ad8f0264d4c7f2`
- **Scope Boundary**: **Single-Column Unique Subject Primary Key v1 ONLY**（复合主键如 `SUBJID+AESEQ` 显式排除并以 `HTTP 422 COMPOSITE_PRIMARY_KEY_UNSUPPORTED` 拒止；100% `SYN-*` / `SYNTH_*` 合成数据；仅提交至独立 worktree Draft PR `Refs #5`，不推 `main`、不合并、不部署）

---

## 1. 范围与基线演进对照表（`main@5cef0501` -> `PIS-F05 v1`）

| 维度 | `main@5cef0501` 既有状态 | `PIS-F05` (`qitong/ICDE#5`) v1 交付规格 |
|---|---|---|
| **主键范围** | `DiffCalculator` 硬编码默认 `SUBJID` 且未校验重复/缺失/空值/复合键，CSV 默认读取丢失前导零（`001 -> 1`） | **单列唯一主键 v1 + 词法无损保真**：按 `显式 key_column -> #17 primary_key -> dataset.patient_id_column -> 共享 SUBJID` 确定性解析并以 `dtype=str` 读取主键列（保留 `"001"` vs `"1"` 与 `" A "` vs `"A"`）；复合主键显式返回 `HTTP 422` |
| **Diff 执行引擎** | Python 双重循环逐行 `.iloc[0]`，无 HTTP 路由、无分页、重复键静默丢行 | **向量化主键索引对齐掩码比较**（`< 1.0s @ 5,000 × 30`，`NaN == NaN` 零误报，`int64 > 2^{53}` vs `float64` 精确比较，`±Infinity` 独立序列化为 `"+Infinity"/"-Infinity"`，服务端 `search`/`column`/`offset`/`limit` 分页）+ `GET/POST /api/datasets/{id}/diff` |
| **多跳 `Stale` 传播** | `is_stale` / `stale_reason` 字段存在但上传/关联新版本时未自动触发 | 同项目新版本创建/关联时自动执行防环 **多跳 DAG BFS**（覆盖 `source_dataset_id` 与 PR #27 `DatasetLineage` 多父边），精准标记全部 `1..K` 跳下游 `DERIVED` 表 |
| **一键 `Re-derive`** | 需手工新建派生表，原过期表无法一键刷新并更新上游版本绑定 | `POST /api/datasets/{id}/re-derive` 校验同版本链 `VERSION_OF` 上游约束（拦截无关表 `422 UNRELATED_REDERIVE_SOURCE_DATASET`），复用 5 层隔离 `ScriptExecutor` 子进程生成唯一修订文件并在 `db.commit()` 成功后清理旧文件（提交失败自动回滚且零残留） |
| **前端交互闭环** | `DatasetMetaPanel` 仅静态展示 `is_stale` 文本，无对比弹窗与重算按钮，`FileTree` 无 `Stale` 徽标 | `CompareVersionsModal`（KPI 摘要 + Schema 徽标 + 截断态自动服务端检索/按列过滤/翻页单元格变更表 + `±Infinity` 区分渲染 + `422` 诊断卡）+ 全工作区黄色 `Stale` 徽标 + 一键 `Re-derive` |

---

## 2. `类别：功能`（Researcher-Visible Product Features：`F05-1 .. F05-3`）

| ID | 类别 | 功能描述 | 涉及实现文件 | 自动化验收用例（`100% SYN-*`） |
|---|---|---|---|---|
| **F05-1** | `类别：功能` | **版本对比弹窗视图（Compare Versions Modal / View）**：在 `DatasetMetaPanel.tsx` 为存在同项目版本链/兄弟版本的数据集提供 `Compare Versions` 入口；弹窗支持切换基准旧版本与目标新版本、可选指定单列主键，展示 `+Added / -Removed / ~Modified / =Unchanged` 受试者 KPI 卡、`added_columns` / `removed_columns` 字段变更徽标（融合 `#17` 中文临床标签）、区分渲染 `null (NaN)` / `+Infinity` / `-Infinity` / `"" (empty)` 的 `old -> new` 单元格变更表；在 `truncated=true` 或分页筛选态下自动触发服务端 `search`、`column`、`offset` 查询并展示 `filtered_cell_changes / total_cell_changes`，在触发 `HTTP 400/422` 时内联展示结构化诊断提示。 | `frontend/src/types/index.ts`<br>`frontend/src/services/api.ts`<br>`frontend/src/utils/versionDiffStale.ts`<br>`frontend/src/components/modals/CompareVersionsModal.tsx`<br>`frontend/src/components/modals/index.ts`<br>`frontend/src/components/lineage/DatasetMetaPanel.tsx`<br>`frontend/src/components/lineage/LineageView.tsx` | `frontend/src/utils/__tests__/versionDiffStale.test.ts`<br>`frontend/tests/f05VersionDiffStale.test.tsx`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05EndToEndVersionDiffStaleRederive`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05CodexRound1Regressions` |
| **F05-2** | `类别：功能` | **全工作区黄色 `Stale` 徽标与过期原因透传**：下游 `DERIVED` 数据集处于 `is_stale = True` 时，在左侧资产树 `FileTree.tsx`、血缘依赖图节点 `LineageNode.tsx`（含后端血缘节点 `stale_reason` 透传）及右侧 `DatasetMetaPanel.tsx` 统一展示醒目黄色 `Stale` 徽标与具体 `stale_reason`（悬浮提示与详情卡片），与 `SYN-LINEAGE-DEMO`（PR #27）及 `SYN-ONCO-2026`（PR #26）完全兼容零回归。 | `frontend/src/components/sidebar/FileTree.tsx`<br>`frontend/src/components/lineage/LineageNode.tsx`<br>`frontend/src/components/lineage/LineageGraph.tsx`<br>`frontend/src/components/lineage/DatasetMetaPanel.tsx`<br>`frontend/src/utils/lineageLayout.ts`<br>`backend/app/services/lineage_graph_service.py` | `frontend/tests/f05VersionDiffStale.test.tsx`<br>`frontend/src/utils/__tests__/versionDiffStale.test.ts`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05EndToEndVersionDiffStaleRederive` |
| **F05-3** | `类别：功能` | **一键 `Re-derive` 按钮与纪元安全刷新闭环**：在 `DatasetMetaPanel.tsx` 为关联脚本的 `DERIVED` 数据集提供 `Re-derive` 按钮（含加载防连点态、可选级联上游刷新提示及成功/错误内联反馈），在 `ProjectEpochCoordinator` 课题纪元保护下调用 `POST /api/datasets/{id}/re-derive`，成功后自动刷新项目数据集列表与血缘图并清除黄色 `Stale` 徽标。 | `frontend/src/components/lineage/DatasetMetaPanel.tsx`<br>`frontend/src/components/lineage/LineageView.tsx`<br>`frontend/src/services/api.ts`<br>`frontend/src/utils/versionDiffStale.ts` | `frontend/tests/f05VersionDiffStale.test.tsx`<br>`frontend/src/utils/__tests__/versionDiffStale.test.ts`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05EndToEndVersionDiffStaleRederive` |

---

## 3. `Web Service／性能与工程验收子项`（Backend Engine, Contracts, Isolation & Safety：`F05-4 .. F05-6`）

| ID | 类别 | 服务契约、性能指标与安全护栏 | 涉及实现文件 | 自动化验收用例（`100% SYN-*`） |
|---|---|---|---|---|
| **F05-4** | `Web Service／性能与工程验收子项` | **向量化主键索引对齐 Diff 引擎、词法主键保真、`NaN`/`±Infinity`/`>2^53` 精确语义与 `< 1.0s` 性能基准**：<br>- 暴露 `GET /api/datasets/{dataset_id}/diff` 与 `POST /api/datasets/{dataset_id}/diff`。<br>- CSV/Excel 先读表头解析主键并以 `dtype=str` 保真读取（严格区分 `"001"` vs `"1"` 及 `" A "` vs `"A"`）。<br>- 基于 `pd.Index` 对齐与按列类型安全掩码比较，严格保证双端 `NaN/None` 零误报、单端 `NaN <-> value` 100% 检出、`int64/float64` 等值（`10 == 10.0`）零假阳性、`int64 > 2^{53}` vs `float64`（`9007199254740993` vs `9007199254740992.0`）精确检出零假阴性，以及 `±Infinity` 序列化为 `"+Infinity"/"-Infinity"`。<br>- 原生支持服务端 `search`、`column` / `column_filter`、`offset`、`limit` 稀疏坐标分页切片（`total_cell_changes`, `filtered_cell_changes`, `returned_cell_changes`, `truncated`）并融合 `#17` `DatasetVariable.label`。<br>- `5,000 rows × 30 columns` 合成锁库表服务端 Diff 耗时严格 **`< 1.0s`**。 | `backend/app/services/file_parser.py`<br>`backend/app/services/diff_calculator.py`<br>`backend/app/schemas/dataset.py`<br>`backend/app/routers/datasets.py` | `backend/tests/test_f05_version_diff_stale.py::TestF05PerformanceAndNanEquivalence`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05CodexRound1Regressions` |
| **F05-5** | `Web Service／性能与工程验收子项` | **单列唯一主键防御性 `HTTP 422` 契约、`#17` Q2 防泄露、`#3` `project_id` 结构化隔离与 `TrialAuthMiddleware` 鉴权对齐**：<br>- 复合主键请求（`SUBJID,AESEQ`、`SUBJID+AESEQ`、多列数组）-> `HTTP 422 (COMPOSITE_PRIMARY_KEY_UNSUPPORTED)`。<br>- 缺失主键列 -> `HTTP 422 (MISSING_PRIMARY_KEY_COLUMN)`（返回缺失侧与共享列名列表，零 `KeyError` 500）。<br>- 空或纯空白主键值 -> `HTTP 422 (NULL_OR_BLANK_PRIMARY_KEY)`。<br>- 重复主键值（纵向随访表）-> `HTTP 422 (DUPLICATE_PRIMARY_KEY_VALUES)`（返回重复键计数、行数与候选列头名提示，**严禁泄露自由文本或个体单元格原文**，零静默丢行）。<br>- 缺省 `project_id` -> 结构化 `HTTP 422 (PROJECT_SCOPE_REQUIRED)`；跨项目 Diff / Re-derive -> 结构化 `HTTP 404 (CROSS_PROJECT_DATASET_ACCESS_DENIED)` / `HTTP 422 (CROSS_PROJECT_DIFF_FORBIDDEN / CROSS_PROJECT_REDERIVE_FORBIDDEN)`；`ICDE_TRIAL_MODE=1` 未授权请求返回 `HTTP 401`。 | `backend/app/services/diff_calculator.py`<br>`backend/app/services/stale_propagation.py`<br>`backend/app/routers/datasets.py`<br>`backend/app/schemas/dataset.py` | `backend/tests/test_f05_version_diff_stale.py::TestF05NegativeDefensiveContracts`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05CodexRound1Regressions` |
| **F05-6** | `Web Service／性能与工程验收子项` | **版本环路拦截、多跳 DAG BFS `Stale` 传播、版本链约束与跨磁盘/DB 事务原子 `Re-derive` 及 `RAW 0o444` 不变性**：<br>- `POST /api/datasets` 与 `PUT /api/datasets/{id}/relationship` 同步 `DatasetLineage` 并拦截自环与多跳有向环（`HTTP 422 VERSION_CYCLE_DETECTED / LINEAGE_CYCLE_DETECTED`）。<br>- 新版本挂载（及上传文件后）执行同 `project_id` 防环多跳 DAG BFS（覆盖 `source_dataset_id` 与 `DatasetLineage` 多父边），自动将 `1..K` 跳下游 `DERIVED` 表置为 `is_stale=True` 并写入确定性 `stale_reason`。<br>- `POST /api/datasets/{id}/re-derive` 校验 `DERIVED` + 关联脚本（缺失脚本返 `422 REDERIVE_SCRIPT_REQUIRED`，显式传入非当前上游 `VERSION_OF` 版本链的数据集返 `422 UNRELATED_REDERIVE_SOURCE_DATASET`，直接上游过期默认返 `422 UPSTREAM_DATASET_STALE` 且支持 `cascade_upstream=true`，多父汇聚返 `422 MULTI_INPUT_REDERIVE_UNSUPPORTED`），经既有 `ScriptExecutor` 子进程生成唯一修订文件 `{dataset_id}_r{rev}.csv/.parquet`、更新 `DatasetFile.file_path` 并在 `db.commit()` 成功后才删除旧文件（`db.commit()` 失败时回滚并删除新修订文件，原文件字节与 `is_stale=True` 100% 完好），并通过 `WorkspaceGuard` 严格守护 `RAW 0o444` 权限、SHA-256 不变性与 `backend/uploads/` 零残留。 | `backend/app/services/stale_propagation.py`<br>`backend/app/routers/datasets.py`<br>`backend/app/schemas/dataset.py`<br>`backend/app/services/lineage_graph_service.py` | `backend/tests/test_f05_version_diff_stale.py::TestF05EndToEndVersionDiffStaleRederive`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05NegativeDefensiveContracts`<br>`backend/tests/test_f05_version_diff_stale.py::TestF05CodexRound1Regressions` |
