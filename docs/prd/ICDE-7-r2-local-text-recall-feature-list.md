# F07-R2 Feature List：本地事件文本候选

- PRD：[ICDE-7-r2-local-text-recall-prd.md](./ICDE-7-r2-local-text-recall-prd.md)
- 交付边界：仅 SYN、本地、只读、人工逐条确认展示；不固化 `DERIVED`，不合并、不部署。
- 字典契约：当前写接口支持 `text`；召回读取端仅兼容已有 `free_text` 标记，不增加字典写类型。

| ID | 功能与验收 | 实现及测试 |
| --- | --- | --- |
| F07-R2-1 | 显式选项目内事件表文本列和字面词；只返回同项目连接键候选，附源表、文件、行、列与原始日期。 | `backend/app/services/event_timeline.py`、`backend/app/schemas/event_timeline.py`、`backend/app/routers/event_timeline.py`；`backend/tests/test_f07_r2_text_recall.py::test_syn_event_text_01_positive_negative_and_conservation` |
| F07-R2-2 | 否定表达阻断；未确认、否定或跨项目候选不得进入文本时序；确认可逐条撤销，查询词或项目变化清空确认；确认后的展示仍有基线与事件两侧来源。 | `frontend/src/components/timeline/EventTimelineView.tsx`、`TextRecallResults.tsx`、`frontend/tests/f07TextRecall.test.tsx`、`frontend/tests/f07EventTimelineRace.test.tsx` |
| F07-R2-3 | 日期沿用结构化判断，部分日期仍待人工评估；文本确认不能将其升格为日期命中。 | `backend/tests/test_f07_r2_text_recall.py`、既有 `test_f07_event_timeline.py` |
| F07-R2-4 | 跨项目、非文本列、空词、非 SYN 数据失败关闭；RAW 字节及模式、SQLite 字节、上传目录文件不变；结构化时序与跨卡回归通过。 | `backend/tests/test_f07_r2_text_recall.py`、既有 `test_f07_event_timeline.py`、`frontend/tests/f07EventTimeline*.test.tsx` |
| F07-R2-5 | 恰好 200 条候选不标截断；实际发现第 201 条才标截断，响应只展示前 200 条；非 SYN 表名及两侧连接键均拒绝。 | `backend/tests/test_f07_r2_text_recall.py::test_text_candidate_limit_reports_only_actual_omission`、`::test_syn_event_text_02_scope_type_and_syn_guards` |
