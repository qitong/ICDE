# ICDE-C29 · SYN 验收

本验收只使用 `SYN-*` 合成数据，执行 `backend/tests/test_c29_data_quality_gate.py` 与 `frontend/tests/c29DataQualityGatePanel.test.tsx`。

| 用例 | 输入/操作 | 断言 |
| --- | --- | --- |
| SYN-DQG-01 | 60 行 `SYN_ADAE_DQ`，显式日期对与 AGE `[0,120]` | 日期倒挂 2，部分日期 3，非法日期 1，码表外值 1，超范围 1；数值脏值独立计数 1；响应无个体值 |
| SYN-DQG-02 | 无合理性配置；日期列显式 `missing_codes=["UNK"]`；另有全合法 `SYN_CLEAN_DQ` | 两类合理性 `not_configured`；日期缺失 1、已知非法 1（`UNK` 不增加非法数）；完整度声明缺失码 1；全合法表所有已执行规则 `passed` 且零违背 |
| SYN-DQG-03 | 跨项目、反向范围、非日期列时序、缺列 | 404/422；检查前后 RAW `0o444`/SHA-256 和 SQLite 所有表快照相同 |
| 前端 | 页签展示、规则提交、切项目 | 三维度清单；旧请求 AbortController 中止且不覆盖新结果；只展示计数 |
| SYN-DQG-R1-P1-1 | `UPLOAD_DIR` 外、`..`、符号链接、`.staging` 文件与 RAW 快照异常 | 受控 404，`ReadOnlyDatasetViolationError` 原样透传 |
| SYN-DQG-R1-P1-2 | 空白日期；Parquet 字面 `null`、`NaN` | D1 日期缺失与 D2 完整度数一致，未声明字面值不算空值，且与 `#17` profile 一致 |
| SYN-DQG-R1-P1-3 | 同日倒挂时间戳、跨时区换算、非法 `+99:99`、混合精度 | 完整时间比较；非法时区归非法日期；混合精度跳过 |
| SYN-DQG-R1-P1-4 | FastAPI 422 错误数组、半填规则、切数据集和 C25 未选数据集 | 可读提示、阻止提交、Quality Gate 页签保留、无数据集时入口禁用 |
| SYN-DQG-R1-P2-2 | `1_000`、日期自身比较、空白项目 ID、无关键列 | 脏数值 1、422、422、完整度 `not_configured` |

全量门禁：`cd backend && ../.venv311/bin/pytest -q`；`cd frontend && npm run test:node && npm run test:vitest && npm run lint && npm run build`。测试环境用隔离临时目录与 SQLite，禁止真实患者数据。
