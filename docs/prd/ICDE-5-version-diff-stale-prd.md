# PRD: PIS-F05 (`qitong/ICDE#5`) — 单列唯一主键锁库版本 Diff、多跳血缘 Stale 传播与一键 Re-derive（v1）

## F05-R2 增量：显式有序 2–3 列唯一复合键（2026-12-22）

- **授权与基线**：启曈 2026-12-22 10:39 CST 在 Plannotator `msg_01MADSWC9K34ZZXQ5S39WEE0CY` 批准本增量；仅在 `qitong/ICDE#5` 施工。基线为 `origin/main@ee8a07771382a37167937fc39737e599516c2926`，包含 C27 合入；CI `51010099735` 后端、前端均通过。以下为 v1 文档的增量规格，原 v1 范围记录保留为历史。
- **研究者操作**：沿用 Compare Versions 弹窗与 GET/POST `/api/datasets/{dataset_id}/diff`。默认单列模式照旧自动解析或填 `key_column`；切换复合键模式后按顺序填写前两列，可选第三列，点击 Compare 才请求。未显式选择时绝不根据重复值猜测配对。
- **接口与显示**：复合键仅用重复 GET 参数 `key_columns=SUBJID&key_columns=VISIT[&key_columns=AESEQ]` 或 POST JSON `key_columns: ["SUBJID", "VISIT", ...]`；必须是有序、互异、非空的 2–3 列。`key_column` 保持原单列接口语义，既有单元素 `key_columns` 别名亦保留；旧式 `key_column=SUBJID,AESEQ` 或 `key_column` 数组继续 422。响应保留全部既有单列字段；复合请求增加有序 `key_columns`，`key_column` 显示列名组合，`subject_id` / 增删改 ID 使用紧凑 JSON 字符串数组表示复合元组，避免分隔符碰撞和前导零损失。KPI 计数在复合模式指唯一行键数，单元格比对排除全部键列。
- **拒止与保全**：任一侧缺少任一键列返回 `422 MISSING_PRIMARY_KEY_COLUMN`（含两侧缺失列名）；任一键分量缺失、空或纯空白返回 `422 NULL_OR_BLANK_PRIMARY_KEY`；任一侧重复完整组合返回 `422 DUPLICATE_PRIMARY_KEY_VALUES`。错误仅返回列名与计数，不返回个体值或自由文本；跨项目沿用 `CROSS_PROJECT_DIFF_FORBIDDEN` / `CROSS_PROJECT_DATASET_ACCESS_DENIED`；只读 Diff 保持 RAW `0o444`、SHA-256 与数据库不变。
- **验收**：`SYN-DIFF-COMP-01` 对双列和三列记录乱序、增删与变值作精确配对，并与原单列 Diff、C27 `subject-coverage/preview` 同入口联合回归；`SYN-DIFF-COMP-02` 覆盖缺列、空分量、重复组合、非法列序列、跨项目拒止及 RAW/数据库保全。仅 100% `SYN-*` 合成数据，Draft PR 待异 Agent 只读复核，不合并、不部署。`F07-R2` 不在本卡范围。

---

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
  3. **可搜索与按列筛选的单元格变更明细表（Cell-Level Diff Table）**：逐条展示 `SUBJID`（受试者主键）、变量名（含可选 `#17` 中文标签）、`Old Value -> New Value`（显式区分 `null / NaN`、`"+Infinity" / "-Infinity"` 与空字符串 `""` 及真实值），支持按受试者 ID / 列名 / 中文标签 / 单元格值实时检索、按变更列过滤及分页加载。当变更单元格超出单页 `limit`（`truncated === true` 或处于服务端筛选分页态）时，搜索输入（含防抖与回车即时查询）、列筛选与翻页自动向后端发起带 `search`、`column`、`offset`、`limit` 的服务端查询，消除仅过滤首页数据的盲区，并在底栏精确展示 `filtered_cell_changes`（匹配数）与 `total_cell_changes`（总变更数）。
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

