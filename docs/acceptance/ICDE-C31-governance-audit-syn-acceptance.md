# PIS-C31 synthetic acceptance · Refs #59

All fixtures are synthetic (`SYN-*`). No real patient content or credentials are used.

| Case | Evidence |
| --- | --- |
| SYN-AUDIT-01 | Upload synthetic RAW; update codebook; confirm cohort; prepare derived codebook and create Table 1 report. Check ordered chain, JSON export, hash verification, RAW `0o444`/SHA invariance, default-off scan, and exact single `n=3` warning at `k=5`. The derived codebook correction adds one extra event to the four core milestones. |
| SYN-AUDIT-02 | Empty project verifies at zero events; export excludes a synthetic canary in project description; whole-project deletion leaves zero audit rows. |
| SYN-AUDIT-03 | Direct SQLite mutation of the second of four synthetic events yields `chain_valid=false` and that event UUID. Cross-project/missing-project access is 404; per-event PATCH/PUT/DELETE is absent; whole-project deletion removes the tampered chain. |
| SYN-AUDIT-CONCURRENT | Twelve concurrent appends from separate SQLite sessions serialize into a 12-link valid chain. |
| SYN-AUDIT-SCAN-INVALID | Free-text, negative, and boolean count leaves return 422 without echoing canary content. |

Run `cd backend && .venv311/bin/python -m pytest tests/test_c31_governance_audit.py`, then the full backend suite. Run `cd frontend && npm test && npm run lint && npm run build`.

Application-layer hashing is not a regulator-certified 21 CFR Part 11 electronic signature or a guarantee of actual patient anonymization.
