# PRD: `PIS-C23` — 脚本静态 AST 契约检查器与下游派生数据集修订影响清单

- **Tracking**: `PIS-C23`（功能 Feature）
- **Authorization**: Owner Qitong (`Plannotator msg_01MA99DZGDCKBBRGQZH0GH03KM`); frozen spec SHA-256 `e28ab87beb49d720f8a02416a2e855c38edc277820a936da28dcd7f2a1fe4aaf`
- **Branch Baseline**: `qitong/icde-c23-script-ast-contract` synced to `origin/main@fd63e0b8421621133940c0c6aba2669aab8ffc24`
- **Feature List**: [docs/prd/ICDE-C23-script-ast-contract-feature-list.md](./ICDE-C23-script-ast-contract-feature-list.md)
- **Delivery**: Isolated Draft PR only — no merge, no push to `main`, no remote deployment

---

## 1. 背景与研究者可见问题

研究者在脚本元数据页需要核对转换脚本的入口函数契约（参数、默认值、返回类型与 docstring），并立刻看到当前课题内哪些下游 `DERIVED` 数据集仍锁定在旧修订、已对齐最新修订，或处于 `Stale（待重算）`。现有 `ScriptMetadataView` 使用 `setTimeout(1500ms)` 伪造 “Generate with AI”，既不能静态解析真实源码，也不能展示派生集锁定修订影响。

`PIS-C23` 作为**功能 Feature**，向研究者提供：

1. **只读静态 AST 契约预览**：入口函数签名、检查修订 `r{N}` 与短 SHA-256、参数表（参数名 / 类型注解 / 必填可选 / 默认值 / Docstring 说明）与返回契约。
2. **显式确认写入脚本契约元数据**：仅在检查**当前修订**且解析出有效入口函数时，允许把 `parameters_schema` / `returns_schema`（以及可选 docstring `description`）写入脚本元数据；保存时必须携带检查时的 `expected_revision_number` 与 `expected_code_sha256`，不匹配则 HTTP 409 并要求重新检查；不改 `code`，不新增 `ScriptRevision`。
3. **下游派生数据集锁定修订影响清单（只读）**：汇总绑定该脚本的同课题 `DERIVED` 数据集，区分 `对齐当前修订` / `锁定旧修订` / `Stale`，并支持跳转数据集详情。

---

## 2. 非目标（Non-Goals & Hard Red Lines）

1. **零执行红线**：契约检查只使用 Python 标准库 `ast.parse(source, mode="exec")` 与 AST 节点检查。严禁 `exec` / `eval` / `compile` 执行、`importlib`、`__import__`、`subprocess`、`ScriptExecutor`，也不得为 import 写入临时 `.py` 文件。顶层对抗代码（`raise RuntimeError(...)`、`os.system(...)`、`while True: pass`、文件 I/O）不得被执行。
2. **`#4` 沙箱执行门禁保持不动**：本特性不运行脚本、不做试验数据预览跑数。
3. **`#19` 外发门禁保持不动**：不导出 `.py` 源码包，不新增外部导出通道。
4. **不自动批量重派生**：影响清单只读展示锁定修订与 stale 状态，不触发 batch re-derivation。
5. **100% 合成数据**：开发、测试与演示夹具仅使用 `SYN-*` 标识符，零真实患者数据。
6. **已合并与共享文件隔离**：不修改已合入 main 的锁库清单对比文件，以及 `AppContext.tsx`、`api.ts`、`types/index.ts`、`frontend/package.json`。

---

## 3. 核心设计

### 3.1 零执行静态契约提取（工程子项）

