# PRD: `PIS-F22` (`qitong/ICDE#22`) — 数据血缘写路径、增量 DAG 可达性 DFS 环路 `422` 拦截、一键解除/重设上游绑定与跨模块跳转闭环

- **Tracking Issue**: [`qitong/ICDE#22`](https://github.com/qitong/ICDE/issues/22) (`PIS-F22`)
- **Deduplicated Scope Reference**: [`qitong/ICDE#22#issuecomment-7688097958`](https://github.com/qitong/ICDE/issues/22#issuecomment-7688097958) (`3.5–5.5h`, 扣除已合入 `PR #27` 只读多跳血缘图与 `SYN-LINEAGE-DEMO` 播种能力后的剩余写路径与交互导航闭环)
- **Feature List**: [docs/prd/ICDE-22-feature-list.md](./ICDE-22-feature-list.md)
- **Prior PR #27 Sub-Scope Doc**: [docs/prd/f22-synthetic-lineage-demo.md](./f22-synthetic-lineage-demo.md)
- **Branch & Delivery Gate**: `feat/icde-22-lineage-write-path`（基于最新 `origin/main` 独立隔离 worktree；仅提交 **Draft PR** 并等待同 HEAD Backend + Frontend CI 双绿；不转 Ready、不合并、不部署）

---

## 1. 范围去重与既有合入特性（`PR #27`, `#5`, `#6`, `#14`, `#18`）的正交协同

### 1.1 与 `PR #27`（`main@59c9ec68` 已交付子范围）的严格去重边界

| 能力维度 | `PR #27` 已交付基线（零回归保留） | 本次 `PIS-F22` 写路径与导航闭环交付范围（In Scope） | 严禁越界红线（Out of Scope / Hard Red Lines） |
|---|---|---|---|
| **合成血缘 Demo 与只读多跳图** | `SYN-LINEAGE-DEMO`（6 个 `100% SYN-*` 表 + 3 个转换脚本 + 5 条有向血缘边）、`synthetic_lineage_demo_seeder.py`、`POST /api/projects/seed-lineage-demo`、`LineageGraph.tsx` 分层 DAG 只读渲染 | 在保留全部只读图布局、缩放及 `[SYNTHETIC DEMO]` 权威校验徽标的前提下，补齐上游节点聚焦跳转与视口居中定位；对经清单校验通过的官方 `SYN-LINEAGE-DEMO` 基线项目实施写路径只读保护（`PUT /api/datasets/{id}/relationship` Fail-Closed 返回 `HTTP 409 DEMO_PROJECT_READ_ONLY` 并在前端面板展示只读提示，保证重复点击播种始终 `200 already_seeded`） | 严禁破坏 `SYN-LINEAGE-DEMO` 清单完整性校验与幂等播种语义；严禁引入任何真实患者数据（100% `SYN-*` / `SYNTH_*`） |
| **血缘写路径与环路防护** | `PR #27` 明确未触碰写路径改造 | `PUT /api/datasets/{dataset_id}/relationship` 增量有向图可达性 DFS/BFS 环路拦截（`HTTP 422` 返回 `LINEAGE_CYCLE_DETECTED`、有序 `cycle_path` 与可读 `cycle_display`）、`#3` 跨项目数据集/脚本绑定拦截、`relationship_type="none"` 一键解绑、以及 `version` / `derived`（支持可选 `script_id`）手动重绑 | 严禁修改受保护沙箱执行文件（`backend/app/services/script_executor.py`、`backend/app/services/_script_runner.py`）；严禁触碰或 `chmod` 松动任何 `RAW` 数据集文件（`0o444` 文件 / `0o555` 目录权限与 SHA-256 字节 100% 不变） |
| **血缘面板可读跳转与内联管理** | `DatasetMetaPanel.tsx` 仅静态只读展示上游名称 | `DatasetMetaPanel.tsx` 支持：**①** 可读上游数据集徽标（含 `VERSION_OF` / `DERIVED_FROM` 及双父汇聚节点）一键点击在 `LineageGraph` 中聚焦跳转；**②** 可读转换脚本名称（保留 `#18` `Locked Script: vN · sha256:...` 指纹徽标）一键跨模块跳转打开 `ScriptView` 代码标签页（脚本已删除时优雅降级为不可点击状态）；**③** 内联一键 **「解除绑定」** 与 **「绑定/重设上游关系」** 控件及 `HTTP 422` 环路路径可视化错误提示；**④** `(projectId, datasetId, ticket)` 异步竞态防护 | 零回归保留 `#5` `Compare Versions`、`Stale` 黄色告警与 `Re-derive`（含 `Cascade Re-derive`）交互，以及 `#18` 锁定脚本版本徽标与闭集 `manifest.json` 导出 |

### 1.2 多父汇聚拓扑（如 `SYN_SAFETY_DERIVED`）的确定性读写契约

1. **读路径（多父完整保留）**：
   - `GET /api/datasets/{dataset_id}/lineage` 与 `GET /api/projects/{project_id}/lineage` 从 `Dataset` 外键列与 `DatasetLineage` 表去重汇总同项目全部逐跳有向边，边对象完整携带 `parent_name`、`child_name`、`script_id`、`script_name`、`script_display_name`、`script_revision_number` 与 `script_code_sha256`。
   - `DatasetMetaPanel` 对多父汇聚派生集（如同时 `DERIVED_FROM` `SYN_DM_RAW_V2` 与 `SYN_LAB_RAW_V1` 的 `SYN_SAFETY_DERIVED`）逐一渲染所有上游父数据集的可读名称与关系徽标，每项均支持独立点击聚焦对应上游节点。
2. **手动写路径（单次 `PUT /api/datasets/{dataset_id}/relationship` 确定性替换语义）**：
   - 当 `relationship_type == "none"`（一键解除绑定）时：在同一事务内删除该目标数据集的所有入向血缘行（`DatasetLineage.child_id == target_dataset.id`），并清空 `parent_dataset_id = None`、`source_dataset_id = None`、`script_id = None`、`is_manual = False`、`is_stale = False`、`stale_reason = None`，将数据集类型复位为独立 `RAW`。
   - 当 `relationship_type in ("version", "derived")`（手动绑定/重设单父上游关系）时：确定性替换 `target_dataset.id` 的既有入向边为本次请求指定的新上游有向边 `upstream_dataset.id -> target_dataset.id`。在执行写入前的增量 DAG 可达性 DFS 环路检测时，**仅排除 `target_dataset.id` 即将被本次 `PUT` 替换的既有入向边（`* -> target_dataset.id`）**，保留项目内所有其他有向边（含 `target_dataset.id` 的出向边及其他节点的多父汇聚边），既杜绝旧入边造成假阳性误拦，又 100% 捕获自环与任意跨 `VERSION_OF` + `DERIVED_FROM` 混合多跳有向环。

---

## 2. 功能设计（研究者可见能力） vs. Web Service／性能与安全边界

### 2.1 功能 Feature（研究者可见能力与交互结果）

1. **`F22W-1` — 上游数据集可读展示与血缘图一键聚焦跳转**：
   - 在 `DatasetMetaPanel` 的血缘区块中，每个上游父数据集均展示完整可读数据集名称与明确的关系类型标签（`VERSION_OF` 或 `DERIVED_FROM`），只要资产存在于当前项目中绝不退化为 8 位截断 UUID。
   - 点击任一上游父数据集条目，立即触发血缘图切换聚焦至该上游节点（调用 `viewDatasetMetadata(parentId)` 并在缩放状态下将 `LineageGraph` 视口平移居中到目标节点坐标），方便研究者沿 3 跳及多父 DAG 逐级溯源。

2. **`F22W-2` — 转换脚本可读名称展示、历史锁定指纹共存与跨模块一键打开 `ScriptView`**：
   - 派生数据集在 `DatasetMetaPanel` 中同时展示可读转换脚本显示名/文件名（如 `Build Synthetic FAS Cohort (syn_build_fas.py)` / `syn_build_fas.py`）以及 `#18` 永久锁定的历史修订徽标（`Locked Script: v1 · sha256:xxxxxxxx`）。
   - 点击转换脚本条目，一键跨模块切换至工作区 `Content` 代码视图（`ScriptView`）并激活该脚本：若脚本已在前端 `state.scripts` 缓存中则零等待直接激活；若尚未加载则按当前 `project_id` 拉取脚本详情后激活；若原转换脚本已被删除，则优雅展示为非交互式禁用标签（如 `脚本已删除`），同时完好保留历史锁定版本与 SHA-256 指纹徽标。

3. **`F22W-3` — 内联一键「解除绑定」与「绑定/重设上游关系」及环路路径可视化提示**：
   - 当选中数据集存在任何上游血缘（`parent_dataset_id`、`source_dataset_id` 或入向 `DatasetLineage` 边）时，提供一键 **「解除绑定」** 按钮，提交 `relationship_type="none"` 后原子刷新项目数据集列表与当前血缘图。
   - 提供内联可展开 **「绑定/重设上游关系」** 表单：支持选择关系类型（`version` 版本演进 / `derived` 派生来源）、从当前项目候选数据集中选择上游表（自动过滤排除自身 `selectedDataset.id`），并在 `derived` 模式下可选关联当前项目的转换脚本。
   - 当后端检测到自环或多跳血缘环路返回 `HTTP 422`（`LINEAGE_CYCLE_DETECTED` / `VERSION_CYCLE_DETECTED`）时，面板内联渲染醒目错误告警，直观展示完整人类可读环路链路（如 `检测到血缘环路：SYN_A → SYN_B → SYN_C → SYN_A`），保持当前节点选中态与既有血缘图零损坏。

### 2.2 Web Service／性能与安全工程边界 Feature

4. **`F22W-4` — 增量有向图可达性 DFS 环路拦截契约（`HTTP 422 LINEAGE_CYCLE_DETECTED`）**：
   - 在写入任何 SQLite 字段或 `DatasetLineage` 行之前，聚合 `effective_project_id` 内来自 `DatasetLineage`（`VERSION_OF`、`DERIVED_FROM`）与 `Dataset.parent_dataset_id` / `Dataset.source_dataset_id` 的全部有向边（仅剔除 `child_id == target_dataset.id` 的待替换旧入边）。
   - 若 `upstream_id == target_dataset.id`（自环 `A -> A`），或从 `target_dataset.id` 沿出向有向边执行确定性可达性搜索（带 `visited` 集合，$O(V + E)$ 步终止）可到达 `upstream_id`（路径 `[target_dataset, ..., upstream_dataset]`），则判定新增 `upstream_dataset -> target_dataset` 构成有向环 `[upstream_dataset, target_dataset, ..., upstream_dataset]`，立即回滚并返回 `HTTP 422`：
     ```json
     {
       "code": "LINEAGE_CYCLE_DETECTED",
       "message": "LINEAGE_CYCLE_DETECTED: Linking 'SYN_B' under 'SYN_A' would form a directed lineage cycle: SYN_A -> SYN_B -> SYN_C -> SYN_A",
       "cycle_path": [
         {"dataset_id": "...", "dataset_name": "SYN_A"},
         {"dataset_id": "...", "dataset_name": "SYN_B"},
         {"dataset_id": "...", "dataset_name": "SYN_C"},
         {"dataset_id": "...", "dataset_name": "SYN_A"}
       ],
       "cycle_display": "SYN_A -> SYN_B -> SYN_C -> SYN_A",
       "detail": {
         "code": "LINEAGE_CYCLE_DETECTED",
         "message": "...",
         "cycle_path": [...],
         "cycle_display": "SYN_A -> SYN_B -> SYN_C -> SYN_A"
       }
     }
     ```
   - 向后兼容 `#5` 既有回归断言：当旧版调用方仅传 `parent_dataset_id`（未传 `source_dataset_id`）发起纯 `VERSION_OF` 版本环时保持 `code="VERSION_CYCLE_DETECTED"` 并同样附带结构化 `cycle_path` 与 `cycle_display`；其余所有派生环、混合环及使用 `source_dataset_id` 的请求统一返回 `code="LINEAGE_CYCLE_DETECTED"`。数据库在任何 `422` 拒绝前后保持零脏边写入。

5. **`F22W-5` — `#3` 项目作用域严格隔离、`ICDE_TRIAL_MODE=1` `401` 鉴权门禁与零跨项目信息泄露**：
   - `PUT /api/datasets/{dataset_id}/relationship` 同时支持查询参数 `?project_id=` 与请求体 `project_id`：
     - 若 query `project_id` 与 body `project_id` 同时提供且不一致，立即 Fail-Closed 返回 `HTTP 422`（`CROSS_PROJECT_RELATIONSHIP_FORBIDDEN`）。
     - 若显式提供 `project_id` 但目标数据集属于其他项目，返回 `HTTP 404`（目标数据集为未归属 `project_id IS NULL` 时返回 `HTTP 422 CROSS_PROJECT_LINK_FORBIDDEN`，严格兼容 `#3` 隔离套件）；若遗留调用方未传 `project_id`，则从 `target_dataset.project_id` 推断 `effective_project_id`（若亦为 `NULL` 则返回 `422 PROJECT_SCOPE_REQUIRED`）。
     - 无论是否显式传 `project_id`，均强制校验 `upstream_dataset.project_id == effective_project_id` 且（当提供 `script_id` 时）`script.project_id == effective_project_id`；任何跨项目 `source_dataset_id` / `parent_dataset_id` 或跨项目 `script_id` 一律 Fail-Closed 返回 `HTTP 422`（`CROSS_PROJECT_RELATIONSHIP_FORBIDDEN` / `CROSS_PROJECT_LINK_FORBIDDEN`），响应体绝不回显跨项目数据集名或脚本名。
   - `ICDE_TRIAL_MODE=1` 下未携带有效凭证调用 `PUT /api/datasets/{dataset_id}/relationship` 必被 `TrialAuthMiddleware` 拦截返回 `HTTP 401`，SQLite 文件 SHA-256 字节级零变化。

6. **`F22W-6` — `#5` 版本家族与纯元数据重绑 `Stale` 传播、`SYN-LINEAGE-DEMO` 只读保护、`#18` `ScriptRevision` 版本锁定、`manifest.json` 闭集导出与 `RAW 0o444` 只读不变量协同**：
   - `relationship_type="derived"`（纯元数据血缘绑定/重绑，不重算磁盘派生文件字节）时：
     - **版本家族过期评估与继承**：实时检查 `source_dataset` 在当前项目 `VERSION_OF` 家族中是否已被更新版本取代（存在下游 `VERSION_OF` 后代或多分叉最新叶节点），或 `source_dataset.is_stale == True`；一旦命中，立即将 `target_dataset.is_stale` 置为 `True` 并生成与 `StalePropagationService` 一致的可读 `stale_reason`。
     - **纯元数据重绑完整血缘四元组过期评估与保持**：在替换入向边前快照既有 `DERIVED_FROM` 完整血缘四元组集合 `{(parent_id, script_id, script_revision_number, script_code_sha256)}` 并与新解析的四元组精确比对。若 `target_dataset` 在本次请求前已处于 `is_stale == True`，或原先已存在 `DERIVED_FROM` 血缘且四元组发生任何变更（包括切换上游父节点、多父 `DERIVED_FROM` 坍缩为单父、同源切换 `script_id`、同源 `None <-> script_id` 切换、或脚本编辑/回滚后重新绑定锁定新 `script_revision_number` / `script_code_sha256`）而在未重新执行脚本重算磁盘文件字节的情况下仅变更血缘元数据，则严格标记/保持 `target_dataset.is_stale = True`（提示需执行 `POST /api/datasets/{id}/re-derive` 重算刷新数据），绝不因仅改血缘/脚本指针而误标未重算文件为最新；仅当（1）首次手动 `derived` 绑定（无既有 `DERIVED_FROM` 边）或（2）完全相同的 `(parent_id, script_id, script_revision_number, script_code_sha256)` 幂等重提交，且 `was_stale == False` 且 `source_dataset` 为当前未过期版本家族叶节点时，保持 `is_stale = False`。
     - **多跳下游传播**：凡 `target_dataset.is_stale == True`，立即沿同项目 `DERIVED_FROM` 有向边执行带 `visited` 的多跳 BFS，将全部下游派生后代同步标记为 `is_stale = True`。
   - `relationship_type="derived"` 且携带同项目 `script_id` 时，通过 `ScriptRevisionService.ensure_initial_revision(db, script)` 解析当前修订号与 64-hex `code_sha256`，并原子冻结到新建 `DatasetLineage(relationship="DERIVED_FROM", script_id=..., script_revision_number=..., script_code_sha256=...)` 行上；未传 `script_id` 时上述脚本字段置为 `None`。
   - `relationship_type="version"` 绑定新版本时，自动衔接 `propagate_stale_on_new_version` 触发同项目下游派生表 `is_stale=True` 传播；`relationship_type="none"` 解绑复位独立表（`is_stale=False, stale_reason=None`）。对官方校验通过的 `SYN-LINEAGE-DEMO` 基线项目，任何非环合法 `PUT /api/datasets/{id}/relationship` 请求均以 `HTTP 409`（`code="DEMO_PROJECT_READ_ONLY"`）拒绝直接篡改，确保后续 `POST /api/projects/seed-lineage-demo` 始终幂等返回 `HTTP 200 already_seeded`。重绑/解绑后调用 `#18` `GET /api/projects/{id}/lineage-manifest` 依然 100% 通过闭集校验、规范 SHA-256 自校验与金丝雀零外泄门禁。
   - 写路径全程仅更新 SQLite 关系元数据，**绝不调用 `unlock_for_deletion` 或篡改任何既有 `RAW` 磁盘文件权限/内容**：所有 `RAW` 数据集的 `0o444` 文件权限、`0o555` 目录权限与文件 SHA-256 在绑定、重绑、解绑与 `422`/`409` 拒绝前后 100% 恒等。

7. **`F22W-7` — 前端 `(projectId, datasetId, ticket)` 票据化异步竞态防护（`LineageRelationshipOpGuard`）**：
   - 纯函数与防护模块 `frontend/src/utils/lineageWritePath.ts` 实现按 `(projectId, datasetId, ticket)` 三元组绑定的 `LineageRelationshipOpGuard` 并联动 `ProjectEpochCoordinator`。
   - 当研究者在 Dataset A 解绑/重绑或拉取脚本请求在途时快速切换至 Dataset B（含 `A -> B -> A` 往返且未在 B 发起新请求、在 B 发起新请求 `T2`、或同节点快速连发 `T1 -> T2`、或切换至 Project B），旧票据立即 `abort()` 失效并同步清理其对应的 React 活跃票据状态（`prev?.ticket === handle.ticket ? null : prev`），同时将业务响应/横幅更新与 `guard.isCurrent()` 严格解耦：既彻底消除 `A -> B -> A` 悬空票据导致按钮永久 Loading 锁死，又确保旧请求迟到响应/迟到 `422` 错误横幅绝不污染新节点、迟到结算绝不误清活跃新票据 `T2` 的加载态 Spinner。

---

## 3. 100% `SYN-*` / `SYNTH_*` 自动化验收矩阵

| 编号 | 维度 | 验收场景（`100% SYN-*` 合成数据） | 预期判定标准 |
|---|---|---|---|
| **AC-22W-1** | 环路拦截（负向） | 自环 `SYN_A -> SYN_A` 及跨 `VERSION_OF` + `DERIVED_FROM` 混合边 / 多父 DAG 的 3 跳有向环 `SYN_A -> SYN_B -> SYN_C -> SYN_A` | `PUT /api/datasets/{id}/relationship` 返回 `HTTP 422`，`code == "LINEAGE_CYCLE_DETECTED"`，`cycle_path` 精确列出有序闭环节点，`cycle_display` 可读，SQLite 零脏边写入。 |
| **AC-22W-2** | 写路径闭环、`#5` 过期传播与 `SYN-LINEAGE-DEMO` 只读保护 | 构建 4 节点 3 跳链 `SYNTH_RAW_V1 -> SYNTH_RAW_V2 -> SYNTH_FAS -> SYNTH_SUBGRP`、先有 `V2 VERSION_OF V1` 再绑 `D DERIVED_FROM V1`（及下游 `E DERIVED_FROM D`）、纯元数据重绑完整 `(parent_id, script_id, script_revision_number, script_code_sha256)` 四元组比对（含换源、多父坍缩、同源换脚本 `SYN_SCRIPT_A -> SYN_SCRIPT_B`、`None <-> script_id`、脚本 `v1 -> v2` 后重绑标记 `is_stale=True` 直至 `re-derive`，以及未变更四元组幂等重提交保持 `is_stale=False`）、`relationship_type="none"` 一键解绑、以及 `seed -> PUT relationship -> seed` 确定性契约 | 血缘图 `nodes`/`edges` 与多跳 `is_stale` 状态精确反映版本家族取代、上游过期继承及完整四元组纯元数据重绑规则（`re-derive` 重算字节后才清除 `is_stale=False`）；解绑后上游指针与 `is_stale` 全部清空；`SYN-LINEAGE-DEMO` 直接写关系返 `409 DEMO_PROJECT_READ_ONLY` 且重播种保持 `200 already_seeded`；所有 `RAW` 表 `0o444`/`0o555` 权限与 SHA-256 100% 不变。 |
| **AC-22W-3** | `#18` 版本锁定与闭集清单协同 | 手动 `derived` 绑定传入同项目 `script_id`（随后脚本编辑升级 `v2`），以及重绑/解绑后导出 `GET /api/projects/{id}/lineage-manifest` | 绑定时永久冻结当时 `script_revision_number` 与 `script_code_sha256`；重绑/解绑后 `lineage-manifest` 返回 `200`，`manifest_content_sha256` 校验通过，金丝雀命中数为 `0`。 |
| **AC-22W-4** | `#3` 跨项目隔离与 `401` 门禁（负向） | 跨项目 `source_dataset_id`、跨项目 `script_id`、query/body `project_id` 冲突、异项目 `project_id`、以及 `ICDE_TRIAL_MODE=1` 未认证 `PUT /relationship` | 跨项目与冲突请求全部 Fail-Closed（`404`/`422`）、零外泄异项目资产名称、零 DB 变更；未认证请求返回 `401` 且 SQLite 文件 SHA-256 字节级不变。 |
| **AC-22W-5** | 前端可读跳转、解绑/重绑与防竞态 | 4 节点多跳图点击上游数据集聚焦跳转、点击转换脚本跨模块打开 `ScriptView`（同时保留 `#5` `Compare Versions`/`Stale`/`Re-derive` 与 `#18` `Locked Script: vN` 徽标）、一键解绑更新图、`422` 渲染 `SYN_A → SYN_B → SYN_C → SYN_A` 告警、快速切节点/切项目竞态测试 | Node 单测 `lineageWritePath.test.ts` 与 Vitest 组件测试 `f22LineageWritePath.test.tsx` 全绿；既有全量后端 `pytest`、前端 `lint`、`test`、`build` 与同 HEAD GitHub Actions 双 Job 全绿。 |