#### `F05-4` — 向量化索引对齐版本 Diff 引擎、词法主键无损保留、`NaN`/`±Infinity`/`>2^53` 精确语义与 `< 1.0s`（`5,000 × 30`）性能契约
- **接口路由**：
  - `GET /api/datasets/{dataset_id}/diff`（支持查询参数 `project_id`、`base_dataset_id`、`key_column`、`limit`、`offset`、`column` / `column_filter`、`search`）
  - `POST /api/datasets/{dataset_id}/diff`（支持 JSON 请求体传入同构参数，兼容 `key_column` 字符串或列表校验）
- **单列主键确定性解析优先级与词法字符串无损读取（Lexical PK Preservation）**：
  1. 请求显式指定的单列 `key_column`（经复合主键拦截校验后）；
  2. `#17` 临床变量字典（`DatasetVariable.clinical_role == "primary_key"`，优先读取目标新版本主表配置，其次基准旧版本主表配置）；
  3. 数据集元数据 `dataset.patient_id_column`（优先目标版本，其次基准版本）；
  4. 默认列名 `"SUBJID"`（仅当新旧两张表均存在 `"SUBJID"` 列时回退生效）。
  - **CSV / Excel 词法主键保真与仅空单元格缺失策略（Empty-Cell-Only Missing Policy，对齐 `#17`）**：先通过 `FileParser.read_header_columns` 读取表头解析候选主键列，再经 `FileParser.read_file_for_diff(..., string_columns=[resolved_pk])` 以 `keep_default_na=False, na_values=[""]` 读取 CSV/Excel（`.csv` / `.xlsx` / `.xls`）：仅将真正空单元格（CSV `""`、Excel 空单元格 `None` / `""`）视为缺失值 `NaN`（JSON `null`），100% 保留字面非空字符串（如 `"NA"`、`"UNK"`、`"N/A"`、`"null"` 在数据列或 `SUBJID` 主键列中均作为真实字符串保留，因此 `"NA" -> ""` 精确识别为 `1` 处 `"NA" -> null` 单元格变更，且 `SUBJID="NA"` 作为合法词法主键通过校验），同时 100% 保留前导零（如 `"001"` vs `"1"` 严格判定为 `1 added ("1"), 1 removed ("001"), 0 unchanged`；`"00101"` 保持 `"00101"`）及非空首尾空格差异（`" A "` 与 `"A"` 不静默折叠合并），并将真正空单元格或纯空白字符串主键（`""`、`"   "`）拦截为 `HTTP 422 NULL_OR_BLANK_PRIMARY_KEY`。
- **向量化索引对齐掩码算法（Index-Aligned DataFrame Mask Diff with NaN-Equivalence）**：
  - 彻底移除逐行 `.iloc[0]` Python 循环：校验主键非空且唯一后，以无损词法字符串主键构造 `pd.Index`，通过 C 层哈希 `.isin()` 与 `.reindex(common_ids)` 在 `O(N)` 时间内对齐共同受试者子表。
  - **严格 `NaN` 等价、`> 2^{53}` 大整数精确比较、`±Infinity` 显式区分与混合类型安全比较**：
    - 双端均为缺失值（`na_old & na_new`，涵盖 `NaN / None / pd.NA / pd.NaT`）严格判定为 **未变更（`False`，`0` 误报）**，JSON 序列化为 `null`；
    - 单端缺失（`na_old ^ na_new`，即 `NaN -> value` 或 `value -> NaN`）严格判定为 **已变更（`True`）**；
    - **`±Infinity` 语义与 JSON 安全序列化**：`+inf == +inf` 与 `-inf == -inf` 判定为未变更；`+inf` vs `-inf` 及 `±inf` vs `NaN` 严格判定为已变更；JSON 响应中分别序列化为字符串 `"+Infinity"` 与 `"-Infinity"`（绝不与 `null / NaN` 混淆），前端 `formatDiffCellValue` 独立渲染为 `+Infinity` / `-Infinity`；
    - **双端非空数值与 `int64 > 2^{53}` 精确语义**：常规范围（`|val| <= 2^{53}`）走 NumPy `float64` 向量化快速路径（确保 `10 == 10.0` 零假阳性）；当 `int64` 与 `float64`（或 `object` 混合数值列）存在超过 IEEE-754 双精度精确整数上限（`|val| > 2^{53}`，如 `9007199254740993` vs `9007199254740992.0`）时，自动回退至 Python `int != float` / `Decimal` 精确比较，严格消除大整数精度丢失导致的假阴性；
    - 一端数值、一端 `object` 字符串对可解析数值按 `Decimal` 精确比较、不可解析文本判定变更；布尔与数值严格区分（防止 `True == 1` 陷阱）。
  - **服务端过滤与稀疏坐标内存有界分页**：通过 `np.nonzero(diff_matrix)` 定位全部变更坐标，服务端原生支持按 `column`（或 `column_filter`）精确列过滤与按 `search`（匹配 `subject_id`、列名、`#17` 中文标签、序列化 `old_value`/`new_value`）全文检索，再对过滤后坐标切片 `[offset : offset + limit]`（默认 `limit=500`，上限 `5000`），返回 `total_cell_changes`、`filtered_cell_changes`、`returned_cell_changes`、`offset`、`limit`、`truncated`。
