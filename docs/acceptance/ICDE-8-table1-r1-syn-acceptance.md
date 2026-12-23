# ICDE#8 · F08-R1 SYN 验收与回证

日期：2026-12-23 CST。仅人工合成 `SYN-*` 行；未读取真实患者数据。固定施工规格 SHA-256：`48c82782c6de7983741ba987f84025175f2fa44e812fd0d09db5ea885f9ea085`。施工基线远端 `main=ee8a07771382a37167937fc39737e599516c2926`。开放 Draft #45 `de1af54`、#46 `e68d5c4` 的实时 changed files 与本 PR 文件零交集；主工作区的未提交改动未触碰。

## 独立 Oracle

用独立 Python 3.11.11 / SciPy 1.15.3 命令直接调用 `scipy.stats`，随后服务以另一路合成文件/API 重算。非零参考值相对误差要求 `<1e-6`，参考 0 的绝对容差 `<1e-12`；同时核对方法、有效 n、缺失分母和状态。SciPy 1.15.3 在本机对 MW/χ² 的末位分别返回 `0.3778216371000639` / `0.1213352503584821`，与规格文字末位 `…638` / `…208` 的差远小于容差，不改变已批口径。

| SYN | 独立输入和回证 | 服务验收 |
| --- | --- | --- |
| 01A | AGE A=`[10,12,14,16]`、B=`[12,14,16,18]`；均值 13/15，样本方差各 `20/3`；SMD `−0.7745966692414834`；Welch P `0.3153335962012296`；MW U=`4.5`、P `0.3778216371000639` | 数值、方法 ID、4/4 有效 n、未确认 P=`null/not_requested`、RCT 默认不显示 SMD；两种方法确认后各自结果 ID 改变 |
| 01B | 显式指定阳性等级 `1` 后，阳性 2/4 对 1/4，SMD `0.5345224838248488`；改选 `0` 则符号反转；稀疏 `[[1,29],[0,30]]` Fisher P=`1.0`；分离 `[[4,0],[0,4]]` Fisher P=`0.028571428571428567` | 未选时描述仍出，RWS SMD=`null/not_estimable/positive_level_required`，配置与指标都记录 `positive_level=null`；选后配置与指标记录 `1` 且结果 ID 变化；稀疏 χ²=`null/not_estimable_sparse_table`；完全分离时 P 可估，SMD=`null/zero_variance` |
| 01C | `[[12,18],[18,12]]` 期望四格均 15，Pearson χ²=`2.4`，P=`0.1213352503584821` | 无 Yates 校正，仅人工确认后计算 |
| 01D | 60 人三臂各 20，ECOG 缺失 2/2/1 | 有效 n 18/18/19；Missing 10%/10%/5%，Total 5/60；P/SMD=`deferred_multiarm` |
| 02 | 单臂、全缺失、全常量、零方差、某臂有效 n=1、稀疏 2×K、未确认方法、错误范围和非法列；数值列词法 `nan`/`NaN`、`+inf`/`-inf` | 合法降级均 200 + `null`/原因；多臂全缺失按已批优先序记不可估计；`nan`/`NaN` 沿用 C26 标准缺失（F08/C26 均得有效 n=6、各臂 3）；`+inf`/`-inf` 为 422；非法范围 404/422，无受试者值、NaN/Infinity 或 500 |

## 白盒、黑盒与不变性

- 白盒直接检验数值/二分类 SMD、Welch、MW、Fisher、稀疏 χ² 的算子和零方差/低 n 边界：`backend/tests/test_f08_table1_statistics_units.py`。
- 黑盒通过真实 FastAPI 上传合成 CSV、设置字典并调用独立 Table 1 端点：`backend/tests/test_f08_table1_results.py`。核对来源 SHA、字典修订改变后的结果 ID、跨项目/跨文件、非法列/键和 C26 单臂仍 422。
- 正例及错误反例均比较请求前后 RAW SHA-256、`0o444` 模式及 SQLite 全表内容；无持久报告或源数据修改。
- 前端 `frontend/tests/f08Table1Panel.test.tsx` 验真实面板组件的 RCT 默认出表、出表前 P 方法禁选与无法确认、RWS SMD 列及未选阳性 N/A、选后结果失效重算、旧响应丢弃、HTML/TSV/可见表同源与复制转义；`frontend/tests/f37CodebookCompare.test.tsx` 验共享入口 Table 1/C26/Compare 切换。C26 原测试继续运行。
- 冻结请求/结果 JSON Schema：`docs/schemas/table1-request-v1.schema.json`、`docs/schemas/table1-result-v1.schema.json`。`backend/tests/test_f08_table1_contract.py` 对运行时 Pydantic 模型做结构回证并检查结果版本与状态封闭集；黑盒测试从 API JSON 独立组装 canonical 字段重算 `result_id`。

## 正式 Chrome 人工合成验收

在已安装的正式版 Google Chrome，打开本地隔离服务 `127.0.0.1:18765` 与临时 `SYN-F08-Table1` 数据集（8 行、仅 `SYN-*` 受试者）。逐次点击数据集 → Variables → Table 1 → RWS → ARM → AGE/ECOG → 生成，观察 SMD 列中 AGE=`-0.774597`、ECOG=`N/A`，脚注明示 `positive_level_required`。再从 ECOG 阳性等级下拉显式选择“受限 (1)”，旧表立即消失；重新生成后 ECOG SMD=`0.534522`，脚注与配置标示等级 `1`。初次打开面板时研究设计为 RCT，默认不显示 P/SMD。

点击“复制 HTML”后，在同一 Chrome 临时富文本编辑区用系统粘贴，AX 树出现真实 `table` 及 `0.534522` 单元格；点击“复制 TSV”后，在临时纯文本框粘贴，获得以制表符分隔的 Total/SYN-A/SYN-B/SMD 表头和相同的 `0.534522` 单元格。两次均显示“已复制”反馈；临时探针标签已关闭。

Chrome DevTools 设备视口设为响应式 `400 × 684` 后，Table 1 表单仍进入 AX 树，但共享工作区保留桌面双栏宽度，主内容被横向裁切且出现水平滚动条。故 **窄屏视觉验收未通过**；这是共享壳层的布局限制，本 PR 保持与开放草稿文件零交集，未改共享布局。恢复 DevTools 并关闭本地验收标签。此项供原 Cursor 增量终验处理。

## 本地运行记录

- 独立 Python 3.11 环境固定 SciPy 1.15.3、NumPy 2.2.6；`backend/requirements.txt` 新增 SciPy 固定版本。首次复用系统包的 venv 继承 NumPy 1.26，现有远端试验安全回归使用 `np._core` 而失败 2 项；改用 NumPy 2.2.6 后这 2 项通过，无产品代码修改。
- 本次增量后端全套 `/tmp/icde-f08-r1-venv/bin/python -m pytest -q`：404 passed（含 F08 黑盒 12、Schema 契约 3、白盒 3、C26 回归 13）。
- 本次增量前端全套 `npm test`：88 node tests + 87 Vitest tests passed；`npm run lint`、`npm run build` 通过。构建仅有仓库现有的大 bundle 警告。
- 精确推送 HEAD 的 GitHub 前后端 CI 状态见 Draft PR Checks；此页为本地 SYN 验收证据。
