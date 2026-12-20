# PIS-C25 · 课题级 Stale DAG 重算顺序与锁库就绪度看板

## 批准与基线

- 固定候选稿 SHA-256：`e28ab87beb49d720f8a02416a2e855c38edc277820a936da28dcd7f2a1fe4aaf`；启曈于 Plannotator `msg_01MA99DZGDCKBBRGQZH0GH03KM` 批准 C23→C26 串行施工。
- 本卡从 `main@fd63e0b8421621133940c0c6aba2669aab8ffc24` 开始；#39 已合入，#40/#41 为待审 Draft PR，文件交集为零。
- 范围只含 C25；C26 和第二梯队均不实施。

## 用户目标

研究者在 Lineage / Metadata 视图可直接看到当前课题的四类锁库前治理项，并按上游至下游顺序处理已过期派生集。所有记录仅提供导航至既有单点视图；研究者在单点视图决定是否执行重算、编目或裁定。

## 功能与口径

1. **过期派生集**：从项目数据集读取 `type=DERIVED && is_stale`，从项目血缘图读取 `derived_from` 边。仅保留两端均为当前项目数据集的边，对过期子图执行 Kahn 拓扑排序；每层按名称、ID 排序。显示现有 `stale_reason`，没有原因时明确提示需核查。检测到环路则视为读取失败，不生成顺序。
2. **旧脚本修订锁**：项目血缘边的 `script_revision_number` 小于同项目脚本的 `current_revision_number` 时显示数据集、脚本及两个修订号。缺失或未知修订号不作推断。
3. **日期待裁定草案**：按项目数据集逐一读取草案摘要，只取 `status=draft`，再读取草案详情的实时 `consort.total_pending_adjudication_count`；大于零才显示。请求并发上限为四。
4. **未归类数据集**：复用 #21 的 `Uncategorized` 研究名和 `Default` 锁库分期口径；任一为默认值即列入。
5. 看板展示四类计数、明细、类别筛选、手动刷新。数据集项进入详情，旧修订项进入脚本视图，草案项进入对应数据集与文件的队列构建器并选中草案。
6. 全部读取完成且四类计数均为零时显示「全部就绪」。任一请求失败显示独立错误与重试；中途切换项目或关闭看板时取消旧请求，旧结果不可污染新项目。

## 数据与权限边界

- 只调用现有项目限定 GET：`/api/datasets`、`/api/scripts`、`/api/projects/{id}/lineage`、`/api/datasets/{id}/cohorts/drafts`、`/api/cohorts/drafts/{id}`；项目内数据再按 `project_id` 过滤，`project_id IS NULL` 不纳入。
- 看板不调用 POST/PATCH/PUT/DELETE，不修改 RAW 文件、数据单元格或 SQLite；不提供一键批量自动重算或批量改写编目。
- 不引入临床统计、P 值、SMD、安全架构或长期临床判定规则。「全部就绪」只表示上述四类治理项均为零，不代替正式临床锁库签批。

## SYN 验收

- `SYN-READINESS-01`：`SYN_RAW_v2 → SYN_CLEAN → SYN_FAS → SYN_SUB` 三跳过期链，旧修订 `r1/r2`、未裁定草案、`Uncategorized / Default`，验证顺序、计数和精确导航。
- `SYN-READINESS-02`：项目 B、未归属资产、环路、零待办、接口失败及重试、项目切换旧响应，验证零跨项目污染；实际 HTTP 只读巡检前后 17 张 SQLite 表一致，RAW `0o444` 与 SHA-256 一致。
- 跨卡联合验证：#5 Stale 状态和血缘边、#18 修订锁、#6 日期待裁定草案、#21/#39 锁库编目读取契约。

## 已知限制

- 多数据集项目需按数据集读取草案清单，再对每份未固化草案读取动态 CONSORT；手动刷新可能耗时。并发限制为四且支持取消。
- 旧脚本修订号缺失时无法可靠判定，界面不将其归入旧修订计数。
