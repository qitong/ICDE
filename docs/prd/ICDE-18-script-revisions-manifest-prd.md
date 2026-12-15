# PRD: `PIS-F18` (`qitong/ICDE#18`) — 转换脚本不可变修订链、行级对比回滚、派生集版本锁定与零自由文本闭集血缘清单导出

- **Tracking Issue**: [`qitong/ICDE#18`](https://github.com/qitong/ICDE/issues/18) (`PIS-F18`, `ICDE/ICDE-M-ALT-REPRO`)
- **Freeze Batch & Authorization**: `2026-12-14` (`reviewVersion=2026-12-14-4c6adcdc61ac`, [`qitong/ICDE#18#issuecomment-7688097431`](https://github.com/qitong/ICDE/issues/18#issuecomment-7688097431); `4.0–6.0h`; **仅交付隔离待审 Draft PR — 严禁合并、严禁推 `main`、严禁连接或部署任何远端实例**)
- **Branch Baseline**: `feat/icde-18-script-revisions-manifest` from `origin/main@5cef0501def2ed01f2c4eeb549ad8f0264d4c7f2`
- **Feature List**: [docs/prd/ICDE-18-feature-list.md](./ICDE-18-feature-list.md)

---

## 1. 背景与临床研究可复现性问题陈述

在多轮临床统计探索（如从清洗版人口学表派生 `SYNTH_FAS` 全分析集、随后尝试调整纳排阈值或补充亚组分层逻辑）中，研究者与统计师频繁面临三项可复现性与数据安全痛点：

1. **脚本原地覆盖导致历史逻辑丢失**：当 `Script.code` 被直接 `PUT` 原地覆盖后，早期版本（`v1`）的确切筛选逻辑无法与当前版本（`v2`）逐行核对，也无法无损回退。
2. **已生成派生集与后续脚本修改解耦不足**：`SYNTH_FAS` 由脚本 `v1` 派生生成后，若研究者继续编辑该脚本保存为 `v2` 或回滚生成 `v3`，血缘边若仅记录 `script_id` 外键，审阅者将误以为 `SYNTH_FAS` 反映了最新的 `v2`/`v3` 代码，破坏临床审计追踪（Audit Trail）不可篡改性。
3. **跨环境复核清单外发的安全红线（严守 `#19` 未放行门槛）**：在不允许将 `.py` 脚本源码、LLM 提示词、变量样本值、本机存储路径或任何自由文本随包外发（`PIS-F19` `planEligible=false`）的前提下，课题组仍需导出一份**从类型系统层即可证明 100% 零敏感字面量泄露**的结构化加密指纹清单（`manifest.json`），用于核验 `RAW`/`DERIVED` 数据集文件 SHA-256、脚本修订演进链以及每条派生边的版本锁定关系。

---

## 2. 安全与冲突边界（Non-Goals & Hard Red Lines）

1. **严守 `#19` 零源码与零自由文本外发红线**：
   - 本特性**绝对不导出** ZIP 代码包、`.py` 脚本源码、CSV/Parquet 表格行或自由文本摘要。
   - 导出端点 `GET /api/projects/{project_id}/lineage-manifest` 的 SQL 查询投影与 Pydantic `ConfigDict(extra="forbid")` 闭集模型**物理禁止读取和序列化** `Script.code`、`ScriptRevision.code`、`created_from_prompt`、`description`、`notes`、`sample_values`、`missing_codes`、`file_path`、`folder_path` 以及任何未受限自由字符串名称（`project.name`、`dataset.name`、`script.name`、`file_name`）。
2. **100% 合成数据验证（`^SYN-` / `^SYNTH_`）**：
   - 所有开发测试与演示夹具 100% 采用合成标识符（`SYN-*` / `SYNTH_*`），零真实受试者数据、零真实密钥、零个人本机路径。
3. **在途 PR 最小冲突隔离**：
   - 严禁修改 `datasets.py`、`cohorts.py`、`chat.py`、`harness/*`、`script_executor.py`、`_script_runner.py`、`ChatPanel.tsx`、`FileTree.tsx`、`TabBar.tsx`、`Canvas.tsx`。

---

## 3. 核心架构与详细设计

### 3.1 内容寻址不可变脚本修订链（`ScriptRevision`）

#### 数据模型（`backend/app/models/script.py`）
新增关系表 `script_revisions`（唯一约束 `uq_script_revisions_script_rev (script_id, revision_number)`）：

| 字段 | 类型 | 约束与语义 |
|---|---|---|
| `id` | `String(36)` | 主键 UUID |
| `script_id` | `String(36)` | `ForeignKey("scripts.id", ondelete="CASCADE")`, 非空, 索引 |
| `project_id` | `String(36)` | `ForeignKey("projects.id", ondelete="CASCADE")`, 可空（兼容 `#3` 历史未归属池，项目级接口强制非空校验）, 索引 |
| `revision_number` | `Integer` | 单脚本内严格递增正整数（`1, 2, 3, ...`） |
| `code` | `Text` | 该修订快照源码（**仅限同项目本地编辑器预览/Diff/回滚接口使用，严禁进入 `manifest.json`**） |
| `code_sha256` | `String(64)` | UTF-8 `code` 的 64 位小写十六进制 SHA-256 指纹 |
| `line_count` | `Integer` | 行数（`>= 0`） |
| `byte_length` | `Integer` | UTF-8 字节长度（`>= 0`） |
| `change_kind` | `String(20)` | 闭集枚举：`"initial"` \| `"edit"` \| `"rollback"` |
| `source_revision_number` | `Integer` | 可空；仅当 `change_kind == "rollback"` 时记录回滚源版本号（如 `1`） |
| `created_at` | `DateTime` | UTC 创建时间戳 |

同时在 `scripts` 主表幂等补列并自动为存量无修订脚本回填 `v1`（`change_kind="initial"`）：
- `current_revision_number: Integer`（默认 `1`）
- `code_sha256: String(64)`（当前代码 UTF-8 SHA-256）

#### 不可变追加语义
- **创建（`POST /api/scripts` / MCP `icde_save_script` 新建 / 演示种子）**：在同一数据库事务内写入 `Script(current_revision_number=1, code_sha256=sha)` 与 `ScriptRevision(revision_number=1, change_kind="initial")`。
- **编辑（`PUT /api/scripts/{script_id}?project_id=...` / MCP `icde_save_script` 更新）**：
  - 若新 `code` 与当前最新修订 `code` **不同**，在同一事务内追加 `v_{N+1}`（`change_kind="edit"`, `source_revision_number=None`），同步更新 `Script.current_revision_number = N + 1` 与 `Script.code_sha256`。
  - 若仅更新 `display_name`/`description` 等元数据或 `code` 未发生变化，**不产生冗余空修订**。
  - **任何已写入的 `ScriptRevision` 行永不原地覆盖、修改或截断**。
- **追加式回滚（`POST /api/scripts/{script_id}/revisions/{target_revision}/rollback?project_id=...`）**：
  - 读取同项目 `target_revision` 的源码快照，追加创建全新修订 `v_{max+1}`（`change_kind="rollback"`, `source_revision_number=target_revision`, `code_sha256=target.code_sha256`），同步更新 `Script.code`、`Script.current_revision_number = max + 1`、`Script.code_sha256`，保留 `v1..v_{max}` 全部历史记录。

### 3.2 确定性 Myers 行级 Diff 与修订查询 API

全部接口受 `TrialAuthMiddleware`（`ICDE_TRIAL_MODE=1` 未认证请求返 `HTTP 401` 且零写库）与 `#3` `project_id` 作用域保护（缺失 `project_id` 返 `HTTP 422 PROJECT_SCOPE_REQUIRED`；脚本不存在、未归属或跨项目访问一律 fail-closed 返 `HTTP 404`）：

1. `GET /api/scripts/{script_id}/revisions?project_id=...`
   - 按 `revision_number DESC` 返回修订摘要列表（不含 `code` 大文本），并附带同项目内当前锁定到该版本的派生数据集引用列表 `locked_datasets: [{dataset_id, dataset_name, lineage_id, locked_at}]`。
2. `GET /api/scripts/{script_id}/revisions/diff?project_id=...&from_revision=1&to_revision=2`
   - 基于确定性 Myers 最短编辑脚本（Shortest Edit Script）算法输出逐行结构化差异：
     - `from_revision`, `to_revision`, `from_sha256`, `to_sha256`
     - `added_lines`, `removed_lines`, `unchanged_lines`
     - `lines: [{tag: "equal" | "insert" | "delete", old_line_no: int | null, new_line_no: int | null, content: str}]`
   - 任一版本号不存在返 `HTTP 404`（`code="SCRIPT_REVISION_NOT_FOUND"`）。
3. `GET /api/scripts/{script_id}/revisions/{revision_number}?project_id=...`
   - 返回单个本地修订详情（含 `code`），不存在返 `HTTP 404`（`code="SCRIPT_REVISION_NOT_FOUND"`）。
4. `POST /api/scripts/{script_id}/revisions/{target_revision}/rollback?project_id=...`
   - 执行原子追加式回滚，目标版本号不存在返 `HTTP 404`（`code="SCRIPT_REVISION_NOT_FOUND"`）。

### 3.3 派生数据集脚本版本与指纹永久锁定（`DatasetLineage`）

1. 在 `DatasetLineage`（`backend/app/models/lineage.py`）幂等新增两列：
   - `script_revision_number: Optional[int]`
   - `script_code_sha256: Optional[str]`（64 位小写 hex SHA-256）
2. 通过 SQLAlchemy `Session` `before_flush` 生命周期钩子与显式服务绑定双重保障：
   - 无论通过 `POST /api/scripts/{id}/run`（及 `/execute` 别名）、`POST /api/datasets/{id}/derive`（无需改动 `datasets.py` 或 `script_executor.py`）、MCP `icde_derive_dataset` 还是 `SYN-LINEAGE-DEMO` 创建派生边，均在派生事务写入瞬间冻结当时的 `(script.current_revision_number, script.code_sha256)`。
   - 后续脚本升级为 `v2` 或回滚为 `v3`（乃至脚本被删除导致 `script_id` 置 `NULL`），原派生边上的 `(script_revision_number, script_code_sha256)` **永久保持冻结值不变**。
   - 对历史 `script_revision_number IS NULL` 的存量边保持向后兼容读取，绝不抛错。
3. 在 `lineage_graph_service.py` 与 `DatasetMetaPanel.tsx` 增量透出 `Locked Script: v1 · sha256:a1b2c3d4`。

### 3.4 类型层零自由文本闭集 `manifest.json` 导出（`lineage_manifest_service.py`）

- **路由**：`GET /api/projects/{project_id}/lineage-manifest`（支持 `?download=1` 返回 `Content-Disposition: attachment; filename="icde-lineage-manifest-<project_id>.json"`；项目不存在或跨项目参数不匹配返 `HTTP 404`）。
- **零自由文本类型闭集（Zero-Free-Text Closed-Set Schema）**：
  所有嵌套 Pydantic 模型均启用 `ConfigDict(extra="forbid", frozen=True)`，且所有字段严格属于以下 5 类安全标量：
  1. **严格规范化十六进制 UUID 标识符（`SafeIdentifier`）**：类型正则严格限定为 `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`（`0` 个非十六进制字符）；仅原样透传精确 36 字符规范化小写 **UUIDv4**，其余全部非 UUIDv4 主键（含 `SYN-*` 演示主键、空白/大小写变体及任意原始 UUIDv5 字符串）统一经确定性 `_to_opaque_manifest_uuid(entity_kind, raw_id)` 按长度前缀域隔离映射为不透明 **UUIDv5**（利用 `{UUIDv4} ∩ {UUIDv5} = ∅` 保证数学单射无碰撞，同步覆盖 `manifest.json` 全体跨实体引用及 `Content-Disposition` 导出文件名），绝不读取或原样输出任何 `name`/`display_name`/`file_name` 或非 UUID 字符串；
  2. **非负整数**：`revision_number`, `current_revision_number`, `source_revision_number`, `total_revisions`, `line_count`, `byte_length`, `row_count`, `column_count`, `variable_count`, `file_count`, `total_size_bytes`, `usage_count`, `locked_script_revision_number`；
  3. **严格布尔值**：`is_immutable_raw`, `is_stale`, `is_manual`, `file_present_on_disk`, `is_current`, `is_locked_to_script_revision`；
  4. **`Literal[...]` 闭集枚举常量**：
     - `schema_version: Literal["1.0"]`
     - `manifest_kind: Literal["icde_zero_free_text_lineage_manifest"]`
     - `source_code_included: Literal[False]`
     - `tabular_data_included: Literal[False]`
     - `free_text_included: Literal[False]`
     - `data_layer: Literal["RAW", "DERIVED", "UNKNOWN"]`
     - `file_format: Literal["csv", "xlsx", "xls", "parquet", "unknown"]`
     - `parse_status: Literal["pending", "parsed", "error", "unknown"]`
     - `language: Literal["python", "r", "sas", "sql", "unknown"]`
     - `change_kind: Literal["initial", "edit", "rollback"]`
     - `relationship_type: Literal["DERIVED_FROM", "VERSION_OF", "JOINED_FROM", "SUBSET_OF", "UNKNOWN"]`
  5. **UTC ISO-8601 时间戳（`^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$`）与 64 位小写十六进制 SHA-256 摘要（`^[0-9a-f]{64}$`）**：
     覆盖 `file_sha256`、`current_code_sha256`、各历史修订 `code_sha256`、派生边 `locked_script_code_sha256` 以及整份清单规范化 `manifest_content_sha256`。

### 3.5 前端交互与防竞态状态机（`ScriptHistoryDrawer.tsx`, `ScriptView.tsx`, `ExportBar.tsx`）

1. **`ScriptView.tsx` + `ScriptHistoryDrawer.tsx`**：
   - 顶栏展示当前脚本版本与短哈希徽标（如 `v2 · sha256:8f3a1c2b`）及 `Version History` 按钮。
   - 抽屉内展示不可变修订时间线（`v1 initial`、`v2 edit`、`v3 rollback from v1`）、绑定该版本的派生数据集徽标、任意两版本双栏行号高亮 Diff（新增行绿色 `+`、删除行红色 `-`）以及一键追加式 `Rollback` 按钮。
   - 全程接入 `ProjectEpochCoordinator` 与 `ScriptScopedRequestGuard`：快速切换脚本或切换课题项目时自动中止在途请求并丢弃过期响应，所有按钮 loading 状态严格复位。
2. **`ExportBar.tsx`**：
   - 底栏按钮真实接通当前活跃项目 `manifest.json` 一键下载：无活跃项目时禁用并明确提示、下载中防重入、失败时内联错误提示、切换项目时自动中止旧请求并清空旧状态。

---

## 4. 级联删除与存储整洁性保障

- 删除单个脚本（`DELETE /api/scripts/{id}`）：事务内级联清除该脚本全部 `ScriptRevision` 记录，保留已生成派生集历史边上的 `script_revision_number` 与 `script_code_sha256` 审计指纹（`script_id` 安全置 `NULL`）。
- 删除整个项目（`DeletionCoordinator.delete_project`）：三阶段崩溃安全删除在 Phase 2 完整清除该项目下全部 `ScriptRevision`、`Script`、`DatasetLineage` 与 `Dataset`，零外键冲突、零孤儿行。
