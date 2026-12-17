# PRD: `PIS-F21` (`qitong/ICDE#21`) — 按「研究 > 锁库分期 > 数据集」三级目录树归类浏览与临床编目元数据录入及就地编辑

- **Tracking Issue**: [`qitong/ICDE#21`](https://github.com/qitong/ICDE/issues/21) (`PIS-F21`)
- **Approved Scope Reference**: [`qitong/ICDE#21#issuecomment-7688096146`](https://github.com/qitong/ICDE/issues/21#issuecomment-7688096146) (`5.0–8.0h`; **仅交付隔离待审 Draft PR — 严禁转正、严禁合并、严禁部署**)
- **Branch Baseline**: `qitong/icde-21-study-lock-catalog` from `origin/main@77ab91b6934a1fff89e04302b0123cc0e8f07e6d` (contains PR #35 `PIS-F13`)
- **Feature List**: [docs/prd/ICDE-21-feature-list.md](./ICDE-21-feature-list.md)

---

## 1. 背景与临床研究工作流痛点

在真实临床试验统计编程与锁库审阅场景中，同一课题项目（Project）内往往同时承载多个研究编号（Study，如 `SYNTH-NSCLC-301`、`SYNTH-NSCLC-302`）以及同一研究下多次数据切点与锁库分期（Lock Version / Cut，如期中分析 `IA1-Cut`、`IA2-Cut` 与最终锁库 `Final-DBL`）的多张领域数据集（如 `SYNTH_ADSL`、`SYNTH_ADAE`、`SYNTH_ADTTE`）。当前工作区存在三项核心体验断点：

1. **上传入口缺少临床编目录入**：尽管后端 `Dataset` ORM 已预留 `study_name`、`version_name`、`crf_version`、`patient_id_column`、`description` 字段，但前端 `UploadModal` 上传时仅能填写数据集名称与描述，研究者无法在导入数据时录入研究编号、锁库分期、CRF 版本与受试者单列主键列名。
2. **存量与已上传数据集无法就地修订编目**：后端缺少局部编目更新接口 `PATCH /api/datasets/{dataset_id}`，前端右侧详情面板 `DatasetMetaPanel` 仅做只读展示，研究者无法对历史未编目（`Uncategorized / Default`）数据集或需要更正分期标签（如 `IA1-Cut -> IA2-Cut`）的数据集执行就地修订。
3. **侧边栏缺少 `Study > Lock Version > Dataset` 三级目录树视图**：后端虽已有 `GET /api/projects/{project_id}/tree`，但前端侧边栏 `FileTree` 尚未提供「按研究分期（Study > Lock Version）」目录树视图切换与持久化能力，所有数据集难以按临床研究与锁库批次直观归组检索。

---

## 2. 严格边界与安全红线（Scope & Hard Red Lines）

1. **严格范围收敛**：
   - 本卡仅覆盖：
     1. 侧边栏 `Study > Lock Version > Dataset` 三级目录树视图入口、实时搜索过滤、空分组自动收敛与刷新后归组持久化；
     2. `UploadModal` 上传时录入与 `DatasetMetaPanel` 就地编辑数据集名称（`name`）、研究编号（`study_name`）、锁库分期（`version_name`）、CRF 版本（`crf_version`）、受试者单列主键列（`patient_id_column`）及描述（`description`）；
     3. 后端 `PATCH /api/datasets/{dataset_id}` 局部编目更新契约（严格沿用 `#3` `project_id` 作用域契约，空名称、复合主键或已解析表头中不存在的主键列返回结构化 `HTTP 422`）；
     4. 旧未编目记录（`study_name IS NULL/""`, `version_name IS NULL/""`）向 `Uncategorized > Default` 的平滑兼容。
   - **严禁跨卡扩写**复合多列主键算法、不新增任何临床统计推断规则、不改变既有客户端 REST 契约字段类型。
2. **`PATCH` 仅更新数据集级编目元数据 & 源数据 `RAW 0o444` 零触碰铁律**：
   - `PATCH /api/datasets/{dataset_id}` 启用 `ConfigDict(extra="forbid")`，**仅允许更新 SQLite `datasets` 表的编目元数据字段**（`name`, `description`, `study_name`, `version_name`, `crf_version`, `patient_id_column`, `updated_at`）。
   - 严禁通过该接口篡改 `id`、`type`、`folder_path`、`parent_dataset_id`、`source_dataset_id`、`script_id`、`is_stale`、`file_count`、`total_size` 等结构/血缘字段（传入未知或非编目字段一律 fail-closed 返回 `HTTP 422`）。
   - 编目修订前后：原数据集 `id`、磁盘 `RAW` 物理文件 `0o444`（目录 `0o555`）只读权限与字节级 SHA-256 哈希、`#13/#17` CDISC 变量标签与分页预览/原始文件下载哈希、`#22` 血缘边及 `#18` 锁定脚本修订（`script_revision_number` / `script_code_sha256`）、以及 `#5` 锁库版本差异对比（`GET/POST /api/datasets/{id}/diff`）必须 100% 保持正确与零回归。
3. **沙箱保护、`SYN-LINEAGE-DEMO` 只读基线保护与 `100% SYN-*` 数据合规**：
   - **严禁修改**受保护脚本执行沙箱（`backend/app/services/script_executor.py`、`backend/app/services/_script_runner.py`）。
   - 对 `#22` 官方只读验证基线项目 `SYN-LINEAGE-DEMO`（`is_verified_official_synthetic_lineage_demo_project == True`），`PATCH /api/datasets/{dataset_id}` 与血缘写接口保持一致，拒绝篡改并返回 `HTTP 409 DEMO_PROJECT_READ_ONLY`，防止破坏官方合成演示快照完整性。
   - 全程研发与自动化测试 **100% 仅使用程序化生成的 `SYN-*` / `SYNTH_*` 合成数据**，零真实患者数据、零明文密钥、零测试上传残留。

---

## 3. 核心架构与详细设计

### 3.1 SQLite 幂等兼容迁移与 `ProjectTree` 聚合服务（`backend/app/database.py`, `routers/projects.py`, `schemas/project.py`）

1. **旧库幂等 Schema 兜底（`migrate_sqlite_schema`）**：
   - 在 `backend/app/database.py` 中对已存在的 `datasets` 表执行幂等列检查（补齐历史库可能缺失的 `study_name VARCHAR(255)`、`version_name VARCHAR(100)`、`crf_version VARCHAR(50)`、`patient_id_column VARCHAR(100)`），并建立复合索引 `ix_datasets_project_study_version ON datasets (project_id, study_name, version_name)`，保障大项目目录树聚合稳定在毫秒级。
2. **三级目录树聚合端点 `GET /api/projects/{project_id}/tree`**：
   - 严格仅查询 `Dataset.project_id == project_id` 的课题内数据集（绝不混入 `project_id IS NULL` 的历史未归属池资产）；若可选查询参数 `?project_id=` / `?scope_project_id=` 与路径 `{project_id}` 冲突，fail-closed 返回 `HTTP 404`。
   - 空白安全的历史兼容归组：
     - `study_label = (dataset.study_name or "").strip() or "Uncategorized"`
     - `version_label = (dataset.version_name or "").strip() or "Default"`
   - 确定性排序：命名研究按大小写无关字典序排列在前，`"Uncategorized"` 置于末尾；同一研究下的命名锁库分期按字典序排列在前，`"Default"` 置于末尾；同一锁库分期内的数据集按 `(name.casefold(), created_at, id)` 稳定排序。
   - `DatasetSummary` 在 100% 保留既有字段（`id`, `name`, `type`, `file_count`, `created_at`）基础上，向后兼容附带 `study_name`、`version_name`、`crf_version`、`patient_id_column`、`is_stale`、`stale_reason`、`is_manual` 摘要字段。

### 3.2 `PATCH /api/datasets/{dataset_id}` 局部编目更新与表头感知 `422` 校验契约（`backend/app/schemas/dataset.py`, `routers/datasets.py`）

1. **请求模型 `DatasetUpdate`（`extra="forbid"`）**：
   - 支持按需局部提交（基于 `model_fields_set` 区分「未传字段保持原值」与「显式传 `null` / 空串清空可选编目字段」）：
     - `name: Optional[str]`（必填非空：显式提交 `null`、`""` 或纯空白字符立即返回 `HTTP 422 EMPTY_DATASET_NAME`；超 255 字符返回 `HTTP 422 DATASET_NAME_TOO_LONG`）。
     - `study_name: Optional[str]`（可选，`<= 255` 字符；显式提交 `null` 或空白串时归一化为 `None`，回退至 `Uncategorized`）。
     - `version_name: Optional[str]`（可选，`<= 100` 字符；显式提交 `null` 或空白串时归一化为 `None`，回退至 `Default`）。
     - `crf_version: Optional[str]`（可选，`<= 50` 字符；显式提交 `null` 或空白串时归一化为 `None`）。
     - `description: Optional[str]`（可选；显式提交 `null` 或空白串时归一化为 `None`）。
     - `patient_id_column: Optional[str]`（受试者单列主键，`<= 100` 字符）：
       - 未包含在 `model_fields_set` 中时：**完全保留存量值不触发误杀**（兼容未含 `SUBJID` 列的旧未编目表仅修改 `study_name` / `version_name` 等编目信息）；
       - 显式传 `null` 时：清空为 `None`；
       - 显式传空白字符串 `""` / `"   "` 时：返回结构化 `HTTP 422 EMPTY_PATIENT_ID_COLUMN`；
       - 显式传非空列名时：实时只读读取该数据集主已解析表格文件的物理表头（`FileParser.read_header_columns`）：
         1. 若包含复合主键分隔符（如 `SUBJID,AESEQ`、`SUBJID+VISIT`、`SUBJID;VISIT`）且非真实单列列名，返回 `HTTP 422 COMPOSITE_PRIMARY_KEY_UNSUPPORTED`；
         2. 若数据集尚无已成功解析的表格文件（如 `0` 文件或 `parse_status == "error"`），返回 `HTTP 422 PATIENT_ID_COLUMN_UNVERIFIABLE`；
         3. 若指定列名不存在于已解析表头中，返回 `HTTP 422 PATIENT_ID_COLUMN_NOT_FOUND`（严格遵守 `#17` Q2 零个体值泄露纪律，错误载荷仅含结构化错误码与诊断说明，绝不输出单元格数据）。
     - `project_id: Optional[str]`（仅作查询参数/请求体双重作用域一致性校验，绝不修改 `dataset.project_id`）。
2. **作用域、只读保护与原子回滚**：
   - 沿用 `_resolve_dual_project_scope` + `_get_scoped_dataset`：缺失 `project_id` 返回 `422 PROJECT_SCOPE_REQUIRED`；query 与 body `project_id` 不一致返回 `422 CROSS_PROJECT_CATALOG_FORBIDDEN`；跨项目访问、不存在的数据集或 `project_id IS NULL` 未归属数据集一律返回 `HTTP 404`。
   - 任何 `422` / `404` / `409` 校验失败均在事务提交前拦截，SQLite 原记录 100% 保持零变动。
   - 对 `DatasetType.RAW` 数据集，在提交前（`db.flush()` 后、`db.commit()` 前）通过 `WorkspaceGuard.snapshot_raw_files(..., enforce_readonly_modes=True)` + `verify_raw_files_unchanged` 强制防御性校验磁盘物理文件权限（文件 `0o444`、目录 `0o555`、无软链且严格收敛于 `UPLOAD_DIR`）与 SHA-256 摘要零变动；任何权限漂移或校验失败均 fail-closed 返回 `HTTP 409 RAW_READONLY_INTEGRITY_VIOLATION`（或回滚异常），保证 RAW 验证失败绝不提交编目元数据。
3. **创建入口 `DatasetCreate` 同步加固**：
   - `POST /api/datasets` 同步拦截纯空白 `name`（`HTTP 422`）及复合主键表达式 `patient_id_column`（`HTTP 422 COMPOSITE_PRIMARY_KEY_UNSUPPORTED`），并对 `study_name`、`version_name`、`crf_version`、`description` 做去首尾空白与空串转 `None` 归一化。

### 3.3 前端交互与防竞态设计（`studyLockCatalog.ts`, `FileTree.tsx`, `UploadModal.tsx`, `DatasetMetaPanel.tsx`, `LineageView.tsx`）

1. **纯逻辑聚合、搜索剪枝与防竞态模块（`frontend/src/utils/studyLockCatalog.ts`）**：
   - `buildStudyLockCatalogTree`：消费 `state.projectTree`（`GET /api/projects/{id}/tree`）并与当前课题 `scopedDatasets` 按 `dataset.id` 融合，生成三级 `Study > Lock Version > Dataset (> Files)` 树结构；支持按研究编号、锁库分期、CRF 版本、数据集名称及内部文件名实时过滤并自动展开命中路径，清空搜索词后完整恢复原展开状态。
   - 视图开关状态（`'default' | 'study_lock'`）持久化至 `localStorage['icde_dataset_tree_view_mode']`，保证浏览器刷新后仍保持「按研究分期」三级目录树归组视图。
   - `buildDatasetCatalogPatchPayload`：对比原 `Dataset` 与编辑草稿，仅向 `PATCH /api/datasets/{id}` 发送实际变更的编目字段（清空可选字段时显式发送 `null`），确保对历史遗留表仅修订 `Study / Lock Version` 时平滑生效。
   - `DatasetCatalogUpdateGuard`：绑定 `(projectId, datasetId, ticket)` + `AbortController` + `ProjectEpochCoordinator`，防止在并发点击保存、快速切换选中数据集或切换课题项目时发生跨数据集/跨项目状态串写。
2. **`UploadModal.tsx` 上传编目录入**：
   - 在上传表单中提供 `Study ID`、`Lock Version / Cut`、`CRF Version`、`Subject Primary Key Column`（单列主键，默认占位 `SUBJID`）与 `Description` 输入栏。
   - 在 `runDatasetUploadFlow` 与后端 `POST /api/datasets`（`ephemeral_upload_shell=true` 签发一次性 `upload_cleanup_token`）、`POST /api/datasets/{id}/files?patient_id_column=...` 与 `DELETE /api/datasets/{id}`（校验 `X-ICDE-Upload-Cleanup-Token`）中：
     1. **共享单数据集原子并发保护、提交前严格 `RAW 0o444/0o555` 核实与 SQLite 提交不确定性保全契约（`backend/app/services/dataset_concurrency.py`, `backend/app/routers/datasets.py`）**：
        - 清理资格检查（`is_authorized_ephemeral_upload_shell_cleanup` 纯谓词）与 `DeletionCoordinator.delete_dataset` 三阶段删除动作，同所有数据集落库/变更提交共享同一按 `dataset_id` 字典序加锁的原子临界区。
        - **提交前严格 `RAW 0o444/0o555` 锁定与重验（`_lock_and_verify_raw_upload_tree_or_raise`）**：严禁吞掉目录遍历（`os.walk(..., onerror=...)`）、`os.lstat` 或 `os.chmod` 异常；提交前对所有目录与文件重新执行 `os.lstat` 核实实际权限确为 `0o555` / `0o444`（非软链常规文件/目录），任何权限异常一律走可恢复的提交前失败（`500 RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED`，仅回滚当次新晋升文件、100% 保全既有文件与临时壳恢复资格）。
        - **SQLite 提交结果核实与不确定性保全（`_verify_persisted_upload_commit_state`）**：若 `db.commit()` 抛出异常，先通过 `db.get_bind()` 独立连接核实 `dataset_files` 真实持久状态——仅在证明未提交（`0` 持久化记录）时才清理当次晋升文件；若核实已持久化则保全只读文件、吊销临时壳清理令牌并恢复响应；若无法判断（`indeterminate`）则严禁删除可能关联持久化记录的文件，吊销自动清理资格并返回 `UPLOAD_COMMIT_OUTCOME_INDETERMINATE` 恢复提示；提交后 `db.refresh` 异常亦完整保全文件、记录、归属与只读权限。
     2. **前端严格区分「上传尚未提交」、「上传响应不确定」与「文件已落库但编目更新失败」**：
        - **上传尚未提交**（`uploadFiles` 明确返回 `400/413/415/422` 提交前拒绝，或 `5xx`/网络异常经 `getDataset` 探针确认为 `0` 文件）：仅对当前上传流程显式创建并持有所有权证明的未提交临时空壳执行补偿清理；若清理异常，回显告警并提供一键「重试清理残留数据集」恢复（收到 `409 EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED` 时自动撤销本地临时壳标记以保全已提交数据）。
        - **上传响应不确定**（`uploadFiles` 发生 `5xx` 提交后读取异常或响应中断）：先通过 `getDataset` 核对服务端真实落库状态——若检测到文件已提交则立即撤销删除资格并无缝进入预览/编目恢复流程；若 `getDataset` 亦不可达导致状态不确定，立即撤销本地自动清理资格、**严禁调用 `deleteDataset` 且严禁渲染删除重试提示**，引导用户先核对已落库数据。
        - **文件已落库但编目更新失败**（`uploadFiles` 已成功落库并加锁 `RAW 0o444/0o555`，后续 `PATCH /api/datasets/{id}` 编目更新失败）：立即吊销前端临时壳清理资格、**严禁调用 `deleteDataset`**，完整保留已落库数据集与物理文件，并在预览步展示专属编目恢复提示横幅（支持点选已解析表头列芯片就地「重试保存编目」或一键「前往详情面板编辑编目」）。
3. **`DatasetMetaPanel.tsx` & `LineageView.tsx` 就地编目编辑**：
   - 右侧详情面板「Clinical Catalog & Basic Information」区块完整展示 `Study`、`Lock Version`、`CRF Version`、`Patient ID Column` 与 `Description`（未编目字段清晰显示 `Uncategorized` / `Default`）。
   - 点击「编辑编目（Edit Catalog）」展开就地编辑表单，支持从当前数据集已解析列名列表（`<datalist>` 候选）选择或输入单列主键、修改名称/研究/锁库分期/CRF 版本/描述并一键保存；`422` 校验错误在面板内以结构化告警横幅即时展示且不污染原展示值；保存成功后同步刷新 `datasets`、`projectTree` 与当前 `metadataData`，侧边栏三级目录树与版本对比弹窗即时联动更新。
4. **`FileTree.tsx` 三级目录树切换与一键预览**：
   - `datasets` 目录栏内置视图切换按钮组（`默认视图` / `研究分期 Study > Lock`），切换至 `研究分期` 后按 `Study > Lock Version > Dataset` 三级层级清晰渲染，保留 `RAW` / `DERIVED` 图标、`CRF` / 文件数徽标及 `#5` 黄色 `Stale` 过期徽标；点击数据集可查看/编辑详情编目，点击快捷预览按钮或展开内部数据文件即可直接在 `FilePreviewView` 分页预览数据。
