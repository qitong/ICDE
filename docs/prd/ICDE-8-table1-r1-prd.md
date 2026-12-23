# ICDE#8 · F08-R1 Table 1 PRD

状态：待审 Draft PR。批准依据为 2026-12-23 Plannotator `msg_01MAGNP1TE8E0M6FMJKMTW63CT` 的 A/A 与固定候选规格第 3–6 节；规格 SHA-256 `48c82782c6de7983741ba987f84025175f2fa44e812fd0d09db5ea885f9ea085`。本版仅实现 #8 的窄首版，不表示 Issue 完成。

## 用户目标与入口

研究者在已核对的项目内单表、一人一行分析集上，显式选择 `RCT` 或 `RWS`、分组列和 1–30 个非主键分析变量，得到 Total 与 1–10 组的描述表。共享变量字典入口新增 **Table 1** 面板，与 C26 的“分组基线预览”并列。项目、文件、字典或选项变化会清空旧结果和方法确认；过期响应无法覆盖新范围。

RCT 默认只显示描述、Missing 和有效分母。RWS 另外默认显示两臂 SMD 列；二分类只有研究者显式选定阳性等级后才能给 SMD 数值，未选仍出描述表及 `null/not_estimable/positive_level_required`。P 只能逐变量开启、手选方法、确认后计算。面板展示变量类型、各组有效 n、2×K 期望频数及当前可用方法，不进行自动推荐或临床解释。

## 统计与显示规则

- 分组顺序为 Unicode 稳定排序；Total 在前。`N_g` 为组内唯一受试者数。Missing 包含 C26 既有标准空值（包括词法 `nan`、`NaN`）与该列字典显式缺失码；词法 `+inf`、`-inf` 等非有限数值按 422 拒绝。Missing 百分比以组 N 为分母，分类等级百分比以变量组内有效 n 为分母。每变量单独使用两臂非缺失观测。
- 数值描述使用原始未舍入值：Mean、样本 SD (`ddof=1`)、Median、线性插值 Q1/Q3。单组有效 n=1 时抑制该组数值与 Total 数值。显示阶段数值描述保留 2 位，P/SMD 保留 6 位；JSON 仍为原始浮点值。此显示精度只属 F08-R1，F10 另定。
- 两臂数值 SMD 为 `(mean_A-mean_B)/sqrt((s_A²+s_B²)/2)`。两臂二分类 SMD 为 `(p_A-p_B)/sqrt((p_A(1-p_A)+p_B(1-p_B))/2)`。二分类阳性等级须由研究者在看见有效等级后显式选择，并写入结果配置及指标；缺选不推定末级，SMD 返回 `null/not_estimable/positive_level_required`，描述与独立可估的 P 仍可出。多类别整体 SMD 延后。零分母、低 n、非有限结果分别显式降级；不会给伪 0。
- 数值 P 可人工选择双侧 Welch t 或 Mann–Whitney U（SciPy 渐近、tie 修正、连续性校正）。分类 P 可选择双侧 2×2 Fisher，或不做 Yates 校正的 Pearson χ²。Chi² 要求所有期望格 `≥5`；稀疏 2×K 不自动转用别的检验。全常量、两臂内零方差、空边际不产出 P。
- 单臂仅描述，P/SMD 为 `not_estimable_single_arm`。3–10 臂仅描述，P/SMD 为 `deferred_multiarm`。状态优先序：单人保护 `suppressed`，再不可估计，再延后，再未请求。
- HTML/TSV 复制与可见表格取自同一显示模型。脚注说明分母、方法、方向、版本、状态原因及探索性双侧 P 未作多重校正。HTML 使用三线边框；TSV 防电子表格公式触发。均为复制，不生成可复现 `.py`、不外发源码。

## API 与稳定信封

`POST /api/datasets/{id}/table1-results` 要求 body 中 `project_id`、与路径相同的 `dataset_id`、`file_id`、`study_design`、`group_column` 和变量配置。前提输入失败为 422，跨项目/跨文件为 404，错误不回显受试者值。C26 `/baseline-preview` 契约及其 2–10 组限制不变。

`Table1ResultV1` 固定 `schema_version=icde.analysis-result.v1`、`kind=table1`、`method_spec_version=f08-r1-candidate`。`source` 含项目/数据集/文件、RAW SHA-256、该文件完整字典规范摘要及排序受试者键摘要；`configuration` 含设计、组顺序、缺失策略、显示策略、逐列选项与已确认方法。`variables` 含 Total/各臂描述与每项指标，`metrics` 提供扁平稳定 ID 列表；每项指标有 `value|null`、状态、原因、方法、各组有效 n 和适用阳性等级。`engine` 记录 Python、SciPy、pandas 版本。

`result_id=sha256:` 加对排除 `result_id` 本身的源、配置、方法版本、未舍入结果和引擎版本所作 UTF-8 canonical JSON（字典键排序、无空格、保留 Unicode、禁止 NaN/Infinity）摘要。相同输入与引擎版本稳定；源/字典/配置/方法/结果变化则变。信封不含行级受试者值、原始单元格、RAW 本机路径、提示词或密钥。F09 可单独采用共有信封概念；F10 按 `metric_id` 回源并按其审批规则舍入。此版无耐久保存和重开。

版本化机器契约保存在 [`docs/schemas/table1-request-v1.schema.json`](../schemas/table1-request-v1.schema.json) 与 [`docs/schemas/table1-result-v1.schema.json`](../schemas/table1-result-v1.schema.json)。两份 JSON Schema 由 Pydantic 模型导出，结构回证测试比较冻结文件与运行模型；人工 P 确认的跨字段约束另由请求模型 validator 和 422 测试保障。`result_id` 测试再从 API JSON 独立组装 canonical 字段与哈希，防止源/配置/指标字段漂移。

## 阶段边界与验收

不含自动 Shapiro/偏度推荐、ANOVA/Kruskal、多臂 Fisher/整体 SMD、多类别联合 SMD、Word/PDF、脚本生成或外发、F09 生存分析、F10 自动文字。验收只用 `SYN-*` 合成数据，包含固定 Oracle、错误/降级、RAW 0o444 与 SHA-256/SQLite 不变、共享入口前端回归以及同精确推送 HEAD 的前后端 CI。重要统计方法仍交启曈人审；#8 不关闭。
