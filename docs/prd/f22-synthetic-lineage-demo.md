# PRD: F22 最小子范围 (`qitong/ICDE#22`) — 完全合成血缘 Demo 项目与多跳可见血缘依赖图

- **Tracking Issue**: [`qitong/ICDE#22`](https://github.com/qitong/ICDE/issues/22) (`PIS-F22`)
- **Owner Authorization (`2026-12-11` 最小子范围直接授权)**:
  - **授权范围**: **仅做完全合成 Demo 项目（`SYN-LINEAGE-DEMO`）、若干合成数据集（6 个 `SYN_*` 表 + 3 个转换脚本元数据）及多跳可见血缘依赖图。**
  - **严格门禁**: **其他 F22 范围仍需单卡门槛；不含任何真实患者数据（100% `^SYN-SUBJ-\d{4}$`）、不推 `main`、不合并、不部署，仅在独立隔离 worktree 内提交至 Draft PR 并确保同 HEAD CI 双绿。**
- **Branch Baseline**: `feat/icde-22-synthetic-lineage-demo` branched cleanly from `origin/main` (`f5b7444e592b7da25e2da2b0afa77ca471719cf3`)

---

## 1. 范围边界、与 `main@f5b7444e` 及在途 `PR #26` (`#20`) 的正交隔离说明

### 1.1 本次授权范围 vs. 严禁越界范围外清单

| 维度 | 本次 `2026-12-11` 最小子范围授权（In Scope） | 未授权范围（Strictly Out of Scope — 仍需独立单卡门槛） |
|---|---|---|
| **合成血缘 Demo 项目与数据集** | 独立服务 `synthetic_lineage_demo_seeder.py` + `POST /api/projects/seed-lineage-demo` 确定性生成 `SYN-LINEAGE-DEMO` 项目（6 个真实落盘 CSV 数据集 + `FileParser` 元数据 + 3 个转换脚本元数据 + 5 条真实有向血缘边，`N=60`，`SYN-SUBJ-0001..0060`） | 严禁使用任何真实临床患者数据；严禁依赖任意用户脚本执行沙箱；严禁向 HTTP 接口暴露 `reset=true` 等破坏性删库参数 |
| **只读多跳血缘接口与项目全图** | 向后兼容扩展 `GET /api/datasets/{dataset_id}/lineage`（保留 `dataset`/`ancestors`/`descendants`，增量返回同 `project_id` 连通分量 `nodes[]` 与真实逐跳有向 `edges[]`）及新增只读 `GET /api/projects/{project_id}/lineage` | **严禁修改 `PUT /api/datasets/{dataset_id}/relationship` 写路径**（不做写路径 DAG 环路 `422` 拦截改造） |
| **前端多跳可见血缘依赖图** | 纯函数多跳 DAG 拓扑分层布局 `lineageLayout.ts`、升级 `LineageGraph`/`LineageNode`/`LineageEdge`/`LineageView`（真实多跳连线、区分 `version_of` 与 `derived_from`、展示转换脚本名、自适应 `viewBox` 与缩放/重置、空态及顶栏「加载合成血缘 Demo（SYN-*）」按钮与 `[SYNTHETIC DEMO]` 徽标、`DatasetMetaPanel` 只读展示完整上游名称） | **严禁在前端加入一键解绑/手动编辑血缘关系写表单**；**严禁做跨模块打开脚本编辑器跳转**；严禁改动沙箱(`#4`)、统计(`#6-#10`)、远程凭证(`#16`)、源码外发(`#19`)相关代码 |

### 1.2 与 `main@f5b7444e` 及在途 `PR #26` (`#20`) 的正交防冲突设计

| 资产维度 | `main@f5b7444e` 既有试用脚本 | 在途 `PR #26` (`qitong/ICDE#20`) | 本 PR (`qitong/ICDE#22` 最小子范围) |
|---|---|---|---|
| **服务模块** | 无独立 Web 服务（仅 CLI `backend/scripts/seed_syn_trial_data.py`） | `backend/app/services/synthetic_demo_seeder.py` | **`backend/app/services/synthetic_lineage_demo_seeder.py`**（完全独立文件，零修改 `seed_syn_trial_data.py`） |
| **CLI 脚本** | `backend/scripts/seed_syn_trial_data.py` | 修改 `seed_syn_trial_data.py` | **`backend/scripts/seed_syn_lineage_demo.py`**（薄封装调用 `seed_synthetic_lineage_demo`） |
| **HTTP 路由** | 无 | `POST /api/projects/seed-synthetic-demo` | **`POST /api/projects/seed-lineage-demo`** 与 **`GET /api/projects/{project_id}/lineage`**（追加在 `projects.py` 末尾，并在 `ProjectResponse` 增加只读字段 `is_verified_synthetic_lineage_demo: bool = False`，零 SQLite 表结构迁移，且 `ProjectCreate`/`ProjectUpdate` 不接受该字段） |
| **Demo 项目名** | `SYN-ONCO-2026` | `SYN-ONCO-2026` | **`SYN-LINEAGE-DEMO`**（描述含 `[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]`） |
| **前端入口** | 无 | `CapabilitiesDrawer.tsx` / `ChatPanel.tsx` / `/api/chat/stream` | **`LineageView.tsx` 空态与血缘视图顶栏**（严禁触碰 `CapabilitiesDrawer` 或 `/api/chat/stream`） |

---

## 2. 功能设计（Feature） vs. Web Service / 性能与安全工程边界

### 2.1 `[用户可见功能]`（Researcher-Facing Capabilities）

1. **`F22-1` — 一键加载 `SYN-LINEAGE-DEMO` 完全合成多跳血缘项目**:
   - 研究者在 `Metadata`（血缘视图）空态或顶栏点击 **「加载合成血缘 Demo（SYN-*）」**，即可一键初始化并切换至 `SYN-LINEAGE-DEMO` 项目（`LineageView` 中 `[SYNTHETIC DEMO]` 徽标与「零真实患者数据」横幅严格仅由后端权威只读字段 `ProjectResponse.is_verified_synthetic_lineage_demo === true` 驱动，绝不凭用户可填 `name`/`description` 启发式判断；普通项目或伪造同名同描述项目必为 `false`），自动聚焦下游节点 `SYN_SUBGRP_DERIVED` 打开完整 6 节点 5 边血缘依赖图；在途播种期间若用户切换/删除/重置项目或组件卸载，自动递增代际令牌并 `abort()` 在途请求，静默丢弃迟到成功与迟到错误且立即复位按钮加载态。
   - 项目内预置 6 个可预览（`Content`）、可查临床变量字典（`Variables`）、可看血缘（`Metadata`）的 100% 合成数据集（`N=60`，`SYN-SUBJ-0001` .. `SYN-SUBJ-0060`）：
     1. `SYN_DM_RAW_V1`（`RAW`，基线人口学表 V1，60 例）
     2. `SYN_DM_RAW_V2`（`RAW`，数据清理锁库修订版 V2，60 例，`VERSION_OF` 自 `SYN_DM_RAW_V1`）
     3. `SYN_LAB_RAW_V1`（`RAW`，基线与治疗期实验室检查表 V1，60 例）
     4. `SYN_FAS_DERIVED`（`DERIVED`，全分析集派生表，54 例，经 `syn_build_fas.py` 自 `SYN_DM_RAW_V2` 派生）
     5. `SYN_SAFETY_DERIVED`（`DERIVED`，安全性分析集派生表，双父汇聚：经 `syn_build_safety.py` 同时自 `SYN_DM_RAW_V2` 与 `SYN_LAB_RAW_V1` 关联派生）
     6. `SYN_SUBGRP_DERIVED`（`DERIVED`，目标获益亚组分析派生表，多跳下游：经 `syn_build_subgrp.py` 自 `SYN_FAS_DERIVED` 二次派生）

2. **`F22-2` — 真实多跳 + 分支 + 双父汇聚有向血缘依赖图可视化**:
   - 取代旧版「所有远端祖先/后代直接连向中心节点」的扁平星型伪连线：基于真实逐跳有向边绘制 **3 跳派生链 + 版本演进边 + 双父汇聚** DAG。
   - 视觉语义清晰区分：
     - `version_of`（虚线有向箭头 + 版本标签）与 `derived_from`（实线有向箭头 + 边上/悬浮转换脚本徽标如 `syn_build_fas.py`）；
     - `RAW`（蓝色胶囊徽标）与 `DERIVED`（橙色圆角矩形徽标）及当前聚焦节点高亮、行数/列数摘要；
     - 自适应 SVG `viewBox` + 轻量缩放（放大/缩小/重置 `100%`）与「当前连通血缘 / 项目血缘全图」只读视图，确保 6 节点多跳分支图在常规视口内完整可见不裁切。
   - 点击任意节点即调用 `viewDatasetMetadata(id)` 聚焦切换；右侧 `DatasetMetaPanel` 只读展示完整上游数据集名与脚本名（替代截断 UUID，不提供任何写/解绑控件）。

### 2.2 `[性能/服务工程与安全边界]`（Web Service, Atomicity, Isolation & Safety）

3. **`F22-3` — 确定性合成构建、清单绑定幂等性、同名防误接管（Fail-Closed `409`）与原子加锁**:
   - 固定随机种子 `SYN_LINEAGE_SEED = 20261211`，纯 `numpy`/`pandas` 内存确定性生成并写入真实 CSV、通过 `FileParser.parse_file` 解析列元数据（绝不调用任意脚本沙箱）。
   - **跨请求/跨进程串行化互斥锁**：结合进程内 `threading.Lock` 与基于 `UPLOAD_DIR` 的跨进程 `fcntl.flock` 文件锁，进入临界区后通过 `session.expire_all()` 读取最新已提交状态，确保并发双重播种确定性收敛为 1 次 `seeded` + 1 次 `already_seeded`（无需修改 `Project` 表结构，且若历史库存在多个同名项目则 Fail-Closed 返回 `HTTP 409`）。
   - **确定性规范 SHA-256 权威基准 + 专属清单精确集合相等校验（`.lineage_demo_manifest.json`）**：代码内通过 `_compute_canonical_table_sha256_map()` 与 `_compute_canonical_script_sha256_map()`（`lru_cache` 缓存，基于确定性 `_build_synthetic_tables(SYN_LINEAGE_SEED)` 与统一 UTF-8 LF CSV 序列化）计算全部 6 个官方 CSV 与 3 个官方脚本的权威规范 SHA-256；在项目受管派生表目录持久化绑定 `project_id`、6 个官方数据集 ID/文件名/64-hex SHA-256、3 个官方脚本 ID/`code_sha256` 及 5 条有向血缘边的清单（零 `Project` SQLite 表迁移，`DeletionCoordinator.delete_project` 删除项目时天然物理清理零残留）；校验已有项目时**强制磁盘实际 CSV SHA-256 与三份清单中的 SHA-256 双双精确等于代码内确定性规范 SHA-256**（任何同步伪造 CSV + 同步改写全部清单 SHA-256 均 100% 检出），同时要求数据集集合、脚本名称/代码集合、目录文件集合及项目全图有向边集合与官方定义精确相等；`GET /api/projects`、`GET /api/projects/{id}`、`POST /api/projects`、`PUT /api/projects/{id}` 仅在 `project.name == "SYN-LINEAGE-DEMO"` 且完整通过上述服务端规范校验时返回 `is_verified_synthetic_lineage_demo = True`（普通项目 `O(1)` 直接返回 `False`）。
   - **同名碰撞与漂移篡改 Fail-Closed（`HTTP 409`）**：若库中已存在名为 `SYN-LINEAGE-DEMO` 的项目但缺少与该 `project.id` 绑定的有效官方清单（如用户手工自建同名同描述项目或多个同名项目），直接返回 `HTTP 409`（`code="LINEAGE_DEMO_NAME_CONFLICT"`）且 `is_verified_synthetic_lineage_demo = False`，严禁启发式接管或覆盖；若官方项目存在额外脏边、人工删表/增表、脚本数量或代码漂移、篡改 CSV（含同步改写三份清单 SHA-256）、破坏清单或松动 `RAW` 权限，一律返回 `HTTP 409`（`code="LINEAGE_DEMO_INTEGRITY_ERROR"`）且 `is_verified_synthetic_lineage_demo = False`，绝不误报 `already_seeded`。
   - **事务与磁盘原子性**：`WorkspaceGuard.lock_raw_dataset_files`（`0o444` 文件 / `0o555` 目录）严格在最终 `session.commit()` 之前执行；提交前任何异常均回滚 DB 并解锁清理本次新建目录（`uploads/` 零残留）；`committed=True` 后严禁回滚磁盘文件避免 DB/磁盘分叉。

4. **`F22-4` — `TrialAuthMiddleware` 认证保护、`project_id` 严格隔离与脏环安全终止**:
   - `POST /api/projects/seed-lineage-demo`、`GET /api/projects/{project_id}/lineage` 与 `GET /api/datasets/{dataset_id}/lineage` 全程受最外层 `TrialAuthMiddleware` 保护（`ICDE_TRIAL_MODE=1` 未认证必返 `401` 且零落盘）。
   - 血缘 BFS 严格校验同 `project_id`：绝不遍历或泄露其他项目/`project_id IS NULL` 的数据集节点与脚本名。
   - 后端 BFS（`visited_nodes` + `seen_edges`）与前端 `computeLineageLayout`（Kahn 拓扑分层 + 环路破环回退）双重环路保护：即使数据库存在历史脏自环或二跳环，亦在有限步 $O(V + E)$ 内确定性终止返回，零死循环、零前端崩溃。

---

## 3. 100% `SYN-*` 正向与负向验收矩阵

| 用例编号 | 类型 | 验收场景与输入 | 预期输出与判定标准 |
|---|---|---|---|
| **P1** | 正向 | 首次、二次及双线程并发调用 `POST /api/projects/seed-lineage-demo`；核验数据集、脚本、受试者 ID 与 `RAW` 锁 | 首次返回 `200` (`status="seeded"`)，二次返回 `200` (`status="already_seeded"`) 且 `project_id` 一致；并发双请求严格串行化为 1 次 `seeded` + 1 次 `already_seeded`（仅 1 个项目、6 个数据集与 6 个磁盘目录）；描述含 `[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]`；6 个数据集 CSV 全部可经 `FileParser` 预览、3 个脚本落库；所有 `SUBJID` 100% 匹配 `^SYN-SUBJ-\d{4}$`；3 个 `RAW` 表文件 `0o444`、目录 `0o555`。 |
| **P2** | 正向 | 调用 `GET /api/datasets/{subgrp_id}/lineage?project_id=...` 与 `GET /api/projects/{project_id}/lineage` | 返回 6 个 `nodes` 与精确 5 条逐跳有向 `edges`（`DM_V1→DM_V2`, `DM_V2→FAS`, `DM_V2→SAFETY`, `LAB_V1→SAFETY`, `FAS→SUBGRP`）；**零** `DM_V1→SUBGRP` 或 `DM_V2→SUBGRP` 伪直连边；衍生边携带 `syn_build_fas.py` / `syn_build_safety.py` / `syn_build_subgrp.py`；旧版 `dataset`/`ancestors`/`descendants` 完整保留，既有 `test_api.py` 零改动全绿。 |
| **P3** | 正向/恢复 | 新建独立 DB Session 模拟服务重启后重调播种接口；随后模拟追加额外脏边、脚本漂移、人工删表、篡改 CSV 内容（含同步改写三份清单 SHA-256）、破坏清单 SHA-256 或 `commit()` 前抛异常；以及经 `DeletionCoordinator` 删除项目后重调 | 重启后清单与规范 SHA-256 完整时返回 `already_seeded` 且 `is_verified_synthetic_lineage_demo=True`；追加额外脏边（`SYN_DM_RAW_V1→SYN_SUBGRP_DERIVED`）、脚本/数据集漂移、人工删表、篡改文件 SHA（即使同步改写全部清单 SHA-256）、破坏清单或松动 `RAW` 权限时拒绝误报 `already_seeded`，返回结构化 `HTTP 409` 且 `is_verified_synthetic_lineage_demo=False`；`commit()` 前故障回滚 DB 且清理暂存目录零残留并支持重试成功；正常删除项目后 `uploads/` 零残留且再次播种成功返回 `seeded`。 |
| **N1** | 负向 | `ICDE_TRIAL_MODE=1` 配置认证密码/Token 时，未携带凭证调用 `POST /api/projects/seed-lineage-demo` 与 `GET /api/projects/{id}/lineage` | 均返回 `HTTP 401`，数据库零新增项目/数据集，`uploads/` 目录零文件落盘。 |
| **N2** | 负向 | 跨项目 `project_id` 请求 `GET /api/datasets/{id}/lineage`；或用户先手工自建同名同描述项目 `SYN-LINEAGE-DEMO` 后查询项目列表与调用 `POST /api/projects/seed-lineage-demo` | 跨项目访问返回 `HTTP 404`；手工同名同描述非清单项目在 `POST /api/projects` 与 `GET /api/projects` 中 `is_verified_synthetic_lineage_demo` 严格为 `False`，播种碰撞返回 `HTTP 409` (`LINEAGE_DEMO_NAME_CONFLICT`)，用户原项目描述、数据集与文件零改动。 |
| **N3** | 负向 | 尝试覆盖写入或 `unlink` 删除 `SYN_DM_RAW_V1` / `SYN_DM_RAW_V2` / `SYN_LAB_RAW_V1` 磁盘文件，以及 `WorkspaceGuard.assert_writable` 检查 | 操作系统层触发 `PermissionError`，`WorkspaceGuard.assert_writable` 抛出 `ReadOnlyDatasetViolationError`，文件 SHA-256 100% 不变。 |
| **N4** | 负向 | 直接向 SQLite 注入数据集自环（`A→A`）与二跳环（`A⇄B`），分别调用后端 `GET /api/datasets/{id}/lineage` 与前端 `computeLineageLayout` | 后端有限步安全返回 `200`、节点与有向边去重准确、无无限递归；前端布局有限步输出有效无重叠坐标、零崩溃；旧版无 `nodes/edges` 负载优雅降级。 |
