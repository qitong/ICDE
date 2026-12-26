# PIS-C28 Feature List (Refs #56)

| 编号 | 功能项 | 验收状态 |
| --- | --- | --- |
| C28-1 | Fail-closed 安全 XML 解析与零落盘上传（复用 `#15` 防线：纯内存流式 multipart 零 `SpooledTemporaryFile` 落盘、`Content-Length` 413 预检、阻断 `<!DOCTYPE`/`<!ENTITY`/DTD `SYSTEM`/`PUBLIC`/自定义实体、UTF-16 BOM、>10 MB、可执行双扩展、节点炸弹与超长 `OrderNumber` 422 拦截） | 已实现 |
| C28-2 | 兼容 CDISC Define-XML v2.1（`def/v2.1`）与 v2.0（`def/v2.0`）双版本命名空间、实际 Define 元数据校验（拒绝未使用 `xmlns:def` 的普通 ODM 及空 `ItemGroupDef`）与 `def:DefineVersion` 校验 | 已实现 |
| C28-3 | `POST /api/datasets/{dataset_id}/define-xml/inspect` 只读对齐体检（`UPLOAD_DIR` 逐级 `lstat` 边界校验 + RAW `0o444`/`0o555` 强检、`ItemGroupDef`/`ItemRef`/`ItemDef`/`CodeList`/`def:Origin`、多域自动匹配与切换） | 已实现 |
| C28-4 | 严格遵循 `#17` Q2 零原值回显的受控码表未定义值计数 `unmapped_code_count`（`inspect` `current_value_labels` 仅留规范声明键交集、`apply` 仅返摘要零原值，自动排除标准空值与 `#17` 显式 `missing_codes`） | 已实现 |
| C28-5 | `POST /api/datasets/{dataset_id}/define-xml/apply` 显式勾选列无损回填 `#17` 字典，区分既往 Define-XML 回填与研究者人工纠偏（默认 `preserve_manual_overrides=true` 严格保护手工改写并支持新版规范更新既往回填字段），同步更新 `codebook_revision` | 已实现 |
| C28-6 | 前端 `DefineXmlPanel.tsx`、`defineXmlApi.ts` 与 `VariablesCodebookView.tsx` 集成（`apply` 后走既有 `#17` 刷新流、明确人工纠偏覆写提示、`AbortController` 切项目防竞态，不影响 F08/F09/F10/C26/Compare） | 已实现 |
| C28-7 | 100% `SYN-*` 前后端验收测试（`SYN-DEFXML-01/02/03` + R1 全部 P1/P2 回归用例）、仓内 PRD/验收/HTML 接口说明文档与同 HEAD CI 双绿 Draft PR | 已实现 |

交付停在待审 Draft PR（`Refs #56`）；严禁取消 Draft、合并或部署。
