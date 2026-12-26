# ICDE#9 · F09-R1 生存分析 SYN 验收与回证

日期：2026-12-26 CST。100% 人工合成 `SYN-*` 数据；未读取真实患者数据、未修改主工作区或 `MEMORY.md`。基线 `origin/main=10d3c8ce3cbd080ddb1767f95b0d4987a0d06171`（已合入 `#47` F08-R1 与 `#48` F10-R1a）。

## 一、独立解析与官方 R `survival 3.8-12` Oracle 回证

后端纯 NumPy/SciPy（零新增 `backend/requirements.txt` 外部包）实现，通过 `POST /api/datasets/{id}/survival-results` 黑盒与白盒双重回证：

| SYN 基准 | 冻结独立基准 / 官方 R `survival 3.8-12` Oracle | F09-R1 实测验收结果 |
| --- | --- | --- |
| `SYN-SURV-16` | RAW SHA `e7799efcfe2340da6229ee92652f2e7f97d5984e76442cfcba0c08bb3381c53a`；A/B 事件 `5/4`；在险表 `t=0,2,4,8` A `[8,7,4,1]` / B `[8,7,5,1]`；A 中位 `5 [1,8]`、B 中位 `6 [2,NR]`；Log-rank χ² `0.347164135555981` / P `0.555722850742269`；Cox Efron ARM HR `0.641816074002191`、X HR `1.738583815187330`；R `cox.zph(rank)` ARM χ² `0.18156518572548452` / X `2.1426253270701627` / GLOBAL `2.1937174311143579` (df=2) | 全部整数逐格精确一致；浮点相对误差 `< 1e-6`；rank PH 满足 `abs(diff) <= 1e-8 + 1e-6 * abs(R)` 且 `GLOBAL != sum(per-coef)` |
| `SYN-SURV-120` | RAW SHA `1e3a78a6844fb6123f5dfce3adb10f856a660a24f0ee62b6efafec928e38259b`；A/B 事件 `48/45`；在险表 `t=0,5,10,20` A `[60,48,33,3]` / B `[60,51,36,6]`；A 中位 `12 [9,14]`、B 中位 `14 [10,16]`；Log-rank χ² `1.139270158972712` / P `0.285806599419673`；Cox ARM HR `0.795589334120569`、X HR `1.663611064658985`；R `cox.zph(rank)` ARM `0.043583779766705244` / X `0.83605454771278231` / GLOBAL `0.86110701668939182` (df=2) | 全部整数与浮点精确对齐；rank PH 与官方 R 误差 `< 1e-12` |
| `SYN-PH-CROSS-120` | ARM 单协变量 R `cox.zph` χ² `56.248497678148546` / P `6.3866613874925372e-14` (df=1)；ARM+X 双协变量 ARM 同值、X χ² `0` / P `1`、GLOBAL χ² `56.248497678148546` / P `6.1065219359266451e-13` (df=2) | 单/双协变量均精确对齐 R oracle，`warning=true`，`rmst_auto_switch=false`，不自动切换 RMST |
| `ZERO-SAP` | `zero_time_valid=false` 时 422 阻断；`zero_time_valid=true` 时 A `t=0` 风险 3/事件 1/之后 2/`S_A(0)=2/3`，B `t=0` 风险 3/删失 1/之后 2/`S_B(0)=1` | 门禁与数值全部精确通过 |
| `HALF-PLATEAU` | `[(1,1),(1,1),(3,1),(4,0)]` 恰为 `0.5` 平台 `[1,3]`，获批中位数 `2.0` | 精确输出 `2.0`（非 `1.0`） |
| `INPUT-NEG` | 缺 SAP、非法码 `2`、竞争事件码、重复 ID、主键/分组/时长/状态缺失及 `#17` 缺失码、负时长、`NaN`/`Inf`/`-inf`、单臂/三臂、自由文本、跨项目/错文件 | 全部 422/404 阻断，零受试者 ID 回显；仅协变量缺失时保留全量 `N` 的 KM 与 Log-rank，Cox/PH 标 `not_estimable (missing_covariate_values)` |
| `NR-COX` | 单臂零事件、双臂全删失、共线 `X == ARM`、完全分离、强制 `max_iter=0` 不收敛 | Cox 与 PH 标 `not_estimable + reason`（无伪 HR/无 500），可估计的 KM 与 Log-rank 正常保留 |
| PH 临界与多水平因子 | `P < 0.05` 触发警示、恰为 `0.05` 与 `> 0.05` 不触发；3 水平 `STAGE (I/II/III)` 因子 | 逐系数 2 个 1-df 项、多水平 `STAGE` 项 `df=2`、`GLOBAL` 项 `df=3` |

## 二、F08 / F09 / F10 联合与只读完整性验收

