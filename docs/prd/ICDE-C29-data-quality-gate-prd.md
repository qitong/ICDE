# ICDE-C29 · 纯本地确定性数据质量门控 PRD

## 场景与边界

研究者在数据集工作区运行只读质检，获得 Conformance、Completeness、User-Declared Plausibility 三维度计数清单。C25 锁库就绪度看板提供入口提示；C25 原有四类统计字段、`isReady` 口径保持原样。结果不作临床合格或监管递交认证。

## 输入与输出

`POST /api/datasets/{dataset_id}/quality-gate?project_id=...`，请求体可传 `file_id`、`key_columns`、`date_order_rules[{start_col,end_col}]`、`numeric_range_rules[{column,min,max}]`。`project_id` 必填；目标数据集不属于项目时为 404。空请求体 `{}` 合法。响应只有数据集/文件 ID、行数、列名及声明类型、各规则计数/状态、治理提示；没有行索引、受试者 ID、单元格值或失败值样本。

## 确定性规则

1. **Conformance**：仅对 `#17` 已声明 `value_labels` 的列统计码表外非缺失值；对日期列复用 `#6` 日历日期分类器，区分完整、部分、非法、缺失，完整日期另要求 ISO `YYYY-MM-DD` 或 ISO 时间戳；对数值列统计非缺失但无法解析为有限浮点数的单元格。码表大小写按原声明精确匹配。
2. **Completeness**：默认检查数据集已存在的受试者键及 `#17` 标为 primary_key、treatment_arm、endpoint 的列，再并入请求中的 `key_columns`。空值与声明缺失码分开计数，合计缺失率分母为全表行数；空值优先，不重复计数。`UNK` 等字面值只有在该列的 `missing_codes` 明确声明时才是缺失。
3. **User-Declared Plausibility**：只对请求中显式配置的日期对或数值范围检查。日期对只比较两端均为完整有效日期的行；部分、非法、缺失行计入 `skipped_count`，不补日期。数值区间是闭区间 `[min,max]`，缺失与脏数值不计违背而计入跳过。未配置某类时返回该类 `status=not_configured`。不存储规则，也无内置年龄、实验室值等临床阈值。

## 验证和治理

不存在列、非日期列日期对、非数值列范围、无上下界、非有限界值、`min > max` 返回 422。`passed` 表示违反数为零，`warning` 对应部分日期或关键列缺失，`failed` 对应非法格式、码表外值或显式合理性违背；这些状态都不意味着临床结论。读取当前文件及 `#17` 覆盖元数据，不写 RAW、SQLite、日志或临时报告。每次请求是一次即时快照；规则变更须重新运行，不支持纵向版本比较。低频计数仍可能有小单元格推断风险，访问继承项目/试用鉴权边界，不对外发布真实患者质检报告。