- **性能硬指标**：`5,000 rows × 30 columns`（`150,000` 单元格，含双端 `NaN`、单端 `NaN` 与混合类型列）合成锁库表服务端 Diff 全流程耗时严格 **`< 1.0s`**。

#### `F05-5` — 单列唯一主键防御性 `HTTP 422` 契约、`#17` Q2 零泄露纪律与 `#3` `project_id` 严格隔离
- 所有校验异常统一返回结构化 `HTTP 422`（顶层与 `detail` 均包含机器可读 `code` 与可读 `message`，零 `500 KeyError / ValueError` 崩溃、零静默截断丢行）：
  1. **复合主键显式拒止（`COMPOSITE_PRIMARY_KEY_UNSUPPORTED`）**：传入多列列表（如 `["SUBJID", "AESEQ"]`）、重复查询参数 `?key_column=SUBJID&key_column=AESEQ`、逗号分隔串 `"SUBJID,AESEQ"` 或非单列字面量的 `"SUBJID+AESEQ"` 时，立即返回 `HTTP 422` 说明 v1 仅支持单列唯一主键、复合主键另行单列评审。
  2. **缺失主键列（`MISSING_PRIMARY_KEY_COLUMN`）**：任一版本缺少目标主键列时返回 `HTTP 422`，附带 `key_column`、`missing_in_old`、`missing_in_new` 及两表共享可用列名列表 `available_shared_columns`（仅列头名）。
  3. **空或空白主键值（`NULL_OR_BLANK_PRIMARY_KEY`）**：任一版本主键列含 `NaN / None / ""` 或纯空白字符串时返回 `HTTP 422`，附带 `old_null_or_blank_count`、`new_null_or_blank_count`、`old_row_count`、`new_row_count`。
  4. **重复主键值（`DUPLICATE_PRIMARY_KEY_VALUES`）与 `#17` Q2 零泄露纪律**：纵向多行随访/不良事件表出现重复 `SUBJID` 时返回 `HTTP 422`，附带 `duplicate_key_count`、`old_duplicate_key_count`、`new_duplicate_key_count`、`old_duplicate_row_count`、`new_duplicate_row_count`、`max_occurrences`、`old_row_count`、`new_row_count` 以及候选区分列头提示 `candidate_extra_columns`（**仅输出非主键列头名称，严禁在错误响应中倾倒任何自由文本列或个体单元格原始值**，100% 遵守 `#17` Q2 防泄露纪律）。
  5. **同版本自比与缺省基准防御（`MISSING_COMPARE_TARGET` / `IDENTICAL_DATASET_DIFF_INVALID`）**：缺少可解析对比基准或指定自身对比时返回结构化 `HTTP 422`。
  6. **`#3` 项目空间 Fail-Closed 隔离与 `ICDE_TRIAL_MODE` 鉴权对齐**：`/diff` 与 `/re-derive` 所有范围与资源错误统一返回结构化 `{code, message, detail}` JSON 载荷：缺省/空白 `project_id` 返回 `HTTP 422 (PROJECT_SCOPE_REQUIRED)`；不存在的数据集返回 `HTTP 404 (DATASET_NOT_FOUND)`；缺少可解析表格文件返回 `HTTP 404 (TABULAR_FILE_NOT_FOUND)`；目标数据集不属于 `project_id` 在 `/diff` 返回 `HTTP 404 (CROSS_PROJECT_DATASET_ACCESS_DENIED)`、在 `/re-derive` 返回 `HTTP 422 (CROSS_PROJECT_REDERIVE_FORBIDDEN)`；跨项目 `base_dataset_id` 或 query/body `project_id` 冲突返回 `HTTP 422 (CROSS_PROJECT_DIFF_FORBIDDEN / CROSS_PROJECT_REDERIVE_FORBIDDEN)`。同时在 `ICDE_TRIAL_MODE=1` 下受全局 `TrialAuthMiddleware` 强制保护，未携带有效凭据请求 `/diff` 与 `/re-derive` 均返回 `HTTP 401`。

