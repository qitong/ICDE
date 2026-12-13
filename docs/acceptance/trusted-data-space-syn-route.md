# ICDE 可信数据空间（Trusted Data Space）模块级 4 步合成验收路线（`SYN-*`）

## 1. 基线版本与在线预览入口实核

### 1.1 固定代码基线与覆盖模块范围
- **目标模块**：可信数据空间（Trusted Data Space）已合并交付能力组合：
  - `#3` 同实例 `project_id` 课题工作区空间隔离与三阶段安全删除
  - `#17` 临床变量字典（类型人工纠偏、Q1 显式缺失码、客观完整性/分位/频数画像、Q2 双端 `sample_values` 脱敏导出）
  - `#22` 100% 合成多跳临床数据集血缘依赖图 Demo（`SYN-LINEAGE-DEMO`）与服务端防伪徽标认证
  - `#20` 无工具纯文本降级护栏、`Capabilities` 工具状态抽屉与 `WorkspaceGuard`（`RAW 0o444` / 目录 `0o555` 只读锁）
- **`main` 合入基线**：`main@9f2e46f8b17eeddfeb0fc4ca3dcea753c62dfdd0`（对应 `main` GitHub Actions CI Run `48938385483` Backend + Frontend 双绿）。
- **数据合规红线**：全程 100% 使用确定性合成数据（受试者主键 100% 符合 `^SYN-SUBJ-\d{4}$`），零真实患者数据、零明文凭据或 API Key、零宿主机个人目录路径。

### 1.2 在线预览现状核实（2026-12-13 14:32 CST 只读实核）
- **本机端口探测**：
  - `http://127.0.0.1:18613/api/health` → `Connection refused`
  - `http://127.0.0.1:8000` → `Connection refused`
  - `http://127.0.0.1:5173` → `Connection refused`
- **远端共享主机状态**：
  - `spark-e420:8613` 仍停留在 `2026-12-04` 旧版 `main@a5596214`（尚未包含 `#3`、`#17`、`#22`、`#20` 合入能力）；
  - 本验收试点未获远端主机部署授权，共享主机部署统一归口 `小卡比·代码·部署`。
- **实核结论**：当前**无运行 `main@9f2e46f8` 的 Mac 可达在线预览入口**。本路线绝不冒称远程 GPU 在线演示，提供以下**离线确定性 CLI/Pytest + 本地临时目录隔离双服务（`uvicorn` + `vite`）双模复现实验路线**。

### 1.3 可复现本地隔离启动与清理命令

#### 模式 A：一键确定性离线 HTTP 验收与同版 `SYN-*` 数据包生成（零常驻进程）
在仓库根目录执行（内部自动创建并彻底清理独立 `mktemp -d` 临时工作区，绝不写入 `backend/uploads/` 或 `backend/icde.db`）：

```bash
python backend/scripts/run_trusted_data_space_acceptance.py \
  --bundle-out /tmp/SYN-ICDE-TDS.zip \
  --receipt-out /tmp/tds-acceptance-receipt.json
```

#### 模式 B：本地隔离 `uvicorn` + `vite` 交互式 UI 验收启动
使用 `realpath` 解析后的临时目录隔离 SQLite 数据库、上传目录与密钥文件（避免 macOS `/tmp` 软链触发 `SYMLINK_UPLOAD_DIR_FORBIDDEN` 防护）：

```bash
TDS_TMP="$(python3 -c 'import pathlib, tempfile; print(pathlib.Path(tempfile.mkdtemp(prefix="icde_tds_ui_")).resolve())')"
mkdir -p "$TDS_TMP/uploads"

# 终端 1：启动隔离后端 API（假设绑定空闲端口 18000，前端运行于 15173）
DATABASE_URL="sqlite:///$TDS_TMP/icde_tds.sqlite" \
ICDE_UPLOAD_DIR="$TDS_TMP/uploads" \
LLM_SECRET_KEY_FILE="$TDS_TMP/.icde_secret_key" \
ICDE_CORS_ORIGINS="http://127.0.0.1:15173,http://localhost:15173" \
uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 18000

# 终端 2：启动隔离前端开发服务器并代理至上述后端
VITE_DEV_BACKEND_URL="http://127.0.0.1:18000" \
npm --prefix frontend run dev -- --host 127.0.0.1 --port 15173 --strictPort
```

