# C32 · F08 Table 1 的 CDISC ARS v1.0 与 SAP 壳对照

事项 690 勘误适用于本契约。T149 §3 的 LF 拼接描述应读作 **排序后的唯一受试者键组成紧凑 JSON 数组，使用 UTF-8 字节计算 SHA-256**。沿用 F08 的 `analysis_set_digest`，冻结的 12 例 SYN 摘要为 `sha256:87fa106e3347668ec46b35828f2df60d339a64b7a387d0d34cb0efd0047c3c4f`。个体键不进入 ARS、Sidecar 或壳对照响应。

官方 Draft-07 schema 来自 CDISC ARS v1.0.0 提交 `18243bbf92a2ab62801f0813127452e25dd6b432`，本地 `backend/app/schemas/vendor/ars_v1_0_0/ars_ldm.schema.json` 的 SHA-256 为 `bf8dd98f3cf0abc4e88624600e3cf1962db0fd76f461a1d7e5c841bd788102e4`。验证覆盖官方文件根和其中的严格 `ReportingEvent` 定义，以及输出在 C32 使用的实体和操作引用。

## 来源与返回

两个 POST 路由共用项目作用域 `/api/projects/{project_id}/ars`。

| 路由 | 请求 | 成功响应 |
| --- | --- | --- |
| `/export` | 来源对象 | `reporting_event` 和 `sidecar` 两个独立对象，可分别下载为 `ars_reporting_event.json` 和 `icde_ars_sidecar.json` |
| `/compare-shell` | `source` 来源对象和 `shell_json` UTF-8 JSON 文本 | `counts` 及按壳分析顺序排列的 `rows` |

- `table1_result` 来源传 `cohort_draft_id`、`cohort_snapshot_id`、`table1_request` 和 `result_id`。用 `POST /api/datasets/{dataset_id}/table1-results?ars_context=true` 获取同一次计算的结果及 `X-ARS-Cohort-Draft`、`X-ARS-Cohort-Snapshot` 响应头。仅当 F06 已确认、分析变量的检验方法均已确认并且两次来源检查一致时提供这些头。
- `verified_report` 来源传 `report_id` 和 `revision`。仅接受当前已核验且所有检验方法均已确认的 F10 R1a 修订。报告导出采用已保存的 Table 1 快照，实时检查来源字节、F06/F08 复算、保存的来源指纹和报告修订。
- 两条路径均限定项目作用域和 SYN 数据，来源缺失或越项目返回 404，来源未确认、报告未核验或发生漂移返回 409，非法壳返回 422。C32 请求不提交 SQLite、修改报告状态或写入来源文件。

## 统计和壳对照

方向沿用 F08 组别次序。Welch t 根据 F08 冻结的两组均值、样本 SD 和有效 N 还原。P 和 SMD 取自 F08；数值采用有限十进制字符串，通常保留六位小数，极小非零值保留可表达的十进制值。不可估计时省略 `rawValue`，用 `NE(reason)` 表示，状态置于 Sidecar。Sidecar 的 `canonical_sha256` 按紧凑、键排序的 UTF-8 JSON 表示计算。

数值描述中，有效 n=0 的分层记为 `NE(low_n)`，受 F08 单人保护的分层及总计记为 `NE(single_valid_numeric)`。数值描述保留 F08 的可估结果，P/SMD 保留各自的 F08 状态和原因。

分析 ID 使用 `AN_<variable>`，方法 ID 使用 F08 的 `welch_t`、`mann_whitney_u`、`fisher_2x2` 或 `pearson_chi2`。`AGE/SEX/BMI/ECOG/HEIGHT/WEIGHT` 以受控名称表示，其余列使用稳定变量标识符 `VAR_<digest>`。组别和分类水平使用受控名称或顺序编号，来源标签、名称、备注和报告文本不会复制到导出。对照使用分析 ID、变量及方法 ID，产生 `matched`、`method_mismatch` 或 `missing_analysis`。变量不一致或缺失时，即使分析 ID 相同，仍为 `missing_analysis`，其 `actual_method` 为 `null`。壳限 5 MiB 和 32 层容器，壳中自由文本不会返回或落盘。

## SYN 复验

```sh
cd backend
python -m pytest -q tests/test_c32_ars.py tests/test_c32_joint_syn.py
cd ../frontend
npm run test:vitest -- tests/c32Ars.test.tsx tests/f08Table1Panel.test.tsx tests/f10ReportWorkspace.test.tsx tests/c35WideParquetPreview.test.tsx
```

用例覆盖冻结的 AGE/SEX oracle、SAP 壳一致和差异项、不可估计、零个体 ID、错误壳和来源拒绝。联合验收在同一 SYN 课题检查高序号 Parquet 列投影、尾页、中英文 F10 R1b 报告、R1a ARS 入口、报告与文件跨课题 404、来源内容和权限一致。前端回归覆盖宽表横向滚动及切课题时忽略迟到响应。