#### `F05-6` — 版本链环路拦截、多跳 DAG BFS `Stale` 传播、原子子进程 `Re-derive` 与 `RAW 0o444` 守卫
- **版本与派生关系环路防护（`HTTP 422`）**：
  - `POST /api/datasets`（带 `parent_dataset_id`）与 `PUT /api/datasets/{dataset_id}/relationship`（`version` / `derived` / `none`）同步维护 `Dataset` 外键列与 `DatasetLineage` 有向边，并严格拦截自环（`dataset_id == parent_dataset_id` / `source_dataset_id`）及任意多跳有向环（`VERSION_CYCLE_DETECTED` / `LINEAGE_CYCLE_DETECTED`，返回 `HTTP 422` 且零脏写）。
- **多跳有向无环图 BFS `Stale` 自动传播（`StalePropagationService`）**：
  - 当数据集 `V_new` 在同 `project_id` 内创建或关联为 `V_old` 的新版本（`V_old --VERSION_OF--> V_new`）时，仅沿 `VERSION_OF` 父边**严格向上回溯**收集同项目版本链中被 `V_new` 取代的 `V_old` 及其上游历史版本祖先集合（排除 `V_new` 自身及其下游，且**绝不向下遍历污染平级无关兄弟版本分支**：例如在 `V1 -> V2A`、`V1 -> V2B` 分叉版本树中挂载 `V2A -> V3A` 时，仅 `V2A` 与 `V1` 的下游派生表置为 `is_stale = True`，兄弟分支 `V2B` 的下游派生表保持 `is_stale = False`），以该集合作为种子沿同项目内所有 **`DERIVED_FROM` 边（同时覆盖 `Dataset.source_dataset_id` 与 PR #27 `DatasetLineage` 多父边）** 执行带 `visited` 防环集合的广度优先搜索（BFS）。
  - 所有可达下游 `DERIVED` 数据集（1 跳、2 跳……$K$ 跳）自动更新 `is_stale = True` 与确定性 `stale_reason`（包含新锁库版本名称/版本号、直接上游名称与跳数 `hop=1..K`）；**绝不修改任何 `RAW` 数据集的 `is_stale` 状态、磁盘权限（`0o444`/`0o555`）或文件 SHA-256**。
