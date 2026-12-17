# ICDE Codebook Compare Feature List

1. **Variables 页面比对入口 (Variables Page Compare Entry)**
   - UI 按钮 "Compare..."。
   - 对比数据集选择弹窗，限制为同项目 (Same Project)。

2. **前端比对引擎 (Frontend Diff Engine)**
   - 精确列名匹配 (Exact Case-Sensitive Column Matching)。
   - 字段级比对：标签、有效类型、单位、角色、值标签集、缺失码集。
   - 集合比对忽略顺序 (Order-agnostic comparison for Value Labels and Missing Codes)。
   - 识别状态：Added, Removed, Modified, Identical。

3. **差异化视图展示 (Diff View Presentation)**
   - 顶部分类筛选：All, Added, Removed, Modified, Identical。
   - 表格/列表渲染：对于 Modified 字段，直观显示 Old -> New (Base -> Current)。
   - 无缝退出比对模式 (Exit compare mode)。

4. **异常与安全性处理 (Error & Security Handling)**
   - 竞态条件阻断 (Race condition prevention during rapid switching)。
   - 跨项目数据隔离 (Cross-project datasets are filtered out/rejected)。
