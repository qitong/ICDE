# PRD: PIS-F20 (`qitong/ICDE#20`) — 无工具降级提示横幅、对话异常结构化恢复卡与 `SYN-*` 合成演示项目一键体验

- **Tracking Issue**: [`qitong/ICDE#20`](https://github.com/qitong/ICDE/issues/20) (`PIS-F20`)
- **Branch & Baseline**: `feat/icde-20-degraded-syn-demo` — 初建基线 `origin/main` @ `f5b7444e592b7da25e2da2b0afa77ca471719cf3` (post PR #23 `a559621`, PR #24 `4ad0d2c` S1 Project Isolation, and PR #25 `f5b7444` S2 Clinical Codebook) / 当前合并基线 `origin/main` @ `59c9ec68a97c6966dcc82626673fc46466133275` (已无损合并 PR #27 F22 `SYN-LINEAGE-DEMO`)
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
- 当助手消息收到 `execution_mode === 'direct_llm_fallback'` 时，在 `MessageBubble.tsx` 助手气泡顶部固定展示醒目琥珀色/黄色警示横幅，并将 `execution_mode` 与脱敏后的 `degraded_reason` 持久化写入 `chat_messages` 表，确保刷新页面或从历史会话抽屉重开会话（`GET /api/chat/conversations/{id}`）后黄色降级警示条完整保留回放：
  - 主提示文案明确告知：**「无工具纯文本降级模式（Direct LLM Fallback）：当前未连接 OpenCode 确定性工具底座，纯文本回答仅供参考，不可替代 Scripts 确定性脚本计算的临床统计结论。」**
  - 副文案展示后端下发的白名单/脱敏 `degraded_reason`（严禁拼接 `OPENCODE_SERVER_URL` 原文、URL userinfo 或私网 IP/端口）。
- 当 `execution_mode === 'opencode_harness'` 时不展示降级横幅，正常展示工具调用徽标与审批卡。

#### `F20-2` — 对话失败结构化诊断与一键恢复操作卡（Zero-Mock Error Recovery Card）
- 当 `/api/chat/stream` 返回 HTTP 非 200、SSE `error` 帧、或 SSE 流在未收到 `done` 帧前意外提前 EOF（`STREAM_TRUNCATED`）时：
  - 助手消息状态设为 `status: 'error'`（绝不置为 `'complete'`），记录经脱敏的可读错误摘要、`errorCode`（如 `API_KEY_NOT_CONFIGURED`、`PROVIDER_DISABLED`、`UNKNOWN_PROVIDER`、`CONFIGURATION_ERROR`、`LLM_STREAM_ERROR`、`STREAM_TRUNCATED`）以及该轮原始 `retryPayload: { content, mentions }`。
  - `MessageBubble.tsx` 渲染红色结构化诊断卡：
    1. 清晰展示错误原因与 Zero-Mock 科研诚信声明（零伪造统计词条、零凭据/内网 URL 泄露）；
    2. **「重试（Retry）」** 按钮：受 `state.isProcessing` 与 `ProjectEpochCoordinator` 保护，点击后在当前课题作用域下重新发起该轮 `content + mentions` 请求；
    3. **「打开模型设置（Open LLM Settings）」** 按钮：直接触发 `ChatPanel` 打开 `LLMSettingsModal`。

#### `F20-3` — 右栏 `Capabilities` 抽屉与一键加载 `[SYNTHETIC DEMO]` `SYN-*` 合成演示项目
- `ChatPanel.tsx` 顶栏新增 `Capabilities` 按钮（`Sparkles` 图标，`aria-label="Toggle capabilities drawer"`），与 `History` 历史会话抽屉严格互斥（打开其中一个自动关闭另一个）。
- `CapabilitiesDrawer.tsx` 展示三大分区：
  1. **执行底座与 `RAW 0o444` 守卫状态**：通过单调序号 + `AbortController` 防乱序协调器（`HarnessStatusRequestTracker`）与课题作用域绑定状态调用 `api.getHarnessStatus(state.currentProjectId)`；切换课题时立即清空上一课题旧状态，若状态请求失败（如 404 / 网络异常）则清空旧状态并在抽屉顶部展示显式错误告警条与一键重试按钮；成功时展示当前执行引擎状态（`OpenCode 就绪` vs `纯文本降级模式` + 白名单诊断说明）及 `WorkspaceGuard` `RAW 0o444` 只读锁状态（严格校验 `workspace_root` 目录包含、全路径零 symlink 且磁盘非可写权限位的受保护 RAW 数据集计数）。
  2. **6 个 `icde-mcp` 临床数据工具清单**：逐项展示 `icde_list_datasets`、`icde_inspect_dataset`、`icde_list_scripts`、`icde_save_script`、`icde_derive_dataset`、`icde_request_approval` 的就绪状态徽标与简洁双语用途说明。
  3. **一键加载 `[SYNTHETIC DEMO]` 合成演示项目**：提供「加载合成演示项目（`SYN-*`）」按钮（含 `seeding` 防连点禁用态、单调请求序号与课题切换纪元防护的结果/错误提示条：切换课题或切至无项目态时立即清空旧结果与旧错误，且切走后迟到的非 `AbortError` 失败响应亦静默丢弃），调用 `POST /api/projects/seed-synthetic-demo` 后自动刷新项目列表、经 `switchProject(result.project.id)` 安全切入 `SYN-ONCO-2026` 并刷新 `HarnessStatus`。

---

### 3.2 性能 / Web Service 与工程验收子项（契约、幂等、隔离与测试门禁：`F20-4` .. `F20-6`）

#### `F20-4` — `/api/chat/stream` 执行模式首帧、持久化回放、提前 EOF 拒止与全链路脱敏错误码契约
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
      {"type": "execution_mode", "execution_mode": "direct_llm_fallback", "degraded_reason": "<whitelisted/sanitized reason>"}
      ```
      随后回退至 `llm_service.stream_chat(...)`。
  - **统一结构化错误码与全链路脱敏（落库写 + 历史接口读 + SSE 帧）**：
    - 未配置 API Key -> `code: "API_KEY_NOT_CONFIGURED"`
    - Provider 被禁用 -> `code: "PROVIDER_DISABLED"`
    - 未知 Provider -> `code: "UNKNOWN_PROVIDER"`
    - 其他配置参数校验异常 -> `code: "CONFIGURATION_ERROR"`
    - 跨项目/权限错误 -> `code: "CONVERSATION_PROJECT_MISMATCH"` / `"PROJECT_SCOPE_REQUIRED"`
    - OpenCode 运行时异常 -> `code: "OPENCODE_UNAVAILABLE"` / `"RAW_DATASET_VIOLATION"` / `"HARNESS_STREAM_ERROR"`
    - 上游 LLM 流式调用异常 -> `code: "LLM_STREAM_ERROR"`
    - 前端 SSE 非 Abort 提前 EOF（未收到 `done` 或 `error` 终态帧） -> `code: "STREAM_TRUNCATED"`
    - `normalize_error_code` 在适配器事件翻译、SSE 错误帧下发、落库写与历史会话读全链路严格校验错误 `code` 白名单（未知或未受信任的上游 `code` 统一规范化为 `OPENCODE_SESSION_ERROR`，彻底阻断错误码字段夹带凭据泄露）；对可识别异常类别优先返回白名单固定安全摘要，`sanitize_diagnostic_message` 在落库前与 `GET /api/chat/conversations/{id}` 读出时双重剥离任意带 scheme URL、userinfo（`user:pass@host`）、私网/回环 IPv4、方括号/裸 IPv6（如 `[fd00::1]:8080/internal`）、无 scheme 主机端口或内网后缀端点（如 `internal-api.local:8443/private`）、绝对文件路径（如 `/private/...`）、`Bearer`/`Basic` 头、`sk-*` 令牌及 `key=`/`api_key=`/`token=`/`secret=`/`password=` 等敏感键值。
  - `chat_messages` 表新增 `execution_mode`、`degraded_reason`、`error_code` 可空列（`init_db()` 自动兼容存量 SQLite 迁移），保证重开历史会话后降级横幅与错误码完整回放。
  - 向后兼容性：`backend/tests/test_opencode_harness.py` 全部既有 SSE 断言 100% 原样通过。

#### `F20-5` — 幂等无损、防同名劫持、跨进程安全合成种子接口 `POST /api/projects/seed-synthetic-demo` 与 `?project_id=` 状态扩展
- 共享服务 `backend/app/services/synthetic_demo_seeder.py`：
  - `SYN_STUDY_ID = "SYN-ONCO-2026"`，`SYN_SEED_KEY = "SYN-ONCO-2026-v1"`（持久化于 `projects.synthetic_seed_key` `UNIQUE` 列），`SYN_SEED = 20261204`。
  - `SYN_PROJECT_DESCRIPTION = "[SYNTHETIC DEMO] [100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] Synthetic NSCLC Cohort Demo (SYN-SUBJ-0001..SYN-SUBJ-0120)"`。
  - **防劫持同名用户项目、零启发式清单绑定与保留字段保护**：严格基于 `Project.synthetic_seed_key == "SYN-ONCO-2026-v1"`（`UNIQUE`）与 `Project.synthetic_seed_manifest`（`version == 1`，持久化 4 张官方 RAW 表、1 张官方派生表与 3 个官方脚本的精确 UUID 及 64 位小写十六进制 CSV SHA-256 指纹）识别官方资产，**彻底禁止任何凭可编辑字段（`name` / `study_name` / `description`）的启发式接管**；普通创建/更新接口（`ProjectCreate` / `ProjectUpdate`）开启 `extra="forbid"` 拒绝 `synthetic_seed_key`、`synthetic_seed_manifest` 及任何未知字段（返回 **`HTTP 422`**；仅对 F22 只读响应字段 `is_verified_synthetic_lineage_demo` 作 `exclude=True` 无副作用忽略以兼容 F22 伪标防御契约）；若数据库中已存在同名 `"SYN-ONCO-2026"` 非合成用户项目，返回 **`HTTP 409 Conflict`（`code: "SYNTHETIC_PROJECT_NAME_CONFLICT"`）**；当 `synthetic_seed_manifest` **缺失、为空、无法解析或 ID 映射结构无效（`_parse_seed_manifest_strict` 返回 `None`）**时，官方资产 ID 清单视为空集——若项目内存在任何占用 5 个官方保留数据集名或 3 个官方保留脚本名的既有行，一律严格 Fail-Closed 返回 **`HTTP 409 Conflict`（`code: "SYNTHETIC_ASSET_CONFLICT"`）**，零修改数据库行与磁盘文件；仅当项目内零保留名资产占位时，允许分配全新官方 ID 从零播种并写入完整 `version == 1` 清单（返回 **`HTTP 200` / `status = "seeded"`**）；当 `synthetic_seed_manifest` **可解析且官方 ID 映射完整，但版本号不为 `1`（`version != 1`）或任意官方资产 SHA-256 缺失/非法/与磁盘不匹配**时，保留已登记官方 ID 进行碰撞保护与原位原子修复（仍对任何未登记于清单却占用保留名的非官方行返回 **`HTTP 409 Conflict`（`code: "SYNTHETIC_ASSET_CONFLICT"`）**），并重写完整的 `version == 1` 清单与标准 SHA-256。
  - **暂存先行、原位保留官方 ID、提交前加锁与单事务原子自愈**：校验器强制核验清单 `version == 1` 且全部 5 个官方数据集均具备合法 64 位小写 hex SHA-256 并与磁盘字节（及 `SYN_SEED = 20261204` 标准 RAW 指纹）精确相等，**绝不将磁盘未校验字节反写提升为官方指纹**；任一缺失或不匹配均进入基于固定种子的暂存重建：先在系统临时暂存目录完成全部 CSV 解析与 `commit=False` 的 `SYN_ADSL_FAS_v2` 派生，原位保留既有官方 `Dataset.id` / `DatasetFile.id`（用户派生表 `source_dataset_id` 与 `DatasetLineage` 100% 不断裂），切换目录后**在最终 `session.commit()` 之前**完成全部 `0o444`/`0o555` 加锁与校验，最后执行唯一一次 `session.commit()`（提交前任一步异常均完整回滚 DB 并恢复旧备份，0 DB/磁盘分叉、0 孤儿目录；提交成功后严禁回滚磁盘，备份清理异常仅记日志不影响已提交一致性）。
  - **跨进程 + 进程内并发幂等**：结合系统临时目录跨进程 `fcntl.flock`（绝不在 `UPLOAD_DIR` / `backend/uploads` 遗留锁文件）、`threading.RLock` 与 `UNIQUE(synthetic_seed_key)` `IntegrityError`/busy 重读机制，多进程同时首次 POST 仅创建唯一项目且全部返回 `HTTP 200`。
  - **严格拒绝破坏性参数**：`POST /api/projects/seed-synthetic-demo` 对任何传入 `reset` query 参数或非空未知 JSON body（如 `{"reset": true}`）严格 Fail-Closed 返回 **`HTTP 422`**。
  - `GET /api/harness/status` 支持可选查询参数 `project_id: Optional[str] = Query(None)`：传入非空 `project_id` 时先校验项目存在性（不存在返回 **`HTTP 404`**），并严格校验该课题下位于 `workspace_root` 内、全路径零 symlink 且磁盘具备只读权限（非写权限位）的受保护 RAW 数据集数量；缺省参数时保持全局统计兼容行为。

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
