# PIS-C28 · CDISC Define-XML v2.1 / v2.0 只读对齐核验与人工勾选回填 `#17` 变量字典

关联 Issue：`Refs #56` · 批次：T148 第二波 · 数据边界：仅限 `SYN-*` 完全合成数据验收，不改变真实患者数据处理授权。

## 1. 锁定决策（T148 推荐方案）

| 决策项 | 锁定选项 | 工程落地边界 |
| --- | --- | --- |
| D1 写入边界 | **选项 B**（只读对齐核验 + 研究者逐列勾选确认后无损回填 `#17`） | `POST /api/datasets/{dataset_id}/define-xml/inspect` 严格只读（零 SQLite 写、零磁盘落盘、RAW `0o444`/SHA-256 不变）；`POST /api/datasets/{dataset_id}/define-xml/apply` 仅回填研究者显式勾选的匹配列，默认 `preserve_manual_overrides=true` 保护既有 `#17` 人工纠偏不被静默覆盖。 |
| D2 规范版本 | **选项 B**（兼容 CDISC Define-XML **v2.1** 与 **v2.0**） | 同时识别 ODM v1.3（`http://www.cdisc.org/ns/odm/v1.3`）下的 Define-XML v2.1（`http://www.cdisc.org/ns/def/v2.1`）与 v2.0（`http://www.cdisc.org/ns/def/v2.0`）命名空间及 `def:DefineVersion` 校验；拒绝混合命名空间、非 Define-XML 文档与不支持版本号。 |

## 2. 用户任务与工作流

1. 研究者在工作区 `Variables`（`#17` 临床变量字典）页签点击 **Define-XML** 入口，打开 `DefineXmlPanel`。
2. 上传与当前数据集（`.xpt` / `.sas7bdat` / `.csv` / `.xlsx` / `.parquet`）配套的 `define.xml` 文件，后端使用纯 Python 标准库 `xml.etree.ElementTree` + 复用 `#15` XML 安全预扫描防线解析 `ItemGroupDef`、`ItemRef`、`ItemDef`、`CodeList`（`CodeListItem` 与 `EnumeratedItem`）与 `def:Origin`。
3. 如 `define.xml` 包含多个 `ItemGroupDef`（如 `ADSL`、`ADAE`），服务端按 `SASDatasetName` → `ItemGroupDef/@Name` → `OID` → 列名最大交集自动匹配当前表，并允许研究者在下拉框中显式切换域。
4. 页面并排呈现规范版本徽标、摘要计数卡与逐列对齐核验表：
   - 匹配变量、实表多余列（规范缺失）、实表缺失列（规范多余）计数与列名；
   - 实表当前标签与 Define-XML 标签差异；
   - `def:Origin` 来源徽标（`CRF`、`eDT`、`Derived`、`Assigned`、`Protocol`、`Predecessor`、`Collected` 及 v2.1 `Source`）；
   - 受控码表（`CodeList`）规范已声明键集合及实表落在码表之外的**未定义值计数 `unmapped_code_count`**（严格遵循 `#17` Q2：`/inspect` 仅返回整数计数与规范已声明码表键，`current_value_labels` 仅保留与 Define `CodeList` 声明键的交集，`/apply` 仅返回回填摘要与 `codebook_revision` 而绝不嵌入含分类频数的完整 `#17` 画像，绝不回显任何个体行原始值或非码表单元格文本；同时排除标准空值与 `#17` 显式声明的 `missing_codes`）；
   - 每列是否已有 `#17` 人工纠偏标记（`has_manual_override` 及具体字段清单）。
5. 研究者逐列勾选需回填的匹配列（默认自动跳过已有人工纠偏列且勾选「保护既有 `#17` 人工纠偏」），点击「应用已勾选列至变量字典」后，后端原子更新 `dataset_variables` 的 `label`、`value_labels` 与 `description`（写入 `[Define-XML v2.x Origin: ...]` 来源说明与轻量哈希溯源标记 `[define-sync:v1;...]`），并刷新与 F08 Table 1 / F10 报告同口径的 `codebook_revision`（`sha256:...`），前端随后通过既有 `#17` 刷新流程重载变量表。既往由 Define-XML 自动回填且未经研究者手工改动的字段可随新版 Define-XML 默认平滑更新；一旦研究者在 `#17` 手工修改任一字段，默认勾选「保护既有 `#17` 人工纠偏」将严格跳过不覆盖（若需以新规范覆盖手工字段，研究者可显式取消勾选）。

## 3. 安全与治理红线

- **零重外部依赖**：不修改 `backend/requirements.txt`，纯标准库 `xml.etree.ElementTree` 解析。
- **零新增业务表**：沿用现有 18 张 SQLite 表与 `dataset_variables` 模型，`test_c25_readiness_readonly.py` 等固定表计数测试保持全绿。
- **Fail-Closed XML 安全与纯内存零落盘防线**：解析前先校验 `Content-Length` 硬上限（超出 10 MB + 256 KB 表单余量立即 `413` 拒绝），并采用纯内存有界流式解析 `multipart/form-data`（不调用 `request.form()`、绝不触发 Starlette `SpooledTemporaryFile` >1 MB 磁盘落盘）；解析前校验 `.xml` 扩展名/双扩展名、XML 体积上限（`<= 10 MB`）、可执行文件魔数与 `#!` shebang、原始字节与解码文本（抗 UTF-8/UTF-16 BOM 绕过）阻断 `<!DOCTYPE`、`<!ENTITY`、DTD `SYSTEM`/`PUBLIC` 外部子集与自定义实体引用，限制最大节点数（`100,000`）与 `OrderNumber` 位数（`<= 18` 位，防止 Python 3.11 4300 位 `int()` 500 崩溃），并拒绝仅声明未使用 `xmlns:def` 或无有效 `ItemRef`/`ItemDef` 的普通 ODM 文档。
- **物理文件边界与 RAW 不可变性**：读取任何数据集文件前，动态校验 `UPLOAD_DIR` 边界，逐路径组件 `os.lstat` 拒绝 `..` 与任何符号链接并限制于数据集目录内；对 `RAW` 数据集强制通过 `WorkspaceGuard(..., enforce_readonly_modes=True)` 校验文件 `0o444`、目录 `0o555` 与 `SHA-256` 摘要不变，任何越界/符号链接/权限破坏统一返回结构化 `422`（`DATASET_PATH_OR_PERMISSION_VIOLATION`）。
- **跨项目隔离**：显式要求 `project_id`（缺失返回 `422`），跨项目或未归属数据集统一返回 `404`。
- **前端防竞态**：`DefineXmlRequestGuard` 维护请求代数与 `AbortController`，切换项目/数据集/文件或卸载时立即中止在途请求并丢弃过期响应。

## 4. 范围外

- 不生成或导出监管递交用 `define.xml` 文件；
- 不自动改写 RAW 数据文件或静默覆盖既有 `#17` 人工纠偏、数据类型、临床角色或缺失码；
- 不调用外部 CDISC CT 在线 API。
