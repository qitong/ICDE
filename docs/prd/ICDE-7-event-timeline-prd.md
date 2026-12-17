# PRD: `PIS-F07` (`qitong/ICDE#7`) — 只读跨表结构化事件时序与受试者时间轴

- **Tracking Issue**: [`qitong/ICDE#7`](https://github.com/qitong/ICDE/issues/7)
- **Baseline**: `origin/main@77ab91b6934a1fff89e04302b0123cc0e8f07e6d`
- **Authorization**: Item 422 reply `e4957` approves a read-only structured first version through a review-ready Draft PR. No merge and no deployment.
- **Open drafts checked before implementation**:
  - PR #36 `ae08fc5b016f7b9013707f88a2d4ca7635b6573e` owns `types/index.ts`, `AppContext.tsx`, `api.ts`, `database.py`, and `datasets.py`.
  - PR #37 `f6f75ed9e58b1fc353af4a239fcc4713021f47d0` owns `VariablesCodebookView.tsx`.
  - This slice does not edit those files. The visible entry stays on the existing Cohort tab in `TabBar` / `Canvas`.

## Locked behavior

Researchers pick one baseline table and one event table in the same project, one join column, one structured event column, and one structured date column on each table. The only relation is “event date strictly after baseline date”.

Exact dates compare directly. A same-day or earlier exact date is not a hit. An incomplete year-month uses that month’s first and last day, and a year uses that year’s first and last day. The stored literal is not rewritten. The event hits only when the baseline’s latest possible day is before the event’s earliest possible day. The reverse strict separation is a miss. Overlap, or equal endpoints when either date is incomplete, is manual. Completely missing dates and illegal dates are separate branches and are never compared.

The baseline join key must be unique and non-empty. Event rows may repeat a key. An event key that matches nobody is listed as unlinked. A blank event key is listed on its own. A duplicate or blank baseline key rejects the preview. A dataset outside the selected project is rejected. A free-text column cannot produce a hit; the response tells the researcher to add a structured column.

The preview reads local structured fields only. It does not write rows or files, embed text, call an external model, build Table 1, run survival analysis, or extend a report. Single-table cohort rules are unchanged: a partial date in an inclusion step still waits for manual adjudication.

## Entry

Open the Cohort tab, then choose 事件时序. 纳排 remains the existing CONSORT workspace.
