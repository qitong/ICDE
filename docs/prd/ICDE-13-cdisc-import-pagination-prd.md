# PRD: `PIS-F13` (`qitong/ICDE#13`) — CDISC 标准数据导入（`.sas7bdat` / `.xpt` / `.parquet`）、双行变量标签展示、服务端 `offset/limit` 分块分页预览与原始只读文件下载

- **Tracking Issue**: [`qitong/ICDE#13`](https://github.com/qitong/ICDE/issues/13) (`PIS-F13`)
- **Approved Scope Reference**: [`qitong/ICDE#13#issuecomment-7688094984`](https://github.com/qitong/ICDE/issues/13#issuecomment-7688094984) (`6.0–9.0h`; **仅交付隔离待审 Draft PR — 严禁转正、严禁合并、严禁部署**)
- **Branch Baseline**: `feat/icde-13-cdisc-import-pagination` from `origin/main@433a9fb`
- **Feature List**: [docs/prd/ICDE-13-feature-list.md](./ICDE-13-feature-list.md)

---

## 1. 背景与临床研究工作流痛点

在临床试验统计分析与递交审阅（SDTM / ADaM）场景中，数据管理（DM）与统计编程（SP）团队交付的数据集普遍采用 SAS 数据集（`.sas7bdat`）、FDA/NMPA 递交传输格式（SAS XPORT `.xpt`）或列式压缩格式（`.parquet`）。当前工作区存在四项核心痛点：

1. **格式准入受限**：`UploadModal` 与后端 `FileParser` 仅接受 `.csv`、`.xlsx`、`.xls`，研究者无法直接拖入临床试验标准 `.sas7bdat`、`.xpt` 或 `.parquet` 文件。
2. **CDISC 内嵌变量标签丢失**：标准 `.sas7bdat`、`.xpt` 及带 Schema 元数据的 `.parquet` 内置了 CDISC 变量中文/英文含义标签（如 `SUBJID -> "Subject ID"`, `AGE -> "Age (Years)"`, `AVAL -> "Analysis Value"`），既往预览表头只展示字段编码与推断类型，且未自动同步至 `#17` 临床变量字典（`DatasetVariable.label`）、`icde_inspect_dataset` 与 `@` 数据集对话上下文。
3. **硬编码 10 行预览与全表内存阻塞**：既往 `FileParser.get_preview` 每次将整张表读入内存并硬编码仅返回前 `PREVIEW_ROWS = 10` 行，研究者既无法翻页核查第 10 行之后的受试者记录，面对数万行大表时全表读取也易造成不必要的延迟与内存占用。
4. **原始数据下载按钮未接通**：`FilePreviewView` 顶栏 `Download` 按钮尚未绑定受 `#3` `project_id` 作用域保护的原文件字节流下载接口，研究者无法原样取回已锁定的 `0o444` 原始数据文件。

---

## 2. 严格边界与安全红线（Scope & Hard Red Lines）

1. **严格范围收敛（严禁跨卡扩写 `PIS-F21`）**：
   - 本卡仅覆盖 CDISC 多格式导入（`.sas7bdat` / `.xpt` / `.parquet` + 既有 `.csv` / `.xlsx` / `.xls`）、内嵌变量标签提取与 `#17` 桥接、双行变量标签表头、服务端 `offset/limit <= 500` 切片分页预览与列检索、以及受 `project_id` 隔离保护的原始文件字节级（SHA-256 零变更）下载。
   - **严禁扩写** `PIS-F21`（`#21` 侧边栏 `Study > Lock Version` 三级目录树或 `PATCH /api/datasets/{id}` 目录元数据编辑）。
2. **沙箱与宿主保护红线**：
   - **严禁修改**受保护脚本沙箱执行文件：`backend/app/services/script_executor.py`、`backend/app/services/_script_runner.py`。
   - 严禁触碰任何外部工作目录或远端试用节点。
3. **文件安全门禁、有界流式多文件上传上限、`RAW 0o444` 不可变锁与损坏二进制无崩溃容错**：
   - 仅允许白名单后缀 `{.csv, .xlsx, .xls, .sas7bdat, .xpt, .parquet}`，并强制执行三层上传容量门禁：单文件上限 `MAX_DATASET_UPLOAD_BYTES = 50 MB`、单次请求文件数上限 `MAX_DATASET_FILES_PER_UPLOAD = 20`、单次请求聚合总字节上限 `MAX_DATASET_TOTAL_UPLOAD_BYTES = 100 MB`。上传采用 `1 MB` 分块流式写入同卷请求级暂存目录（`UPLOAD_DIR/.staging/<uuid>`，绝不在内存保留 `list[bytes]` 全量缓冲），增量计算 SHA-256 与 NUL 字节检查；任何非白名单后缀、文件数超限、单文件超限、聚合总体积超限或流式 I/O 错误立即关闭句柄并清理暂存目录（`0` 数据库提交、`0` 磁盘残留），fail-closed 返 `HTTP 400`。
   - 上传全部校验通过后原子提升至 `uploads/<dataset_id>/` 最终目录并清理空暂存目录，落盘后的 `RAW` 数据文件立即锁定 `0o444`（目录锁定 `0o555`），无论是解析、分页切片预览还是原文件流式下载，落盘前后的文件权限与 SHA-256 摘要必须 100% 保持不变。
   - 对扩展名与体积合法但内部结构截断或损坏的二进制 `.sas7bdat`、`.xpt`、`.parquet`（以及损坏的 `.csv`/`.xlsx`），解析器干净捕获异常，持久化 `parse_status="error"` 与可读 `parse_error`（**绝不抛出未捕获 `HTTP 500` 或拖垮服务进程**），预览接口返回 `parse_status="error"` 与空行列表供前端展示降级提示卡片，且同一项目紧随其后的合法文件上传 100% 正常成功。
4. **`#17` Q2 隐私脱敏铁律与 `100% SYN-*` 合成数据**：
   - 自动同步至 `DatasetVariable.label` 的 CDISC 变量标签在 `icde_inspect_dataset` 与 `@` 数据集对话上下文中展示变量名与标签含义的同时，**严格保留 `#17` Q2 脱敏规则**：主键列（`primary_key` / `patient_id_column`）、自由文本/日期/标识符列以及任何未显式配置受控 `value_labels` 码表的列一律剥离个体 `sample_values`（`sample_values = []`, `sample_values_redacted = True`）。
   - 全部测试 100% 采用程序化实时生成的 `SYN-*` / `SYNTH_*` 合成临床数据（`pyreadstat.write_xport`、`pyreadstat.write_sas7bdat`、`pyarrow.parquet.write_table`），零二进制测试夹具提交入库、零真实患者数据、零明文密钥、零个人宿主路径。

---

## 3. 核心架构与详细设计

### 3.1 依赖与格式解析器扩展（`backend/requirements.txt`, `config.py`, `services/file_parser.py`）

1. **跨平台预编译 Wheel 依赖**：
   - `pyreadstat>=1.3.0,<2.0.0`（支持 `.sas7bdat` 与 SAS Transport `.xpt` 元数据提取及 `row_offset` / `row_limit` C 层窗口切片读取）。
   - `pyarrow>=15.0.0,<25.0.0`（支持 `.parquet` Schema / Field 元数据检查与按 Row Group 窗口切片读取）。
2. **格式感知元数据提取与内嵌 CDISC 变量标签识别**：
   - `.sas7bdat`：`pyreadstat.read_sas7bdat` 提取列名、精确总行数（`meta.number_rows` / `len(df)`）与 `meta.column_names_to_labels`。
   - `.xpt`：`pyreadstat.read_xport` 在上传解析时读取完整行数（避免 XPT v5 `metadataonly=True` 头无总行数的问题）并提取 `meta.column_names_to_labels`。
   - `.parquet`：`pyarrow.parquet.ParquetFile` 读取 `metadata.num_rows`，并依次检查 Arrow `Field.metadata`（`label`、`SAS:label`、`cdisc_label`、`variable_label`、`description`）以及 Schema 级 `pandas` / `huggingface` / `column_labels` JSON 元数据；无内嵌标签的列优雅置为 `None`（前端绝不渲染 `"null"` 或 `"undefined"`）。
   - `.csv` / `.xlsx` / `.xls`：完全兼容既有解析逻辑（UTF-8-SIG / GB18030 / Latin-1 安全回退，拦截含 NUL 字节的伪装二进制）。
3. **服务端窗口化切片读取 `FileParser.read_preview_slice(file_path, offset, limit)`**：
   - `.sas7bdat`：使用 `pyreadstat.read_sas7bdat(path, row_offset=offset, row_limit=limit)` 仅反序列化当前页窗口 `[offset, offset + limit)`。
   - `.xpt`：使用 `pyreadstat.read_xport(path, row_offset=offset, row_limit=limit)` 仅读取目标窗口行。
   - `.parquet`：遍历 `ParquetFile` 的 `num_row_groups`，通过各 Row Group 的 `num_rows` 跳过窗口之前的 Row Groups，仅读取与 `[offset, offset + limit)` 相交的 Row Group 并在内存中精确切片，避免将数万/百万行全表一次性物化并序列化为 JSON。
   - `.csv`：严禁调用 `Path.read_bytes()` 将整文件一次性读入内存解码；先对首部最多 `64 KB` 前缀做非空与 NUL 字节快速门禁，再基于打开的文件流按 `("utf-8-sig", "gb18030", "latin-1")` 顺序通过 `csv.reader` + `itertools.islice` 流式读取表头、跳过 `offset` 条记录并仅截取最多 `limit` 条记录（读至 `offset + limit` 即刻停止磁盘读取），完整保持列类型推断、`NaN` -> JSON `null` 与中英文编码兼容。
   - `.xlsx` / `.xls`：使用 `skiprows=range(1, offset + 1), nrows=limit` 窗口化读取当前页并安全转换 `NaN` / `NaT` / `Timestamp` / `±Infinity` / `bytes` 为 JSON 安全标量。

### 3.2 `#17` 临床变量字典桥接与下游全链路兼容（`codebook_service.py`, `diff_calculator.py`, `cohort_engine.py`, `lineage_manifest_service.py`）

1. **上传即同步 `DatasetVariable.label`**：
   - 在 `POST /api/datasets/{dataset_id}/files`（及 `reparse` / `reparse-all`）成功解析文件后，将提取到的非空 CDISC `column_labels` 幂等写入/补全 `dataset_variables` 表（保留研究者既有人工覆写的 `label` 不被空值冲掉；新上传时自动创建带 `label`、`inferred_data_type`、`effective_data_type` 的 `DatasetVariable` 记录），并将 `label` 一并序列化进 `ColumnInfo.label`（`DatasetFile.column_info` JSON）。
   - 由此，`FilePreviewView`、`#17` `Variables` 字典标签页、`#5` 版本 Diff、`#6` Cohort Builder、`icde_inspect_dataset` 以及 Chat `@` 数据集引用开箱即自动携带 CDISC 变量标签。
2. **下游表格服务兼容扩展**：
   - `CodebookService.TABULAR_FILE_TYPES` 扩展为 `{"csv", "xlsx", "xls", "sas7bdat", "xpt", "parquet"}`，`read_tabular_for_profiling` 支持只读加载 `.sas7bdat`、`.xpt`、`.parquet`。
   - `FileParser.read_file`、`read_header_columns`、`read_file_for_diff` 与 `CohortEngine.read_tabular_lexical` 同步支持 `.sas7bdat`、`.xpt`、`.parquet`（保持主键列字符串精确字面值）。
   - `#18` `LineageManifestService` 的闭集枚举 `ManifestFileFormat` 扩展支持 `"sas7bdat"` 与 `"xpt"`（连同既有 `"csv"`, `"xlsx"`, `"xls"`, `"parquet"`, `"unknown"`），严格保持 100% 零自由文本闭集属性（绝不导出列名或 `DatasetVariable.label` 文本）。

### 3.3 分页预览与原始下载 REST 契约（`backend/app/routers/datasets.py`, `schemas/dataset.py`）

1. **分页数据预览端点**：
   - `GET /api/datasets/{dataset_id}/preview`（以及向后兼容扩展 `GET /api/datasets/{dataset_id}/files/{file_id}/preview`）：
     - 查询参数：
       - `project_id: Optional[str] = Query(None)`（强制执行 `_get_scoped_dataset` `#3` 项目作用域校验；缺失返 `422 PROJECT_SCOPE_REQUIRED`，跨项目或不存在返 `404`）；
       - `file_id: Optional[str] = Query(None)`（若传入不属于当前 `dataset_id` 的 `file_id`，严格返 `HTTP 404`；未传时自动解析数据集下的主表格文件）；
       - `offset: int = Query(0, ge=0)`（`offset < 0` 自动触发 FastAPI `HTTP 422`）；
       - `limit: int = Query(50, ge=1, le=500)`（`limit < 1` 或 `limit > 500` 如 `501`、`99999` 自动触发 `HTTP 422`）；
       - `column_filter: Optional[str] = Query(None)`（可选按字段编码或 CDISC 变量标签子串过滤返回列元数据，同时保留 `total_columns` 总列数信息）。
     - 响应结构（同时兼容既有 `FilePreview` 字段 `sample_rows` / `row_count` / `column_count` 与新增分页契约字段）：
       - `dataset_id`, `file_id`, `file_name`, `file_type`
       - `parse_status` (`"parsed"` | `"error"` | `"pending"`), `parse_error` (`str | None`)
       - `rows` 与 `sample_rows`（同一当前页行切片列表，保障 100% 向后兼容）
       - `columns: List[ColumnInfo]`（每项含 `name`, `label`, `data_type`, `non_null_count`, `unique_count`, `sample_values`）
       - `column_labels: Dict[str, Optional[str]]`（`{column_name: merged_label}`，优先合并 `#17` `DatasetVariable.label` 人工修订与文件内嵌标签）
       - `total_rows` / `row_count`, `total_columns` / `column_count`, `offset`, `limit`, `has_more: bool`
     - 当目标文件 `parse_status == "error"` 时，`GET /api/datasets/{dataset_id}/preview` 与 `GET /api/datasets/{dataset_id}/files/{file_id}/preview` 不抛 `500`，安全返回 `HTTP 200` 结构化降级载荷（`parse_status="error"`, `parse_error=...`, `rows=[]`, `sample_rows=[]`, `total_rows=0`, `has_more=False`），供前端直接渲染可操作的解析错误横幅与重解析/下载排查入口。
2. **原始只读文件流式下载端点**：
   - `GET /api/datasets/{dataset_id}/download`（可选 `?file_id=...&project_id=...`）与 `GET /api/datasets/{dataset_id}/files/{file_id}/download?project_id=...`：
     - 强制 `#3` `project_id` 作用域隔离：缺失 `project_id` 返 `422`；跨项目 `dataset_id`、不存在的 `dataset_id`、不存在的 `file_id`、或将数据集 B 的 `file_id` 拼接在数据集 A 路径下请求时，**一律返 `HTTP 404`**。
     - 校验物理文件路径严格受限于 `UPLOAD_DIR` 内且无符号链接穿越，使用 `FileResponse` 原样流式输出磁盘上的 `0o444` 原始文件，附带安全 RFC 5987 `Content-Disposition: attachment; filename="..."; filename*=UTF-8''...` 响应头，保证下载前后文件权限（`0o444`）与 SHA-256 字节级 100% 一致。

### 3.4 前端交互与 `(projectId, datasetId, ticket)` 异步防竞态（`UploadModal.tsx`, `FilePreviewView.tsx`, `ExportBar.tsx`, `datasetPreviewPagination.ts`）

1. **纯逻辑与竞态防护模块（`frontend/src/utils/datasetPreviewPagination.ts`）**：
   - 分页窗口数学计算：页码范围（`101–150 of 250`）、尾页不满页边界（`241–250 of 250`）、空表边界（`0 rows`）、`limit` 闭集钳制（`25 / 50 / 100 / 250 / 500`，硬上限 `<= 500`）与 `First / Prev / Next / Last` 禁用状态。
   - 双行表头格式化与列快速检索：按变量编码（`SUBJID`）或中英文 CDISC 标签（`Subject ID` / `年龄`）不区分大小写过滤可见列；无标签列返回 `label: null`，绝不渲染 `"null"` / `"undefined"`。
   - `DatasetPreviewRequestGuard`：按 `(projectId, datasetId, fileId, ticket)` + `AbortController` 协调快速翻页（`Page 1 -> Page 3 -> Page 2`）、修改每页行数、切换数据集或切换项目时的并发请求，确保慢返回的旧页数据绝不覆盖新页视图，且加载指示器严格按最新有效 `ticket` 归零。
2. **上传弹窗与预览工作区升级**：
   - `UploadModal.tsx`：支持拖入/选择 `.csv,.xlsx,.xls,.sas7bdat,.xpt,.parquet`，展示格式徽标（`CSV`、`Excel`、`SAS7BDAT`、`CDISC XPT`、`Parquet`），在上传完成步骤展示提取的 CDISC 变量标签列或 `parse_status === 'error'` 文件级清晰错误提示。
   - `FilePreviewView.tsx` & `ExportBar.tsx`：
     - 表头双行展示：第 1 行高亮显示变量编码（`SUBJID`），第 2 行在存在 CDISC 标签时清晰显示变量含义（`Subject ID`），无标签时保持整洁不展示空占位字面量；
     - 顶部提供列编码/标签实时过滤框与一键原文件 `Download` 按钮（同时在底部 `ExportBar.tsx` 当选中数据集文件时提供快捷原始文件下载入口，保留既有零自由文本 `manifest.json` 导出能力）；前端全量 REST、分块上传、SSE 流式对话与 `downloadDatasetFile()` 原始 `Blob` 下载统一经由 `frontend/src/utils/clientAuth.ts` / `api.ts` 的 `authenticatedFetch` 发起，支持 `setTrialAuthToken()` / `getTrialAuthToken()`、`sessionStorage.getItem('icde_auth_token')` 及 `VITE_ICDE_AUTH_TOKEN` 自动注入 `Authorization: Bearer <token>`（未配置 Token 时省略 `Authorization` 头并默认 `credentials: 'same-origin'`，无缝兼容浏览器 HTTP Basic Auth 与仅 Token 的 `ICDE_TRIAL_MODE=1` 模式）；
     - 底部接通真实服务端分页控制栏（`First`、`Prev`、`Next`、`Last`、精确行区间 `101–150 of 250`、每页条数选择器 `25 / 50 / 100 / 500`）；
     - 当 `parse_status === 'error'` 时展示非崩溃结构化错误告警卡片（含具体 `parse_error` 原因、重试解析与原始文件下载按钮）。
