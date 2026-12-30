# PRD: PIS-C30 — CDISC USDM v4.0 JSON 数字方案只读解析、研究设计视图与双版字段级结构化对照

- **关联 Issue**：`qitong/ICDE#58`
- **基线**：`origin/main@d4d38458dc77bc2cc90a70ae5d02668b5fabf7bd`
- **推荐方案锁定（T148 授权）**：
  - **D1 范围**：仅提供只读结构化研究设计视图（Study Arms / Epochs & SoA / Eligibility Criteria / Endpoints & Estimands）与两版字段级结构化 Diff，**绝不自动编译或固化 F06 队列筛选规则**。
  - **D2 容错策略（选项 A）**：严格校验 CDISC USDM v4.0 必需根键（`usdmVersion` 匹配 `4.*`、`study` 对象、`versions`/`studyVersions` 非空数组、`studyDesigns` 非空数组），可选区块（如 `estimands`、`epochs`、`encounters`、`endpoints`）缺失时局部降级提示并记录 `missing_optional_sections` 与 `warnings`，不整文件拒收或崩溃。
- **功能清单**：[ICDE-C30-usdm-protocol-feature-list.md](./ICDE-C30-usdm-protocol-feature-list.md)
- **SYN 验收记录**：[ICDE-C30-usdm-protocol-syn-acceptance.md](../acceptance/ICDE-C30-usdm-protocol-syn-acceptance.md)
- **HTML 功能与接口说明**：[PIS-C30-usdm-protocol.html](../features/PIS-C30-usdm-protocol.html)

---

## 1. 背景与目标

`qitong/ICDE` 既有 `#15`（`references/` 阅读器与本地 Okapi BM25）和 `C24`（两版条款纯文本 Diff）仅支持 `.md`/`.txt`/`.pdf`/`.docx` 四类非结构化文档。随着 CDISC Digital Data Flow（DDF-RA v4.0.0 / USDM v4.0）数字方案标准普及，研究者需要直接在课题工作区只读检视 USDM v4.0 JSON 方案的研究臂、访视计划（SoA）、结构化纳排标准与 ICH E9(R1) Estimands，并在修订升版后执行**字段级结构化对照**，弥补纯文本段落 Diff 无法精准定位 JSON 实体与字段变更的盲区。

## 2. 功能规格与设计约束

### 2.1 零新增外部依赖与零新增 DB 表
- **存储复用**：沿用 `#15` `reference_documents`、`reference_sections` 表及 `<upload_dir>/references/<project_id>/<reference_id>/<safe_filename>` 磁盘布局。
- **不可变锁与级联清除**：通过校验的 `.json` 文件落盘后立即应用 `0o444` 文件只读锁与 `0o555` 目录只读锁；单文档删除与课题级联删除 100% 复用 `DeletionCoordinator`。
- **BM25 与 `@references/` 兼容**：解析时同步生成受限长度的临床结构摘要段落（`ReferenceSection`），使 USDM `.json` 文件天然兼容 `#15` TOC 目录、纯本地 Okapi BM25 检索与聊天 `@references/<filename>` 引用。

### 2.2 安全守卫（Fail-Closed 落盘前阻断）
1. **体积硬限**：单文件上限 `20 MB`（`MAX_USDM_JSON_BYTES = 20 * 1024 * 1024`），超限返 `400 REFERENCE_FILE_TOO_LARGE`。
2. **迭代式深度与节点扫描**：在调用 `json.loads` 之前执行 O(n) 迭代扫描器，硬限最大嵌套深度 `32`（`400 USDM_JSON_DEPTH_EXCEEDED`）与最大结构节点数 `150,000`（`400 USDM_JSON_NODE_LIMIT_EXCEEDED`），绝不依赖 Python `RecursionError`。
3. **严格 JSON 语法**：拒绝畸形 JSON、空文件、UTF-8 编码错误、NUL 字节、可执行文件魔数（PE/ELF/Mach-O）、Shebang、双扩展名可执行伪装、非标准常量（`NaN`/`Infinity`/`-Infinity`）以及同级重复键（`object_pairs_hook`），统一返 `400`。
4. **USDM v4.0 必需根键校验**：拒绝非对象根、缺失或非 `4.*` 的 `usdmVersion`、缺失 `study`/`versions`/`studyVersions`/`studyDesigns` 的普通 JSON，返 `422 INVALID_USDM_SCHEMA`。
5. **零落盘残留**：以上任一失败均在写盘与写库前阻断，保证磁盘与 SQLite 零残留。

### 2.3 四大只读研究设计视图
`GET /api/projects/{project_id}/references/{reference_id}/usdm` 只读解析锁定文件（附带路径约束与 SHA-256 完整性校验），提取并规范化 CDISC Code 对象（`{code, decode}`）：
1. **Study Arms**：`studyDesigns[].arms[]`（名称、标签、描述、臂类型、数据来源类型）。
2. **Epochs & Schedule of Activities (SoA)**：`studyDesigns[].epochs[]`、`encounters[]`，并关联 `scheduleTimelines[].instances[]`、`timings[]`、`activities[]` 呈现每访视所属 Epoch、时间点、访视窗口及活动列表。
3. **Eligibility Criteria**：兼容 `studyDesigns[].eligibilityCriteria[]` 引用 `studyVersion.eligibilityCriterionItems[]`（`criterionItemId`）及内联 `text` 两种 USDM v4.0 常见导出结构，按 `inclusion` / `exclusion` / `other` 分类展示。
4. **Endpoints & Estimands**：提取 `objectives[].endpoints[]`（及可选直挂 `endpoints[]`）与 `estimands[]`（含人群、干预、关注变量、汇总指标及 ICH E9(R1) 伴发事件 `intercurrentEvents[]`）。缺失可选区块时记入 `missing_optional_sections` 与 `warnings` 并优雅降级。

### 2.4 双版字段级结构化 Diff
`GET /api/projects/{project_id}/references/usdm-diff?base_id=...&target_id=...`：
- 仅限同项目内两份不同的 `.json` USDM 参考文档；跨项目返 `404`，同文档或非 USDM 文档返 `422`。
- 按稳定键优先顺序 `id → identifier → 规范化 name (+ discriminator)` 配对六类实体（`arms` / `epochs` / `encounters` / `eligibility_criteria` / `endpoints` / `estimands`），输出确定性 `added / removed / modified / unchanged` 计数与逐项字段变更（含精确路径 `/{section}/{key}/{field}`、旧值与新值）。

### 2.5 前端阅读区集成
- 新增 `UsdmProtocolView.tsx`（含 `UsdmProtocolView` 与 `UsdmProtocolDiffView`），集成至 `ReferenceReaderView.tsx`。
- 阅读 `.json` 参考文档默认展示结构化 USDM 视图，并可一键切换 `Clauses & TOC`（点击 BM25 命中自动切至条款定位）。
- 在 `Compare two revisions` 模式下，双侧均为 `.json` 时自动启用字段级 USDM 结构化 Diff（复用 `ReferenceCompareGuard` 防竞态与 `AbortController`）；任一侧非 `.json` 时完整保留既有 `C24` 纯文本条款对照不受影响。

## 3. 范围外（红线）
- 不自动将 USDM 纳排标准编译、生成或固化为 F06 队列草案或统计脚本。
- 不提供 USDM JSON 在线编辑或写回。
- 不新增外部 Python/Node 依赖，不新增 SQLite 业务表，不引入外网请求或真实患者数据。
