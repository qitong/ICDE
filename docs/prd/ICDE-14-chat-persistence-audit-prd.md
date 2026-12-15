# PRD: PIS-F14 (`qitong/ICDE#14`) — 会话工具与审批状态持久化恢复、Token/延迟可观测日志与异常载荷脱敏

- **Tracking Issue**: [`qitong/ICDE#14`](https://github.com/qitong/ICDE/issues/14) (`PIS-F14`)
- **Feature Classification (`2026-12-04` Standard)**: **性能 Feature（Web Service 会话状态持久化可靠性、Token/延迟可观测性与日志脱敏）**
- **Branch Baseline**: `feat/icde-14-chat-persistence-audit` branched cleanly from `origin/main` (`5cef0501def2ed01f2c4eeb549ad8f0264d4c7f2`)
- **Owner Authorization Record (`2026-12-14`)**:
  - Freeze Batch: `reviewVersion=2026-12-14-4c6adcdc61ac` ([`qitong/ICDE#14#issuecomment-7688096796`](https://github.com/qitong/ICDE/issues/14#issuecomment-7688096796))
  - Authorized Effort & Delivery Gate: **`5.0h – 7.0h`**, **isolated child worktree to Draft PR only** (`100% SYN-*` synthetic data verification + GitHub Actions CI green; **NO merge, NO remote deployment, NO push to `main`**)

---

## 1. 背景痛点、基线差距与严格物理边界

### 1.1 现有基线（`origin/main@5cef0501`）的工程缺口
在既有 PR #12（OpenCode Harness & `icde-mcp`）、PR #24（`#3` S1 项目作用域隔离）、PR #25（`#17` S2 临床变量字典）与 PR #26（`#20` 降级横幅与错误恢复卡片）合入后，对话链路仍存在三项 Web Service 可靠性与可观测性缺口：
1. **工具调用卡片与 PI 审批状态仅驻留前端内存态**：
   - SSE 流式过程中产生的 `tool_call`（如 `icde_inspect_dataset`、`icde_derive_dataset`）和 `approval_required`（`icde_request_approval` 及决议结果 `approved` / `rejected`）仅通过前端 `UPSERT_LAST_MESSAGE_TOOL_CALL` / `UPSERT_LAST_MESSAGE_APPROVAL` 保存在 React 内存态。
   - 一旦研究者刷新浏览器或从历史抽屉重新切回会话（调用 `GET /api/chat/conversations/{conversation_id}`），`ChatMessageResponse` 仅返回纯文本 `content`，导致历史工具执行轨迹与已决议/待决议审批卡片全部丢失。
2. **缺乏单轮（Turn）粒度 Token 与端到端延迟可观测审计日志**：
   - 既有 `chat_messages.tokens_used` 仅在非流式接口部分填充，流式与 Harness 模式缺乏 `prompt_tokens`、`completion_tokens`、`total_tokens`、`token_source`（`provider` vs `estimated`）、端到端耗时 `turn_latency_ms` 以及本轮关联产物（`dataset_ids` / `script_ids`）的结构化持久化与本地审计视图。
3. **超长工具/异常载荷（`>100KB`）缺乏统一双层密钥脱敏与字节边界截断保证**：
   - 工具入参、输出摘要与异常堆栈若混入嵌套敏感字典键（`api_key`, `x-icde-trial-token` 等）、Bearer/sk- 令牌、URL 内嵌凭据、本机个人绝对路径或超 `100KB` 的多字节中英文文本，需在**落库前**与**响应/导出序列化前**执行双层擦除并在合法 UTF-8 字符边界严格截断至 `<= 102,400` bytes。

### 1.2 严守边界与非目标（Non-Goals）
- **与 `#16`（跨进程 OpenCode 凭证传输）严格物理隔离**：本卡仅限 FastAPI 同进程本地 SQLite 读写与本地闭集脱敏 JSON 下载，**零外部遥测上报（严禁引入 OpenTelemetry、Langfuse 等任何外部采集器）**，严禁更改或放宽任何跨进程/跨网凭证传递边界。
- **与在途 PR #29（`F05`）和 PR #30（`F06`）零文件冲突**：严禁触碰 `datasets.py`、`cohorts.py`、`script_executor.py`、`_script_runner.py`、`DatasetMetaPanel.tsx`、`LineageView.tsx`、`TabBar.tsx`、`Canvas.tsx`。
- **100% `SYN-*` 合成数据验证**：所有自动化测试、会话、工具入参与金丝雀密钥均使用 `SYN-*` 明显合成夹具，零真实患者数据、零真实密钥、零宿主个人路径。

---

## 2. 核心架构与数据契约

### 2.1 双层密钥擦除器（`SecretScrubber`）与 `102,400` UTF-8 字节安全截断
位于 `backend/app/services/secret_scrubber.py`，作为落库前（Pre-Persistence）与查询/导出序列化前（Pre-Serialization）的双重强制防线：
1. **第 1 层 — 敏感键名字典与多层嵌套 JSON（`MAX_JSON_DECODE_DEPTH = 6`）递归擦除**：
   - 对 `dict` / `list` / JSON 结构（含多层 `json.dumps` 套娃编码的 `{...}`、`[...]` 及 `"..."` JSON 字符串字面量，最多递归解码 `6` 层并确定性重编码）递归归一化键名（小写并将连字符/空白归一为下划线）。
   - **统计计数字段精确白名单保护**：`prompt_tokens`、`completion_tokens`、`total_tokens`、`max_tokens`、`min_tokens`、`input_tokens`、`output_tokens`、`tokens_used`、`token_count`、`token_source`、`token_usage` 等统计计数键严禁误杀，确保整数统计值原样保留。
   - **敏感凭据键黑名单**：匹配 `api_key`、`apikey`、`x_api_key`、`openai_api_key`、`anthropic_api_key`、`authorization`、`proxy_authorization`、`bearer`、`token`、`access_token`、`refresh_token`、`id_token`、`auth_token`、`x_icde_trial_token`、`trial_auth_token`、`secret`、`client_secret`、`password`、`passwd`、`pwd`、`private_key`、`access_key`、`secret_key`、`cookie`、`set_cookie`、`session_key` 等键名时，统一将值替换为 `"[REDACTED]"`。
2. **第 2 层 — 严格 `O(N)` 线性时间字符串与堆栈擦除 + 流式跨分块回退窗口（`StreamingSecretScrubber`）**：
   - **零二次回溯（`O(N)` Linear Time）**：URL 内嵌凭据（围绕 `"://"` 线性前向探测最多 32 位 RFC-3986 scheme 与有界 authority 段）与 PEM 私钥块（围绕 `"-----BEGIN "` / `"PRIVATE KEY-----"` 的 `str.find` 线性扫描，含未闭合块）均采用纯线性扫描器，所有正则均消除重叠回溯，确保 `150KB` 极端字符串单次脱敏耗时 `< 100 ms`。
   - 使用 ASCII 非标识符边界 `(?<![A-Za-z0-9_-])` 防止中文字符与英文密钥相连时因 Unicode `\b` 失效而漏擦：
     - OpenAI / Anthropic / 通用 `sk-` 密钥：`sk-[A-Za-z0-9_-]{8,}` → `"[REDACTED]"`
     - HTTP `Bearer` / `Basic` 认证头：`(?i)(Bearer|Basic)[ \t]+[A-Za-z0-9._~+/=-]+` → `"\1 [REDACTED]"`
     - GitHub / Google / AWS / Slack 等令牌前缀（`gh[pousr]_...`, `github_pat_...`, `AIza...`, `AKIA...`）→ `"[REDACTED]"`
     - PEM 私钥块：`-----BEGIN [A-Z0-9 ]*PRIVATE KEY----- ... -----END [A-Z0-9 ]*PRIVATE KEY-----`（含截断未闭合块）→ `"[REDACTED]"`
     - URL 内嵌凭据：`scheme://user:pass@host` / `scheme://token@host` → `"scheme://[REDACTED]@host"`
     - 字符串内键值赋值（含任意层反斜杠转义引号 `\"api_key\": \"...\"` / `\\\"token\\\":\\\"...\\\"`，兼容截断/畸形 JSON）：保留键名与转义引号结构，值替换为 `"[REDACTED]"`
     - 宿主个人绝对路径脱敏：`/Users/<username>/...`（含 `/private/Users/...`、`/home/<username>/...`、`C:\Users\<username>\...`）→ `"<REDACTED_PATH>"`。
   - **流式跨分块防泄漏（`StreamingSecretScrubber`）与全字段出站防护**：SSE 文本增量流维护至少 `256` 字符空白边界回退窗口（未闭合 PEM 上限 `16KB`），在 `tool_call`、`approval_required`、`error`、`done` 前自动 `flush()`，落库 `chat_messages.content` 前对完整拼接原始文本整体执行双层擦除；`ApprovalStore`（`harness_approvals` 的 `action`、`title`、`summary`、`options_json`、`selected_option`、`comment`）在写入前与读取时均执行双层擦除，所有出站 SSE 帧均经 `_sanitize_outgoing_harness_event` 脱敏。
3. **`100KB`（`MAX_PAYLOAD_BYTES = 102,400`）UTF-8 安全截断顺序**：
   - **先双层擦除，后按 UTF-8 字节截断**：保证恰好横跨 `102,400` 字节边界的长密钥先被完整替换为 `"[REDACTED]"`，绝不因先截断成半截密钥而逃逸正则匹配。
   - 超出 `102,400` UTF-8 bytes 时，预留 `"...[TRUNCATED]"`（或 JSON 包装载荷）预算，采用 `encoded[:budget].decode("utf-8", errors="ignore")` 在合法多字节字符边界截断，并对截断后尾部再做一次快速脱敏校验，保证最终落库字节数**严格 `<= 102,400` bytes**，返回 `(sanitized_text, truncated=True, original_bytes=...)`。

### 2.2 本地 SQLite 持久化模型（`backend/app/models/chat.py`）
两张表均携带 `project_id` 与 `conversation_id` 索引及 `ON DELETE CASCADE` 外键，并在 `database.py` 的 `init_db()` / `migrate_sqlite_schema()` 中幂等建表，在 `DeletionCoordinator` 删除项目及 `LLMService.delete_conversation` 删除会话时 100% 级联清理零残留：

1. **`ChatTurnAudit`（`chat_turn_audits` — 每轮对话可观测汇总表）**：
   - `id` (`String(36)`, PK, UUID)
   - `project_id` (`String(36)`, FK `projects.id`, indexed, non-null)
   - `conversation_id` (`String(36)`, FK `conversations.id`, indexed, non-null)
   - `user_message_id` (`String(36)`, FK `chat_messages.id`, nullable)
   - `assistant_message_id` (`String(36)`, FK `chat_messages.id`, nullable, indexed)
   - `turn_index` (`Integer`, `>= 1`, 会话内单调递增轮次序号)
   - `model_name` (`String(120)`, non-null)
   - `execution_mode` (`String(64)`, 如 `"opencode_harness"` / `"direct_llm_fallback"` / `"direct_llm"`)
   - `prompt_tokens` (`Integer`, `>= 0`)
   - `completion_tokens` (`Integer`, `>= 0`)
   - `total_tokens` (`Integer`, `>= 0`)
   - `token_source` (`String(32)`: `"provider"` 真实底层 usage——单轮包含多个模型调用步时通过 `_TurnTokenUsageAggregator` 按 `step_id` / `part.id` / `info.id` 去重原地更新并跨不同 step 累加，或 `"estimated"` 确定性 UTF-8 token 估算，绝不为 `None`)
   - `turn_latency_ms` (`Integer`, `>= 0`, 端到端毫秒耗时)
   - `status` (`String(32)`: `"completed"` | `"error"` | `"awaiting_approval"`)
   - `artifact_ids_json` (`Text`, 闭集 JSON `{"dataset_ids": [...], "script_ids": [...]}`)
   - `error_code` (`String(64)`, nullable, 受 `WHITELISTED_ERROR_SUMMARIES` 白名单约束)
   - `error_summary` (`Text`, nullable, 经 `SecretScrubber` + `100KB` 截断)
   - `payload_truncated` (`Boolean`, 本轮本身或任一子事件触发 `>100KB` 截断时为 `True`)
   - `created_at` (`DateTime`), `completed_at` (`DateTime`, nullable)

2. **`ChatTurnEvent`（`chat_turn_events` — 结构化工具调用与审批演进轨迹表）**：
   - `id` (`String(36)`, PK, UUID)
   - `project_id` (`String(36)`, FK `projects.id`, indexed, non-null)
   - `conversation_id` (`String(36)`, FK `conversations.id`, indexed, non-null)
   - `turn_audit_id` (`String(36)`, FK `chat_turn_audits.id`, indexed, non-null)
   - `assistant_message_id` (`String(36)`, FK `chat_messages.id`, indexed, nullable)
   - `sequence_no` (`Integer`, `>= 1`, 会话内严格递增保序)
   - `event_type` (`String(32)`: `"tool_call"` | `"approval"` | `"error"`)
   - `tool_call_id` (`String(128)`, nullable, 关联工具调用 `call_id`)
   - `approval_request_id` (`String(128)`, nullable, 关联审批检查点 `approval_id`)
   - `tool_name` (`String(120)`, non-null)
   - `status` (`String(32)`: `"running"` | `"completed"` | `"failed"` | `"pending"` | `"approved"` | `"rejected"`)
   - `input_summary_json` (`Text`, nullable, 经 `SecretScrubber` + `100KB` 截断)
   - `output_summary_text` (`Text`, nullable, 经 `SecretScrubber` + `100KB` 截断)
   - `duration_ms` (`Integer`, nullable, `>= 0`)
   - `artifact_id` (`String(64)`, nullable), `artifact_type` (`String(32)`, nullable: `"dataset"` | `"script"`)
   - `truncated` (`Boolean`, default `False`), `original_bytes` (`Integer`, default `0`)
   - `created_at` (`DateTime`), `resolved_at` (`DateTime`, nullable, 审批决议或工具终态完成时间)

---

## 3. API 路由、权限与闭集 Schema 契约

所有路由均受最外层 `TrialAuthMiddleware`（`ICDE_TRIAL_MODE=1` 未认证请求返 `HTTP 401` 且零写库）及 `#3` S1 `project_id` 作用域门禁保护（缺失/空白 `project_id` 返 `HTTP 422 PROJECT_SCOPE_REQUIRED`；会话不存在或不属于该 `project_id` 一律 fail-closed 返 `HTTP 404`）：

1. **`GET /api/chat/conversations/{conversation_id}?project_id=...`（100% 向后兼容刷新恢复）**：
   - 保留 `ConversationWithMessages` 既有全部字段不变。
   - 在每条 `ChatMessageResponse` 上增量附带按 `sequence_no` 排序的：
     - `tool_events: List[PersistedToolEventSummary]`
     - `approvals: List[PersistedApprovalSummary]`
     - `turn_audit: Optional[ChatTurnAuditSummary]`
   - 当 PI 通过 `POST /api/harness/approvals/{approval_id}`（或 `POST /api/chat/approvals/{approval_id}`）完成 `"approved"` / `"rejected"` 决议时，同步持久化更新对应 `ChatTurnEvent` 的 `status`、`resolved_at` 与决议选项，刷新页面重拉会话详情可 100% 还原所有工具卡片与已决议/待决议审批终态。
2. **`GET /api/chat/conversations/{conversation_id}/audit?project_id=...`（会话可观测审计聚合查询）**：
   - 返回 `SessionAuditResponse`（`ConfigDict(extra="forbid")`），包含会话级聚合指标（`total_turns`, `total_prompt_tokens`, `total_completion_tokens`, `total_tokens`, `total_latency_ms`, `average_latency_ms`, `tool_call_count`, `approval_count`, `truncated_event_count`）及按 `turn_index` 排序的 `turns`（内含按 `sequence_no` 排序的 `events`）。
   - 响应构建前再次经过 `SecretScrubber` 二次防线校验。
3. **`GET /api/chat/conversations/{conversation_id}/audit/export?project_id=...`（闭集脱敏 JSON 审计导出）**：
   - 返回 `Content-Type: application/json; charset=utf-8` 与 `Content-Disposition: attachment; filename="session-audit-<conversation_id>.json"`。
   - 采用严格闭集 Pydantic Schema `SessionAuditExportPayload`（`ConfigDict(extra="forbid")`），**绝不包含未脱敏原始消息全文或自由未校验字典**，所有摘要字段均经 `SecretScrubber` 双层擦除与 `<= 102,400` UTF-8 字节截断保证。

---

## 4. 前端会话轨迹恢复与 `SessionAuditDrawer` 交互契约

1. **刷新/重选历史会话 100% 恢复轨迹**：
   - `frontend/src/utils/sessionAudit.ts` 与 `workspaceState.ts` 将服务端 `ChatMessage` 返回的 `tool_events`、`approvals` 与 `turn_audit` 无损映射为 UI `Message.toolCalls`、`Message.approvals` 与 `Message.turnAudit`。
   - 已决议审批卡片（`status === 'approved' | 'rejected'`）在刷新后直接渲染终态徽标与 `PI Decision` 选项，不再显示悬空待批按钮；待决议审批（`status === 'pending'`）保留真实可操作按钮。
2. **异步请求代数防竞态（`ProjectEpochCoordinator` + `SessionAuditRequestTracker`）**：
   - 快速切换项目（Project A → Project B）或快速切换会话（Session A → Session B）时，中止并丢弃旧项目/旧会话迟到的 `getConversation` 与 `getConversationAudit` 响应，严禁旧会话数据污染当前活跃会话。
3. **`SessionAuditDrawer.tsx`（本地会话审计抽屉）**：
   - `ChatPanel.tsx` 顶栏新增「审计日志（Audit Log）」入口按钮（选中活跃会话时可打开，与其他顶栏抽屉互斥切换）。
   - 展示顶部汇总指标卡（总轮次、`Prompt / Completion / Total Tokens`、平均与累计端到端延迟 `ms`、截断保护计数）、按轮次时间线（模型名、执行模式、`provider`/`estimated` Token 明细、工具耗时、审批决议状态徽标、`Truncated (>100KB)` 警示徽标）以及一键「导出脱敏 JSON（Export Sanitized JSON）」按钮。
