# ICDE-C29 · 纯本地确定性数据质量门控 PRD

## 场景与边界

研究者在数据集工作区运行只读质检，获得 Conformance、Completeness、User-Declared Plausibility 三维度计数清单。C25 锁库就绪度看板提供入口提示；C25 原有四类统计字段、`isReady` 口径保持原样。结果不作临床合格或监管递交认证。

## 输入与输出

`POST /api/datasets/{dataset_id}/quality-gate?project_id=...`，请求体可传 `file_id`、`key_columns`、`date_order_rules[{start_col,end_col}]`、`numeric_range_rules[{column,min,max}]`。`project_id` 必填；目标数据集不属于项目时为 404。空请求体 `{}` 合法。响应只有数据集/文件 ID、行数、列名及声明类型、各规则计数/状态、治理提示；没有行索引、受试者 ID、单元格值或失败值样本。

## 确定性规则

1. **Conformance**：仅对 `#17` 已声明 `value_labels` 的列统计码表外非缺失值；对日期列复用 `#6` 日历日期分类器，区分完整、部分、非法、缺失，完整日期另要求 ISO `YYYY-MM-DD` 或 ISO 时间戳，时区偏移小时须为 `00..23`、分钟须为 `00..59`；对数值列统计非缺失但无法解析为有限浮点数的单元格，带下划线的字面数值如 `1_000` 属脏值。码表大小写按原声明精确匹配。
2. **Completeness**：默认检查数据集已存在的受试者键及 `#17` 标为 primary_key、treatment_arm、endpoint 的列，再并入请求中的 `key_columns`。D1 与 D2 共用 `CodebookService` 的标准空值与声明缺失码判定：空值与声明缺失码分开计数，合计缺失率分母为全表行数；空值优先，不重复计数。未声明的纯空白日期字符串属于非法日期；Parquet/SAS/XPT 中未声明的字面 `null`、`NaN` 均不属于空值。`UNK` 等字面值只有在该列的 `missing_codes` 明确声明时才是缺失。无任何关键列时返回 `key_completeness` 的 `status=not_configured` 占位。
3. **User-Declared Plausibility**：只对请求中显式配置的日期对或数值范围检查。日期对只比较两端均为完整有效日期的行；两端均为纯日期时按日历日比较，两端均为完整时间戳时按完整时刻比较，双方均带时区时先换算 UTC；纯日期与时间戳混用、带时区与不带时区时间戳混用均跳过并计入 `skipped_count`。部分、非法、缺失行亦计入跳过，不补日期或时间。数值区间是闭区间 `[min,max]`，缺失与脏数值不计违背而计入跳过。未配置某类时返回该类 `status=not_configured`。不存储规则，也无内置年龄、实验室值等临床阈值。

## 验证和治理

不存在列、非日期列日期对、日期列自身比较、非数值列范围、无上下界、非有限界值、`min > max`、纯空白 `project_id` 返回 422。跨项目返回 404。`passed` 表示违反数为零，`warning` 对应部分日期或关键列缺失，`failed` 对应非法格式、码表外值或显式合理性违背；这些状态都不意味着临床结论。只允许读取当前动态 `UPLOAD_DIR` 内的已解析文件；路径穿越、符号链接和 `.staging`/`.deleting` 路径均受控拒绝。RAW 文件及目录只读模式和读取后快照均验证，不写 RAW、SQLite、日志或临时报告。每次请求是一次即时快照；规则变更须重新运行，不支持纵向版本比较。低频计数仍可能有小单元格推断风险，访问继承项目/试用鉴权边界，不对外发布真实患者质检报告。
