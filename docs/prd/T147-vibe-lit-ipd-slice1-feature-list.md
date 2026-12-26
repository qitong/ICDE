# T147 Slice 1 feature list

| Feature | Slice 1 behavior | Gate / test |
| --- | --- | --- |
| Signed pseudo-literature | Self-authored `SYN-PSEUDO-LIT-001`, two arms, zero PHI attestation, canonical content SHA-256 | AC-03 |
| Semantic and contract lock | Modeled verified metric only, fixed seed, synthetic-only locked contract | AC-02 |
| Deterministic inverse KM | Solve integer interval events/censors from survival and Number-at-Risk; serialize synthetic CSV | AC-01 |
| Baseline sampling | Fixed NumPy RNG, exact category counts, sample age mean/SD, bounded sample correlations | AC-01, AC-04 |
| Independent back calculator | Re-read CSV; KM product limit, median, events, Table 1, correlation checks | AC-01, AC-04 |
| Atomic frozen bundle | Input/output byte hashes, manifest seal, detached manifest byte hash; never overwrite | AC-01, AC-05 |
| Offline replay | Hash first, verify boundaries, regenerate and compare all output bytes | AC-01, AC-05 |
| CLI and diagnostics | `generate`, `demo`, `backcalc`, `replay`; JSON output and structured stderr on HALT | AC-01–05 |

Every CLI and JSON artifact is synthetic and watermarked. Every numeric tolerance is a **拟议设计门槛，非临床效力声称**.
