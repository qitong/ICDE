# ICDE#9 · F09-R1 生存分析窄首版 PRD

状态：待审 Draft PR（仅至待审草稿，不自动 Ready、不合并、不部署）。批准依据为 2026-12-25 冻结的六项临床统计合同（`icde-f09-r1-frozen-contract-2026-12-25.md`）及官方 R `survival 3.8-12` `rank` PH 数值补证（`icde-f09-r1-rank-ph-oracle-supplement-2026-12-25.md`）。本版仅交付 `qitong/ICDE#9` 的**两臂、单终点**窄首版，不表示 Issue 全部完成。

## 一、范围与研究 SAP 显式门禁

- **首版范围**：两臂、单终点，包含 Kaplan-Meier 生存曲线与同步在险人数表、中位生存期及 95% 区间、普通双侧 Log-rank（`rho=0`）、预指定协变量的无惩罚 Efron Cox 回归与系数森林图、以及 `rank` 时间变换的逐系数/逐项/全局比例风险（PH）诊断与警示。
- **范围外（严禁越界）**：亚组 HR 与交互检验、RMST（限制平均生存时间）、竞争风险估计（CIF / Fine-Gray）、自动协变量筛选，以及 F10-R1b 生存报告导出（严禁把 F09 数值、HR、P 或图形注入已合入的 F10-R1a 报告 token）。
- **显式 SAP 端点声明（HTTP 422 fail-closed）**：严禁根据 `AVAL`/`CNSR`/`TIME` 等列名自动推测终点或编码。研究者必须显式填写：
  - 终点标识（`endpoint_name`）、分析人群（`analysis_population`，支持可选绑定已确认 F06 队列 `cohort_draft_id` 或使用全表分析集）、起算点说明（`time_origin`）、时间单位（`time_unit`）、观察截止说明（`observation_cutoff`）；
  - 受试者唯一键列（`subject_id_column`，限一人一行）、分组列（`arm_column`）及互斥两臂取值（`reference_arm`、`comparison_arm`）；
  - 时长列（`time_column`）、事件/删失状态列（`status_column`）及互斥二元编码（`event_code`、`censor_code`）；
  - 显式布尔声明 `zero_time_valid`（默认 `false`：仅当 SAP 明确声明 `zero_time_valid=true` 时接受 `time == 0`，否则 `422 ZERO_TIME_NOT_ALLOWED` 阻断）；
  - 可选预指定协变量列表（`covariates`：数值或显式指定 `reference_level` 的分类/多水平协变量）。
- **硬阻断（HTTP 422 / 404，零静默删行、零竞争事件改判删失、零受试者值回显）**：
  - 缺必填 SAP 字段、重复受试者 ID、主键/分组/时长/状态存在空单元格或 `#17` 自定义缺失码、存在未声明状态码或竞争事件码、非有限值（`NaN`/`Inf`）或负时长、未获 SAP 许可的零时长、自由文本/日期列误用、两臂以外额外组值或任一臂样本量为 0，一律返回 `422`；跨项目或跨文件请求返回 `404`。
- **协变量缺失分级降级**：当仅预指定协变量存在缺失（含 `#17` 缺失码）而端点/分组/时长/状态全部合法时，不静默执行 complete-case 删行；在完整分析集 `N` 上照常产出 KM 曲线、在险人数表与双侧 Log-rank，同时将 Cox 与 PH 明确标为 `not_estimable`（`reason="missing_covariate_values"`，附 `analysis_set_n`、`model_set_n`、`missing_covariate_count`、`missing_covariate_columns`）。

## 二、冻结统计口径

