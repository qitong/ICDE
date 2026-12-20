# PRD: PIS-C24 — 研究方案与 SAP 两版条款只读对照

- 批准依据：启曈 Plannotator `msg_01MA99DZGDCKBBRGQZH0GH03KM`，批准 `PIS-C23 → C24 → C25 → C26` 顺序施工。
- 固定规格：`icde-2026-12-17-next-candidate-pool.md`，SHA-256 `e28ab87beb49d720f8a02416a2e855c38edc277820a936da28dcd7f2a1fe4aaf`。
- 前置：C23 已交待审 Draft PR [qitong/ICDE#40](https://github.com/qitong/ICDE/pull/40)，冻结 HEAD `82db2d27adb95d5a5330ae068182659a3566b51e`。
- 基线：`origin/main@fd63e0b8421621133940c0c6aba2669aab8ffc24`。
- 功能清单：[ICDE-C24-reference-clause-compare-feature-list.md](./ICDE-C24-reference-clause-compare-feature-list.md)。

## 目标与使用场景

研究者在同一课题的 `references/` 中已有两版临床研究方案或统计分析计划，需直接核查升版后的章节新增、删除和条款正文修改。读者可选择基准与目标资料，查看并排章节和逐段差异，筛选变动，复制标准 `@references/<文件名>` 引用，或跳回单篇原文定位阅读。

## 功能和判定规则

1. 在现有 `ReferenceReaderView` 增加「Compare two revisions」只读模式。仅列出 `state.references` 中当前 `project_id` 的资料；默认基准为第一篇、目标为第二篇。两侧选同一篇时停止请求并提示。
2. 复用 `GET /api/references/{id}?project_id=...` 的已解析 `sections`，不增加后端路由。两侧请求共用 AbortController 和票据；切换项目、文档或关闭模式时立即失效。返回的文档 ID 和项目 ID 再次与请求配对校验。
3. 按 Unicode NFKC、空白合并、大小写折叠后的完整章节路径精确配对；同名重复章节按出现顺序配对；解析器生成的 `(Part n/N)` 分块在同章节合并后比较。仅正文段落变化计为修改。未配对章节分别计为新增或移除。
4. 对已配对正文用纯本地 Myers 段落最短编辑路径形成相同、删除、新增段落，分别在基准与目标栏显示；不解释医学含义，不自动判断修订临床影响。
5. 展示新增、移除、修改、相同四类计数；支持仅看变化、章节关键词过滤、一键交换方向、逐侧复制 `@references/<文件名>` 和定位回单文档章节。
6. 任一侧 `has_text_layer=false` 或 `parse_status` 非 `parsed` 时明确提示「该资料无可用文本层，不支持正文条款对照」；不把它当成全文删除。

## 数据与权限边界

- 功能只调用现有同项目 GET 接口；比较和筛选均在浏览器内完成。无外网、云向量化、LLM、OCR、文档导出、批注回写或原文件修改。
- 服务端已有 `project_id` 必填与跨项目 `404` 保护；前端仅显示当前项目清单并校验详情返回作用域。
- 所有验收样本用程序化 `SYN-*` 文档；不使用真实患者资料。只读 GET 前后验证 `references/` 原件 `0o444` 与 SHA-256 不变，并沿用 `RAW` 的 `0o444` 保护。
- PR 保持 Draft 待启曈亲审，不合并、不部署。C25/C26 与第二梯队不在本卡范围。

## 验收

- `SYN-REF-DIFF-01`：`SYN_SAP_v1.md` / `SYN_SAP_v2.md` 中一章相同、一章正文阈值改变、一章移除、一章新增，四类计数各 1；逐段红绿标记、交换方向、新旧版 `@references` 令牌、多点号文件名契约和定位阅读正确。
- `SYN-REF-DIFF-02`：同文档阻断；扫描 PDF 不误判全删；跨项目直调 `404`；异步旧响应在文档或项目切换、关闭重开后不污染现视图；`references/` 原件与 `RAW` 文件权限、SHA-256 不变。
