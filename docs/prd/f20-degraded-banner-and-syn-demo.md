# PRD: PIS-F20 (`qitong/ICDE#20`) — 无工具降级提示横幅、对话异常结构化恢复卡与 `SYN-*` 合成演示项目一键体验

- **Tracking Issue**: [`qitong/ICDE#20`](https://github.com/qitong/ICDE/issues/20) (`PIS-F20`)
- **Branch & Baseline**: `feat/icde-20-degraded-syn-demo` branched cleanly from `origin/main` @ `f5b7444e592b7da25e2da2b0afa77ca471719cf3` (post PR #23 `a559621`, PR #24 `4ad0d2c` S1 Project Isolation, and PR #25 `f5b7444` S2 Clinical Codebook)
- **Deduplicated Ready Effort**: **`4.0h – 5.5h`** (tightened from legacy `7.0–10.0h` and `2026-12-07` `5.0–7.0h` review snapshot after deduplicating PR #23 and PR #24 deliverables at `0h`)
- **Delivery & Security Gate**:
  - **100% `SYN-*` Synthetic Data Only**: Zero real patient data across seeders, fixtures, tests, and UI flows.
  - **Isolated Worktree -> Draft PR Only**: No push to `main`, no merge, no deployment; subject to GitHub Actions CI green (`Backend` + `Frontend`) and same-HEAD heterogeneous independent review (**Codex**) prior to human review.
  - **Strict Orthogonality**: Strictly excludes `#6` (CONSORT / inclusion-exclusion), `#17` (already merged S2 codebook), `#4` (sandbox expansion), `#16` (remote credential bridging), and `#19`.

---

## 1. 去重边界对照表（相对 PR #23 / PR #24 / PR #25 基线 `f5b7444e`）

| 模块维度 | 已随 PR #23 / #24 / #25 合入并剔除（`0h` 重复计入） | 本卡（`PIS-F20`）保留的独立施工范围（`4.0h – 5.5h`） |
| --- | --- | --- |
| **对话异常零伪造保护** | PR #23 已物理删除 `generateMockResponse` 虚构统计回复，异常时输出纯文本 Zero-Mock 提示（`workspaceAsyncFlows.ts:436-455`）；PR #24 已清除初始状态 `mockFiles`（`ADSL.sas7bdat` 等）并建立静态假文件扫描测试（`s1WorkspaceIsolation.test.ts:42-84`）。 | 1) 失败路径将助手消息状态准确置为 `status: 'error'`（修复原 `COMPLETE_LAST_MESSAGE` 误标 `'complete'`）；<br>2) 后端 SSE `error` 帧统一输出结构化 `code`（`API_KEY_NOT_CONFIGURED` / `PROVIDER_DISABLED` / `LLM_STREAM_ERROR` 等，绝不回显密钥）；<br>3) 前端 `MessageBubble.tsx` 渲染结构化诊断操作卡，支持一键 **「重试（Retry）」** 与 **「打开模型设置（Open LLM Settings）」**。 |
| **无工具纯文本降级提示** | PR #23 在 `ICDE_TRIAL_MODE=1` 下默认禁启本地 `opencode serve` 子进程（`opencode_adapter.py:469-490`）。 | 1) `POST /api/chat/stream`（`mode="harness"`）首帧稳定下发 `execution_mode`（`opencode_harness` / `direct_llm_fallback` + `degraded_reason`），100% 向后兼容 `test_opencode_harness.py`；<br>2) 前端在 `executionMode === 'direct_llm_fallback'` 时于助手气泡顶部固定展示醒目黄色降级警示横幅，消除静默退回纯文本自由口算的科研误导风险。 |
| **右栏 `Capabilities` 抽屉与 `SYN-*` 一键演示** | PR #12 已提供 `GET /api/harness/status` 与 6 个 `icde-mcp` 工具；PR #23 已提供 CLI 幂等合成种子脚本 `backend/scripts/seed_syn_trial_data.py`（`SYN_SEED=20261204`, `RAW 0o444` 锁）；PR #25 升级了 `icde_inspect_dataset` 变量字典脱敏摘要（工具总数仍为 6 个）。 | 1) 提取共享服务 `backend/app/services/synthetic_demo_seeder.py`（`seed_syn_trial_data.py` 薄封装保持 100% 向后兼容），暴露幂等无损接口 `POST /api/projects/seed-synthetic-demo`（显式带 `[SYNTHETIC DEMO]` 标记、并发/连点安全、重申 `0o444`/`0o555` 锁、兼容 PR #24 `project_id` 隔离与 `TrialAuthMiddleware`）；<br>2) `GET /api/harness/status` 支持可选 `?project_id=` 统计当前课题受保护 RAW 表数；<br>3) 右栏 `ChatPanel.tsx` 新增 `Capabilities` 按钮与 `CapabilitiesDrawer.tsx`（与 `History` 抽屉互斥），展示 6 个 MCP 工具、`RAW 0o444` 状态及「一键加载合成演示项目（`SYN-*`）」按钮并经 `ProjectEpochCoordinator` 自动切入项目。 |
| **前端自动化回归门禁** | PR #24 已在 `.github/workflows/ci.yml` 挂载 `npm test`（`tsc + node --test` 运行纯 TS 工具单测与 1000-node 基准）。 | 轻量接入 `vitest`（`vitest.config.ts` + `npm test` 串联 `node --test` 与 `vitest run`，确保 PR #24/#25 零退化），新增针对降级横幅、错误操作卡、`Capabilities` 抽屉、连点幂等及伪造统计词条（`generateMockResponse`、`450 subjects`、`58.3`、`1,234`、`-2.45`、`p < 0.001`）双端零命中的自动化断言。 |
| **API 基地址配置** | PR #23 已在 `frontend/src/services/api.ts:29` 与 `vite.config.ts` 完成 `VITE_API_BASE_URL` 配置与回退。 | 已完成，0h 剔除。 |

---

## 2. 研究者痛点与产品价值

1. **消除“无工具纯文本自由口算”被误判为确定性脚本统计的风险**：
   - 在试用部署（`ICDE_TRIAL_MODE=1`）或本地未启动 `opencode serve` 但已配置外部 LLM API Key 时，现行 `/api/chat/stream`（`chat.py:200-260`）静默回退至无工具纯文本 `LLMService.stream_chat`，研究者无法分辨当前回答是否经过确定性脚本 / MCP 工具核验。
2. **对话失败从“纯文本报错死胡同”升级为“可操作恢复闭环”**：
   - 未配模型密钥或上游超时/报错时，现行气泡虽无伪造数字，但被标为 `complete` 且无交互出口；研究者需要一键「打开模型设置」补配密钥，或一键「重试」重放原问题与 `@` 引用。
3. **开箱即查看工具底座状态并一键体验 100% 合成 `SYN-*` 肿瘤试验项目**：
   - 研究者进入空白工作区时，无需手跑 CLI 脚本即可在右栏 `Capabilities` 抽屉核查 6 个临床数据工具与 `RAW 0o444` 原始数据防篡改锁状态，并一键幂等加载带 `[SYNTHETIC DEMO]` 标记的 `SYN-ONCO-2026` 合成队列（`SYN-SUBJ-0001..0100` `SYN_ADSL_v1` 及 `v2`/`ADAE`/`ADLB`/`FAS`）。

---

## 3. 功能与性能 / Web Service 规格拆解

### 3.1 功能 Feature（研究者可直接感知的产品能力：`F20-1` .. `F20-3`）

#### `F20-1` — 无工具纯文本降级警示横幅（Degraded Plain-LLM Warning Banner）
- 当助手消息收到 `execution_mode === 'direct_llm_fallback'` 时，在 `MessageBubble.tsx` 助手气泡顶部固定展示醒目琥珀色/黄色警示横幅：
  - 主提示文案明确告知：**「无工具纯文本降级模式（Direct LLM Fallback）：当前未连接 OpenCode 确定性工具底座，纯文本回答仅供参考，不可替代 Scripts 确定性脚本计算的临床统计结论。」**
  - 副文案展示后端下发的脱敏 `degraded_reason`（如 `ICDE_TRIAL_MODE` 禁用本地守护进程或 OpenCode 服务未启动）。
- 当 `execution_mode === 'opencode_harness'` 时不展示降级横幅，正常展示工具调用徽标与审批卡。

#### `F20-2` — 对话失败结构化诊断与一键恢复操作卡（Zero-Mock Error Recovery Card）
- 当 `/api/chat/stream` 返回 HTTP 非 200、SSE `error` 帧或网络中断时：
  - 助手消息状态设为 `status: 'error'`（绝不置为 `'complete'`），记录可读错误摘要、`errorCode`（如 `API_KEY_NOT_CONFIGURED`、`PROVIDER_DISABLED`、`LLM_STREAM_ERROR`）以及该轮原始 `retryPayload: { content, mentions }`。
  - `MessageBubble.tsx` 渲染红色/琥珀色结构化诊断卡：
    1. 清晰展示错误原因与 Zero-Mock 科研诚信声明（零伪造统计词条）；
    2. **「重试（Retry）」** 按钮：受 `state.isProcessing` 与 `ProjectEpochCoordinator` 保护，点击后在当前课题作用域下重新发起该轮 `content + mentions` 请求；
    3. **「打开模型设置（Open LLM Settings）」** 按钮：直接触发 `ChatPanel` 打开 `LLMSettingsModal`。

#### `F20-3` — 右栏 `Capabilities` 抽屉与一键加载 `[SYNTHETIC DEMO]` `SYN-*` 合成演示项目
- `ChatPanel.tsx` 顶栏新增 `Capabilities` 按钮（`Sparkles` 图标，`aria-label="Toggle capabilities drawer"`），与 `History` 历史会话抽屉严格互斥（打开其中一个自动关闭另一个）。
- `CapabilitiesDrawer.tsx` 展示三大分区：
  1. **执行底座与 `RAW 0o444` 守卫状态**：实时调用 `api.getHarnessStatus(state.currentProjectId)`，展示当前执行引擎状态（`OpenCode Harness Ready` vs `Direct LLM Fallback (No Tools)` + 诊断说明）及 `WorkspaceGuard` `RAW 0o444` 只读锁状态（受保护的 RAW 数据集计数）。
  2. **6 个 `icde-mcp` 临床数据工具清单**：逐项展示 `icde_list_datasets`、`icde_inspect_dataset`、`icde_list_scripts`、`icde_save_script`、`icde_derive_dataset`、`icde_request_approval` 的就绪状态徽标（OpenCode 就绪时为 `Ready`，否则为 `Fallback / Offline`）与简洁双语用途说明。
  3. **一键加载 `[SYNTHETIC DEMO]` 合成演示项目**：提供「加载合成演示项目（`SYN-*`）」按钮（含 `seeding` 防连点禁用态与错误提示条），调用 `POST /api/projects/seed-synthetic-demo` 后自动刷新项目列表、经 `switchProject(result.project.id)` 安全切入 `SYN-ONCO-2026` 并刷新 `HarnessStatus`。

---

### 3.2 性能 / Web Service 与工程验收子项（契约、幂等、隔离与测试门禁：`F20-4` .. `F20-6`）

#### `F20-4` — `/api/chat/stream` 执行模式首帧与结构化错误码 SSE 契约
- 请求 `POST /api/chat/stream`：
  - 先执行既有 S1 `validate_chat_project_scope`（缺省/空白 `project_id` 立即 Fail-Closed 返回 `HTTP 422 PROJECT_SCOPE_REQUIRED`）。
  - 当 `request.mode == "harness"` 时：
    - 若 `HarnessStatus.available == True`：SSE 第一帧固定为：
      ```json
      {"type": "execution_mode", "execution_mode": "opencode_harness", "degraded_reason": null}
      ```
      随后流式输出 `adapter.stream_turn(...)` 的既有事件（`tool_call`、`workspace_event`、`approval_required`、`content`、`done` / `error`）。
    - 若 `HarnessStatus.available == False`：SSE 第一帧固定为：
      ```json
      {"type": "execution_mode", "execution_mode": "direct_llm_fallback", "degraded_reason": "<sanitized reason>"}
      ```
      随后回退至 `llm_service.stream_chat(...)`。
  - 直接 LLM 流失败时，将异常分类映射为结构化错误码并清洗潜在密钥片段：
    - 未配置 API Key -> `code: "API_KEY_NOT_CONFIGURED"`
    - Provider 被禁用 -> `code: "PROVIDER_DISABLED"`
    - 未知 Provider / 参数校验错误 -> `code: "INVALID_PROVIDER_CONFIG"`
    - 跨项目/权限错误 -> `code: "CONVERSATION_PROJECT_MISMATCH"`
    - 上游流式调用异常 -> `code: "LLM_STREAM_ERROR"`
  - 向后兼容性：`backend/tests/test_opencode_harness.py` 全部既有 SSE 断言 100% 原样通过。

#### `F20-5` — 幂等无损合成演示种子接口 `POST /api/projects/seed-synthetic-demo` 与 `?project_id=` 状态扩展
- 共享服务 `backend/app/services/synthetic_demo_seeder.py`：
  - `SYN_STUDY_ID = "SYN-ONCO-2026"`，`SYN_SEED = 20261204`。
  - `SYN_PROJECT_DESCRIPTION = "[SYNTHETIC DEMO] [100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] Synthetic NSCLC Cohort Demo (SYN-SUBJ-0001..SYN-SUBJ-0120)"`（显式包含 `[SYNTHETIC DEMO]` 水印）。
  - 进程内线程锁 `_SEED_LOCK` + 数据库存在性检查保证并发/连点幂等：
    - 首次创建返回 `status = "seeded"`，生成 4 张 RAW 表（`SYN_ADSL_v1` `N=100` `SYN-SUBJ-0001..0100`、`SYN_ADSL_v2` `N=120`、`SYN_ADAE_v1`、`SYN_ADLB_v1`）、3 个 `syn_*` 转换脚本、1 张派生表 `SYN_ADSL_FAS_v2`，并对所有 RAW 文件施加 `0o444`、目录施加 `0o555` 只读锁。
    - 重复或并发调用返回 `status = "already_seeded"` 与完全相同的 `project_id`，同时确保项目描述包含 `[SYNTHETIC DEMO]` 并重申 `WorkspaceGuard.lock_raw_dataset_files()` `0o444` / `0o555` 只读锁。
  - HTTP 接口 `POST /api/projects/seed-synthetic-demo` **绝不接受** `reset` 参数，防止任何线上误删风险；严格使用 `projects.py:_resolve_active_upload_dir()` 与 `TrialAuthMiddleware` 统一鉴权。
  - `GET /api/harness/status` 新增可选查询参数 `project_id: Optional[str] = Query(None)`：传入非空 `project_id` 时，`protected_raw_datasets` 统计该课题下的 RAW 数据集数量；未传时保持全局统计行为 100% 向后兼容。

#### `F20-6` — 前端 `vitest` 运行器接入与双端零伪造自动化回归门禁
- `frontend/package.json` 接入 `vitest`（配合轻量渲染/DOM 断言），`npm test` 串联执行既有 `tsc + node --test` 套件与 `vitest run`，使 `.github/workflows/ci.yml` 中的 `npm test` 自动执行双套件验证且既有 S1/S2 单测与 1000-node 基准零退化。

---

## 4. 100% `SYN-*` 正向与负向自动化验收矩阵（P1–P3 / N1–N3）

| 编号 | 类型 | 验收场景（100% `SYN-*` 合成数据） | 自动化预期结果 |
| --- | --- | --- | --- |
| **P1** | 正向 | OpenCode Harness 就绪（`available=True`）时在 `SYN-*` 项目下请求 `POST /api/chat/stream`（`mode="harness"`） | 首帧 `type=="execution_mode"`, `execution_mode=="opencode_harness"`, `degraded_reason is None`；后续 `tool_call`/`content`/`done` 正常且 `test_opencode_harness.py` 全量通过；前端不展示黄色降级横幅。 |
| **P2** | 正向 | OpenCode 未就绪（如 `ICDE_TRIAL_MODE=1` 默认禁启本地二进制，`available=False`）但已配置合成测试 Provider 密钥时请求 `POST /api/chat/stream`（`mode="harness"`） | 首帧 `type=="execution_mode"`, `execution_mode=="direct_llm_fallback"`, `degraded_reason` 非空且无密钥泄露；前端助手气泡顶部展示黄色无工具纯文本降级警示横幅。 |
| **P3** | 正向 | 打开右栏 `Capabilities` 抽屉核查 6 工具与 `RAW 0o444` 状态，并连续两次调用/点击加载 `SYN-*` 合成演示项目 | 抽屉准确展示 6 个 `icde-mcp` 工具与 `RAW 0o444` 守卫状态；连续两次请求分别返回 `seeded` 与 `already_seeded` 且 `project_id` 完全一致；项目描述含 `[SYNTHETIC DEMO]`，受试者 ID 100% 匹配 `^SYN-SUBJ-\d{4}$`（含 `SYN_ADSL_v1` `SYN-SUBJ-0001..0100`），所有 `RAW` 文件 `0o444` / 目录 `0o555`；前端经 `ProjectEpochCoordinator` 自动切换至该项目。 |
| **N1** | 负向 | 未配模型密钥或上游抛错时发送 `"analyze baseline demographics and efficacy endpoint"` | 后端返回结构化错误帧（如 `code=="API_KEY_NOT_CONFIGURED"`），前端消息状态为 `'error'`，渲染「重试」与「打开模型设置」按钮并可触发对应回调；运行时响应与 `frontend/src` 源码中 `generateMockResponse`、`450 subjects`、`58.3`、`1,234`、`-2.45`、`p < 0.001` 命中数严格为 **0**。 |
| **N2** | 负向 | `ICDE_TRIAL_MODE=1` 启用鉴权下，无凭证请求 `POST /api/projects/seed-synthetic-demo` 与 `POST /api/chat/stream` | 统一被 `TrialAuthMiddleware` 拦截返回 `HTTP 401`，数据库项目/数据集行数为 0、磁盘零文件写入。 |
| **N3** | 负向 | PR #24 项目空间隔离与 `RAW 0o444` 防篡改校验 | 对种子生成的任一 `RAW` CSV 尝试写入/删除抛出 `PermissionError`（非 root）；另建空白项目 `SYN-PROJ-EMPTY` 查询数据集/脚本/会话与 `SYN-ONCO-2026` 零串扰；`POST /api/chat/stream` 缺省 `project_id` 时严格返回 `HTTP 422 PROJECT_SCOPE_REQUIRED`。 |