1. **在险人数与同刻规则**：时点前风险集 `N(t-) = #{T_i >= t}`（同刻事件与删失均计入该时点风险集），时点后 `N(t+) = #{T_i > t}`；绝不对同刻事件加人工微扰或去重。风险表支持自动网格与自定义展示时点（`risk_table_times`），改变展示时点不改变 KM、Log-rank、Cox 或 PH 底层统计口径。
2. **KM、95% Greenwood log-log 区间与中位数反演**：右删失乘积极限 `S(t) = ∏(1 - d_j / n_j)`，95% Greenwood log-log 点置信区间（精确处理 `S(t)=1` 与 `S(t)=0` 边界，严禁输出 `NaN`/`Infinity`）。中位生存及其 95% 区间由曲线/置信带反演；**恰为 `0.5` 的平台取平台两端中点**（`HALF-PLATEAU` 精确返回 `2.0`）；未达阈值标 `status="not_reached"`、`value=null`（前端展示 `NR`）。
3. **普通双侧两臂 Log-rank（`rho=0`）**：按事件时点合并同刻风险集与超几何方差；方差为 0（如双臂全删失）标 `not_estimable`，不产出伪 P 值。
4. **无惩罚 Efron Cox 回归与 Wald 95% CI**：基于纯 NumPy/SciPy 的阻尼 Newton-Raphson 精确求解 Efron 部分似然解析 score 与信息矩阵（零额外外部统计包依赖），输出模型标准误、Wald 95% CI、双侧 Wald P 与 `HR = exp(beta)`。不自行增设未经批准的最低事件数或 EPV 门槛；当任一臂零事件、设计矩阵秩亏（如 `X == ARM`）、完全/准完全分离、信息矩阵奇异或迭代未收敛时，Cox 与 PH 标 `not_estimable` + 明确 `reason`，同时保留可估计的 KM 与（若方差 > 0）Log-rank。
5. **比例风险（PH）假设检验（精确对齐 R `survival 3.8-12` `cox.zph`）**：采用全观测时长平均秩 `rank(t)` 变换与 Efron 缩放 Schoenfeld 残差精确 score test（Schur 补有效信息矩阵 `W = H_tt - H_tb H_bb^{-1} H_bt`），输出逐系数（1-df）、逐协变量项（多水平分类 `df = K - 1`）与联合 `GLOBAL`（`df = p`，绝不将逐项 χ² 相加冒充 GLOBAL）。严格以 `P < 0.05` 触发 `warning=true` 与警示横幅（恰为 `0.05` 不触发），且 `rmst_auto_switch` 恒为 `false`。

## 三、API、版本化结果契约与前端工作区

- **后端路由**：`POST /api/datasets/{dataset_id}/survival-results`，严格项目与文件隔离、只读执行（RAW `0o444` / SHA-256 与 SQLite 全表零变更）。
- **版本化契约**：`SurvivalRequestV1`、`SurvivalResultV1`（`schema_version: "icde.analysis-result.v1"`、`kind: "survival"`、`method_spec_version: "f09-r1-frozen"`），冻结机器 Schema 保存在 [`docs/schemas/survival-request-v1.schema.json`](../schemas/survival-request-v1.schema.json) 与 [`docs/schemas/survival-result-v1.schema.json`](../schemas/survival-result-v1.schema.json)。
- **来源与摘要绑定**：`source` 记录 `project_id`、`dataset_id`、`file_id`、`raw_sha256`、`codebook_revision`、`cohort_id`、`analysis_set_digest`、`endpoint_config_digest`、`model_set_digest`；`result_id` 为排除 `result_id` 与 `governance_notice` 的 canonical JSON SHA-256。任意来源、字典或 SAP 参数变更必改变摘要与 `result_id`。
- **前端入口与免重算样式/导出**：在 `VariablesCodebookView` 共享变量字典工具栏新增 `Survival` 互斥模式入口（与 `Table 1`、`分组基线预览`、`Compare` 互斥，与 `Table 1 → Reports` 零冲突），遵循瑞士红 `#E42313` / `#0D0D0D` / `#FFFFFF` 视觉规范；支持原生 SVG KM 生存曲线 + 同步在险人数表、调整 Cox 森林图、PH 诊断表与警示条；支持纯前端免重算样式调整（标题、双臂配色、图例名称/位置、CI 阴影带/删失刻度/中位线/网格开关，0 次额外 API 调用）及绑定当前 `result_id` 的 SVG 与 2× PNG 导出；切换项目/文件/字典时通过 `AbortController` 与请求序号防止旧响应回填。
