# ICDE-C28 Define-XML 合成数据验收记录（`SYN-DEFXML-01/02/03`）

关联 Issue：`Refs #56` · 仅使用 100% 程序化构造的 `SYN-*` 合成数据与合成 `define.xml` 夹具，零真实患者数据。

## 复现命令

```sh
# 后端 C28 专项 + 固定表数只读回归 + 全量 pytest
cd backend && pytest tests/test_c28_define_xml.py tests/test_c25_readiness_readonly.py -v
cd backend && pytest

# 前端 C28 专项 + 全量 Node/Vitest + ESLint + TypeScript/Vite 构建
cd frontend && npx vitest run tests/c28DefineXmlPanel.test.tsx
cd frontend && npm run lint && npm test && npm run build
```

## 验收用例矩阵

| 用例编号 | 覆盖场景 | 预期与核验要点 |
| --- | --- | --- |
| `SYN-DEFXML-01` | Define-XML v2.1 & v2.0 正常对齐、`def:Origin` 渲染、多域匹配/切换、勾选回填 `#17` 与下游 `codebook_revision` 一致性 | 1) v2.1 与 v2.0 只读 `/inspect` 准确识别版本、匹配变量、`dataset_only`（`EXTRA_COL`）、`define_only`（`RACE`）、`def:Origin` 徽标（`Derived`、`Collected (Investigator)`、`Assigned (Sponsor)`、`CRF`、`eDT`）与 `CodeList`/`EnumeratedItem`；SQLite 18 表快照完全不变。<br>2) 仅勾选 `["AGE", "SEX"]` 执行 `/apply` 后，`#17` 字典写入标签、`value_labels` 与 Origin 说明，未勾选的 `ARM` 保持不变。<br>3) `apply` 返回新 `codebook_revision` 与下游 F08 `Table1ResultV1.source.codebook_revision` 精确一致。<br>4) RAW `.xpt` 文件权限 `0o444` 与 SHA-256 严格不变。 |
| `SYN-DEFXML-02` | 码表外值 Q2 零原值回显 + `#17` 声明缺失码排除 + 既有人工纠偏保护 | 1) 实表含 2 条码表外秘密字符串与 1 条 `#17` 显式缺失码 `UNK`；`/inspect` 返回 `unmapped_code_count=2`、`checked_non_missing_count=3`，响应全文零回显任何原始未定义值。<br>2) 已有人工 `label`/`description` 的 `AGE` 标记 `has_manual_override=true`；默认 `preserve_manual_overrides=true` 执行 `/apply` 保护 `AGE` 不被覆盖，仅回填 `SEX` 并保留 `SEX` 既有 `missing_codes`。<br>3) 显式传 `preserve_manual_overrides=false` 才允许更新勾选列标签。 |
| `SYN-DEFXML-03` | Fail-closed 安全与边界拒绝 | 1) XXE（UTF-8 `<!DOCTYPE`/`<!ENTITY`、`SYSTEM`、`PUBLIC`、UTF-16 BOM 绕过、自定义实体 `&lol;`）均返回 `400 XML_ENTITY_FORBIDDEN`。<br>2) 损坏 XML、空文件、可执行双扩展（`evil.py.xml`）、二进制魔数（`MZ`）返回 `400`；非 Define-XML ODM / 通用 XML、混合 v2.0+v2.1 命名空间、不匹配版本号、`>10 MB` 超大文件返回 `422`（超 10 MB+256 KB 封套在读取前返回 `413`）。<br>3) 跨项目 `project_id` 返回 `404`，缺失 `project_id` 返回 `422`，空选列或包含 `define_only` 列的 `/apply` 原子回滚返回 `422`。<br>4) 所有失败用例后 SQLite 18 表快照、上传目录（零新增残留）与 RAW `0o444`/`0o555`/SHA-256 完全不变。 |
| `R1-P1-1..4` & `R1-P2-1..2` | Codex 独立复核（`b5480f81...`）全部 4 项 P1 与 2 项 P2 闭环回归 | 1) **P1-1（Q2 零原值泄露）**：在 `SEX` 含 `SYN_UNMAPPED_SECRET_A` 且预先存在 `#17` overlay 键的情况下，`POST /inspect`（仅留规范声明键交集）与 `POST /apply`（不再嵌入含频数原值的 `variables`）全响应体零回显任何原始值。<br>2) **P1-2（`UPLOAD_DIR` 与 RAW 模式强校验）**：`../` 路径穿越、外部符号链接、篡改 RAW 文件 `0o644` 与目录 `0o755` 在 `/inspect` 与 `/apply` 均 fail-closed 返回 `422 DATASET_PATH_OR_PERMISSION_VIOLATION`。<br>3) **P1-3（纯内存零落盘 multipart）**：2 MB 合法合成 Define-XML 上传全程零 `SpooledTemporaryFile` 落盘；>10 MB+256 KB 封套预检返回 `413`。<br>4) **P1-4（5000 位 `OrderNumber` 防 500）**：返回受控 `422 INVALID_DEFINE_XML_ORDER_NUMBER`，零未捕获 `ValueError`。<br>5) **P2-1（未使用 `xmlns:def` 与空组拒绝）**：仅声明未使用 `xmlns:def` 的普通 ODM 返 `422 NOT_DEFINE_XML`，无有效 `ItemRef`/`ItemDef` 的空 `ItemGroupDef` 返 `422 NO_DEFINED_VARIABLES_IN_DEFINE_XML`。<br>6) **P2-2（溯源区分既往回填与手工纠偏）**：新版 Define-XML 默认可更新既往 Define-XML 回填字段，而研究者后续手工修改字段仍严格受默认 `preserve_manual_overrides=true` 保护。 |
| Frontend `c28DefineXmlPanel.test.tsx` | 前端上传体检、指定列勾选回填与切项目防竞态 | 1) 上传 `SYN_DEFINE_V21.xml` 渲染版本徽标、Origin 徽标、未定义值计数与人工纠偏提示。<br>2) 仅对勾选列 `['SEX']` 调用 `applyDefineXml(..., preserveManualOverrides: true)` 并触发 `#17` 刷新回调（响应不嵌入 `variables`）。<br>3) 请求在途切换 `projectId`/`datasetId`/`fileId` 时 `AbortSignal.aborted === true` 且晚到的旧响应被完全丢弃。 |
