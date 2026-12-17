# Feature List: `PIS-F07` (`qitong/ICDE#7`)

- **PRD**: [docs/prd/ICDE-7-event-timeline-prd.md](./ICDE-7-event-timeline-prd.md)
- **Baseline**: `origin/main@77ab91b6934a1fff89e04302b0123cc0e8f07e6d`
- **Boundary**: read-only structured match. No merge, deployment, write-back, free-text recall, embeddings, Table 1, or survival analysis.

| ID | What the researcher sees | Verification |
|---|---|---|
| F07-1 | Cohort workspace adds 事件时序 beside 纳排. The form asks for two tables in the current project, one join column, structured event and date columns, and a locked “strictly after” condition. Changing the table, file, key, date, event label, or project clears the previous preview immediately. | `frontend/src/components/workspace/Canvas.tsx`, `frontend/src/components/timeline/CohortWorkspace.tsx`, `frontend/src/components/timeline/EventTimelineView.tsx`, `frontend/tests/f07EventTimelineRace.test.tsx` |
| F07-2 | Hit pairs show the subject, both raw dates, the event label, and the source file plus row. Earlier and same-day exact events stay off that list and remain visible on the subject timeline. | `SYN-TIME-01` in `backend/tests/test_f07_event_timeline.py`; `frontend/tests/f07EventTimeline.test.tsx` |
| F07-3 | `2025-03` versus `2025-04-02` hits, versus `2025-02-28` misses, and versus `2025-03-15` or `2025-03-31` stays manual. Missing dates, illegal dates, blank event keys, and unmatched events each have their own list. Duplicate or blank baseline keys and cross-project tables fail before a result is shown. | `SYN-TIME-02` in `backend/tests/test_f07_event_timeline.py` |
| F07-4 | The same synthetic project still reads the variable dictionary and runs single-table cohort preview. Partial dates remain pending there. Free-text event labels are rejected. Raw file mode and hash do not change, and no cohort draft is written. | `test_joint_dictionary_cohort_and_structured_timeline` |
