# Feature List: 锁库分期数据集清单只读对比

- **PRD**: [docs/prd/ICDE-lock-inventory-compare-prd.md](./ICDE-lock-inventory-compare-prd.md)
- **Branch**: `qitong/icde-lock-inventory-compare` from `origin/main@4650ea23da1ca5650d8cf2772aaf5f986e3aabc5`
- **Delivery**: isolated Draft PR only. No ready-for-review conversion, no merge, no deployment.

## 1. 功能 Feature

| ID | 类别 | 研究者可见功能 | 实现 | 状态 | 验收 |
|---|---|---|---|---|---|
| INV-1 | `[功能 Feature]` | 在同一项目、同一已编目研究中选择基准分期和目标分期，按精确文件名查看两期均有、仅基准有、仅目标有、待核对，并分别跳转到对应数据集详情。 | `frontend/src/utils/lockInventoryCompare.ts`<br>`frontend/src/components/modals/LockInventoryCompareModal.tsx`<br>`frontend/src/components/sidebar/FileTree.tsx` | 已实现 | `frontend/src/utils/__tests__/lockInventoryCompare.test.ts`<br>`frontend/tests/fLockInventoryCompare.test.tsx`<br>`SYN-INVENTORY-01` |
| INV-2 | `[功能 Feature]` | 交换基准与目标；按类别筛选；同名重复全部进入待核对；`ADVS.csv` 与 `advs.csv` 不配对；相同分期被明确拒绝。 | `frontend/src/utils/lockInventoryCompare.ts`<br>`frontend/src/components/modals/LockInventoryCompareModal.tsx` | 已实现 | `frontend/src/utils/__tests__/lockInventoryCompare.test.ts`<br>`frontend/tests/fLockInventoryCompare.test.tsx`<br>`SYN-INVENTORY-02` |
| INV-3 | `[功能 Feature]` | 说明未编目、其他项目和未归属记录被排除；空分期与读取失败分开提示；重试可恢复；切换范围或关闭重开后忽略迟到响应。 | `frontend/src/utils/lockInventoryCompare.ts`<br>`frontend/src/components/modals/LockInventoryCompareModal.tsx` | 已实现 | `frontend/tests/fLockInventoryCompare.test.tsx`<br>`SYN-INVENTORY-03` |

## 2. 工程与只读不变量

| ID | 类别 | 行为 | 实现 | 状态 | 验收 |
|---|---|---|---|---|---|
| INV-4 | `[只读边界]` | 既有项目范围列表和目录树读取返回 `.xpt` / `.parquet` / `.csv` 文件名元数据。跨项目与 `project_id IS NULL` 不混入当前研究。读取前后 RAW SHA-256、`0o444` / `0o555`、编目、变量字典和血缘快照不变。 | 既有 `GET /api/datasets` 与 `GET /api/projects/{id}/tree`；无新写接口 | 已实现 | `backend/tests/test_syn_lock_inventory_readonly.py` |
| INV-5 | `[异步边界]` | `(projectId, studyName, baselineVersion, targetVersion)` 单调票据加 `AbortController`，旧响应不能覆盖当前对比。 | `LockInventoryRequestGuard` | 已实现 | `frontend/src/utils/__tests__/lockInventoryCompare.test.ts`<br>`frontend/tests/fLockInventoryCompare.test.tsx` |
