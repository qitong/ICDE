# T147 Slice 2A — 离线合成伪文献与红队验收 PRD

**状态：实验原型。** 全部输入和输出均为 `SYNTHETIC_ONLY`、`NOT_FOR_CLINICAL_DECISION`；数值容差均属**拟议设计门槛，非临床效力声称**。本模块的进程内 socket 禁用不替代 **ICDE Issue #4 OS 级沙盒**，不用于真实临床患者数据或临床决策。

## 目标与范围

在既有 `SYN-PSEUDO-LIT-001` 和 Slice 1 CLI 完全兼容的基础上，为 `vd.semantic/0.1`、`vd.contract/0.1`、`vd.lit_ipd/0.1`、`vd.replay/0.1`、`vd.redteam/0.1` 加入严格门控和可复算的两类自制模拟文献。全部采样使用固定种子和本地 Python 标准库；无联网、无 LLM 调用、无真实文献或患者数据。

### Feature 1：严格契约与语义门

- 五份完整 JSON Schema 从 VD-MVP-01~05 上游规格提取至实验目录，并对上游未声明 `additionalProperties` 的红队根对象补充关闭门；`validate_schema` 对未知属性、缺失必填、错误类型和非对象根节点失败关闭。CLI 错误返回 `rc=2` 和四要素结构化诊断。
- `validate_semantics` 区分未注册指标与 `draft`/`learned` 禁入确认或生成；覆盖过期版本、N:M Join、物理列绕过、冲突别名、自然月/财月、失效 VQR、时间零点缺失或时序倒置，以及多轮模糊指代。
- `pre_audit` 检查样本量、事件数、日期与假设前提；确认模式或因果措辞在审计未过时中止。`ForkLedger` 用带父子哈希与字段 Diff 的只增 JSONL 保存探索历史并检查预期分叉数量。报告渲染数字绑定到规范结果表，重放时逐项复核。

### Feature 2：两类完全合成队列

- `SYN-PSEUDO-LIT-002`：双臂、各 150 例的自制生存伪文献；显式声明对称半正定相关矩阵、年龄与风险评分的非零相关、以及预设亚组 HR 的方向和量级。输出 `subject_id, arm, time, event, index_date` 与基线协变量。CSV 独立反算 `BC-01a/01b/02a/02b/04a/04c/05a/05b`。`BC-05b` 仅对单一二元亚组按 Breslow ties 重算 Cox 部分似然 HR，属于合成完整性门，不提供 F09 生存分析功能或临床结论。
- `SYN-PSEUDO-LIT-003`：双臂各 120 例，基线加三次计划访视的连续结局。输出 `subjects.csv`、`outcomes.csv`、严格三列 `scores.csv`，后者覆盖受试者 × 访视完整笛卡尔积。`ScoreManifest.source="synthetic"`，模型及训练/验证队列 ID 满足 `synthetic_[a-z0-9_]{1,64}`。独立 CSV 反算检查主键、缺失率、均值、SD、跨访视相关和有限评分。不执行 ProCova MMRM/F5。
- 所有包包含冻结的输入、结果、`backcalc_receipt.json`、带数值绑定槽的 `report_rendered.md`、逐文件 SHA-256 manifest 与分离的 manifest seal。重放先检查哈希和符号链接，再检查契约与报告，最后离线重建并逐字节比较。

### Feature 3：15 组红队评测

`python3 -m backend.app.experimental.vibe_lit_ipd redteam --output <new-dir>` 顺序执行 8 组 RWS、4 组经营、1 组合成边界负例、2 组干净对照；07/08 同时执行规定的 A/B 变体。每组实际调用门控、生成或重放逻辑并对比预期码，产出 `redteam_scorecard.json`；合格门槛为 13/13 负例精确命中、2/2 干净对照无误报。

经营干净对照用固定种子生成 60 个纯合成项目 × 6 财月、显式项目 ID 与签约额 CNY 字段，封存 CSV 哈希后离线再生并要求 `REPLAY_EXACT`。

## 工程与隔离边界

功能范围限定在 `backend/app/experimental/vibe_lit_ipd/`；不改 `main.py`、路由、服务、schemas、前端、依赖清单、F09、C28~C31、ProCova 或 EmulatRx。既有 Slice 1 测试文件保持 **0 字节改动**。

本 PR 使用分支 `qitong/icde-vibe-data-slice2a`。原因是 Slice 1 测试 `test_t147_vibe_lit_ipd_slice1.py:456-473` 的遗留交付范围断言针对含 `t147` / `vibe-lit-ipd` 的分支，只接受首片新增文件，无法容纳本片的必需文档与测试。Slice 2 新增更严格的范围门禁；待 PR #65/#68 合入后可单独清理该遗留断言，此次不触碰该文件。

## 验收映射

| ID | 通过条件 |
| --- | --- |
| S2-AC-01 | Slice 1 原 57 项全绿，测试文件 0 字节变化，diff 仅许可路径 |
| S2-AC-02 | 五类严格 Schema 负例和细分语义码稳定输出 JSON；分叉、审计、报告数字门控有效 |
| S2-AC-03 | 002 固定种子生成、相关矩阵/亚组反算、非 PSD 阻断、`REPLAY_EXACT` |
| S2-AC-04 | 003 三表契约、独立反算、`REPLAY_EXACT` |
| S2-AC-05 | 15/15 scorecard 精确匹配，干净对照 0 假阳性 |
| S2-AC-06 | 同 HEAD 三项 CI 成功，Draft PR，不合并或部署；合成水印与限制声明完整 |
