# Feature List & Verification Matrix: `PIS-C23`

- **PRD**: [docs/prd/ICDE-C23-script-ast-contract-prd.md](./ICDE-C23-script-ast-contract-prd.md)
- **Classification**: **功能 Feature**（研究者可见的脚本契约预览、显式元数据确认写入、下游派生修订影响清单）
- **Branch Baseline**: `qitong/icde-c23-script-ast-contract` synced to `origin/main@fd63e0b8421621133940c0c6aba2669aab8ffc24`

---

## 1. `[用户可见功能]`（`C23-1 .. C23-3`）

| ID | 类别 | 功能描述 | 核心实现文件 | 自动化验收测试（`100% SYN-*`） |
|---|---|---|---|---|
| **C23-1** | `[用户可见功能]` | **脚本元数据页只读静态 AST 契约预览**：替换伪造 `Generate with AI`；展示入口函数签名、检查修订 `r{N}` 与短 SHA-256、参数表与返回契约；支持当前/历史修订下拉与手动重检。 | `frontend/src/components/workspace/ScriptMetadataView.tsx`<br>`frontend/src/services/scriptContractApi.ts`<br>`backend/app/services/script_ast_inspector.py`<br>`backend/app/routers/scripts.py` | `backend/tests/test_c23_script_ast_contract.py`<br>`frontend/tests/fC23ScriptAstContract.test.tsx` |
| **C23-2** | `[用户可见功能]` | **显式确认写入脚本契约元数据**：仅当前修订且解析成功时可点击“确认更新至脚本契约”，经现有 `PUT /api/scripts/{id}?project_id=...` 写入 `parameters_schema` / `returns_schema`（及可选 description），不改 `code`、不新增 `ScriptRevision`。语法错误时禁用写入并保留已保存契约。 | `frontend/src/components/workspace/ScriptMetadataView.tsx`<br>`backend/app/routers/scripts.py` | `backend/tests/test_c23_script_ast_contract.py`<br>`frontend/tests/fC23ScriptAstContract.test.tsx` |
| **C23-3** | `[用户可见功能]` | **下游派生数据集锁定修订影响清单（只读）**：汇总同课题绑定该脚本的 `DERIVED` 数据集，展示 `对齐当前修订` / `锁定旧修订` / `Stale（待重算）` 计数与行状态，并提供“跳转数据集详情”。 | `frontend/src/components/workspace/ScriptMetadataView.tsx`<br>`backend/app/routers/scripts.py` | `backend/tests/test_c23_script_ast_contract.py`<br>`frontend/tests/fC23ScriptAstContract.test.tsx` |

---

## 2. `[性能/安全工程]`（`C23-4 .. C23-6`）

| ID | 类别 | 工程契约、错误码与安全红线 | 核心实现文件 | 自动化验收测试（`100% SYN-*`） |
|---|---|---|---|---|
| **C23-4** | `[性能/安全工程]` | **零执行 `ast.parse` 静态提取**：仅标准库 AST；对抗顶层代码不执行；`SyntaxError` 返回 HTTP 200 诊断而非 500；无入口函数返回 `no_entry_function`。 | `backend/app/services/script_ast_inspector.py` | `backend/tests/test_c23_script_ast_contract.py` |
| **C23-5** | `[性能/安全工程]` | **课题作用域隔离与只读不变性**：缺失 `project_id` → 422；跨课题 / 未归属 / 未知脚本 / 未知修订 → 404；`ICDE_TRIAL_MODE=1` 未认证 → 401 且零写库；检查前后 `ScriptRevision` 链、RAW `0o444` 与 SHA-256 不变。 | `backend/app/routers/scripts.py` | `backend/tests/test_c23_script_ast_contract.py` |
| **C23-6** | `[性能/安全工程]` | **异步过期响应取消**：`ScriptContractInspectionGuard` 在切换脚本、修订或 `projectA -> pending projectB -> null` 时中止在途请求，丢弃迟到成功/失败，loading 不卡住。 | `frontend/src/utils/scriptRevisions.ts`<br>`frontend/src/components/workspace/ScriptMetadataView.tsx` | `frontend/src/utils/__tests__/scriptRevisions.test.ts`<br>`frontend/tests/fC23ScriptAstContract.test.tsx` |
| **C23-7** | `[跨卡联合回归]` | **已合并目录树 / 变量字典 / 脚本修订 / 血缘 / 只读事件时间轴 / 锁库清单对比只读目录正交验收**：C23 检查前后这些只读接口结果保持一致；跨课题脚本、字典、目录树、时间轴与数据集列表均隔离；RAW `0o444` 与 SHA-256 不变。 | `backend/app/routers/scripts.py` | `backend/tests/test_c23_script_ast_contract.py` |

---

## 3. 非目标

- 不执行 `exec` / `eval` / `import` / subprocess（`#4` 沙箱门禁不动）。
- 不做试验数据预览跑数。
- 不导出 `.py` 文件（`#19` 门禁不动）。
- 不自动批量重派生下游数据集。
