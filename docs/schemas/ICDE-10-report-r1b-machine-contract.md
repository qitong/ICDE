# ICDE#10 · F10-R1b 机器合同

基线 `origin/main@ad037f6735c640632d0e6869f56e9f653f8fda57`；权威规格为 2026-12-30 R1b 备审稿及 2026-12-31 合后补遗。当前分支在编码前冻结如下实现合同。

1. **版本矩阵**：未带 `report_type` 的已存 `icde.report.v1` 视作 `table1`，只接受原 R1a 模板和格式；`survival` 报告仍在项目报告资源中，独立 `zh/en-survival-v1`、`f10-survival-display-v1`、`f10-survival-chart-v1`。请求必须通过严格 `SurvivalRequestV1`，存完整规范化 JSON，不存客户端结果或图。
2. **来源**：服务端每次由存储请求重算 F09 `SurvivalResultV1`。F09 `source.project_id/dataset_id/file_id/raw_sha256/codebook_revision/analysis_set_digest` 必须等于 F08，`source.cohort_id` 等于 F06 草案，`subject_key` 等于 F06 确认键，`total_n=F06 n_final=F08 total_n=arms.n 之和`。这些值与 F06 `snapshot_id`、F08/F09 `result_id`、引擎、模板、显示和图版本、绑定目录及图规范进入 R1b `source_digest`；`governance_notice` 不参与身份。
3. **字段路径**：每个可见统计数及状态有唯一 token：`result_id + JSON 路径 + metric_id + role/term/scope + status + raw_value + display policy + source_cell_set_digest`。CI、风险表、PH χ²/df 和计数从嵌套字段取值，不依赖 F09 `metrics[]`。重建行键/列坐标集合并按 F09 结果校验 N/事件/删失/`N(t-)`/`N(t+)`；不一致即不能 verified。无原值的 `NR/not_estimable` 为状态 token，不能转为零。
4. **安全显示**：统计正文和图数据标签只接受绑定字段；默认中英生存段落可编辑、删减或经 `/bind` 显式增加 token，核验时仍须匹配授权 token 次数与顺序，数字字面量及无来源替换拒绝。固定 `95%`、图号、HR=1、页码和轴生成刻度为有类型模板常量。R1a 旧格式不受 R1b 影响。R1b 计数整数、P 三位；时间两位、HR 三位，正非零舍零时三位有效数字科学计数。结果状态和警示由未舍入 F09 字段决定。
5. **图规范**：图类型仅 `km-risk`、`cox-coefficients`，固定尺寸、轴规则、色板、双语图题/轴标签、代码本臂标签和 `result_id`；规范内容摘要属于报告身份。服务端以支持 CJK 的字体重绘嵌图，风险时点文字与 KM x 坐标对齐，最终宽/高像素各不小于 `ceil(300 × 嵌入英寸)`。DOCX OOXML 图片关系/尺寸及 PDF 实际 `Do` 绘制顺序、XObject 身份、页面坐标/尺寸重解析核对像素摘要、图注和指纹。
6. **状态**：列表只读指纹检查 F06/F08 文件、字典、确认链和 F09 请求/版本/图规范，零 F08/F09 全量统计重算且零库写；旧 R1a 八键指纹不加生存键。详情完整重放并持久 stale；verify/export 完整重放、绑定序列及图模型核验。样式或图题 PATCH 在提交前先完整重放旧来源，漂移或已 stale 时拒绝重建快照；合法样式修改增加修订并撤销 verified，前端未保存样式关闭核验/下载；风险时点修改改变 F09 `result_id`。导出仅允许当前 verified 修订，失败无成功审计事件，成功审计绑定最终字节 SHA。
7. **范围**：仅 SYN，禁止真实数据、客户端自由图、F09 方法更改、C31 新审计事件或 C32 并行化。跨项目和错源返回 404/422，响应/审计/文件不含受试者 ID、行级值、本机路径。
