# T147 Slice 1 — synthetic pseudo-literature to virtual IPD

This isolated CLI reads only the self-authored, signed `SYN-PSEUDO-LIT-001` fixture. It contains no real paper or patient data. Every output carries `SYNTHETIC_FIXTURE=true` and `SYNTHETIC_ONLY` / `NOT_FOR_CLINICAL_DECISION` watermarks. All tolerances are **拟议设计门槛，非临床效力声称** (proposed design thresholds, not a clinical efficacy claim).

From the repository root:

```sh
python3 -m backend.app.experimental.vibe_lit_ipd demo --output /tmp/t147-syn-demo
python3 -m backend.app.experimental.vibe_lit_ipd replay --bundle /tmp/t147-syn-demo
python3 -m backend.app.experimental.vibe_lit_ipd backcalc --csv /tmp/t147-syn-demo/outputs/syn_ipd.csv
```

From `backend/`, use `python3 -m app.experimental.vibe_lit_ipd`. The output directory must be new and must not be a symlink or beneath a user-controlled symlink. `generate` writes only after synthetic, semantic, contract, and independent back calculation gates pass. The locked contract binds both the semantic snapshot digest and fixture content digest. Generation stages files in the destination parent and renames the complete bundle into place. `replay` rejects symlinks, missing files, and nonregular paths before reading bundle content, then verifies the exact detached seal bytes, internal manifest seal, and every frozen file byte hash before recomputing any statistics.

The KM inversion is a narrow, auditable Guyot-style interval reconstruction: from each signed target survival ratio and starting Number-at-Risk, solve an integer event count; use the next risk count to solve censor count; place events at declared synthetic interval event time and censoring later in that interval. This fixture is exactly realizable by those integer counts. It does not infer a unique patient history from a publication. Right-tail subjects are administratively censored. Covariates use a fixed local NumPy generator, exact binary margins, sample-standardized age, and deterministic permutation search for the declared `|Pearson r| <= 0.15` pairwise covariate and covariate-to-time/event checks (`BC-05a`/`BC-05b`). The back calculator reads only serialized CSV plus the signed summary; it validates row domains and unique subject IDs before independent statistics, never trusting generator intermediate arrays.

The snapshot contains one modeled verified survival metric and one learned draft example. Generation rejects either an absent or draft metric. There is no API registration, network client, LLM call, data upload, or change to existing ICDE code. Replay compares regenerated output bytes with frozen output bytes; environment versions are recorded for audit. Its socket guard is a process-local TCP defense, not an OS network sandbox. This Slice 1 does not implement full VD-MVP-01–05 schemas, real literature digitization, effect estimates, or clinical method validation.
