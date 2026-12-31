# PIS-C35 · Wide Parquet preview

Status: implementation for review on an isolated Draft PR. Refs qitong/ICDE#72.

## Problem and outcome

The existing preview reads every Parquet column in each intersecting row group and renders every cell in a page. For a wide 500-row page this wastes Arrow memory and creates a large DOM. The preview should retain complete column metadata while reading and rendering the current row and column viewport.

## Contract

- Existing preview URLs, pagination, `column_filter`, project scope, CSV/Excel/SAS/XPT and RAW download behavior remain compatible.
- Optional repeated `projected_columns` query parameters name exact columns. Duplicates are removed; output follows file order. A supplied empty/unknown selection or more than 500 names is 422. When combined with `column_filter`, rows and `columns` contain their intersection; `all_columns`, `column_labels` and `total_columns` describe the full file.
- Parquet reads pass selected names to `ParquetFile.read_row_group(columns=...)` and serialize Arrow records without pandas `iterrows()`.
- At most four preview readers run at once. Excess requests receive `503 PREVIEW_BUSY` and `Retry-After: 1`. Database queries and path confinement happen before dispatching a read-only worker. Disconnects request cancellation at row-group boundaries; an active synchronous row-group read finishes before cancellation.
- `Server-Timing` reports only bounded phase durations (`scope`, `read`, `total`), with no names, paths, labels or values.
- The UI keeps the existing abort and project epoch guard, debounces column search, fetches the current Parquet column window, and renders only a bounded two-dimensional viewport. Zero-sized viewports use a small fallback window.

## Acceptance

Use fixed-seed SYN 20,000×200 / four-row-group Parquet. Check 50 projected rows against full rows, full metadata, at least 90% reduction in Arrow loaded bytes, invalid request rejection, cancellation and 503 behavior, and a 500×200 page with no more than 800 `<td>` elements. Record wall time for context only. No real data, merge or deployment is included.