验收完成后停止两个进程，解锁 `0o444`/`0o555` 只读目录并删除临时目录：

```bash
chmod -R u+w "$TDS_TMP" && rm -rf "$TDS_TMP"
```

---

## 2. 同版 100% 合成验收数据包（`SYN-ICDE-TDS-<short_sha>.zip`）

由 `build_synthetic_bundle(zip_path, base_commit)` 固定排序与固定 ZIP 时间戳（`2026-12-13T00:00:00`）确定性构建，包含以下 5 个文件：

| 文件名 | 行数 / 条目数 | 字节数 | 固定 SHA-256（内容摘要） | 用途说明 |
| --- | ---: | ---: | --- | --- |
| `SYN_ADSL_TDS_20.csv` | `20` 行（7 列） | `844` | `d17111bbd553b8b4f22d12f5b060cfa0ed2d924a78a44c0a7f27fd840b6ec6b8` | `SYN-SUBJ-0001..0020` 合成肿瘤基线表：`AGE` 含 3 例空值、`ECOG` 含 2 例 `'UNK'`、`SEX` (`M`/`F`)、`CNSR` (`0`/`1`)、`ARM` (`SYN-ARM-EXP`/`SYN-ARM-CTRL`)、`OS_MONTHS` |
| `SYN_CODEBOOK_VALID.json` | `7` 列定义 | `2050` | `740e6d572d48d88827c9e5d510a828156abc16f6cd98ec12f71b098e971c3a3f` | 合法临床变量字典：纠偏 `SEX`/`CNSR` 为 `categorical`、声明 `CNSR` 中文标签与 `0/1` 码表、声明 `ECOG` `missing_codes=["UNK"]`、绑定 `SUBJID` `primary_key` |
| `SYN_CODEBOOK_BAD_UNKNOWN_COL.json` | `2` 列定义 | `452` | `47bc65290704cc2f36a57df04b0525bb2e587b093d634015b32b2a240b825718` | 负例测试字典：混合 1 个合法列修改（`AGE`）与 1 个不存在列（`NON_EXISTENT_BIOMARKER`），用于验证 `HTTP 422` 全批原子回滚 |
| `manifest.json` | 4 文件清单 | 动态绑定 commit | 随 `base_commit_sha` 确定性生成 | 记录 `base_commit_sha`、`synthetic_attestation` 与各文件 `sha256`/`bytes`/`rows`（零宿主机路径、零密钥） |
| `README.md` | 复现说明 | 动态绑定 commit | 随 `base_commit_sha` 确定性生成 | 数据包结构与本地隔离复现命令说明 |

> 当 `--base-commit 9f2e46f8b17eeddfeb0fc4ca3dcea753c62dfdd0` 时，整包 ZIP 确定性 SHA-256 为 `1bae0925534dc6e45cd3bcf031a1d507946513bc7077269f575702e63ca358a1`。

---

## 3. 可信数据空间 4 步 `SYN-*` 用户验收路线总表