- **一键 `Re-derive` 原子重算接口（`POST /api/datasets/{dataset_id}/re-derive`）**：
  - 强制校验 `project_id`（`422 PROJECT_SCOPE_REQUIRED`；跨项目 `404` / `422 CROSS_PROJECT_REDERIVE_FORBIDDEN`）。
  - 校验目标必须为关联了有效同项目 `Script` 的 `DERIVED` 数据集：对 `RAW` 数据集、手工上传（`is_manual=True` 且无脚本）或缺失脚本的数据集返回结构化 `HTTP 422`（`REDERIVE_NON_DERIVED_DATASET` / `REDERIVE_SCRIPT_REQUIRED`）；对多输入双父汇聚派生表返回结构化 `HTTP 422`（`MULTI_INPUT_REDERIVE_UNSUPPORTED`），绝不静默丢列。
  - **上游版本链边界约束与多跳顺序一致性**：
    - 默认从当前派生表的直接上游数据源 `source_dataset_id` 出发，沿正向 `VERSION_OF` 后代演进边解析最新分支末端（Branch Tip / Leaf）：当当前上游沿自身后代路径存在**唯一确定**的最新版本末端时自动解析重算（例如 `V1` 分叉为 `V2A` 与 `V2B` 且 `V2A -> V3A` 时，源自 `V2A` 的 `DERIVED_2A` 沿 `V2A -> V3A` 唯一线性后代路径无歧义自动解析至 `V3A`，不受兄弟分支 `V2B` 干扰）；当从当前上游出发存在**多个不同**的最新分叉版本末端且未显式指定 `source_dataset_id` 时（例如直接源自 `V1` 的 `DERIVED_1` 面对 `V3A` 与 `V2B` 双末端），严格 Fail-Closed 返回结构化 `HTTP 422 (AMBIGUOUS_UPSTREAM_VERSION)` 要求显式指定 `source_dataset_id`，绝不任意盲选兄弟分支末端。
    - 当请求显式指定 `source_dataset_id` 时，严格校验该数据集不仅属于同一 `project_id`，且**必须位于当前直接上游数据源的连通 `VERSION_OF` 版本家族链内**；若传入同项目但不相关的其他数据表（如试图将源自 `SYNTH_ADSL_V1` 的 `SYNTH_FAS` 重绑至无关的 `SYNTH_AE`），立即返回结构化 `HTTP 422 (UNRELATED_REDERIVE_SOURCE_DATASET)` 拒绝越界重绑。
    - 若解析出的直接上游父表本身为 `is_stale == True` 的 `DERIVED` 表：默认（`cascade_upstream=False`）返回结构化 `HTTP 422 (UPSTREAM_DATASET_STALE)` 提示先重算上游父表；当显式传入 `cascade_upstream=True` 时，按拓扑顺序自顶向下依次通过 `ScriptExecutor` 重算上游过期 `DERIVED` 祖先再重算当前节点。
  - **既有 `ScriptExecutor` 隔离执行与跨磁盘/数据库事务的原子指针切换（Atomic Revision Pointer Swap）**：
    - 100% 复用既有 5 层隔离 `ScriptExecutor`（`_script_runner.py` 独立子进程 + AST 白名单 + `RLIMIT_NOFILE=(0,0)` + PEP 578 审计钩子 + 纯 JSON IPC，零 `eval`/`exec` 弱化）。
    - **严格跨文件系统与 `db.commit()` 原子性**：先在临时暂存目录执行脚本并通过 `WorkspaceGuard` 校验上游 `RAW` 文件 `0o444` 与 SHA-256 零变化；随后在目标 `DERIVED` 目录写入带唯一修订令牌的新文件名（`{dataset_id}_r{rev_token}.csv` 与 `.parquet`，**在 `db.commit()` 成功前绝不原地覆盖旧派生文件**），在 SQLAlchemy 会话中更新 `DatasetFile.file_path`、`source_dataset_id`、`DatasetLineage` 及 `is_stale = False` (`stale_reason = None`)（同时标记更下游未刷新 `DERIVED` 子孙为 `is_stale = True`），执行 `db.commit()`；**仅当 `db.commit()` 成功后**才清理已被取代的旧版 `.csv`/`.parquet` 文件。若在 `db.commit()` 之前或提交过程中发生任何异常，立即执行 `db.rollback()` 并仅删除本次新建的修订文件，100% 保留原有线上派生文件字节与数据库 `is_stale=True` 元数据且零孤儿文件残留。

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
