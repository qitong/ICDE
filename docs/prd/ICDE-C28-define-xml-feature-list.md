# PIS-C28 Feature List (Refs #56)

| 编号 | 功能项 | 验收状态 |
| --- | --- | --- |
| C28-1 | Fail-closed 安全 XML 解析（复用 `#15` 防线：阻断 `<!DOCTYPE`/`<!ENTITY`/DTD `SYSTEM`/`PUBLIC`/自定义实体、UTF-16 BOM 绕过、>10 MB、可执行双扩展与节点炸弹） | 已实现 |
| C28-2 | 兼容 CDISC Define-XML v2.1（`def/v2.1`）与 v2.0（`def/v2.0`）双版本命名空间及 `def:DefineVersion` 校验 | 已实现 |
| C28-3 | `POST /api/datasets/{dataset_id}/define-xml/inspect` 只读对齐体检（`ItemGroupDef`/`ItemRef`/`ItemDef`/`CodeList`/`def:Origin`、多域自动匹配与切换） | 已实现 |
| C28-4 | 严格遵循 `#17` Q2 零原值回显的受控码表未定义值计数 `unmapped_code_count`（自动排除标准空值与 `#17` 显式 `missing_codes`） | 已实现 |
| C28-5 | `POST /api/datasets/{dataset_id}/define-xml/apply` 显式勾选列无损回填 `#17` 字典，默认 `preserve_manual_overrides=true` 保护既有人工纠偏并同步更新 `codebook_revision` | 已实现 |
| C28-6 | 前端 `DefineXmlPanel.tsx`、`defineXmlApi.ts` 与 `VariablesCodebookView.tsx` 集成（含 `AbortController` 切项目防竞态，不影响 F08/F09/F10/C26/Compare） | 已实现 |
| C28-7 | 100% `SYN-*` 前后端验收测试（`SYN-DEFXML-01/02/03`）、仓内 PRD/验收/HTML 接口说明文档与同 HEAD CI 双绿 Draft PR | 验收中 |

交付停在待审 Draft PR（`Refs #56`）；严禁取消 Draft、合并或部署。
