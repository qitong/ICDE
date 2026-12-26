# ICDE#9 · F09-R1 生存分析 Feature List

| 功能模块 | F09-R1 首版交付行为 | SYN 验收落点 |
| --- | --- | --- |
| 显式 SAP 端点门禁 | 必填终点/人群/起算点/单位/截止/主键/两臂/时长/状态码、`zero_time_valid` 默认 `false`、可选已确认 F06 队列引用 | 缺项/同臂/同码/非法码/竞争事件/重复键/缺失/负时长/NaN/Inf/未授权零时长均 422；跨项目/文件 404 |
| 协变量缺失分级降级 | 协变量含缺失或 `#17` 缺失码时拒绝静默 complete-case，保留全量 `N` 的 KM 与 Log-rank，Cox/PH 标 `not_estimable` | `missing_covariate_values` 附 `analysis_set_n`/`model_set_n`/`missing_covariate_count` |
| KM、Greenwood 区间与中位数 | 乘积极限、95% Greenwood log-log CI、0.5 平台中点、未达标 `null` + `not_reached`（UI 显示 `NR`） | `SYN-SURV-16/120`、`ZERO-SAP`、`HALF-PLATEAU`（精确 `2.0`） |
| 同步在险人数表 | 输出 `N(t-)`、`N(t+)`、精确/区间/累计事件与删失；支持自定义展示时点且不改统计口径 | `SYN-SURV-16` `[8,7,4,1]`/`[8,7,5,1]`、`SYN-SURV-120` `[60,48,33,3]`/`[60,51,36,6]` |
| 普通双侧 Log-rank | 两臂 `rho=0` 合并同刻风险集与超几何方差；方差为 0 标 `not_estimable` | `SYN-SURV-16/120` 精确对齐独立解析脚本；双臂全删失返回 `not_estimable` |
| 无惩罚 Efron Cox | 纯 NumPy/SciPy 阻尼 Newton-Raphson 求解 Efron 部分似然、模型 SE、Wald 95% CI、双侧 Wald P；无未经批准 EPV 阈值 | `SYN-SURV-16/120` 精确对齐；零事件臂/共线/完全分离/强制不收敛均 `not_estimable` |
| R 精确 `rank` PH 检验 | 精确对齐 R `survival 3.8-12` `cox.zph(transform="rank", terms=FALSE, global=TRUE)`；逐系数 + 多水平项 + `GLOBAL`；`P < 0.05` 警示且 `rmst_auto_switch=false` | 4 组官方 R oracle 逐项与全局误差 `< 1e-8`；临界 `0.05` 边界与 3 水平因子 `df=2`/`GLOBAL df=3` |
| 版本化机器契约 | `SurvivalRequestV1` / `SurvivalResultV1`（`kind="survival"`、`method_spec_version="f09-r1-frozen"`）、独立 JSON Schema 与 canonical `result_id` | 模型与 Schema 结构回证；F08/F09 同源独立；漂移改变相应摘要与 `result_id` |
| 前端图形、免重算样式与导出 | `SurvivalPanel` 接入 `VariablesCodebookView`；原生 SVG KM+风险表与森林图；纯前端样式切换 0 次重算；SVG/PNG 导出；项目切换 `AbortController` 防竞态 | Vitest 覆盖表单校验、渲染、Cox NR 保留 KM、免重算 0 次 API、SVG 导出、竞态与共享入口互斥 |
| F08/F10 串行隔离与只读 | F08 → F10-R1a 链路零回归；F10 token 不含任何 `survival/` 指标；RAW `0o444`/SHA-256 与 SQLite 零变化 | `SYN-F08-F09-SAME`、`SYN-F08-F09-F10-SERIAL` 与前后字节/DB 快照一致 |

阶段外：亚组 HR/交互检验、RMST、竞争风险估计、F10-R1b 生存报告导出。本版验收不关闭 `qitong/ICDE#9`。