| 场景 ID | 验收目标 | UI 交互入口 | REST / RPC 接口契约 | 100% 合成输入 | 预期画面、状态码与安全不变量 | 归档证据文件名 |
| --- | --- | --- | --- | --- | --- | --- |
| `TDS-SYN-01` | 创建合成隔离项目并确认能力护栏 | 顶栏 `Project Workspace Selector` → `新建课题项目 (New Project)`；右栏 `AI Assistant` 顶部 `Capabilities` 按钮（`toggle-capabilities-drawer-btn`） | `POST /api/projects`；`GET /api/harness/status?project_id=<id>` | 项目名 `SYN-TRUSTED-SPACE-DEMO` | `POST /api/projects` 返回 `HTTP 201`，普通项目 `is_verified_synthetic_lineage_demo=false`（血缘视图顶栏不展示服务端防伪 `[SYNTHETIC DEMO]` 绿标，即使请求体伪造传入该字段亦被忽略）；`Capabilities` 抽屉展示 `6` 个 MCP 工具与 `WorkspaceGuard RAW 0o444 只读锁`（`raw_guard_enabled=true`），零内部 URL 或密钥泄露 | `tds-step1-project-and-capabilities.png`、`tds-acceptance-receipt.json` |
| `TDS-SYN-02` | 加载合成临床数据与变量字典纠偏 / 自定义缺失码 / 双端脱敏导出 | 左栏底部 `Upload Dataset` 弹窗上传 CSV；选中数据集后切入主工作区 `Variables` 页签编辑、保存并点击 `导出 JSON` | `POST /api/datasets`（`201`）+ `POST /api/datasets/{id}/files?project_id=<id>`（`200`）；`GET/PATCH /api/datasets/{id}/variables?project_id=<id>`；`GET /api/datasets/{id}/variables/export?project_id=<id>&format=json`；`POST /api/harness/mcp?project_id=<id>`（`icde_inspect_dataset`） | `SYN_ADSL_TDS_20.csv`（SHA-256 `d17111bb...`）与 `SYN_CODEBOOK_VALID.json` | 上传后底层 `RAW` CSV 立即锁定 `0o444`（目录 `0o555`）；纠偏 `SEX`/`CNSR` 为 `categorical`（展示 `已纠偏` 标记），设置 `CNSR` 标签 `"总生存删失标志"` 与 `{"0":"死亡事件","1":"删失"}`（`8 (40.0%)` / `12 (60.0%)`），为 `ECOG` 显式声明 `missing_codes=["UNK"]`（缺失由 `0` 变为 `2 / 20 (10.0%)`），`AGE` 展示缺失 `3 / 20 (15.0%)` 与五数分位 `48 / 60 / 65 / 71 / 79`；导出的 `codebook.json` 与 MCP `icde_inspect_dataset` 双端剥离 `SUBJID` 个体 `sample_values`（`sample_values_redacted=true`）；`RAW` 文件保持 `0o444` 且 SHA-256 零变化 | `tds-step2-variables-codebook.png`、`tds-acceptance-receipt.json` |
| `TDS-SYN-03` | 查看已合并多跳合成血缘依赖图与幂等防重 | 切入主工作区 `Metadata` 页签 → 点击 `加载合成血缘 Demo（SYN-*）` → 切换 `项目全图` 并点击节点聚焦 | `POST /api/projects/seed-lineage-demo`（连续调用 2 次）；`GET /api/projects/{id}`；`GET /api/projects/{id}/lineage`；`GET /api/datasets/{focus_id}/lineage?project_id=<id>` | 固定种子 `SYN_LINEAGE_SEED=20261211` 自动生成的 `SYN-LINEAGE-DEMO`（6 表共 340 行） | 首次返回 `status="seeded"`，`GET /api/projects/{id}` 返回 `is_verified_synthetic_lineage_demo=true`，`Dataset Lineage DAG` 顶栏展示服务端认证 `[SYNTHETIC DEMO]` 徽标；渲染 `6` 个多跳/分支/双父汇聚合成数据集节点（`340/340` 行全符合 `^SYN-SUBJ-\d{4}$`，3 张 `RAW` 表锁定 `0o444`）与 `5` 条逐跳有向边；点击节点聚焦右侧只读详情；二次调用幂等返回 `status="already_seeded"`（零重复项目、零新增磁盘目录） | `tds-step3-lineage-graph.png`、`tds-acceptance-receipt.json` |
| `TDS-SYN-04` | 跨项目隔离与非法输入失败关闭负例（`4a` / `4b` / `4c`） | 切回 `SYN-TRUSTED-SPACE-DEMO` 的 `Variables` 页签 → 点击 `导入字典 (.json/.csv)` 上传非法字典 `SYN_CODEBOOK_BAD_UNKNOWN_COL.json` 观察 `HTTP 422` 拦截横幅与原表零污染；配合 HTTP 负例断言 | `4a`: `GET /api/datasets/{ds_a}/variables?project_id={proj_b}`；`4b`: `POST /api/datasets/{ds_a}/variables/import?project_id={proj_a}`；`4c`: `POST /api/projects`（注入 `synthetic_seed_key`）、`POST /api/projects/seed-synthetic-demo?reset=true`、`ICDE_TRIAL_MODE=1` 未认证写请求 | `SYN-ISOLATION-PEER`、`SYN_CODEBOOK_BAD_UNKNOWN_COL.json`（含合法 `AGE` 修改 + 未知列 `NON_EXISTENT_BIOMARKER`） | `4a`: 跨项目读取变量字典/导出均返回 `HTTP 404`（`CROSS_PROJECT_DATASET_ACCESS_DENIED`），零字段泄露；`4b`: 导入返回 `HTTP 422`（`code="UNKNOWN_COLUMNS"`, `unknown_columns=["NON_EXISTENT_BIOMARKER"]`），UI 顶部弹出红色报错提示且同批合法列 `AGE`（`"入组基线年龄"` / `"岁"`）100% 原子回滚零半截写入，`RAW` 文件保持 `0o444`；`4c`: 注入 `synthetic_seed_key` 与 `?reset=true` 均返回 `HTTP 422`，`ICDE_TRIAL_MODE=1` 未携带凭据写请求返回 `HTTP 401`（含 `WWW-Authenticate`）且零 DB/磁盘落盘 | `tds-step4-fail-closed-evidence.png`、`tds-acceptance-receipt.json` |

