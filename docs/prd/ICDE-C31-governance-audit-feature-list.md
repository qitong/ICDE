# PIS-C31 feature list · Refs #59

| Capability | Delivered behavior | Boundary |
| --- | --- | --- |
| Project audit chain | Append-only events for RAW lock, codebook change, cohort adjudication/confirmation, re-derive, Table 1 report creation, report verification/export | Closed metadata; no per-event update/delete API |
| Timeline | Project-scoped pagination and enum/asset filters | Read-only, latest-first page |
| Verify | Recompute whole ordered chain, return validity, checked count, first broken event UUID | Empty chain is valid |
| Export | JSON with events, verification summary, and disclaimer | Strict event field allowlist plus `SecretScrubber` check |
| Disclosure scan | Explicit `enabled: true`, configurable `2 ≤ k ≤ 100`, scans `0 < count < k` | Returns positions/count only; no workflow gate |
| Project deletion | Transactional 100% audit-row removal | Existing three-phase deletion coordinator |

The application-layer hash chain is not a regulator-certified 21 CFR Part 11 electronic signature or a guarantee of actual patient anonymization.