- **`SYN-F08-F09-SAME-120`**：同项目/数据集/文件、同 RAW SHA、同代码本与受试者集合下，F08 `total_n=120` 与 F09 起点 `N(0-)=60+60=120` 及 `analysis_set_digest` 完全一致；`kind`（`table1` vs `survival`）、`result_id`、`metric_id` 各自独立。
- **`SYN-DRIFT`**：仅改风险表展示时点不改变 `endpoint_config_digest`、KM、Log-rank、Cox 与 PH，仅改变 `result_id`；改 SAP 起算点/编码/协变量则同时改变 `endpoint_config_digest` 与 `result_id`；改字典或源字节改变 `codebook_revision` / `raw_sha256` 与 `result_id`。
- **`SYN-F08-F09-F10-SERIAL`**：已确认 F06 队列同时供 F09（记录 `cohort_id`）与 F08→F10-R1a 报告核验使用；F10-R1a 报告目录不含任何 `survival/` 或 F09 token，F08/F10 全量回归全绿。
- **只读不变性**：正例与全部 422 反例请求前后，合成 RAW 文件 SHA-256、`0o444` 权限与 SQLite 全表快照完全一致。

## 三、本地验证与共享入口回归记录

- **后端全量测试**（隔离 Python 3.11.11 / SciPy 1.15.3 / NumPy 2.4.6 / pandas 3.1.2）：`503 passed`（含 F09 测试 44 项：Schema 双向实例契约 5、统计白盒与 R `survival 3.8-12` `cox.zph`/`quantile.survfit` oracle 及全数量级风险网格 6、API 黑盒/跨格式 Parquet+XPT+CSV 含 `int64 > 2^53`、`decimal128` 超 28 位无损高精度与 `float64` 最短往返/下溢守卫/严格布尔/精确 `int(sys.float_info.max)` 上限/边界/漂移/F08+F09+F10 串行隔离与 RAW `0o444`/SQLite 只读不变性 33；原有 F08 18 项与 F10 47 项全部通过）。
- **前端检查、测试与构建**：
  - `npm run lint`（ESLint）：通过（0 errors / 0 warnings）。
  - `npm test`：**88 node tests + 105 Vitest tests（23 files）= 193 passed**（含 `frontend/tests/f09SurvivalPanel.test.tsx` 6 项：SAP 表单校验与自由文本屏蔽、KM/含同刻事件+删失+`N(t+)` 的在险审计表/森林图/PH 警示渲染、免重算样式切换 0 次额外 API 调用、SVG 与高分辨率 2× PNG 导出、Cox `not_estimable` 保留 KM、项目/文件切换 `AbortController` 竞态丢弃；以及 `f37CodebookCompare.test.tsx` 共享入口 `Table 1 / Survival / 分组基线预览 / Compare` 互斥回归与 `f08Table1Panel` / `f10ReportWorkspace` 全绿）。
  - `npm run build`（`tsc -b && vite build`）：通过。
- **独立复核 Round 1（2 P1 + 3 P2）收敛记录**：
  - **P1-1（末端 0.5 平台中位数）**：按 R `survival:::findq` 修复 `_invert_step_half`，末端 0.5 平台取 `(t_first + t_max) / 2`，`[1,1,3,4]/[1,1,0,0]` 精确输出 `2.5`、CI `[1.0, NR]`，并补 7 组 R `quantile.survfit` 单元/黑盒回归。
  - **P1-2（数值等价状态码/臂码碰撞）**：按列物理/字典数值表示对 `(event_code, censor_code)` 与 `(reference_arm, comparison_arm)` 做前置规范化等价检测，Parquet/XPT/CSV 数值列 `"0"` vs `"0.0"` 与 `"1"` vs `"1.0"` 均前置 422 阻断，同时保留 CSV 分类列字面语义。
  - **P2-1（极小正时长下溢与舍零）**：`default_risk_table_times` 改为数量级感知且采用有效数字格式化，防 `5e-324` 下溢与 `1e-11` 舍零，网格严格递增并覆盖最大观测时间。
  - **P2-2（前端在险表同刻事件/删失与 `N(t+)`）**：HTML 风险表清晰展示每时点 `N(t-)`、`N(t+)`、同刻事件/删失及累计计数，并与 KM SVG 共享刻度与 `result_id`，补 `SYN-SURV-16` A 臂 `t=2` 断言。
  - **P2-3（JSON Schema 与 Pydantic 双向一致）**：补齐非空白 `minLength`/`pattern`、分类协变量 `if/then`、严格非负有限数值 `risk_table_times`（拒绝 `"1"`/`true`）及跨字段 `x-runtime-invariants`，并补实例级双向测试。
