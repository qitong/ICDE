# ICDE T142-GAP-03 — 合成扩展夹具与运维冒烟闭环验收标准

- **关联 Issue**: `qitong/ICDE#54`
- **测试套件**: `backend/tests/test_t142_gap03_syn_demo_and_smoke.py` + 全量既有后端 `pytest` + 前端 `lint`/`test`/`build` + GitHub Actions CI (`backend`, `frontend`, `docker-build`)

## 1. 验收用例矩阵（100% `SYN-*` 合成数据，零真实患者数据）

| 验收 ID | 验收场景 | 输入 / 触发方式 | 必须满足的断言与硬门禁 |
| --- | --- | --- | --- |
| `GAP03-AC-01` | 旧 `SYN-ONCO-2026-v1` 字节与 SHA-256 零破坏 | 先播种 v1 记录全部 5 份 CSV 的字节与 SHA-256，再调用 `POST /api/projects/seed-synthetic-demo-v2` 与 CLI `--include-v2` | v1 全部 4 张 RAW 与 1 张 DERIVED 文件字节与 SHA-256 100% 不变；v1 `dataset_count == 5`、`protected_raw_datasets == 4`、manifest 5 项 SHA 锚点完全不变。 |
| `GAP03-AC-02` | `SYN-ONCO-2026-V2` 版本化扩展夹具、非破坏性原位自修复与安全边界 | `POST /api/projects/seed-synthetic-demo-v2`（正例 2 次 + `?reset=true` / `{"reset": true}` 负例 + 同名非合成用户项目冲突 + 删 `CLINICAL_NOTE` 字典项后原位修复 + 损坏 manifest / 非官方同名资产冲突） | 首次返回 `seeded`、二次返回 `already_seeded`；`reset`/未知字段返回 `422`；原位修复保持 `project_id` 与用户脚本/数据集 100% 存活并补齐 `CLINICAL_NOTE`；损坏 manifest 返回 `409 SYNTHETIC_V2_MANIFEST_INVALID`、非官方同名资产返回 `409 SYNTHETIC_V2_ASSET_CONFLICT` 且不删用户数据；3 张 RAW 表均锁 `0o444`/`0o555`；`SYN_ADSL_v2` SHA-256 与 v1 逐字节一致。 |
| `GAP03-AC-03` | 合法 F06 确认演示队列 & F08/F10-R1a 开箱链路 | 在 `SYN-ONCO-2026-V2` 中直接调用 `GET /api/cohorts/drafts/{id}`、`GET /report-sources`、`POST /table1-results`、`POST /reports` → `/verify` → `/export?format=docx|pdf` | F06 草案 `status == "confirmed"`、`conservation_holds == True`、`total_pending_adjudication_count == 0`、`DERIVED_FROM` 血缘完备；F08 返回 `sha256:` result_id 且 `total_n == n_final`；F10-R1a 核验 `200 verified`、DOCX/PDF 导出魔数合法；篡改未绑定数字（`HR=0.51`）触发 `422 UNBOUND_NUMBER` 与导出 `409`。 |
| `GAP03-AC-04` | F07-R1 & F07-R2 开箱本地文本候选召回与非 SYN 拒绝 | 在 `SYN-ONCO-2026-V2` 直接调用 `/api/event-timelines/preview`（`SYN_EVENTS_V2`）与 `/api/event-timelines/text-candidates`（`SYN_NOTES_V2`, `"发热"` / `"fever"`），并测试非 SYN 项目/表与非文本列负例 | F07-R1 返回 `hit`/`miss`/`manual`；F07-R2 返回 `read_only=True`、`synthetic_only=True`，覆盖正例 `hit`、`negation` 拦截、`manual` 部分日期、`miss` 基线前，且零 RAW/DB 改动；非 SYN 项目或表返回 `422 SYN_ONLY_RECALL`，非文本列返回 `422 TEXT_COLUMN_REQUIRED`。 |
| `GAP03-AC-05` | `smoke_trial.sh` 离线/本地试跑、URL 脱敏与重复运行资产计数 | `bash -n` + `--help` + 含凭据 `@`/查询 `?`/片段 `#` 的非法 `--base-url` 负例 + 对本地 live uvicorn 实例连续运行 2 次 `smoke_trial.sh --local --no-auth --skip-spa` | 非法 `--base-url` 立即退出码 2 且日志零密钥回显；正常输出仅打印 `scheme://host[:port]`；`1/9..9/9` 与 `EXT 1/6..6/6` 全通过，如实报告 `SYN-ONCO-2026-V2` 每次净增 `+1` 条已核验合成报告（`0->1`、`1->2`）且 `SYN-ONCO-2026` v1 数据集保持 `5` 零漂移。 |
| `GAP03-AC-06` | `rollback_trial.sh` 固定卷绑定与独占快照保护 | `bash -n` + `--help` + 错卷 `ICDE_DATA_VOLUME=SYN_wrong_volume` 拒绝 + 缺 `--snapshot-dir`、`/`、`..` 及符号链接祖先拒绝 + `--dry-run` + Mock `docker` 连续 2 次实测独占快照打包与 `.sha256` 生成 | 默认 `purge_data_volume: 0` 严格保留固定卷 `icde_trial_8613_data`；任何不匹配固定卷名或非法字符的 `ICDE_DATA_VOLUME` 与符号链接祖先路径均退出码 2 拒绝；绝不将卷名拼入 `sh -c`；连续两次快照产出不同 16 位随机 hex 独占 `.tar.gz` 与 `O_EXCL` `.sha256` 文件，绝不覆盖旧备份或静默删卷。 |
| `GAP03-AC-07` | CI 固定镜像构建检查与零回归 | `.github/workflows/ci.yml` 新增 `docker-build` job（`push: false`、固定 `node:20-bookworm-slim` & `python:3.11-slim-bookworm`、非 root `10001:10001`、前端 `dist/index.html` 与 `synthetic_demo_v2_seeder` 导入验证） | 同 HEAD GitHub Actions `backend`、`frontend`、`docker-build` 全部 `success`；不推送远端镜像库、不连接任何共享主机。 |

## 2. 严格红线核验

- 严禁连接或部署任何远端/共享主机（如 `spark-e420:8613`）。
- 仅交付待审 Draft PR（`Refs #54`），不取消 Draft、不合并。
- `backend/uploads/` 仅保留 `.gitkeep`，无测试残留文件与 `.icde_secret_key`。
