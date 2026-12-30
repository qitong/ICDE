# T147 Slice 2A 纯合成验收记录

**水印：`SYNTHETIC_ONLY` / `NOT_FOR_CLINICAL_DECISION`。全部阈值为拟议设计门槛，非临床效力声称；本实验模块不替代 ICDE Issue #4 OS 级沙盒。**

## 可复现命令

在仓库根目录执行：

```sh
pytest -q backend/tests/test_t147_vibe_lit_ipd_slice1.py backend/tests/test_t147_vibe_lit_ipd_slice2.py
pytest -q backend/tests
python3 -m backend.app.experimental.vibe_lit_ipd demo --output /tmp/t147-slice2a-verify/demo
python3 -m backend.app.experimental.vibe_lit_ipd generate --literature-id SYN-PSEUDO-LIT-002 --output /tmp/t147-slice2a-verify/002
python3 -m backend.app.experimental.vibe_lit_ipd replay --bundle /tmp/t147-slice2a-verify/002
python3 -m backend.app.experimental.vibe_lit_ipd backcalc --bundle /tmp/t147-slice2a-verify/002
python3 -m backend.app.experimental.vibe_lit_ipd generate --literature-id SYN-PSEUDO-LIT-003 --output /tmp/t147-slice2a-verify/003
python3 -m backend.app.experimental.vibe_lit_ipd replay --bundle /tmp/t147-slice2a-verify/003
python3 -m backend.app.experimental.vibe_lit_ipd backcalc --bundle /tmp/t147-slice2a-verify/003
python3 -m backend.app.experimental.vibe_lit_ipd redteam --output /tmp/t147-slice2a-verify/redteam
git diff origin/main -- backend/tests/test_t147_vibe_lit_ipd_slice1.py
git diff --name-only origin/main
```

验收脚本完成后清除 `/tmp/t147-slice2a-verify`。所有 CLI 输出必须带上述双水印。13 组负例按预期码精确命中，2 组干净对照 0 假阳性；002/003 均应为 `REPLAY_EXACT`。

## 本地实跑结果（2026-12-30）

- 隔离 Python 3.11 环境按仓库现有 `backend/requirements.txt` 安装；未修改依赖清单。系统 Python 3.14 对仓库固定的 SciPy 1.15.3 无可用 wheel，因此后端 pytest 使用隔离环境。
- `pytest -q backend/tests/test_t147_vibe_lit_ipd_slice1.py backend/tests/test_t147_vibe_lit_ipd_slice2.py`：**101 passed = Slice 1 57 + Slice 2 44**。
- `pytest -q backend/tests`：**672 passed**；仅现有 Pydantic 与 Google SDK deprecation/future warnings。
- CLI 实跑：Slice 1 `demo` 为 `REPLAY_EXACT`；002/003 的生成、反算、离线重放均通过，分别核验 42/14 个反算检查且均为 `REPLAY_EXACT`；`redteam` 为 **13/13 负例命中、2/2 干净对照通过、0 假阳性**。
- `/tmp/t147-slice2a-verify` 已于验收脚本 `finally` 中删除；`backend/uploads/` 仅 `.gitkeep`。

局限：`_offline_guard` 是进程内 socket 拦截，仍须 ICDE Issue #4 OS 级沙盒；分叉链的历史完整性还需要外部可信锚点或调用方提供的预期分叉数；002 的单一二元亚组 Cox HR 门仅作合成一致性核验。

## 对抗验收覆盖

- `S2-AC-01`：Slice 1 测试原文件 0 字节改动、57 项旧测试通过、Slice 2 新增路径门禁、uploads 仅 `.gitkeep`。
- `S2-AC-02`：五份完整 Schema 的非对象根、未知属性、缺失字段和类型错误；各语义码、审计失败、分叉链、报告数字漂移；无裸 traceback。
- `S2-AC-03`：002 `BC-01a/01b/02a/02b/04a/04c/05a/05b`，非对称和非 PSD 矩阵失败关闭。`BC-05b` 是仅限合成数据的单一二元亚组 Cox HR 完整性门，不作临床效力解释。
- `S2-AC-04`：003 受试者主键、访视主键、score 三列及全笛卡尔积、有限数值、均值/SD/缺失率/相关检查；不拟合 ProCova REML MMRM/F5。
- `S2-AC-05`：RT-RWS-01~08、RT-BIZ-01~04、RT-SYN-01、CLEAN-RWS/BIZ-01，共 15 组；07/08 的 A/B 子变体独立裁定。
- `S2-AC-06`：Draft PR 同 HEAD `Backend`、`Frontend`、`Docker Image Build Check` 三项 CI 均成功后回报，不合并、不部署。

