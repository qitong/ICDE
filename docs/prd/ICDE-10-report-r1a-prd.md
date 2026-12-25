# ICDE#10 · F10-R1a 可溯源队列与 Table 1 报告 PRD

**状态**：启曈于 2026-12-25 原 Plannotator 线程 `msg_01MANHG6A167PZ2CWVE0AA1QSW` 回复 `msg_01MANJ01R9JVRHGTSPVCN1QAXB`，确认本首阶段范围、下述通用格式／固定双语模板，以及正文编辑与唯一数字来源绑定。工作基线 `origin/main@b96b9730dc21028a003a4abdb1960112a31ddf3b`；只允许 SYN 合成数据，交付止于待审 Draft PR。F09 生存段落和图待其方法与独立 oracle 另审，不属于 R1a。完整决策沿革见 bot home `deliverables/icde-f10-candidate-spec-2026-12-25.md`。

## 用户路径与范围

1. 在已确认 F06 草案派生的分析数据集运行 F08 Table 1。报告入口从当前 Table 1 结果配置打开，选择同项目且 `confirmed_dataset_id` 等于 F08 数据集的 F06 草案。
2. 系统重算 F06 与 F08，不接受客户端自报统计值。生成中文或英文固定 Methods/Results 草稿、Table 1 三线表及逐数来源图谱；Methods 按 F08 已确认的逐变量方法标识写出 Welch、Mann–Whitney、Fisher 或 Pearson，未请求／不可估计保留状态而不编造 P；保存后在项目 `reports/` 中重开。
3. 正文可编辑；统计数字以唯一来源绑定的 token 插入或保留。无源数字、改写 token、错绑、来源漂移立即使核验失效。项目报告列表与详情重开时同步重算来源，漂移当次响应为 `stale` 且 `verified_revision=null`，前端立即禁用下载；导出时仍再次核来源及最终文件的数字。
4. 悬停数字显示来源指标、分母、方法／状态、来源文件 SHA 与参与单元格集合摘要；项目内授权查看参与行键／列坐标。报告文件只含聚合统计与指纹，不含行级值、脚本源码或 RAW 路径。

## 机器合同

- F06 汇总快照来自确认草案的重算结果：`n0/n_final`、逐步 `n_in/n_out/rule_excluded/missing/partial_pending/partial_excluded/marginal_hit`、全源 N0 分母、步骤签名、人工裁定摘要与源文件 SHA。必须守恒、`pending=0`，最终受试者键集合必须与确认 DERIVED 数据集一致。草案变更或来源变化时重算不一致即 `stale`；F06 不曾提供可持久引用的 result ID，F10 自己计算 canonical snapshot digest。
- F08 直接消费已合 `Table1ResultV1`，版本、项目／文件、字典、结果 ID、方法配置、组序、`valid_n`、状态及引擎均冻结在报告来源快照。服务端按所存请求再次调用 F08 计算；`analysis_set_digest` 只证明键集合，源文件字节 SHA 与 F06 lineage 另核。不可估计、未请求或延期指标只出 N/A 和原因，不能写成零或推断结论。
- `ReportV1`（响应 `icde.report.v1`）保存项目、F06 草案 ID、F08 请求、语言、模板版本 `zh-academic-v1`／`en-academic-v1`、格式版本 `f10-display-v1`、正文结构化 token、绑定出现顺序／次数、修订号、核验状态／来源摘要。服务端产生所有绑定和显示文本；新增 token 必须经明确插入绑定，复制或交换既有 token 而不重新绑定会阻断核验。首版支持修改 token 周围正文、删除或显式追加绑定；统计子句重排留待明确重绑定交互，不静默接受。并发修改用 expected revision 拦截。项目／数据集删除须级联删除报告记录；跨项目读写返回 404。
- 固定格式：计数整数；百分比与描述统计两位小数；SMD 三位；P 三位，`0<p<0.001` 写 `P<0.001`，精确零写 `0.000`；十进制 `ROUND_HALF_UP`，负零规整。核验要求精确格式化文本与来源绑定，不用 F08 算法 oracle 的 `<1e-6` 作为文字篡改容差。统计 token 覆盖正文、表格和最终导出字节；预设模板常量按类型白名单处理。
- 标题中的文档序号仅接受明确类型的 `Table 1`、`表1`、`Report 2`／`报告2` 等有限正整数前缀；其余标题文本仍逐字符拒绝自由数字，`Table 1 P=0.012`、数字 token 标题以及正文中的无源数均不得借标题豁免。
- DOCX/PDF 取同一报告文档模型，三线表无竖线，含来源／方法／模板指纹脚注；文件重解析后逐数与表格核对。R1a 无 F09 HR、CI、KM 或 300 DPI 生存图。

## 非目标与门槛

没有自由 LLM 医学结论、期刊品牌认证、F19 `.py` 外发、真实资料或生存结果。F06 的已批纳排／日期规则与 F08 的已批 RCT/RWS、逐变量 P、SMD 和降级口径直接沿用，不重定。R1a 验收不关闭整个 #10；同 HEAD CI、独立异 Agent 复核和启曈重要医学输出人审后再决定合并，未经授权不部署。

## 工程复估

F06/F08 适配与单元格索引 6–9h；持久版本和失效 5–7h；双语模板／表／悬停 5–7h；逐数核验 6–9h；DOCX/PDF 5–7h；SYN 与联合 CI 6–8h；**合计 33–47 有效人时**，不含人审等待或 F09 适配。原 Issue 7–10h 为未拆分粗估。
