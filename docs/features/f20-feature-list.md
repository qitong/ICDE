# Feature List & Verification Matrix: PIS-F20 (`qitong/ICDE#20`)

- **PRD**: [docs/prd/f20-degraded-banner-and-syn-demo.md](../prd/f20-degraded-banner-and-syn-demo.md)
- **Tracking Issue**: [`qitong/ICDE#20`](https://github.com/qitong/ICDE/issues/20)
- **Branch & Baseline**: `feat/icde-20-degraded-syn-demo` @ `origin/main` (`f5b7444e592b7da25e2da2b0afa77ca471719cf3`)
- **Deduplicated Ready Effort**: `4.0h – 5.5h` (PR #23 `generateMockResponse` removal / `VITE_API_BASE_URL` / CLI `seed_syn_trial_data.py` and PR #24 `mockFiles` cleanup / CI `npm test` wiring excluded at `0h`)

---

## 1. 功能 Feature（研究者可直接感知的产品能力：`F20-1` .. `F20-3`）

| Feature ID | 用户可见能力与结果描述 | 核心实现文件 | 对应验收例与自动化测试 |
| --- | --- | --- | --- |
| **`F20-1`** | **无工具纯文本降级警示横幅（Degraded Plain-LLM Warning Banner）**：当 OpenCode 工具底座未就绪但已配模型密钥退回直接 LLM 模式时，在助手气泡顶部固定展示黄色降级警示条与精简降级原因，明确提示纯文本输出未执行确定性脚本、不可替代临床统计计算；OpenCode 正常就绪时不展示横幅。 | `frontend/src/components/chat/MessageBubble.tsx`<br>`frontend/src/utils/workspaceAsyncFlows.ts`<br>`frontend/src/utils/workspaceState.ts`<br>`frontend/src/types/index.ts` | **P1, P2**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx`<br>`backend/tests/test_f20_degraded_and_syn_demo.py` |
| **`F20-2`** | **对话异常结构化诊断与一键恢复操作卡（Zero-Mock Error Recovery Card）**：未配置 API Key、Provider 禁用或流式异常时绝不拼接虚构统计数字，准确将气泡标记为 `status: 'error'`，展示可读错误原因与结构化错误码，并提供可点击的 **「重试（Retry）」**（原样重发当前课题该轮消息与 `@` 引用）与 **「打开模型设置（Open LLM Settings）」**（直达 `LLMSettingsModal`）操作卡。 | `frontend/src/components/chat/MessageBubble.tsx`<br>`frontend/src/components/chat/MessageList.tsx`<br>`frontend/src/components/layout/ChatPanel.tsx`<br>`frontend/src/contexts/AppContext.tsx`<br>`frontend/src/utils/workspaceAsyncFlows.ts`<br>`frontend/src/utils/workspaceState.ts` | **N1**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx`<br>`backend/tests/test_f20_degraded_and_syn_demo.py` |
| **`F20-3`** | **右栏 `Capabilities` 抽屉与一键加载 `[SYNTHETIC DEMO]` `SYN-*` 示例项目**：`ChatPanel` 顶栏新增 `Capabilities` 抽屉按钮（与 `History` 抽屉互斥），实时展示 OpenCode 运行状态、`WorkspaceGuard` `RAW 0o444` 只读保护状态及全部 6 个 `icde-mcp` 工具清单；支持防连点一键加载带 `[SYNTHETIC DEMO]` 标记的 `SYN-ONCO-2026` 合成项目并经 `ProjectEpochCoordinator` 自动切入工作区。 | `frontend/src/components/chat/CapabilitiesDrawer.tsx`<br>`frontend/src/components/layout/ChatPanel.tsx`<br>`frontend/src/contexts/AppContext.tsx`<br>`frontend/src/services/api.ts` | **P3, N3**<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx` |

---

## 2. 性能 / Web Service 与工程验收子项（契约、错误码、幂等性与门禁：`F20-4` .. `F20-6`）

| Sub-Item ID | 服务契约 / 工程质量子项描述 | 核心实现文件 | 对应验收例与自动化测试 |
| --- | --- | --- | --- |
| **`F20-4`** | **`/api/chat/stream` 执行模式首帧与结构化错误码契约**：`mode="harness"` 下流起始首帧稳定输出 `{"type": "execution_mode", "execution_mode": "opencode_harness" \| "direct_llm_fallback", "degraded_reason": ...}`；失败帧携带脱敏错误文案与结构化 `code`（`API_KEY_NOT_CONFIGURED` / `PROVIDER_DISABLED` / `LLM_STREAM_ERROR` 等）；100% 向后兼容 `test_opencode_harness.py` 既有 SSE 断言。 | `backend/app/harness/events.py`<br>`backend/app/routers/chat.py` | **P1, P2, N1, N3**<br>`backend/tests/test_f20_degraded_and_syn_demo.py`<br>`backend/tests/test_opencode_harness.py` |
| **`F20-5`** | **幂等无损合成种子接口 `POST /api/projects/seed-synthetic-demo` 与课题级 `HarnessStatus`**：提取共享 `synthetic_demo_seeder.py`（`seed_syn_trial_data.py` 薄封装保持 100% CLI/单测向后兼容），固定种子 `20261204`、显式 `[SYNTHETIC DEMO]` 描述标记、线程锁并发/连点幂等（`seeded` / `already_seeded`）、不暴露 HTTP `reset` 参数、强制校验/重申 `RAW 0o444` / `0o555` 只读锁并受 `TrialAuthMiddleware` 保护；`GET /api/harness/status` 支持可选 `?project_id=`。 | `backend/app/services/synthetic_demo_seeder.py`<br>`backend/scripts/seed_syn_trial_data.py`<br>`backend/app/routers/projects.py`<br>`backend/app/schemas/project.py`<br>`backend/app/routers/harness.py`<br>`backend/app/harness/opencode_adapter.py`<br>`backend/app/harness/protocol.py` | **P3, N2, N3**<br>`backend/tests/test_f20_degraded_and_syn_demo.py`<br>`backend/tests/test_remote_trial_readiness.py` |
| **`F20-6`** | **前端 `vitest` 运行器接入与 CI 双套件零伪造门禁**：配置 `frontend/vitest.config.ts`，将 `vitest run` 与既有 `node --test` 串联入 `npm test`，确保 PR #24/#25 既有单测与 1000-node 性能基准零退化，并在 GitHub Actions CI 中自动执行 P1–P3 / N1–N3 与伪造统计词条零命中扫描。 | `frontend/package.json`<br>`frontend/vitest.config.ts`<br>`frontend/tsconfig.node.json`<br>`frontend/eslint.config.js`<br>`frontend/tests/f20DegradedAndSynDemo.test.tsx` | **P1–P3, N1–N3**<br>`cd frontend && npm run lint && npm test && npm run build`<br>`cd backend && pytest` |