---

## 4. 分步契约与断言细则

### 4.1 `TDS-SYN-01`：创建合成隔离项目并确认能力护栏
1. **项目空间创建与防伪校验**：
   - 请求 `POST /api/projects`，载荷 `{"name": "SYN-TRUSTED-SPACE-DEMO", "description": "..."}`。
   - 断言响应 `HTTP 201`，返回独立 `id` 且 `is_verified_synthetic_lineage_demo === false`（即便客户端在请求体中附带 `"is_verified_synthetic_lineage_demo": true`，后端 `ProjectCreate` 亦将其作为只读排除项忽略，血缘 DAG 顶栏绝不渲染官方防伪 `[SYNTHETIC DEMO]` 徽标）。
2. **能力底座与只读守卫核验**：
   - 打开右侧 `Capabilities` 抽屉，前端请求 `GET /api/harness/status?project_id=<proj_id>`（`HTTP 200`）。
   - 断言 `mcp_tools` 精确包含 6 个临床数据工具：`icde_list_datasets`、`icde_inspect_dataset`、`icde_list_scripts`、`icde_save_script`、`icde_derive_dataset`、`icde_request_approval`；`raw_guard_enabled === true`；响应体不含任何内部服务地址、凭据令牌或宿主机个人路径。

### 4.2 `TDS-SYN-02`：加载合成临床数据与变量字典纠偏 / 自定义缺失码 / 双端脱敏导出
1. **分步项目级上传与 `RAW 0o444` 锁定**：
   - 前端 `UploadModal` 依次调用 `POST /api/datasets`（`HTTP 201`，显式绑定 `project_id`）与 `POST /api/datasets/{dataset_id}/files?project_id=<proj_id>`（`HTTP 200`，上传 `SYN_ADSL_TDS_20.csv`）。
   - 上传完成后 `WorkspaceGuard.lock_raw_dataset_files` 自动将底层 CSV 设为 `0o444`、数据集目录设为 `0o555`，文件 SHA-256 固定为 `d17111bbd553b8b4f22d12f5b060cfa0ed2d924a78a44c0a7f27fd840b6ec6b8`，`GET /api/harness/status?project_id=<proj_id>` 中 `protected_raw_datasets` 增至 `1`。