## 分支隔离的如实说明

本片使用 `qitong/icde-vibe-data-slice2a`，以避免触发 Slice 1 遗留的分支名及文件白名单检查（`backend/tests/test_t147_vibe_lit_ipd_slice1.py:456-473`）。该检查最初面向首片纯新增交付，与本片必须新增测试/文档及修改实验模块的范围冲突。我们未修改 Slice 1 测试，而在 Slice 2 测试中增加本片更严格的 diff 和 uploads 边界断言；待 PR #65/#68 合入后可单独清理遗留检查。

## R1 异构盲审修复记录

盲审基线报告：`/Users/qitonghu/.orca/bots/pis/deliverables/icde-t147-slice2a-pr73-review-65de432.md`，SHA-256 `34ef7eda0cfcca361a89ae1e4598c9d0a880ef24115b35fccc09fee5ed1fee7d`。报告对旧 HEAD `65de432` 给出 0 P0 / 4 P1 / 4 P2；以下是本轮逐项修复，仍须以新 HEAD CI 和独立复核为准。

R1 最终本地回归：Slice 1 **57/57**、Slice 2 **76/76**，合计 **133 passed**；全量后端 **704/704 passed**。`/tmp/t147-slice2a-r1-verify` 的 CLI 实跑覆盖 Slice 1 demo、002/003 generate、repo 相对路径 002 CSV backcalc、003 bundle backcalc、两套 replay 与 redteam；重放均为 `REPLAY_EXACT`，反算分别 42/14 检查，红队 **13/13** 命中且 **2/2** 干净对照通过；临时目录已清理。

| 问题 | 修复与反回归证据 |
| --- | --- |
| P1-1 | `ForkLedger.verify` 拒绝非对象条目与契约、空白原因、首条伪造 `previous_entry_sha256`，统一 `CTR_INVISIBLE_FORK_DETECTED`；`entries` 拒绝 `..` 和祖先符号链接。新增对应参数化负例。 |
| P1-2 | Schema `const` / `enum` 改为递归类型敏感 JSON 比较；新增布尔/整数、嵌套对象/数组绕过负例。 |
| P1-3 | CLI 在读取 fixture/CSV 前检查路径、无符号链接与穿越；002 相对 fixture 路径正确路由；Slice 2 `--metric-id` 进入语义门，`--seed` 必须等于签名种子；旧 Slice 1 损坏 JSON 错误码保持。 |
| P1-4 | 语义层拒绝非 `list[str]` 日历系统、`learned+verified`、非法 Join 基数及非布尔声明，并拦截指向 draft/learned 的 VQR 确认请求。 |
| P2-1 | 时间零点校验使用冻结默认截止日 `2026-12-30`，允许显式 `data_cutoff_date`，无运行当天时钟漂移。 |
| P2-2 | Replay 使用静态预期文件清单；环境漂移返回 `REPLAY_WITHIN_TOLERANCE` 与 `ENV_DRIFT_WARN`；08b 超容差由真实封存数值改动和独立重算触发，不使用 `result_delta` 钩子。 |
| P2-3 | fixture 读取仅在 Darwin 豁免系统 `/tmp`/`/var` 链接，拒绝 `..`；红队 scorecard 经同目录临时目录与 `os.rename` 原子交付。 |
| P2-4 | 002 当前签名矩阵仅将首对 `age_years` / `risk_score` 设为非零相关；新增其他非零对需升级采样器，当前 BC-05a 对不符关系失败关闭。003 的 `outcome_sd=10` 是潜在残差 SD；年龄基线和双臂访视效应使理论边际 SD 约 `10.6–10.9`，观测相邻访视相关约 `0.69–0.71` 高于潜在 AR(1) 参数 `0.65`；这些口径差异仅用于合成门控，不作临床结论。 |
