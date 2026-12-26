# ICDE T142-GAP-03 — 版本化合成扩展夹具、合法 F06 确认演示队列与试用运维闭环 PRD

- **Issue**: `qitong/ICDE#54`
- **基线**: `origin/main@d4d38458dc77bc2cc90a70ae5d02668b5fabf7bd`
- **数据边界**: 100% 合成数据（`SYN-*` / `SYN-SUBJ-0001..SYN-SUBJ-0120`），零真实患者数据（Zero PHI），零密钥，不触发任何共享主机部署。

## 1. 背景与目标

既有 `SYN-ONCO-2026`（`SYN-ONCO-2026-v1`）合成演示项目包含 4 张只读 RAW 表（`SYN_ADSL_v1`、`SYN_ADSL_v2`、`SYN_ADAE_v1`、`SYN_ADLB_v1`）与 1 张派生表（`SYN_ADSL_FAS_v2`），其文件字节与 SHA-256 锚点已由 `test_f20_degraded_and_syn_demo.py` 与 `test_remote_trial_readiness.py` 严格锁定。随着 `F06`（结构化入排与 CONSORT 确认）、`F07-R2`（SYN 本地文本候选召回与人工确认）、`F08`（Table 1 基线统计）及 `F10-R1a`（来源核验报告与 DOCX/PDF 导出）合入主干，存在三项端到端验收缺口：

1. 旧 `SYN-ONCO-2026-v1` 不含明确标记 `effective_data_type="text"` 的自由文本病程列与 `YYYY-MM-DD` / `YYYY-MM` 混合日期事件表，无法开箱演示 `F07-R2`。
2. 旧 `SYN_ADSL_FAS_v2` 并非经合法 `F06` 队列确认流程产生的 `CohortDraft(status="confirmed")`，导致 `F10-R1a` 的 `/report-sources` 链路开箱为空。
3. 试用运维脚本 `smoke_trial.sh` 仅覆盖旧 9 项基础冒烟；`rollback_trial.sh` 缺少显式回滚前数据卷备份快照选项；GitHub Actions CI 缺少固定版本基础镜像的 Docker 构建自检。

本任务在不改动 `SYN-ONCO-2026-v1` 任何文件字节、SHA-256 与固定表计数的前提下，新增版本化扩展夹具 `SYN-ONCO-2026-V2` 并补齐冒烟、回滚快照与 CI 镜像构建闭环。

## 2. 核心设计方案

### 2.1 版本化合成扩展夹具 `SYN-ONCO-2026-V2`

- **隔离键**: `Project.synthetic_seed_key = "SYN-ONCO-2026-v2"`，`Project.name = "SYN-ONCO-2026-V2"`。与 `SYN-ONCO-2026-v1` 完全正交，零修改旧表字节与 SHA-256。
- **入口与非破坏性自修复**:
  - HTTP: `POST /api/projects/seed-synthetic-demo-v2`（严格 fail-closed：携带 `reset` 或未知参数/字段返回 `HTTP 422`；存在非合成同名项目返回 `HTTP 409 SYNTHETIC_V2_PROJECT_NAME_CONFLICT`；重复调用幂等返回 `already_seeded`；若官方 v2 资产或字典缺失则在同一事务中原位、原 ID 修复并保留用户额外脚本/数据集/报告；若 `synthetic_seed_manifest` 损坏或存在非官方同名冲突资产则 fail-closed 返回 `HTTP 409`，绝不销毁项目）。
  - CLI: `python -m scripts.seed_syn_trial_data --include-v2`（同时播种 v1+v2）与 `--v2-only`（仅播种 v2）；默认不带参数仍保持 100% 向后兼容的 v1 行为。
  - 容器启动脚本 `deploy/spark-e420/entrypoint.sh` 升级为 `python -m scripts.seed_syn_trial_data --include-v2`。
- **数据表清单（全部 `SYN-SUBJ-*`，RAW 文件 `0o444`、目录 `0o555` 只读锁定）**:
  1. `SYN_ADSL_v2`（`RAW`）：使用与 v1 完全相同的 `SYN_SEED = 20261204` 生成，**SHA-256 与 v1 `SYN_ADSL_v2` 逐字节一致**；预置完整 `#17` 临床变量字典（`SUBJID=identifier/primary_key`、`RANDDT=date`、`AGE/BMIBL=numeric`、`ARM/SEX/ECOG/STAGE=categorical`）。
  2. `SYN_EVENTS_V2`（`RAW`）：结构化事件表，含 `EVENT_DT`（标准 `YYYY-MM-DD` 基线后命中、基线前未命中及部分日期 `YYYY-MM` 待人工复核）与 `EVENT_TERM`（分类变量），支持 `F07-R1` 跨表事件时序开箱预览。
  3. `SYN_NOTES_V2`（`RAW`）：合成病程自由文本表，含 `NOTE_DT`（`YYYY-MM-DD` 与 `YYYY-MM`）及明确在 `#17` 字典标记 `effective_data_type="text"` 的 `CLINICAL_NOTE` 列；以确定性规则覆盖 `F07-R2` 全部四类分支（正例 `hit`、中英文否定拦截 `negation`、部分日期 `manual`、基线前 `miss`）。
  4. `SYN_ADSL_V2_FAS_CONFIRMED`（`DERIVED`）：通过**合法 F06 确认链路**生成：创建 `CohortDraft("SYN-V2 FAS Confirmed Cohort")`（纳入 `RANDFL == 'Y'`、排除 `PPROTFL == 'Y'`）→ `CohortCompiler.compile_criteria` → `CohortEngine.evaluate_consort`（校验 `conservation_holds=True` 与 `total_pending_adjudication_count=0`）→ `CohortEngine.generate_cohort_python_script` → `ScriptExecutor` 子进程隔离执行并核对受试者集合逐例一致 → 锁定 `ScriptRevision` 与 `DERIVED_FROM` 血缘 → 写入 `status="confirmed"` 及衍生表 `#17` 临床变量字典，使 `F08` Table 1 与 `F10-R1a` 报告核验/导出开箱即用。