2. **临床变量字典纠偏与 Q1 显式缺失码**：
   - 初始推断下，`N=20` 的 `SEX` 推断为 `text`、`CNSR` 推断为 `numeric`、`ECOG` 中的 `'UNK'` 按 Q1 规则绝不被启发式静默当成缺失（初始 `missing_count=0`）。
   - 在 `Variables` 页签提交 `PATCH /api/datasets/{dataset_id}/variables?project_id=<proj_id>`（`HTTP 200`）：
     - 将 `SUBJID` 标记为 `identifier` + `clinical_role="primary_key"`；
     - 将 `SEX` 与 `CNSR` 人工纠偏为 `categorical`（`is_type_overridden=true`）；
     - 为 `CNSR` 设置中文标签 `"总生存删失标志"`、`clinical_role="censoring"` 及码表 `{"0": "死亡事件", "1": "删失"}`，频数画像精确映射 `0: 死亡事件 -> 8 (40.0%)`、`1: 删失 -> 12 (60.0%)`；
     - 为 `ECOG` 显式声明 `missing_codes=["UNK"]`，缺失画像更新为 `missing_count=2`（`null_missing_count=0`, `sentinel_missing_count=2`, `missing_rate=0.10`）；
     - `AGE` 画像保持 `missing_count=3`（`15.0%`）与精确五数分位 `min=48, p25=60, median=65, p75=71, max=79`。
3. **Q2 双端脱敏导出与 `RAW` 零改动校验**：
   - 调用 `GET /api/datasets/{dataset_id}/variables/export?project_id=<proj_id>&format=json`（`HTTP 200`）与 `POST /api/harness/mcp?project_id=<proj_id>`（`icde_inspect_dataset`）：双端均严格剥离 `SUBJID` 主键列个体样本值（`sample_values_redacted=true`，导出内容零 `SYN-SUBJ-*` 个体编号）。
   - 再次校验底层 `RAW` CSV 权限仍为 `0o444`，SHA-256 与上传初始值 100% 一致。

### 4.3 `TDS-SYN-03`：查看已合并多跳合成血缘依赖图
1. **一键幂等生成与服务端徽标认证**：
   - 调用 `POST /api/projects/seed-lineage-demo`（`HTTP 200`），首次返回 `status="seeded"`，创建 `SYN-LINEAGE-DEMO`；`GET /api/projects/{lineage_proj_id}` 返回 `is_verified_synthetic_lineage_demo=true`，前端 `Dataset Lineage DAG` 顶栏渲染绿色 `[SYNTHETIC DEMO]` 认证徽标。
2. **多跳 / 分支 / 双父汇聚图谱、3 张 `RAW` 表 `0o444` 只读锁与合成主键全量核验**：
   - `GET /api/projects/{lineage_proj_id}/lineage`（`HTTP 200`）返回 `6` 个数据集节点（`SYN_DM_RAW_V1`、`SYN_DM_RAW_V2`、`SYN_LAB_RAW_V1`、`SYN_FAS_DERIVED`、`SYN_SAFETY_DERIVED`、`SYN_SUBGRP_DERIVED`）与 `5` 条逐跳边（含版本演进 `version_of`、单父派生、双父汇聚 `SYN_DM_RAW_V2 + SYN_LAB_RAW_V1 -> SYN_SAFETY_DERIVED` 及二跳派生 `SYN_FAS_DERIVED -> SYN_SUBGRP_DERIVED`）。
   - 逐表核验全部 3 张 `RAW` 数据集（`SYN_DM_RAW_V1`、`SYN_DM_RAW_V2`、`SYN_LAB_RAW_V1`）底层物理 CSV 文件权限均为 `0o444`、所在目录权限均为 `0o555`，且 `GET /api/harness/status?project_id={lineage_proj_id}` 返回 `protected_raw_datasets=3`。
   - 6 张 CSV 合计 `340` 行记录（`60+60+60+54+56+50`），`340/340` 行 `SUBJID` 100% 匹配 `^SYN-SUBJ-\d{4}$`。
   - 点击节点调用 `GET /api/datasets/{focus_id}/lineage?project_id={lineage_proj_id}`（`HTTP 200`）展示右侧只读元数据详情；二次调用 `POST /api/projects/seed-lineage-demo` 幂等返回 `status="already_seeded"`，递归文件树快照与项目数零变化。