- 入口函数选择：优先与 `script.name` 精确同名的顶层函数，否则 `transform` / `main` / `run`，否则第一个公开顶层函数，否则仅存在 `_` 前缀函数时取第一个顶层函数。
- 无顶层函数时返回 `parse_status="no_entry_function"`、HTTP 200，不升为 500。
- `SyntaxError` / 空字节 / `ValueError` 返回 HTTP 200 + `parse_status="syntax_error"` 与精确 `lineno` / `offset` / `text`，不写库，已保存元数据保持不变；下游影响清单仍返回。
- 参数覆盖 positional-only、标准、`*vararg`、keyword-only、`**kwarg`；默认值只做有界 `ast.unparse`，绝不求值。JSON 可序列化且可 UTF-8 编码的字面量可进入 `default_value`；bytes / ellipsis / set / complex / 孤立 surrogate 字符串等仅保留静态 `default_repr`，接口仍返回 HTTP 200。所有对外文本字段（docstring、摘要、注解、诊断、schema 描述等）在响应前做 UTF-8/JSON 安全转义。
- 同名入口以后一次顶层定义为准；仅模块作用域内的后续赋值、导入或其他绑定覆盖入口名时返回 `no_entry_function`。函数定义时求值的 decorator、默认值与注解中的模块级绑定同样视为覆盖。class / 函数局部同名不会视为模块重绑定。
- `ValueError` / NUL 诊断必须按 `\n` / `\r\n` / `\r` 给出 NUL 所在行、列与该行文本。

### 3.2 课题作用域只读接口（工程子项）

`GET /api/scripts/{script_id}/contract-inspection?project_id=...&revision_number=...`

- 缺失/空白 `project_id` → HTTP 422 `PROJECT_SCOPE_REQUIRED`。
- 未知脚本、`script.project_id IS NULL`、或跨课题 → HTTP 404。
- 指定历史 `revision_number` 且不属于 `(script_id, project_id)` → HTTP 404。
- 接口只读：不写 SQLite、不创建/修改 `ScriptRevision`、不触碰 `uploads/` 或 `RAW 0o444` 文件。
- `ICDE_TRIAL_MODE=1` 未认证请求 → HTTP 401 且零写库。

### 3.3 下游派生修订影响分类

仅统计 `Dataset.project_id == required_project_id` 且 `Dataset.type == DERIVED` 的数据集，合并 `DatasetLineage.script_id` 边与遗留 `Dataset.script_id` 行，按 `dataset.id` 去重。

`alignment_status`：

- `dataset.is_stale` → `stale`（UI：`Stale（待重算）`，若锁定旧修订仍展示 `rK`）
- 锁定修订等于当前修订且 SHA 匹配或未记录 SHA → `aligned_latest`（UI：`对齐当前修订 r{N}`）
- 否则 → `locked_older_revision`（UI：`锁定旧修订 r{K}` 或 `未记录修订锁`）

排序：`stale` → `locked_older_revision` → `aligned_latest`，再按 `(dataset_name.lower(), dataset_id)`。

### 3.4 前端交互与异步竞态（工程子项）

- 进入脚本元数据页自动拉取只读检查；支持手动重检与修订下拉（当前 `r{latest}` 与历史 `r1..rN`）。
- 语法错误时展示 `行 X, 列 Y` 诊断，禁用应用按钮，保留已保存契约。
- `ScriptContractInspectionGuard` 以 `(projectId, scriptId, revisionNumber)` + 单调 `requestSeq` + `AbortController` 丢弃过期响应；`projectA -> pending projectB -> null`、切换脚本或修订时立即中止在途请求并清空空作用域状态。

---

## 4. 验收夹具（100% SYN-*）

- `SYN-SCRIPT-AST-01`：`derive_syn_fas(df, min_age=18, arm="SYN-A")` 静态提取；`SYN_FAS_IA1` 锁定 `r1`，`SYN_FAS_FINAL` 对齐 `r2`，另含 stale 派生集；确认写入后 `ScriptRevision` 计数保持 `2`。
- `SYN-SCRIPT-AST-02`：对抗脚本零执行、语法错误诊断、422/404/401 隔离、异步竞态丢弃、RAW `0o444` 与修订链字节级不变。
- `SYN-SCRIPT-AST-03`：与已合并目录树、变量字典、脚本修订、血缘、只读事件时间轴和锁库清单对比只读目录读取联合验收；跨课题 404 隔离；检查前后 RAW `0o444` 与 SHA-256 不变。
