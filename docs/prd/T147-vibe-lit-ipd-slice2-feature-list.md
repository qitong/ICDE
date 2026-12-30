# T147 Slice 2A Feature List

**所有功能均为 `SYNTHETIC_ONLY` / `NOT_FOR_CLINICAL_DECISION`。拟议设计门槛，非临床效力声称；不替代 ICDE Issue #4 OS 级沙盒。**

| Feature | 使用者可见结果 | 工程与校验子项 |
| --- | --- | --- |
| 严格语义和契约准入 | 对不确定指标、口径、Join 和时间零点给出明确阻断码 | 五份上游 Schema、闭合字段校验、`SEM_*` 细分码、四要素诊断 JSON、非对象与符号链接负例 |
| 可追踪探索与可信报告 | 五次窗口探索保留父子链；报告中数字可回算 | `fork_ledger.jsonl` 哈希链、字段 Diff、前置审计、报告绑定槽、哈希先于重放检查 |
| 合成生存伪文献 002 | 含显式相关基线与预设亚组事件风险的双臂 CSV | 对称/PSD 门、固定种子、独立 `BC-01/02/04/05` 反算、`REPLAY_EXACT` |
| 合成纵向伪文献 003 | 可交给 ProCova 上游的三张 CSV 与合成 ScoreManifest | 双臂主键、三列 scores 白名单、全笛卡尔积、有限数值、缺失与访视统计反算 |
| 合成红队评测 | 一条 CLI 命令得到 15 组逐项 scorecard | 07/08 A/B 变体、隐藏分叉、过期 VQR、经营口径、边界负例和干净对照 |

## 操作入口

```sh
python3 -m backend.app.experimental.vibe_lit_ipd generate --literature-id SYN-PSEUDO-LIT-002 --output /tmp/syn002
python3 -m backend.app.experimental.vibe_lit_ipd generate --literature-id SYN-PSEUDO-LIT-003 --output /tmp/syn003
python3 -m backend.app.experimental.vibe_lit_ipd replay --bundle /tmp/syn002
python3 -m backend.app.experimental.vibe_lit_ipd backcalc --bundle /tmp/syn003
python3 -m backend.app.experimental.vibe_lit_ipd redteam --output /tmp/syn-redteam
```

原有 `demo` / `generate` / `replay` / `backcalc` Slice 1 调用方式保持兼容。输出仅用于离线合成测试；没有真实临床患者数据接口、MMRM 拟合或 TTE 因果估计。