### 4.4 `TDS-SYN-04`：跨项目隔离与非法输入失败关闭负例
1. **`4a` 跨项目访问失败关闭（`HTTP 404`）**：
   - 使用 `SYN-LINEAGE-DEMO` 或新建对等隔离项目 `SYN-ISOLATION-PEER` 的 `project_id` 请求 `SYN-TRUSTED-SPACE-DEMO` 下的数据集字典与导出接口（`GET /api/datasets/{ds_a}/variables?project_id={proj_b}`），严格返回 `HTTP 404`（`CROSS_PROJECT_DATASET_ACCESS_DENIED`），零字段名与统计值泄露。
2. **`4b` 非法变量字典导入全批原子回滚（`HTTP 422`）**：
   - 导入 `SYN_CODEBOOK_BAD_UNKNOWN_COL.json`（同时包含对合法列 `AGE` 的标签/单位修改与不存在列 `NON_EXISTENT_BIOMARKER`）。
   - 接口返回 `HTTP 422`（`code="UNKNOWN_COLUMNS"`, `unknown_columns=["NON_EXISTENT_BIOMARKER"]`）；随后读取字典确认 `AGE` 仍为 `"入组基线年龄"`（单位 `"岁"`），零半截落盘污染，底层 `RAW` 文件保持 `0o444` 与原 SHA-256。
3. **`4c` 保留字段 / 破坏性重置 / 未认证试用模式失败关闭（`HTTP 422` / `HTTP 401`）**：
   - `POST /api/projects` 注入保留字段 `synthetic_seed_key` → `HTTP 422`；
   - `POST /api/projects/seed-synthetic-demo?reset=true` → `HTTP 422`（`DESTRUCTIVE_RESET_FORBIDDEN`）；
   - 在 `ICDE_TRIAL_MODE=1`（配合内存随机令牌、零日志/落盘打印）下发起未携带凭据的写请求（`POST /api/projects`、`POST /api/datasets`、`PATCH /api/datasets/{id}/variables`、`POST /api/projects/seed-lineage-demo`）→ 全部返回 `HTTP 401`（含 `WWW-Authenticate: Basic realm="ICDE Synthetic Trial", charset="UTF-8"`），且通过 `sqlite_master` 全表行内容哈希快照与 `uploads` 目录递归逐文件 SHA-256 快照严格断言前后 100% 一致（零就地篡改、零新增落盘）。

---

## 5. 与既有 12/04 周五静态功能报告的边界区分

- **既有 2026-12-04 周五报告定位**：面向阶段性交付的全量静态功能盘点与架构说明。
- **本文件与配套验收套件定位**：聚焦「可信数据空间（Trusted Data Space）」单一业务模块的**端到端可交互 `100% SYN-*` 用户验收试点**，沉淀可确定性复跑的验收脚本（`backend/scripts/run_trusted_data_space_acceptance.py`）、自动化回归测试（`backend/tests/test_trusted_data_space_acceptance.py`）、同版 `SYN-*` 验收数据包以及本地真实 HTTP + Playwright UI 实测收据，供周五统一模块驱动 SDLC HTML 总览按模块直接引用，不替代亦不重复 12/04 静态盘点报告。
