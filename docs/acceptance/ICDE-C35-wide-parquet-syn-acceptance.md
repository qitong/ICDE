# PIS-C35 SYN acceptance · qitong/ICDE#72

Run on 2026-12-31 in the isolated C35 worktree. Only generated `SYN-*` data was used.

| Case | Fixed input and oracle | Result |
| --- | --- | --- |
| SYN-PERF-POS-01 | Seed 3501, 20,000 rows × 200 integer columns, four 5,000-row groups; offset 4,990, limit 50, five exact columns | 50 projected row dictionaries equal the corresponding full rows; file-order, deduplication, full 200-column metadata pass. Actual loaded Arrow row-group bytes: 8,250,000 full → 206,250 projected (97.5% reduction; required ≥90%). |
| SYN-PERF-POS-01 value and timing | Null/date/timestamp/decimal/NaN/Infinity/bool SYN values; API `Server-Timing` | Expected serialization passes; timing has only `scope`, `read`, `total` numeric durations, no source path, file or column name. One local run recorded 20.742 ms projected and 58.356 ms full; these absolute times are informational only. |
| SYN-PERF-POS-02 | 500 rows × 200 columns in the rendered preview | Initial and scrolled viewport contain ≤800 `<td>` elements; scrolled row 301 / column `SYN_C080` and UTF-8 label search resolve to the correct synthetic cells. Metadata-only entry requests only the first column window. Zero-size jsdom viewport uses fallback dimensions. |
| SYN-PERF-NEG-01 | Unknown exact column, 501 requested columns, empty exact list, `file_id=../secret`, saturated read slots | Invalid projections and spoofed path token return 422; saturation returns 503 `PREVIEW_BUSY` with `Retry-After: 1`. |
| SYN-PERF-NEG-02 | Callback disconnects before second intersecting row group; foreign project; CSV and RAW checks | `PreviewCancelled` fires at row-group boundary, closes the Parquet handle, preserves SHA; foreign project 404; legacy CSV rows and bytes unchanged; uploaded RAW SHA and `0o444` unchanged. |

The existing pagination, scope and request-race suites are included in the full local test run. Same-HEAD CI status is recorded in the Draft PR, not inferred from legacy commit statuses.

## Independent-review remediation

| Finding | Disposition |
| --- | --- |
| F-01 | Clamp both viewport starts to valid windows; reset vertical scroll on page/size changes and both axes on file switch. SYN UI tests exercise 500→50 rows, short tail, and 200→10 columns. |
| F-02 | Use a dedicated four-thread pool. Slot ownership moves to the worker only after successful submission; failed submission releases immediately, and request cancellation leaves the worker running to its cooperative checkpoint and `finally` release. |
| F-03 | Initial 503 and other fetch errors leave the loading state, show failure text and expose Retry; the same button retries a failed scrolled column window. |
| F-04 | SYN tests now use four simultaneous held readers, a fifth 503 and recovery, route-level disconnect→499 and outer request cancellation, exact `ParquetFile.close()` and slot release, actual UI horizontal refetch, plus both preview URLs and CSV negative parameters. |
| F-05 | Error payload uses captured scalar identifiers; metadata fallback uses a set for membership and classifies Arrow boolean as categorical. The private legacy dataframe reader remains for compatibility; public Parquet preview uses the projected Arrow path. |
| F-06 | Post-upload Parquet column lookup now requests metadata only. The timing header remains a server response header; the approved C35 contract does not require a browser badge or cross-origin JavaScript access. |
| F-07 | Arrow serialization preserves the old pandas wire type for nullable integers and numeric-only mixed float rows, with a direct old-path oracle regression. |
| F-08 | `metadata_only=true` on CSV/other non-Parquet formats now returns 422; ordinary non-Parquet preview requests retain their previous rows and RAW behavior. |
