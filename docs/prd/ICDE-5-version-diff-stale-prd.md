# PRD: PIS-F05 (`qitong/ICDE#5`) — 单列唯一主键锁库版本 Diff、多跳血缘 Stale 传播与一键 Re-derive（v1）

- **Tracking Issue**: [`qitong/ICDE#5`](https://github.com/qitong/ICDE/issues/5) (`PIS-F05`)
- **Branch & Baseline**: `feat/icde-5-version-diff-stale` branched cleanly from `origin/main` @ `5cef0501def2ed01f2c4eeb549ad8f0264d4c7f2`（已包含 PR #23 OpenCode 执行底座、PR #24 `#3` 项目空间隔离、PR #25 `#17` 临床变量字典、PR #27 `#22` 多跳合成血缘图、PR #26 `#20` 降级提示与合成演示及 PR #28 `SYN-*` 可信数据空间验收基线）
- **Strict Scope Boundary（v1 单列唯一主键边界）**:
  - **In Scope**: 单列唯一受试者主键（Single-Column Unique Subject Primary Key v1，如 `SUBJID`、`#17` 变量字典声明的 `primary_key` 或显式单列 `key_column`）向量化锁库版本对比（`< 1.0s @ 5,000 × 30`，`NaN` 等价零误报）、防御性 `HTTP 422` 诊断契约、同项目版本链环路防护、跨 `Dataset.source_dataset_id` 与 `DatasetLineage`（含 PR #27 多父汇聚边）的多跳 DAG BFS `is_stale` 自动传播、基于既有隔离 `ScriptExecutor` 子进程的一键 `Re-derive` 重算闭环，以及前端版本对比弹窗、黄色 `Stale` 徽标与一键重算交互。
  - **Out of Scope（显式排除）**: **复合主键（Composite Primary Key，如 `SUBJID+AESEQ`、`SUBJID,VISIT`）不属于 v1 范围**（请求复合主键时必须显式返回结构化 `HTTP 422 COMPOSITE_PRIMARY_KEY_UNSUPPORTED`，严禁静默截断取首列）；严禁触碰 `PIS-F06`（纳排/CONSORT）及其他待办卡；**100% `SYN-*` / `SYNTH_*` 合成数据验证**，不推 `main`、不合并、不部署远端环境。

---

## 1. 研究者临床痛点与 `main@5cef0501` 基线差距分析

在临床试验分期锁库（Database Lock，如 `SYNTH_ADSL_V1` 演进至数据清理修订版 `SYNTH_ADSL_V2`）工作流中，`main@5cef0501` 存在三项核心断层：

1. **旧版 `DiffCalculator` 存在逐行 `O(N^2)` 性能瓶颈、缺乏 `HTTP` 路由暴露且对异常主键无防御**：
   - 既有 `backend/app/services/diff_calculator.py` 使用 Python `for patient_id in patients_common` + `df[df[col].astype(str) == patient_id].iloc[0]` 双重循环，在 `5,000 × 30` 规模锁库表上耗时显著劣化，且在重复 `SUBJID`（纵向随访表）下会静默 `.iloc[0]` 丢行截断，在缺失主键列时直接抛出 `KeyError` 导致异常崩溃，亦未接入 `#17` 临床变量字典（`primary_key` 角色与中文变量标签）和分页单元格明细接口。
2. **新锁库版本接入后缺乏多跳 DAG 自动 `Stale` 失效传播**：
   - `Dataset` 模型虽预留了 `is_stale` 与 `stale_reason` 字段，且 PR #27 已支持多跳与双父汇聚血缘可视化，但在通过 `POST /api/datasets` 或 `PUT /api/datasets/{id}/relationship` 挂载新版本（如 `SYNTH_ADSL_V2` 关联为 `SYNTH_ADSL_V1` 的新版本）时，下游 1 跳（`SYNTH_FAS`）及 2+ 跳（`SYNTH_SUBGROUP`）派生表不会自动置为 `is_stale = True`，存在基于过期锁库表继续出具统计结论的科研风险。
3. **下游过期派生表缺乏安全、可追溯的一键 `Re-derive` 重算与前端版本核验闭环**：
   - 研究者在血缘面板看到上游出现新版本后，无法在界面一键查看版本间受试者增删改（`+added / -removed / ~modified`）与字段级 `old -> new` 变更明细，也无法直接基于原转换脚本（经 `ScriptExecutor` 隔离沙箱子进程）针对最新上游版本一键重算并清除 `Stale` 告警。

---

## 2. 功能与 Web Service／性能与工程验收规格（Taxonomy）

本规格严格遵循仓库既有分类体系，拆分为 **`类别：功能`**（研究者在前端可直接感知的业务能力 `F05-1 .. F05-3`）与 **`Web Service／性能与工程验收子项`**（向量化算法、防御性契约、多跳隔离、沙箱重算与 `RAW 0o444` 不变性保障 `F05-4 .. F05-6`）。

### 2.1 `类别：功能`（Researcher-Visible Product Capabilities：`F05-1 .. F05-3`）

#### `F05-1` — 版本对比弹窗视图（Compare Versions Modal / View）与字段级 `old -> new` 核验
- **触发入口**：在 `DatasetMetaPanel.tsx`（血缘详情侧栏）中，当当前选中数据集在同一 `project_id` 内存在版本链历史或同源版本节点（`parent_dataset_id`、子版本或 `version_of` 血缘边）时，展示醒目的 **「Compare Versions（版本对比）」** 按钮并列出同项目版本链节点供切换基准旧版本（Base / Old）与目标新版本（Target / New），同时支持可选单列主键名输入（默认自动解析）。
- **核心核验信息展示**：
  1. **受试者级 KPI 摘要卡**：清晰展示 `+Added`（新增受试者数）、`-Removed`（移除受试者数）、`~Modified`（发生字段值变更的共同受试者数）、`=Unchanged`（完全一致受试者数）及新旧总行数对比（`old_row_count -> new_row_count`）。
  2. **表结构（Schema）变更徽标**：展示新增列（`+Added Columns`）与移除列（`-Removed Columns`）徽标；若列在 `#17` 临床变量字典（`DatasetVariable`）中配置了中文临床标签（`label`），同步展示 `COLUMN (中文标签)`。
  3. **可搜索与按列筛选的单元格变更明细表（Cell-Level Diff Table）**：逐条展示 `SUBJID`（受试者主键）、变量名（含可选 `#17` 中文标签）、`Old Value -> New Value`（显式区分 `null / NaN` 与真实值），支持按受试者 ID / 列名实时检索、按变更列过滤及分页加载（当变更单元格超出单页 `limit` 时显式提示 `returned_cell_changes / total_cell_changes` 与分页切换）。
  4. **内联防御性错误诊断卡**：当后端返回 `HTTP 400/422`（如纵向表存在重复 `SUBJID`、缺失主键列、空主键值、或请求了 v1 不支持的复合主键 `SUBJID,AESEQ`）时，在弹窗内联展示可读结构化诊断说明（含重复键计数、候选辅助列名提示或共享可用列清单），绝不白屏或吞错。

#### `F05-2` — 全工作区黄色 `Stale` 过期警示徽标（Sidebar Tree + Lineage DAG + Meta Panel）
- 当上游数据集挂载新锁库版本（或上游中间派生表完成重算刷新而更下游尚未刷新）导致下游 `DERIVED` 数据集处于 `is_stale = True` 时：
  1. **左侧资产树（`FileTree.tsx`）**：在对应 `DERIVED` 数据集条目右侧显式渲染琥珀色/黄色 **`Stale`** 警示徽标，鼠标悬停 tooltip 展示 `stale_reason`。
  2. **多跳血缘依赖图（`LineageNode.tsx`）**：在过期节点卡片渲染醒目黄色虚线边框、告警图标与黄色 **`STALE`** 胶囊标签，`<title>` 悬浮提示完整展示 `stale_reason`。
  3. **右侧详情面板（`DatasetMetaPanel.tsx`）**：顶部展示黄色结构化过期告警卡（含具体 `stale_reason`，指明触发过期的上游数据集版本与跳数来源）。

#### `F05-3` — 一键 `Re-derive` 派生表安全重算与工作区状态同步
- 在 `DatasetMetaPanel.tsx` 中，针对绑定了可执行转换脚本（`type === 'DERIVED' && script_id`）的数据集提供 **「Re-derive（一键重算）」** 操作按钮（当 `is_stale === true` 时在黄色过期告警卡内突出显示）：
  - 支持重算前确认/加载禁用态（防止并发连点），调用 `POST /api/datasets/{id}/re-derive?project_id=...`（受 `ProjectEpochCoordinator` 课题纪元与 `AbortController` 保护，切换课题时自动丢弃旧响应）。
  - 重算成功后：自动刷新当前项目数据集列表、血缘连通图与项目全图（若当前处于全图模式），目标派生表 `is_stale` 恢复为 `false`、黄色 `Stale` 徽标消失、行数/列数与上游绑定版本实时更新；若该派生表仍有更下游派生子节点（如 2 跳 `SYNTH_SUBGROUP`），更下游节点继续保持/标记为 `Stale` 直至按拓扑顺序完成重算（或通过显式 `cascade_upstream=true` 级联刷新上游）。
  - 若派生表无关联脚本（如手工上传 `is_manual`）、多输入汇聚脚本或直接上游派生父表仍处于 `Stale` 未刷新态，内联展示清晰可执行的结构化错误提示。

---

### 2.2 `Web Service／性能与工程验收子项`（Vectorized Engine, Defensive Contracts, DAG BFS & Sandbox Safety：`F05-4 .. F05-6`）

#### `F05-4` — 向量化索引对齐版本 Diff 引擎、`NaN` 严格等价与 `< 1.0s`（`5,000 × 30`）性能契约
- **接口路由**：
  - `GET /api/datasets/{dataset_id}/diff`（支持查询参数 `project_id`、`base_dataset_id`、`key_column`、`limit`、`offset`、`column_filter`、`search`）
  - `POST /api/datasets/{dataset_id}/diff`（支持 JSON 请求体传入同构参数，兼容 `key_column` 字符串或列表校验）
- **单列主键确定性解析优先级**：
  1. 请求显式指定的单列 `key_column`（经复合主键拦截校验后）；
  2. `#17` 临床变量字典（`DatasetVariable.clinical_role == "primary_key"`，优先读取目标新版本主表配置，其次基准旧版本主表配置）；
  3. 数据集元数据 `dataset.patient_id_column`（优先目标版本，其次基准版本）；
  4. 默认列名 `"SUBJID"`（仅当新旧两张表均存在 `"SUBJID"` 列时回退生效）。
- **向量化索引对齐掩码算法（Index-Aligned DataFrame Mask Diff with NaN-Equivalence）**：
  - 彻底移除逐行 `.iloc[0]` Python 循环：校验主键非空且唯一后，以规范化主键构造 `pd.Index`，通过 C 层哈希 `.isin()` 与 `.reindex(common_ids)` 在 `O(N)` 时间内对齐共同受试者子表。
  - **严格 `NaN` 等价与混合类型安全比较**：
    - 双端均为缺失值（`na_old & na_new`，涵盖 `NaN / None / pd.NA / pd.NaT`）严格判定为 **未变更（`False`，`0` 误报）**；
    - 单端缺失（`na_old ^ na_new`，即 `NaN -> value` 或 `value -> NaN`）严格判定为 **已变更（`True`）**；
    - 双端非空（`~(na_old | na_new)`）时按列执行类型安全向量比较：数值列间（含 `int64` `10` 与因同列其他行引入 `NaN` 退化为 `float64` 的 `10.0`）按精确数值语义等价比较避免 `"10" != "10.0"` 假阳性；一端数值、一端 `object` 字符串（如某行新增 `"PENDING"` 导致整列退化为 `object`）对可解析有限数值按数值比较、不可解析文本判定变更；其余文本/日期/混合对象列安全向量比较且零 `TypeError`。
  - **稀疏坐标提取与内存有界分页**：通过 `np.nonzero(diff_matrix)` 直接定位变更坐标，仅对当前分页窗口 `[offset : offset + limit]`（默认 `limit=500`，上限 `5000`）序列化 `old_value` / `new_value`，返回 `total_cell_changes`、`returned_cell_changes`、`truncated`，杜绝大表全量变更撑爆响应内存。
- **性能硬指标**：`5,000 rows × 30 columns`（`150,000` 单元格，含双端 `NaN`、单端 `NaN` 与混合类型列）合成锁库表服务端 Diff 全流程耗时严格 **`< 1.0s`**。

#### `F05-5` — 单列唯一主键防御性 `HTTP 422` 契约、`#17` Q2 零泄露纪律与 `#3` `project_id` 严格隔离
- 所有校验异常统一返回结构化 `HTTP 422`（顶层与 `detail` 均包含机器可读 `code` 与可读 `message`，零 `500 KeyError / ValueError` 崩溃、零静默截断丢行）：
  1. **复合主键显式拒止（`COMPOSITE_PRIMARY_KEY_UNSUPPORTED`）**：传入多列列表（如 `["SUBJID", "AESEQ"]`）、重复查询参数 `?key_column=SUBJID&key_column=AESEQ`、逗号分隔串 `"SUBJID,AESEQ"` 或非单列字面量的 `"SUBJID+AESEQ"` 时，立即返回 `HTTP 422` 说明 v1 仅支持单列唯一主键、复合主键另行单列评审。
  2. **缺失主键列（`MISSING_PRIMARY_KEY_COLUMN`）**：任一版本缺少目标主键列时返回 `HTTP 422`，附带 `key_column`、`missing_in_old`、`missing_in_new` 及两表共享可用列名列表 `available_shared_columns`（仅列头名）。
  3. **空或空白主键值（`NULL_OR_BLANK_PRIMARY_KEY`）**：任一版本主键列含 `NaN / None / ""` 或纯空白字符串时返回 `HTTP 422`，附带 `old_null_or_blank_count`、`new_null_or_blank_count`、`old_row_count`、`new_row_count`。
  4. **重复主键值（`DUPLICATE_PRIMARY_KEY_VALUES`）与 `#17` Q2 零泄露纪律**：纵向多行随访/不良事件表出现重复 `SUBJID` 时返回 `HTTP 422`，附带 `duplicate_key_count`、`old_duplicate_key_count`、`new_duplicate_key_count`、`old_duplicate_row_count`、`new_duplicate_row_count`、`max_occurrences`、`old_row_count`、`new_row_count` 以及候选区分列头提示 `candidate_extra_columns`（**仅输出非主键列头名称，严禁在错误响应中倾倒任何自由文本列或个体单元格原始值**，100% 遵守 `#17` Q2 防泄露纪律）。
  5. **同版本自比与缺省基准防御（`MISSING_COMPARE_TARGET` / `IDENTICAL_DATASET_DIFF_INVALID`）**：缺少可解析对比基准或指定自身对比时返回结构化 `HTTP 422`。
  6. **`#3` 项目空间 Fail-Closed 隔离**：缺省/空白 `project_id` 返回 `HTTP 422 (PROJECT_SCOPE_REQUIRED)`；目标数据集不属于 `project_id` 返回 `HTTP 404`；跨项目 `base_dataset_id` 对比返回 `HTTP 422 (CROSS_PROJECT_DIFF_FORBIDDEN)`。

#### `F05-6` — 版本链环路拦截、多跳 DAG BFS `Stale` 传播、原子子进程 `Re-derive` 与 `RAW 0o444` 守卫
- **版本与派生关系环路防护（`HTTP 422`）**：
  - `POST /api/datasets`（带 `parent_dataset_id`）与 `PUT /api/datasets/{dataset_id}/relationship`（`version` / `derived` / `none`）同步维护 `Dataset` 外键列与 `DatasetLineage` 有向边，并严格拦截自环（`dataset_id == parent_dataset_id` / `source_dataset_id`）及任意多跳有向环（`VERSION_CYCLE_DETECTED` / `LINEAGE_CYCLE_DETECTED`，返回 `HTTP 422` 且零脏写）。
- **多跳有向无环图 BFS `Stale` 自动传播（`StalePropagationService`）**：
  - 当数据集 `V_new` 在同 `project_id` 内创建或关联为 `V_old` 的新版本（`V_old --VERSION_OF--> V_new`）时，收集同项目版本家族中被 `V_new` 取代的上游旧版本集合（`V_old` 及其上游历史版本祖先，排除 `V_new` 自身及其下游），以该集合作为种子沿同项目内所有 **`DERIVED_FROM` 边（同时覆盖 `Dataset.source_dataset_id` 与 PR #27 `DatasetLineage` 多父边）** 执行带 `visited` 防环集合的广度优先搜索（BFS）。
  - 所有可达下游 `DERIVED` 数据集（1 跳、2 跳……$K$ 跳）自动更新 `is_stale = True` 与确定性 `stale_reason`（包含新锁库版本名称/版本号、直接上游名称与跳数 `hop=1..K`）；**绝不修改任何 `RAW` 数据集的 `is_stale` 状态、磁盘权限（`0o444`/`0o555`）或文件 SHA-256**。
- **一键 `Re-derive` 原子重算接口（`POST /api/datasets/{dataset_id}/re-derive`）**：
  - 强制校验 `project_id`（`422 PROJECT_SCOPE_REQUIRED`；跨项目 `404` / `422 CROSS_PROJECT_REDERIVE_FORBIDDEN`）。
  - 校验目标必须为关联了有效同项目 `Script` 的 `DERIVED` 数据集：对 `RAW` 数据集、手工上传（`is_manual=True` 且无脚本）或缺失脚本的数据集返回结构化 `HTTP 422`（`REDERIVE_NON_DERIVED_DATASET` / `REDERIVE_SCRIPT_REQUIRED`）；对多输入双父汇聚派生表返回结构化 `HTTP 422`（`MULTI_INPUT_REDERIVE_UNSUPPORTED`），绝不静默丢列。
  - **上游版本解析与多跳顺序一致性**：
    - 支持可选显式指定同项目 `source_dataset_id`，或默认沿当前上游数据源的 `VERSION_OF` 演进链自动解析唯一最新叶子版本（若上游存在分叉双叶子版本且未显式指定 `source_dataset_id`，返回 `HTTP 422 AMBIGUOUS_UPSTREAM_VERSION` 拒绝盲猜）。
    - 若解析出的直接上游父表本身为 `is_stale == True` 的 `DERIVED` 表：默认（`cascade_upstream=False`）返回结构化 `HTTP 422 (UPSTREAM_DATASET_STALE)` 提示先重算上游父表；当显式传入 `cascade_upstream=True` 时，按拓扑顺序自顶向下依次通过 `ScriptExecutor` 重算上游过期 `DERIVED` 祖先再重算当前节点。
  - **既有 `ScriptExecutor` 隔离执行与暂存原子替换**：
    - 100% 复用既有 5 层隔离 `ScriptExecutor`（`_script_runner.py` 独立子进程 + AST 白名单 + `RLIMIT_NOFILE=(0,0)` + PEP 578 审计钩子 + 纯 JSON IPC，零 `eval`/`exec` 弱化）。
    - 先在临时暂存目录完成脚本执行与 CSV/Parquet 生成解析，并用 `WorkspaceGuard` 校验上游 `RAW` 文件 `0o444` 与 SHA-256 零变化；仅在执行完全成功后原子替换目标 `DERIVED` 数据集文件、同步更新 `source_dataset_id` 与 `DatasetLineage`（清理已被取代的旧版本 `DERIVED_FROM` 边避免产生幽灵双父边）、清除 `is_stale = False` (`stale_reason = None`)，并将该节点尚未刷新的更下游 `DERIVED` 子孙标记为 `is_stale = True`。若脚本执行失败，原派生表文件与数据库状态完整保留，`backend/uploads/` 零临时残留。

---

## 3. 100% `SYN-*` 验收标准汇总（Acceptance Criteria）

- [x] **AC-F05-1（文档先行）**：`docs/prd/ICDE-5-version-diff-stale-prd.md` 与 `docs/prd/ICDE-5-feature-list.md` 落盘，严格遵循 `类别：功能` vs `Web Service／性能与工程验收子项` 分类并明确单列唯一主键 v1 边界。
- [x] **AC-F05-2（全链路正向 E2E）**：`SYNTH_ADSL_V1 -> SYNTH_FAS (hop 1) -> SYNTH_SUBGROUP (hop 2)` 合成试验链路中，上传并关联 `SYNTH_ADSL_V2`（`+50` 新增受试者、`-5` 移除受试者、`~12` 修改 `AGE`/`ARM`、新增 `BIOMARKER` 列）后：
  1. Diff 接口精确检出 `+50 / -5 / ~12` 受试者变更、新增列 `BIOMARKER` 及全部单元格 `old -> new` 明细；
  2. `SYNTH_FAS`（hop 1）与 `SYNTH_SUBGROUP`（hop 2）以及双父汇聚派生表均自动置为 `is_stale = True` 且携带可读 `stale_reason`；
  3. 依次对 `SYNTH_FAS` 与 `SYNTH_SUBGROUP` 执行 `Re-derive` 后，派生表行数与内容准确刷新、`is_stale` 清除为 `False`，且所有 `RAW` 数据集 `0o444` 权限与 SHA-256 100% 未变。
- [x] **AC-F05-3（性能与 `NaN` 等价基准）**：`5,000 × 30` 含 `NaN` 与混合类型的合成锁库表 Diff 服务端耗时 **`< 1.0s`**；双端 `NaN` 单元格产生 **`0`** 误报，单端 `NaN -> value` 与 `value -> NaN` 100% 检出。
- [x] **AC-F05-4（防御性负向契约 `400/422/404`）**：重复 `SUBJID` 纵向表（含重复计数与 Q2 零原文泄露校验）、缺失主键列、空/空白主键值、复合主键请求（`SUBJID,AESEQ` / `SUBJID+AESEQ` / 多列数组）、跨项目 Diff/版本关联/Re-derive、自环与多跳版本环路、无脚本手工派生表 Re-derive 全部返回预期 `HTTP 404/422` 结构化诊断且零崩溃、零残留。
- [x] **AC-F05-5（前端质量与同 HEAD CI 双绿）**：`CompareVersionsModal`、黄色 `Stale` 徽标与一键 `Re-derive` 交互上线，`npm run lint`（0 错误）、`npm test`（`node --test` + `vitest`）、`npm run build`、全量 `pytest` 及 `backend/uploads/` 零残留门禁在本地与 Draft PR 同 HEAD GitHub Actions CI 全绿通过。
