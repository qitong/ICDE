# PIS-C35 feature list · Refs qitong/ICDE#72

| Feature | Delivered behavior | Check |
| --- | --- | --- |
| Exact Parquet projection | Optional exact column list, file-order intersection with existing search | SYN-PERF-POS-01, NEG-01 |
| Complete metadata | `all_columns` and `total_columns` retain full schema | SYN-PERF-POS-01 |
| Arrow serialization | Window rows use Arrow records and existing value conversion | SYN-PERF-POS-01 |
| Two-dimensional viewport | Debounced search, projected column fetch, clamped row/column DOM, scroll reset and Retry | SYN-PERF-POS-02 |
| Bounded readers | Dedicated four-worker pool, busy response, cooperative row-group cancellation and slot release | SYN-PERF-NEG-01/02 |
| Timing | Phase durations only, without sensitive fields | SYN-PERF-POS-01 |
| Compatibility | Legacy preview requests, CSV and RAW bytes unchanged | SYN-PERF-NEG-02 |
