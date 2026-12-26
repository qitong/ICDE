# ICDE-C29 · SYN 验收

本验收只使用 `SYN-*` 合成数据，执行 `backend/tests/test_c29_data_quality_gate.py` 与 `frontend/tests/c29DataQualityGatePanel.test.tsx`。

| 用例 | 输入/操作 | 断言 |
| --- | --- | --- |
| SYN-DQG-01 | 60 行 `SYN_ADAE_DQ`，显式日期对与 AGE `[0,120]` | 日期倒挂 2，部分日期 3，非法日期 1，码表外值 1，超范围 1；数值脏值独立计数 1；响应无个体值 |
| SYN-DQG-02 | 无合理性配置；日期列显式 `missing_codes=["UNK"]`；另有全合法 `SYN_CLEAN_DQ` | 两类合理性 `not_configured`；日期缺失 1、已知非法 1（`UNK` 不增加非法数）；完整度声明缺失码 1；全合法表所有已执行规则 `passed` 且零违背 |
| SYN-DQG-03 | 跨项目、反向范围、非日期列时序、缺列 | 404/422；检查前后 RAW `0o444`/SHA-256 和 SQLite 所有表快照相同 |
| 前端 | 页签展示、规则提交、切项目 | 三维度清单；旧请求 AbortController 中止且不覆盖新结果；只展示计数 |

全量门禁：`cd backend && ../.venv311/bin/pytest -q`；`cd frontend && npm run test:node && npm run test:vitest && npm run lint && npm run build`。测试环境用隔离临时目录与 SQLite，禁止真实患者数据。
