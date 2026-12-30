# Feature List: PIS-C30 — CDISC USDM v4.0 JSON 数字方案只读解析与双版结构化对照

- **关联 Issue**：`qitong/ICDE#58`
- **基线**：`origin/main@d4d38458dc77bc2cc90a70ae5d02668b5fabf7bd`

| 编号 | 模块 | 功能项 | 关键实现文件 | 状态 |
| --- | --- | --- | --- | --- |
| `C30-F1` | 后端安全校验 | `.json` 上传白名单扩展 + 20 MB 上限 + 迭代深度(32)/节点(150k) 防 JSON 炸弹 + `NaN`/`Infinity`/重复键/非 USDM 普通 JSON 落盘前阻断（`400`/`422` 零残留） | `backend/app/services/usdm_parser.py`, `backend/app/services/reference_parser.py` | 已实现 |
| `C30-F2` | 后端存储与治理 | 复用 `#15` `references/` `0o444`/`0o555` 不可变锁盘、`ReferenceSection` BM25 摘要索引与 `DeletionCoordinator` 级联删除（零新增 DB 表与外部依赖） | `backend/app/services/reference_parser.py`, `backend/app/schemas/reference.py` | 已实现 |
| `C30-F3` | 后端 USDM 解析 | 只读提取 Study Metadata、Study Arms、Epochs & SoA（含 Timings/Activities 解析）、Eligibility Criteria（支持 `criterionItemId` 与内联）、Endpoints & Estimands，缺失可选区块按选项 A 降级提示 | `backend/app/services/usdm_parser.py`, `backend/app/schemas/usdm.py`, `backend/app/routers/references.py` | 已实现 |
| `C30-F4` | 后端结构化 Diff | `GET /api/projects/{project_id}/references/usdm-diff` 按 `id → identifier → name` 稳定键计算 `added/removed/modified/unchanged` 与逐字段路径差异，跨项目 `404`、同文档/非 USDM `422` | `backend/app/services/usdm_parser.py`, `backend/app/routers/references.py`, `backend/app/main.py` | 已实现 |
| `C30-F5` | 前端阅读与对照 UI | `UsdmProtocolView` 四大结构卡片 + 缺失可选区块降级提示 + `USDM Structure`/`Clauses & TOC` 切换；`UsdmProtocolDiffView` 字段级红绿高亮 Diff，保留 `C24` 纯文本对照不受影响 | `frontend/src/components/workspace/UsdmProtocolView.tsx`, `frontend/src/components/workspace/ReferenceReaderView.tsx`, `frontend/src/services/api.ts`, `frontend/src/types/index.ts`, `frontend/src/utils/referenceLibrary.ts` | 已实现 |
| `C30-F6` | 合成验收与文档 | `SYN-USDM-01/02/03` 后端全量测试 + Vitest 前端组件测试 + PRD/Feature List/SYN 验收文档与自包含 HTML 接口手册 | `backend/tests/test_c30_usdm_protocol.py`, `frontend/tests/c30UsdmProtocolView.test.tsx`, `docs/features/PIS-C30-usdm-protocol.html` | 已实现 |