### 2.2 `smoke_trial.sh` 升级（支持离线/本地试跑与全链路新功能冒烟）

- 完整保留原有核心 `1/9..9/9` 正反冒烟项及输出锚点，确保既有回归测试零破坏。
- 新增离线/本地参数：`--local` / `--offline`、`--base-url <URL>`（严格拒绝含凭据 `@`、查询参数 `?` 或片段 `#` 的 URL，且终端/CI 日志仅输出脱敏后的 `scheme://host[:port]`）、`--no-auth`、`--skip-spa`、`--skip-ext`、`-h/--help`。
- 新增 `EXT 1/6..EXT 6/6` 合成工作流正反冒烟：
  - `EXT 1/6`：`seed-synthetic-demo-v2` 负例 `?reset=true`（`422`）与正例幂等播种；
  - `EXT 2/6`：`#17` 变量字典核验（`CLINICAL_NOTE=text`、`NOTE_DT=date`、`ARM=categorical`、`AGE=numeric`）；
  - `EXT 3/6`：合法 `F06` 已确认演示队列守恒及 `GET /report-sources` 挂载核验；
  - `EXT 4/6`：`F07-R2` 本地文本召回（正例覆盖 `hit`/`negation`/`manual`/`miss` 与 `SYN-SUBJ-*`，负例覆盖非文本列 `422`、空词 `422`、跨项目 scope 冲突 `422`）；
  - `EXT 5/6`：`F08` Table 1 计算（Welch t + Fisher 精确检验 + SMD，`total_n == n_final`）与未指定方法 `422` 负例；
  - `EXT 6/6`：`F10-R1a` 报告创建、核验、DOCX/PDF 导出魔数检查、篡改未绑定数字（`HR=0.51`）触发 `422 UNBOUND_NUMBER` 与导出 `409` 负例，并恢复该报告至已核验状态。**持久化披露**：因 F10-R1a 报告按审计追踪设计不提供删除接口，每次运行会在隔离的 `SYN-ONCO-2026-V2` 项目中净增并保留 `1` 条已核验合成冒烟报告，同时显式断言 `SYN-ONCO-2026`（v1）数据集数量与 RAW 文件零变动。

### 2.3 `rollback_trial.sh` 安全数据卷快照保护

- 默认严格保留数据卷 `icde_trial_8613_data`（`PURGE_DATA=0`），绝不静默删卷。
- **固定卷强绑定与白名单校验**：卷名强制与 `docker-compose.trial.yml` 声明的固定卷 `icde_trial_8613_data` 一致并满足 `^[A-Za-z0-9][A-Za-z0-9_.-]*$`；传入任何不等或非法 `ICDE_DATA_VOLUME` 立即 fail-closed（退出码 2），绝不发生“快照错卷后删真卷”。
- **完整路径防护与独占归档**：`--snapshot-before-rollback` 必须显式配合 `--snapshot-dir <DIR>`（或 `ICDE_ROLLBACK_SNAPSHOT_DIR`），逐级检查从根目录至目标路径的全部祖先分量（拒绝 `/`、`..` 及任意符号链接祖先）；绝不将卷名或路径拼入 `sh -c` 字符串（改用单引号常量脚本 + 位置参数 `$1`）；归档采用 `UTC + 16 位随机 hex` 不可预测命名并以 `set -C`（`noclobber`）及宿主 `O_CREAT|O_EXCL|O_NOFOLLOW` 独占写入 `.tar.gz` 与 `.sha256`（拒绝覆盖已有文件或跟随预置符号链接）；若与 `--purge-data` 联用，快照失败立即中止，严禁进入删卷步骤。
- 新增 `--dry-run` 支持本地/CI 无副作用参数、卷绑定与回执校验。

### 2.4 GitHub Actions CI 固定镜像构建验证

- 在 `.github/workflows/ci.yml` 新增 `docker-build` job：校验 `deploy/spark-e420/*.sh` 语法、`Dockerfile` 固定 Bookworm 基础镜像（禁止 `:latest`）与 `docker-compose.trial.yml` 无 `0.0.0.0` 通配绑定；使用 Buildx 基于仓库锁定上下文执行本地构建（`push: false, load: true`），不推送任何远端镜像库、不触发部署，并校验容器非 root 用户 `10001:10001`、前端构建产物 `/app/frontend/dist/index.html` 与 `synthetic_demo_v2_seeder` 运行时导入。
