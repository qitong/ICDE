# T147 Slice 1 synthetic acceptance

Run from repository root with Python 3.11 and the unchanged `backend/requirements.txt` dependencies installed:

```sh
python3 -m pytest -q backend/tests/test_t147_vibe_lit_ipd_slice1.py
python3 -m backend.app.experimental.vibe_lit_ipd demo --output /tmp/t147-syn-demo-new
python3 -m backend.app.experimental.vibe_lit_ipd replay --bundle /tmp/t147-syn-demo-new
```

The demo must report `SYNTHETIC_FIXTURE=true`, both watermarks, `rows=300`, `backcalc_passed=true`, and `replay=REPLAY_EXACT`. The receipt must have `passed=true`, all checks passing, and `tolerance_status=PROPOSED_DESIGN_THRESHOLD_NOT_CLINICAL_EFFICACY_CLAIM`. The threshold label means **拟议设计门槛，非临床效力声称**.

| Case | Expected result |
| --- | --- |
| AC-01 | All six frozen input/output files hashed; manifest sealed; exact offline replay exits 0. |
| AC-02 | Unknown and learned draft metric each return `SEM_UNREGISTERED_METRIC`, `HALT`, nonzero, no output bundle. |
| AC-03 | Missing/false synthetic flag and changed signed fixture each return `CTR_SYNTHETIC_BOUNDARY_VIOLATION`, no output bundle. |
| AC-04 | CSV survival timing perturbation returns `LIT_BACKCALC_SURVIVAL_EXCEEDED`; age shift returns `LIT_BACKCALC_TABLE1_EXCEEDED`. Both include precise expected/actual/tolerance and no passing receipt. |
| AC-05 | Single byte changes to all six frozen files, the manifest, or the detached seal (including its final LF byte) return `HASH_TAMPERED` before replay calculations. |

Additional regressions cover symlink files/directories/root and output paths, missing frozen files, illegal row domains and duplicate IDs, `BC-05a`/`BC-05b` false correlations, contract digest bindings, zero-output failure, and resealed but nonidentical CSV replay. All acceptance outputs go to pytest `tmp_path`; demo should use a disposable temp path. Tests check upload cleanliness and, where `origin/main` is available, that diff paths are only new T147 files. This is a synthetic engineering demonstration, not clinical validation or a claim of statistical reconstruction accuracy for real literature.
