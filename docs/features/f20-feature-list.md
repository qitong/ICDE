# Feature List & Verification Matrix: PIS-F20 (`qitong/ICDE#20`)

- **PRD**: [docs/prd/f20-degraded-banner-and-syn-demo.md](../prd/f20-degraded-banner-and-syn-demo.md)
- **Tracking Issue**: [`qitong/ICDE#20`](https://github.com/qitong/ICDE/issues/20)
- **Branch & Baseline**: `feat/icde-20-degraded-syn-demo` @ `origin/main` (`f5b7444e592b7da25e2da2b0afa77ca471719cf3`)
- **Deduplicated Ready Effort**: `4.0h – 5.5h` (PR #23 `generateMockResponse` removal / `VITE_API_BASE_URL` / CLI `seed_syn_trial_data.py` and PR #24 `mockFiles` cleanup / CI `npm test` wiring excluded at `0h`)

---

## 1. 功能 Feature（研究者可直接感知的产品能力：`F20-1` .. `F20-3`）

| Feature ID | 用户可见能力与结果描述 | 核心实现文件 | 对应验收例与自动化测试 |
| --- | --- | --- | --- |
| **`F20-1`** | **无工具纯文本降级警示横幅与历史会话持久化回放（Degraded Plain-LLM Warning Banner & History Replay）**：当 OpenCode 工具底座未就绪但已配模型密钥退回直接 LLM 模式时，在助手气泡顶部固定展示黄色降级警示条与白名单/脱敏降级原因，并持久化 `execution_mode` + `degraded_reason` 至 `chat_messages`，确保重开历史会话后警示横幅完整保留；OpenCode 正常就绪时不展示横幅。 | `frontend/src/components/chat/MessageBubble.tsx`<br>`frontend/src/utils/workspaceAsyncFlows.ts`<br>`frontend/src/utils/workspaceState.ts`<br>`frontend/src/types/index.ts`<br>`backend/app/models/chat.py`<br>`backend/app/database.py` | **P1, P2**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx`<br>`backend/tests/test_f20_degraded_and_syn_demo.py` |
| **`F20-2`** | **对话异常结构化诊断与一键恢复操作卡（Zero-Mock Error Recovery Card）**：未配置 API Key、Provider 禁用、流式报错或 SSE 提前非正常 EOF（`STREAM_TRUNCATED`）时绝不拼接虚构统计数字，准确将气泡标记为 `status: 'error'`，展示脱敏错误原因与结构化错误码，并提供可点击的 **「重试（Retry）」** 与 **「打开模型设置（Open LLM Settings）」** 操作卡。 | `frontend/src/components/chat/MessageBubble.tsx`<br>`frontend/src/components/chat/MessageList.tsx`<br>`frontend/src/components/layout/ChatPanel.tsx`<br>`frontend/src/contexts/AppContext.tsx`<br>`frontend/src/services/api.ts`<br>`frontend/src/utils/workspaceAsyncFlows.ts`<br>`frontend/src/utils/workspaceState.ts` | **N1**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx`<br>`backend/tests/test_f20_degraded_and_syn_demo.py` |
| **`F20-3`** | **右栏 `Capabilities` 抽屉与一键加载 `[SYNTHETIC DEMO]` `SYN-*` 示例项目**：`ChatPanel` 顶栏新增 `Capabilities` 抽屉按钮（与 `History` 抽屉互斥），经 `HarnessStatusRequestTracker` 防乱序拉取执行底座、实测磁盘只读 `RAW 0o444` 保护状态及全部 6 个 `icde-mcp` 工具清单；支持防连点一键加载带 `[SYNTHETIC DEMO]` 标记的 `SYN-ONCO-2026` 合成项目并经 `ProjectEpochCoordinator` 自动切入工作区。 | `frontend/src/components/chat/CapabilitiesDrawer.tsx`<br>`frontend/src/components/layout/ChatPanel.tsx`<br>`frontend/src/contexts/AppContext.tsx`<br>`frontend/src/services/api.ts` | **P3, N3**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx` |

---

## 2. 性能 / Web Service 与工程验收子项（契约、错误码、幂等性与门禁：`F20-4` .. `F20-6`）

| Sub-Item ID | 服务契约 / 工程质量子项描述 | 核心实现文件 | 对应验收例与自动化测试 |
| --- | --- | --- | --- |
| **`F20-4`** | **`/api/chat/stream` 执行模式首帧、提前 EOF 拒止与全链路脱敏错误码契约**：`mode="harness"` 下流起始首帧稳定输出 `{"type": "execution_mode", "execution_mode": "opencode_harness" \| "direct_llm_fallback", "degraded_reason": ...}`；失败帧与落库/历史回放统一输出脱敏文案（剥离 URL userinfo、私网 IP/端口与密钥）及结构化 `code`（`API_KEY_NOT_CONFIGURED` / `PROVIDER_DISABLED` / `UNKNOWN_PROVIDER` / `CONFIGURATION_ERROR` / `LLM_STREAM_ERROR` / `HARNESS_STREAM_ERROR` / 前端 `STREAM_TRUNCATED`）；100% 向后兼容 `test_opencode_harness.py`。 | `backend/app/harness/events.py`<br>`backend/app/harness/opencode_adapter.py`<br>`backend/app/routers/chat.py`<br>`backend/app/schemas/chat.py`<br>`backend/app/services/llm_service.py`<br>`frontend/src/services/api.ts` | **P1, P2, N1, N3**<br>`backend/tests/test_f20_degraded_and_syn_demo.py`<br>`backend/tests/test_opencode_harness.py`<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx` |
| **`F20-5`** | **防劫持、跨进程幂等、半成品自愈合成种子接口 `POST /api/projects/seed-synthetic-demo` 与课题级实测 `HarnessStatus`**：基于 `Project.synthetic_seed_key == "SYN-ONCO-2026-v1"`（`UNIQUE`）识别官方合成项目（同名非合成用户项目返回 `HTTP 409 SYNTHETIC_PROJECT_NAME_CONFLICT` 且零改动）；传入 `reset` query/body 严格 Fail-Closed 返回 `HTTP 422`；核验全部 4 RAW + 1 DERIVED + 3 脚本与 `0o444`/`0o555` 完整后才返回 `already_seeded`（中途失败原子清理并支持二次重试自愈）；跨进程 `fcntl.flock`（系统临时目录）+ `IntegrityError` 重读保障多进程并发零 500 零双建；`GET /api/harness/status?project_id=...` 校验项目存在（不存在 `HTTP 404`）并实测磁盘只读权限位。 | `backend/app/models/project.py`<br>`backend/app/database.py`<br>`backend/app/services/synthetic_demo_seeder.py`<br>`backend/scripts/seed_syn_trial_data.py`<br>`backend/app/routers/projects.py`<br>`backend/app/schemas/project.py`<br>`backend/app/routers/harness.py`<br>`backend/app/harness/opencode_adapter.py`<br>`backend/app/harness/workspace_guard.py` | **P3, N2, N3**<br>`backend/tests/test_f20_degraded_and_syn_demo.py`<br>`backend/tests/test_remote_trial_readiness.py` |
| **`F20-6`** | **前端 `vitest` 运行器接入与 CI 双套件零伪造门禁**：配置 `frontend/vitest.config.ts`，将 `vitest run` 与既有 `node --test` 串联入 `npm test`，确保 PR #24/#25 既有单测与 1000-node 性能基准零退化，并在 GitHub Actions CI 中自动执行 P1–P3 / N1–N3 与伪造统计词条零命中扫描。 | `frontend/package.json`<br>`frontend/vitest.config.ts`<br>`frontend/tsconfig.node.json`<br>`frontend/eslint.config.js`<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx` | **P1–P3, N1–N3**<br>`cd frontend && npm run lint && npm test && npm run build`<br>`cd backend && pytest` |
