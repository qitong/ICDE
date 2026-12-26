# ICDE T142-GAP-03 — 合成扩展夹具与运维冒烟闭环验收标准

- **关联 Issue**: `qitong/ICDE#54`
- **测试套件**: `backend/tests/test_t142_gap03_syn_demo_and_smoke.py` + 全量既有后端 `pytest` + 前端 `lint`/`test`/`build` + GitHub Actions CI (`backend`, `frontend`, `docker-build`)

## 1. 验收用例矩阵（100% `SYN-*` 合成数据，零真实患者数据）

| 验收 ID | 验收场景 | 输入 / 触发方式 | 必须满足的断言与硬门禁 |
| --- | --- | --- | --- |
| `GAP03-AC-01` | 旧 `SYN-ONCO-2026-v1` 字节与 SHA-256 零破坏 | 先播种 v1 记录全部 5 份 CSV 的字节与 SHA-256，再调用 `POST /api/projects/seed-synthetic-demo-v2` 与 CLI `--include-v2` | v1 全部 4 张 RAW 与 1 张 DERIVED 文件字节与 SHA-256 100% 不变；v1 `dataset_count == 5`、`protected_raw_datasets == 4`、manifest 5 项 SHA 锚点完全不变。 |
| `GAP03-AC-02` | `SYN-ONCO-2026-V2` 版本化扩展夹具与幂等/安全边界 | `POST /api/projects/seed-synthetic-demo-v2`（正例 2 次 + `?reset=true` / `{"reset": true}` 负例 + 同名非合成用户项目冲突负例） | 首次返回 `seeded`、二次返回 `already_seeded`；`reset`/未知字段返回 `422`；同名非合成用户项目返回 `409 SYNTHETIC_V2_PROJECT_NAME_CONFLICT` 且不改用户资产；3 张 RAW 表均锁 `0o444`/`0o555`；`SYN_ADSL_v2` SHA-256 与 v1 逐字节一致；100% `SYN-SUBJ-*`。 |
| `GAP03-AC-03` | 合法 F06 确认演示队列 & F08/F10-R1a 开箱链路 | 在 `SYN-ONCO-2026-V2` 中直接调用 `GET /api/cohorts/drafts/{id}`、`GET /report-sources`、`POST /table1-results`、`POST /reports` → `/verify` → `/export?format=docx|pdf` | F06 草案 `status == "confirmed"`、`conservation_holds == True`、`total_pending_adjudication_count == 0`、`DERIVED_FROM` 血缘完备；F08 返回 `sha256:` result_id 且 `total_n == n_final`；F10-R1a 核验 `200 verified`、DOCX/PDF 导出魔数合法；篡改未绑定数字（`HR=0.51`）触发 `422 UNBOUND_NUMBER` 与导出 `409`。 |
| `GAP03-AC-04` | F07-R1 & F07-R2 开箱本地文本候选召回与非 SYN 拒绝 | 在 `SYN-ONCO-2026-V2` 直接调用 `/api/event-timelines/preview`（`SYN_EVENTS_V2`）与 `/api/event-timelines/text-candidates`（`SYN_NOTES_V2`, `"发热"` / `"fever"`），并测试非 SYN 项目/表与非文本列负例 | F07-R1 返回 `hit`/`miss`/`manual`；F07-R2 返回 `read_only=True`、`synthetic_only=True`，覆盖正例 `hit`、`negation` 拦截、`manual` 部分日期、`miss` 基线前，且零 RAW/DB 改动；非 SYN 项目或表返回 `422 SYN_ONLY_RECALL`，非文本列返回 `422 TEXT_COLUMN_REQUIRED`。 |
| `GAP03-AC-05` | `smoke_trial.sh` 离线/本地试跑与全量正反冒烟 | `bash -n` + `--help` + 对本地 live uvicorn 实例运行 `smoke_trial.sh`（认证模式及 `--local --no-auth --skip-spa` 离线开发模式） | `1/9..9/9` 核心项与 `EXT 1/6..6/6` 扩展项全部 `PASS`，输出 `SMOKE_TRIAL_PASS`，退出码 `0`。 |
| `GAP03-AC-06` | `rollback_trial.sh` 数据卷快照保护 | `bash -n` + `--help` + 缺 `--snapshot-dir` 拒绝（退出码 2）+ `/` 与符号链接目录拒绝 + `--dry-run` + Mock `docker` 实测快照打包与 `.sha256` 生成 | 默认 `purge_data_volume: 0` 严格保留数据卷；开启 `--snapshot-before-rollback --snapshot-dir <DIR>` 时先以 `:ro` 打包非空 `.tar.gz` 并写入 `.sha256` 校验文件及回执；绝不静默删卷。 |
| `GAP03-AC-07` | CI 固定镜像构建检查与零回归 | `.github/workflows/ci.yml` 新增 `docker-build` job（`push: false`、固定 `node:20-bookworm-slim` & `python:3.11-slim-bookworm`、非 root `10001:10001`、前端 `dist/index.html` 与 `synthetic_demo_v2_seeder` 导入验证） | 同 HEAD GitHub Actions `backend`、`frontend`、`docker-build` 全部 `success`；不推送远端镜像库、不连接任何共享主机。 |

## 2. 严格红线核验

- 严禁连接或部署任何远端/共享主机（如 `spark-e420:8613`）。
- 仅交付待审 Draft PR（`Refs #54`），不取消 Draft、不合并。
- `backend/uploads/` 仅保留 `.gitkeep`，无测试残留文件与 `.icde_secret_key`。