- **独立复核 Round 2（2 P1 + 2 P2）彻底收口记录**：
  - **R2 P1-1（未达 `0.5` 近半值置信带）**：`_invert_step_half` 严格按 R `survival:::findq` 先判精确 `max(1 - S) < 0.5` 直接返 `(None, "not_reached")`，再处理 `0.5` 平台中点；补入 `n=2456` 真实 Greenwood log-log 下界 `0.5000000102063118` 与 `0.5 + sqrt(eps)/4` 回归。
  - **R2 P1-2（`int64 > 2^53` 精度碰撞）**：区分物理列模式 `exact_numeric`（`Decimal` 精确十进制/整数规范化，保留全 64 位整数精度）、`float64`（校验 `2^53` 可表示性与浮点碰撞，不可表示返回 422 `UNREPRESENTABLE_NUMERIC_CODE`）与 `lexical`（保留 CSV 分类字面语义）；补 `9007199254740992/9007199254740993/9007199254740994` Parquet `int64`、CSV numeric 与 Parquet `float64` 回归。
  - **R2 P2-1（次正规末点覆盖）**：`default_risk_table_times` 改为严格 `ticks[-1] < max_clean` 补齐精确 `max_clean`，覆盖 `5e-324`、`1e-313`、`1e-311`、`1e-11` 至 `1e100` 全数量级扫描。
  - **R2 P2-3（全字段严格类型）**：`zero_time_valid` 改为 `StrictBool`，必填字符串改为 `strict=True` 且 `cohort_draft_id` 改为 `Optional[StrictStr]`，在 Schema、Pydantic 与 API 三层拒绝 `"false"`/`"true"`/`0`/`1` 及非字符串隐式转型。
- **独立复核 Round 3（1 P1 + 1 P2）收敛记录**：
  - **R3 P1-1（超 28 位高精度 Decimal 无损规范化）**：移除所有 `Decimal.normalize()` 与 `to_integral_value()` 上下文精度受限调用，改为纯 `Decimal.as_tuple()` 去除前导/尾随零与整数指数调整的无损规范键；补齐 CSV `numeric` 与 Parquet `decimal128(38, 29)` 超 28 位相邻小数码（`...81` vs `...82` 未声明 422、双声明 200 精确分计、尾零等价 `...81` vs `...8100` 422）全量回归。
  - **R3 P2-1（`risk_table_times` 有限 float64 上界对齐）**：在 `StrictNonNegNumber` 与冻结 `survival-request-v1.schema.json` 增加 `maximum: 1.7976931348623157e+308`（`sys.float_info.max`），确保 `10^400` 在 JSON Schema、Pydantic 与 API 三层严格拒绝且 `1e308` 三层通过。
- **独立复核 Round 4（1 P1 + 1 P2）最终封口记录**：
  - **R4 P1-1（物理 `float64` 非零下溢归零与超精度舍入数学完备拦截）**：在物理 `float64`（Parquet `float64`、XPT `double`、pandas 浮点列）的 `strict_sap_declaration=True` 路径中，对状态码与臂码统一校验有限性、非零下溢归零（`fv == 0.0 and trimmed != "0"`）以及 IEEE-754 最短精确往返等价（`_canonicalize_decimal_exact(repr(fv)) == _canonicalize_decimal_exact(text)`），全部失败返回 `422 UNREPRESENTABLE_NUMERIC_CODE`，保留 `"0"` vs `"0.0"` 等价碰撞 `422` 与 `"0.1"`/`"0.100"`/`"0.0"`/`"1"`/`"2.5"` 等合法码 `200`；补齐 Parquet `float64` 与 XPT `double` 回归测试。
  - **R4 P2-1（`int(sys.float_info.max) + 1` 转型前精确整数上界守卫）**：在 `StrictNonNegNumber` 通过 `BeforeValidator` 于 Pydantic `float()` 隐式转型前校验精确类型与整数范围 `0 <= v <= int(sys.float_info.max)`，保持冻结 JSON Schema `maximum: 1.7976931348623157e+308` 结构完全一致，补齐 `MAX_FINITE_FLOAT64_INT`（三层全过）、`MAX_FINITE_FLOAT64_INT + 1`（Schema + Pydantic `model_validate` + `model_validate_json` + FastAPI 原始 JSON POST 全拒）、`10**400`、`1e308` 与 `-1` 回归。
- **共享文件触及清单**（零触及 `ReportWorkspace.tsx`、`Table1Panel.tsx`、`Canvas.tsx`、`TabBar.tsx`、`types/index.ts`、`reports.py`、`report_sources.py`、`requirements.txt`）：
  - `backend/app/routers/__init__.py`
  - `backend/app/main.py`
  - `frontend/src/components/workspace/VariablesCodebookView.tsx`
