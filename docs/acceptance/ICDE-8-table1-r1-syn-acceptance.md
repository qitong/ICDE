# ICDE#8 · F08-R1 SYN 验收与回证

日期：2026-12-23 CST。仅人工合成 `SYN-*` 行；未读取真实患者数据。固定施工规格 SHA-256：`48c82782c6de7983741ba987f84025175f2fa44e812fd0d09db5ea885f9ea085`。施工基线远端 `main=ee8a07771382a37167937fc39737e599516c2926`。开放 Draft #45 `de1af54`、#46 `e68d5c4` 的实时 changed files 与本 PR 文件零交集；主工作区的未提交改动未触碰。

## 独立 Oracle

用独立 Python 3.11.11 / SciPy 1.15.3 命令直接调用 `scipy.stats`，随后服务以另一路合成文件/API 重算。非零参考值相对误差要求 `<1e-6`，参考 0 的绝对容差 `<1e-12`；同时核对方法、有效 n、缺失分母和状态。SciPy 1.15.3 在本机对 MW/χ² 的末位分别返回 `0.3778216371000639` / `0.1213352503584821`，与规格文字末位 `…638` / `…208` 的差远小于容差，不改变已批口径。

| SYN | 独立输入和回证 | 服务验收 |
| --- | --- | --- |
| 01A | AGE A=`[10,12,14,16]`、B=`[12,14,16,18]`；均值 13/15，样本方差各 `20/3`；SMD `−0.7745966692414834`；Welch P `0.3153335962012296`；MW U=`4.5`、P `0.3778216371000639` | 数值、方法 ID、4/4 有效 n、未确认 P=`null/not_requested`、RCT 默认不显示 SMD；两种方法确认后各自结果 ID 改变 |
| 01B | 阳性 2/4 对 1/4，SMD `0.5345224838248488`；稀疏 `[[1,29],[0,30]]` Fisher P=`1.0`；分离 `[[4,0],[0,4]]` Fisher P=`0.028571428571428567` | 阳性等级记入结果；稀疏 χ²=`null/not_estimable_sparse_table`；完全分离时 P 可估，SMD=`null/zero_variance` |
| 01C | `[[12,18],[18,12]]` 期望四格均 15，Pearson χ²=`2.4`，P=`0.1213352503584821` | 无 Yates 校正，仅人工确认后计算 |
| 01D | 60 人三臂各 20，ECOG 缺失 2/2/1 | 有效 n 18/18/19；Missing 10%/10%/5%，Total 5/60；P/SMD=`deferred_multiarm` |
| 02 | 单臂、全缺失、全常量、零方差、某臂有效 n=1、稀疏 2×K、未确认方法、错误范围和非法列 | 合法降级均 200 + `null`/原因；多臂全缺失按已批优先序记不可估计；非法范围 404/422，无受试者值、NaN/Infinity 或 500 |

## 白盒、黑盒与不变性

- 白盒直接检验数值/二分类 SMD、Welch、MW、Fisher、稀疏 χ² 的算子和零方差/低 n 边界：`backend/tests/test_f08_table1_statistics_units.py`。
- 黑盒通过真实 FastAPI 上传合成 CSV、设置字典并调用独立 Table 1 端点：`backend/tests/test_f08_table1_results.py`。核对来源 SHA、字典修订改变后的结果 ID、跨项目/跨文件、非法列/键和 C26 单臂仍 422。
- 正例及错误反例均比较请求前后 RAW SHA-256、`0o444` 模式及 SQLite 全表内容；无持久报告或源数据修改。
- 前端 `frontend/tests/f08Table1Panel.test.tsx` 验人工确认、旧响应丢弃、HTML/TSV/可见表同源与复制转义；`frontend/tests/f37CodebookCompare.test.tsx` 验共享入口 Table 1/C26/Compare 切换。C26 原测试继续运行。

## 本地运行记录

- 独立 Python 3.11 环境固定 SciPy 1.15.3、NumPy 2.2.6；`backend/requirements.txt` 新增 SciPy 固定版本。首次复用系统包的 venv 继承 NumPy 1.26，现有远端试验安全回归使用 `np._core` 而失败 2 项；改用 NumPy 2.2.6 后这 2 项通过，无产品代码修改。
- 后端全套 `/tmp/icde-f08-r1-venv/bin/python -m pytest -q`：398 passed；最终规范摘要及负例不变性补强后，F08 黑盒 9、白盒 3、C26 回归 13 项定向复跑共 25 passed。
- 前端全套 `npm test`：88 node tests + 85 Vitest tests passed；`npm run lint`、`npm run build` 通过。构建仅有仓库现有的大 bundle 警告。
- 精确推送 HEAD 的 GitHub 前后端 CI 状态见 Draft PR Checks；此页为本地 SYN 验收证据。
