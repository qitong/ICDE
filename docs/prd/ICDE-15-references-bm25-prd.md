# PRD: `PIS-F15` (`qitong/ICDE#15`) — 临床研究方案与 SAP `references/` 阅读器、安全多格式解析与纯本地 Okapi BM25 `@references` 条款引用

- **Tracking Issue**: [`qitong/ICDE#15`](https://github.com/qitong/ICDE/issues/15) (`PIS-F15`)
- **Approved Scope Reference**: [`qitong/ICDE#15#issuecomment-7688095613`](https://github.com/qitong/ICDE/issues/15#issuecomment-7688095613) (`6.0–9.0h`; **仅交付隔离待审 Draft PR — 严禁转正、严禁合并、严禁部署**)
- **Branch Baseline**: `feat/icde-15-references-bm25` from `origin/main@5373f73bef352d5ce5a5dbfa50bcf975929855c0`
- **Feature List**: [docs/prd/ICDE-15-feature-list.md](./ICDE-15-feature-list.md)

---

## 1. 背景与临床研究工作流痛点

在临床试验统计分析与数据治理过程中，研究者（PI）与生物统计师需要将分析代码、人群纳排（如全分析集 `FAS`、符合方案集 `PPS`、安全性分析集 `SS`）及终点定义严格对齐至**临床研究方案（Clinical Study Protocol）**与**统计分析计划（Statistical Analysis Plan, SAP）**的具体章节条款：

1. **`references/` 目录长期处于占位状态**：左侧课题资产树虽预留了 `references` 分类节点，但研究者无法上传 `.md`、`.txt`、`.pdf`、`.docx` 格式的方案或 SAP 文档，也无法在工作区内按章节目录（TOC）与页码对照审阅原文。
2. **对话分析缺乏精确的本地条款检索与溯源引用**：当研究者在右侧 AI 助手输入 `@references/SYNTH_SAP_v1.md` 询问纳排标准或缺失值填补规则时，若将几十页方案全文塞入上下文会造成 Token 爆炸与注意力稀释；而在受控临床数据环境中，**严禁调用任何外部云端 Embedding API、外部向量库或云端视觉/OCR 接口**。
3. **非结构化文档上传存在安全与扫描件边界风险**：伪装成 `.pdf`/`.docx`/`.txt` 的可执行程序（PE `MZ`、ELF、Mach-O、Shell `#!` 脚本）、含 VBA 宏的 `.docx`、包含 `<!DOCTYPE`/`<!ENTITY` 的 XXE 载荷或高压缩比 ZIP 炸弹必须在落盘前硬性拦截（`HTTP 400`）；同时，纯扫描图片型无文本层 PDF 必须实现无崩溃优雅降级（`has_text_layer=false`），明确提示研究者当前未启用外部 OCR。

---

## 2. 严格边界与安全红线（Scope & Hard Red Lines）

1. **100% 纯本地确定性检索（Zero External Network / Cloud Embedding / OCR）**：
   - 采用纯 Python 本地确定性 **Okapi BM25**（支持英文/数字临床术语与中文单字 + 相邻双字 Bigram 混合分词，标题路径词权重加成），零外部网络请求、零云端向量化、零云端视觉 OCR。
2. **严格文件安全校验与 `0o444` 落盘只读锁**：
   - 仅允许 `{.md, .txt, .pdf, .docx}` 四类扩展名；落盘前对原始字节流执行魔数、NUL 字节、脚本 Shebang、PDF `%PDF-` 头部、加密/损坏结构、OOXML PK 头部、`vbaProject.bin` 宏、`<!DOCTYPE`/`<!ENTITY` XXE 及解压体积预算校验，违规一律返 `HTTP 400` 且零磁盘/数据库残留。
   - 验证通过的原始参考文档保存至 `<UPLOAD_DIR>/references/<project_id>/<reference_id>/<safe_filename>`，文件立即锁定 `0o444`、目录锁定 `0o555`。
3. **100% 合成临床文档验证（`SYN-*` / `SYNTH_*`）**：
   - 全部单元、集成与前端测试 100% 采用程序化生成的合成临床方案与 SAP 文档（如 `SYNTH_SAP_v1.md`、`SYNTH_PROTOCOL_5P.pdf`、`SYNTH_SAP_AMENDMENT.docx`），零二进制测试夹具入库、零真实受试者信息、零明文密钥、零个人宿主路径。
4. **并行 PR 正交零冲突约束（Orthogonality to PR #33 & Sandbox Guard）**：
   - **严禁修改** `backend/app/routers/datasets.py`、`backend/app/schemas/dataset.py`、`backend/app/services/lineage_graph_service.py`、`backend/app/services/stale_propagation.py`、`frontend/src/components/lineage/*`、`backend/app/services/script_executor.py`、`backend/app/services/_script_runner.py`。
   - 保持 `#18` `lineage_manifest_service.py` 零自由文本闭集血缘清单 100% 原样不受影响；所有进入对话持久化与 `#14` 审计日志的参考文档摘录均经过 `SecretScrubber` 双层脱敏。

---

## 3. 核心架构与详细设计

### 3.1 数据库模型与幂等迁移（`backend/app/models/reference.py`, `database.py`）

新增两张严格绑定 `project_id` 的 SQLite 关系表（连同既有 15 张表共 **17 张业务表**）：

#### 1. `reference_documents`（`ReferenceDocument`）
| 字段 | 类型 | 约束与语义 |
|---|---|---|
| `id` | `String(36)` | 主键 UUIDv4 |
| `project_id` | `String(36)` | `ForeignKey("projects.id", ondelete="CASCADE")`, 非空, 索引 |
| `filename` | `String(255)` | 清洗后的安全文件名（如 `SYNTH_SAP_v1.md`） |
| `title` | `String(255)` | 文档标题（优先取首级标题，回退至文件名去后缀） |
| `file_type` | `String(16)` | 闭集：`"md"` \| `"txt"` \| `"pdf"` \| `"docx"` |
| `file_path` | `String(1024)` | `<UPLOAD_DIR>/references/<project_id>/<id>/<filename>`（API 响应绝不向外暴露宿主绝对路径） |
| `file_size` | `Integer` | 原始字节大小（`>= 0`） |
| `sha256` | `String(64)` | 原始文件 64 位小写十六进制 SHA-256 指纹 |
| `page_count` | `Integer` | 可空；PDF 页数（1-based 总页数），非分页格式可为 `None` |
| `section_count` | `Integer` | 解析生成的章节/检索分段数（无文本层时为 `0`） |
| `char_count` | `Integer` | 提取的有效字符总数（无文本层时为 `0`） |
| `has_text_layer` | `Boolean` | 是否提取到有效可检索文本层 |
| `parse_status` | `String(32)` | `"parsed"` \| `"no_text_layer"` \| `"error"` |
| `parse_warning` | `Text` | 可空；无文本层扫描件或空文档的研究者可读降级提示 |
| `created_at` / `updated_at` | `DateTime` | UTC 时间戳 |

#### 2. `reference_sections`（`ReferenceSection`）
| 字段 | 类型 | 约束与语义 |
|---|---|---|
| `id` | `String(36)` | 主键 UUIDv4 |
| `reference_id` | `String(36)` | `ForeignKey("reference_documents.id", ondelete="CASCADE")`, 非空, 索引 |
| `project_id` | `String(36)` | `ForeignKey("projects.id", ondelete="CASCADE")`, 非空, 索引 |
| `section_index` | `Integer` | 文档内从 `0` 开始的确定性递增序号 |
| `heading_level` | `Integer` | 标题层级 `1..6` |
| `section_number` | `String(64)` | 可空；自动识别的条款编号（如 `"3.1"`, `"4.2.1"`） |
| `heading_title` | `String(512)` | 当前章节标题 |
| `section_path` | `Text` | 完整层级面包屑（如 `"3. Study Population > 3.1 Full Analysis Set (FAS)"`） |
| `page_start` / `page_end` | `Integer` | 可空；PDF 1-based 起始页与结束页 |
| `content` | `Text` | 章节正文（单分段上限 `<= 1,500` 字符，超长章节按段落边界自动切分并保留完整 `section_path`） |
| `char_count` | `Integer` | 当前分段字符数 |

### 3.2 落盘前硬安全校验与结构化章节解析器（`backend/app/services/reference_parser.py`）

1. **文件名与大小前置门禁**：
   - 原始上传文件名在剥离路径前即执行严格校验：凡缺失/空白文件名、含路径分隔符（`/` 或 `\`，如 `../../SYN_ESCAPE.md`、`..\SYN_ESCAPE.txt`）、含 NUL 或 ASCII 控制字符、或为 `.`/`..` 目录穿越段一律立即返 `HTTP 400 INVALID_REFERENCE_FILENAME`（零落盘残留）；同时允许不含路径分隔符的合法版本号双点文件名（如 `SYNTH_SAP_v1.2.md`、`SYN_v1..2.md`）。
   - 最终扩展名必须属于 `{.md, .txt, .pdf, .docx}`，并统一使用大小写不敏感的 `FORBIDDEN_EXECUTABLE_EXTENSIONS` 同时审查尾缀与首点至末点之间的**每一个**内部点分后缀段：凡尾缀或任一内部后缀命中可执行程序、脚本或宏格式（如 `.exe/.dll/.so/.dylib/.bin/.bat/.cmd/.ps1/.vbs/.js/.cjs/.mjs/.sh/.bash/.zsh/.py/.pl/.rb/.php/.lua/.jar/.class/.html/.htm/.svg/.docm/.dotm/.xlsm/.pptm`，如 `SYN_script.py.md`、`evil.sh.pdf`、`archive.docm.docx`）一律返 `HTTP 400 EXECUTABLE_REFERENCE_FORBIDDEN`，其余不支持扩展名返 `HTTP 400 UNSUPPORTED_REFERENCE_EXTENSION`。
   - 单文件大小上限 `20 MB`（超出返 `HTTP 400 REFERENCE_FILE_TOO_LARGE`）；`.pdf` 与 `.docx` 0 字节空文件返 `HTTP 400 EMPTY_BINARY_REFERENCE`；0 字节或纯空白 `.md`/`.txt` 确定性归类为 `HTTP 201` + `has_text_layer=False`, `parse_status="no_text_layer"`, `section_count=0` 并附明确 `parse_warning`。
2. **原始字节安全嗅探（零磁盘污染）**：
   - **二进制可执行魔数硬拦截**：无论扩展名为何，凡头部匹配 PE/MZ（`MZ`）、ELF（`\x7fELF`）、Mach-O（32/64/Universal 魔数）一律返 `HTTP 400 EXECUTABLE_REFERENCE_FORBIDDEN`。
   - **`.md` / `.txt` 文本纯净度校验**：存在 `NUL` 字节（`\x00`）返 `HTTP 400 BINARY_DISGUISE_FORBIDDEN`；剥离可选 UTF-8 BOM 与全部前导空白字符（空格、Tab、换行、换页、垂直制表等）后，若首个非空白行以 `#!` 脚本 Shebang 开头（如 `#!/bin/sh`、`  #!/bin/sh`、`\n\t#!/usr/bin/env python3`）一律返 `HTTP 400 EXECUTABLE_REFERENCE_FORBIDDEN`；严格按 UTF-8 / UTF-8-SIG（兼容合法临床中文 GB18030 纯文本，拒绝控制字符乱码）解码，非法二进制乱码返 `HTTP 400 INVALID_REFERENCE_ENCODING`。
   - **`.pdf` 签名、页数上限与扫描件无崩溃降级**：前 8 字节必须包含 `%PDF-`（否则返 `HTTP 400 INVALID_PDF_SIGNATURE`，拦截改后缀的 `.sh`/`.exe`）；使用纯 Python `pypdf.PdfReader` 解析，若加密（`is_encrypted`）或结构损坏返 `HTTP 400 CORRUPTED_OR_ENCRYPTED_REFERENCE`；页数超过 `500` 页返 `HTTP 400 PDF_PAGE_LIMIT_EXCEEDED`；若合法 PDF 全部页面提取非空白字符数为 `0`（扫描件/纯图片 PDF），正常落盘只读锁并返回 `HTTP 201`（`has_text_layer=False`, `parse_status="no_text_layer"`, `section_count=0`, `parse_warning` 明确提示无内嵌文本层且本地环境不调用外部 OCR）。
   - **`.docx` OOXML 安全解析（零外部二进制依赖）**：要求标准 PK ZIP 头 `PK\x03\x04`（否则返 `HTTP 400 INVALID_DOCX_SIGNATURE`）；校验 ZIP 条目数 `<= 500`、累计未压缩总字节 `<= 25 MB` 且单条目膨胀比受控（拦截 ZIP 炸弹，超限返 `HTTP 400 DOCX_ARCHIVE_LIMIT_EXCEEDED`）；对归档内**全部路径**扫描并拦截任意位置的 `.bin`（含 `word/`、`customXml/`、`_rels/` 等）、可执行/宏后缀或 `vbaProject`/`vbaData`/`activeX`/`macroSheets`/`oleObject` 条目，同时解析 `[Content_Types].xml` 与归档内**全部 `.rels` 关系文件**（校验 `<Relationship>` 的 `Type`/`Target`/`TargetMode`，拦截 `vbaProject`/`macro`/`activeX`/`oleObject`/`subDocument`/外部或宏 `attachedTemplate`、`.bin`/可执行目标及 `file:`/`javascript:`/`vbscript:`/`data:`/UNC `\\`/`//` 危险 URI），违规一律返 `HTTP 400 MACRO_DOCX_FORBIDDEN`；要求存在 `word/document.xml`；在调用 `xml.etree.ElementTree.fromstring` 前对全部 `.xml`/`.rels` 原始字节流做大小写不敏感扫描，凡含 `<!DOCTYPE` 或 `<!ENTITY` 立即返 `HTTP 400 XML_ENTITY_FORBIDDEN`（100% 免疫 XXE 与实体膨胀攻击）；支持提取 Word `Heading 1..6` / `outlineLvl` 段落样式与表格单元格内容。
3. **章节层级构建与 `1,500` 字符有界分段**：
   - 识别 Markdown `#..######`、编号条款标题（如 `1. Introduction`, `3.1 Full Analysis Set (FAS)`, `第3章 研究人群`）与 Word 标题样式，维护 `1..6` 级栈生成 `section_path`；对超过 `1,500` 字符的长章节按段落/句子边界切分为多个连续 `ReferenceSection`，防止单章节撑爆 LLM 上下文窗口。

### 3.3 纯本地中英混合分词 Okapi BM25 检索引擎（`backend/app/services/reference_bm25.py`）

1. **中英混合确定性分词器（Hybrid Clinical Tokenizer）**：
   - ASCII 连续字母数字与条款词元：提取小写 `[a-z0-9_]+`（支持 `fas`, `itt`, `exclusion`, `criteria`, `hba1c`, `3`, `1` 及点号条款号如 `3.1`），过滤纯标点噪声。
   - CJK 中文单字（Unigram）+ 相邻双字（Bigram）联合索引：对连续汉字序列 `[\u4e00-\u9fff]+` 同时产出单字与相邻双字词元（例如 `全分析集` -> `全`, `分`, `析`, `集`, `全分`, `分析`, `析集`；`主要终点` -> `主`, `要`, `终`, `点`, `主要`, `要终`, `终点`），无需第三方重型分词词典即可兼顾高准确率与高召回率。
2. **Okapi BM25 评分与上下文预算控制**：
   - 参数：$k_1 = 1.5$, $b = 0.75$，非负平滑逆文档频率 $\text{IDF}(t) = \ln\left(1 + \frac{N - df(t) + 0.5}{df(t) + 0.5}\right)$。
   - 标题与层级路径加权：出现在 `heading_title` / `section_path` / `section_number` 中的词频赋予 `2x` 权重加成，使条款标题命中优先排在前列；同分时按 `(reference.created_at, section_index)` 严格确定性排序。
   - 预算裁剪：强制 `1 <= top_k <= 10`（默认 `5`）与 `max_total_chars` 总字符预算（默认 `4,000` 字符，硬上限 `8,000` 字符），绝不将整本方案全文倾倒进 Prompt。

### 3.4 REST 路由、MCP `icde_read_reference`、Chat `@references/` 与 3 阶段级联删除

1. **REST API（`backend/app/routers/references.py`，前缀 `/api/references`，全部受 `TrialAuthMiddleware` 与 mandatory `project_id` 保护）**：
   - `POST /api/references/upload`（`multipart/form-data`: `file`, `project_id`）：校验、解析、落盘 `0o444`/`0o555` 锁并返回 `201` 文档元数据与章节摘要。
   - `GET /api/references?project_id=...`：列出当前课题下全部参考文档摘要（不含大段 `content` 正文，保障侧边栏轻量快速加载）。
   - `GET /api/references/{reference_id}?project_id=...`：返回文档详情、有序目录（TOC）与全部 `sections` 供 `ReferenceReaderView` 阅读；跨项目或不存在返 `HTTP 404`。
   - `POST /api/references/search` 与 `GET /api/references/search`：在当前 `project_id`（可选限定 `reference_id`）内执行纯本地 BM25 条款检索，返回带 `section_path`、`page_start/page_end`、`score` 与有界 `excerpt` 的命中列表及无文本层提示。
   - `DELETE /api/references/{reference_id}?project_id=...`：安全解锁 `0o555`/`0o444` 并通过原子事务清理磁盘目录、`ReferenceSection` 与 `ReferenceDocument`（`HTTP 204`）。
2. **MCP 工具 `icde_read_reference`（`backend/app/mcp/tools.py`）**：
   - 注册第 7 个 `icde-mcp` 工具 `icde_read_reference(query, project_id=None, reference_id=None, filename=None, top_k=5)`。
   - 强制校验 `_resolve_scope_project_id`，跨项目 `reference_id` 立即抛 `CrossProjectToolAccessError`（拒绝越权读取其他课题方案）；若目标文档为 `has_text_layer == False`，返回结构化降级说明；所有返回摘录经 `SecretScrubber` 清洗。
3. **Chat `@references/<filename>` 自动补全与条款上下文注入（`chat.py`, `llm_service.py`, `schemas/chat.py`）**：
   - `MentionRef.type` 扩展为 `Literal["dataset", "file", "script", "reference"]`；`GET /api/chat/mentionables?project_id=...` 返回 `references` 列表（路径格式 `@references/<filename>`）。
   - `validate_chat_project_scope` 对 `type == "reference"` 及消息正文中的 `@references/<filename>` 引用严格校验归属 `project_id`（跨项目引用 fail-closed 返 `HTTP 422`/`404`）。
   - 对话构建上下文时，自动用用户提问对被引用的项目内参考文档运行本地 Okapi BM25 检索，将预算内的 Top 条款格式化为可溯源引用块（`[Reference: SYNTH_SAP_v1.md | Section: 3.1 Full Analysis Set (FAS) | Page: p.2]`）注入系统上下文，并确保 `ChatTurnAudit` / `SecretScrubber` 全链路脱敏与零臆造临床统计数字。
4. **`DeletionCoordinator` 17 表拓扑级联与磁盘零残留（`deletion_coordinator.py`）**：
   - `delete_project` 将课题关联的 `ReferenceDocument` 纳入 3 阶段 `.deleting/<op_id>/` 暂存、回滚恢复与物理清除，并在 SQLite 事务中按 `ReferenceSection -> ReferenceDocument` 子表先于父表顺序删除，且自动清理空的 `uploads/references/<project_id>` 与 `uploads/references` 目录，确保在 `PRAGMA foreign_keys=ON` 下项目删除后 17 张表 `0` 行残留、磁盘 `0` 文件残留。

### 3.5 前端交互与异步竞态防护（`FileTree.tsx`, `ReferenceReaderView.tsx`, `ChatInput.tsx`, `referenceLibrary.ts`）

1. **左侧资产树 `references/`（`FileTree.tsx`, `treeFilter.ts`）**：
   - 接通 `state.references`，支持 `+` 上传按钮（`accept=".md,.txt,.pdf,.docx"`）、文件类型徽标（`MD`/`TXT`/`PDF`/`DOCX`）、无文本层扫描件警示图标（`No text layer`）、点击打开中心阅读器 Tab（`'reference'`）以及单文档删除按钮。
   - `filterProjectAssetTree` 支持按参考文档文件名与标题实时检索并自动展开 `folder-references`，保持 1,000 节点过滤耗时远低于 `< 16ms`。
2. **中心工作区 `ReferenceReaderView.tsx`（`TabBar.tsx`, `Canvas.tsx`）**：
   - 左侧章节/页码交互式目录（TOC Outline），点击任意章节平滑定位并高亮对应条款卡片。
   - 顶部内联 BM25 条款搜索栏（`Search clauses...`），展示按相关度排序的命中章节、页码徽标与关键词高亮摘要，点击一键跳转至对应原文段落。
   - 当 `has_text_layer === false` 时展示醒目的扫描件无文本层降级横幅，说明当前文档不含内嵌文本层且系统遵循零外部网络策略未调用云端 OCR，建议上传带文本层的 PDF/DOCX/MD 版本。
3. **右侧对话 `@references/<filename>` 引用与防竞态门禁（`ChatInput.tsx`, `MentionDropdown.tsx`, `referenceLibrary.ts`）**：
   - `@` 下拉菜单新增 `References` 分组，展示 `@references/<filename>`（含章节数或 `No text layer` 标记）；在草稿中间位置触发自动补全选择后通过 `useLayoutEffect` 精确将光标置于插入的 `@references/<filename> ` 之后（不产生双空格且不跳至句末），同时前后端一致支持合法双点版本号文件名（如 `@references/SYN_v1..2.md`）并自动剥离句尾标点。
   - `ReferenceRequestGuard` 以 `(projectId, referenceId, ticket)` 追踪文档详情与条款检索请求，在 `Ref A -> Ref B -> Ref A` 或 `Project A -> Project B` 快速切换时精确丢弃过期响应并在 `finally` 中仅清理匹配 `ticket` 的加载态。
