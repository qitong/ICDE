# T147 — Vibe Data literature virtual cohort Slice 1 PRD

## Objective and boundary

Provide one executable, entirely synthetic and offline path: signed self-authored pseudo-literature → verified modeled metric and locked generation contract → deterministic two-arm virtual IPD → independent back calculation → frozen SHA-256 Replay Bundle → exact replay. The only source is `SYN-PSEUDO-LIT-001`; it is not a published paper. No PHI, real patient record, real publication retrieval, LLM sampling, external service, API integration, existing ICDE file edit, frontend change, merge, or deployment is in scope.

## Inputs and contract

- Two arms of `N=150`, synthetic KM points, Number-at-Risk, declared event totals and medians, age mean/SD, two binary proportions, and explicit independence assumptions.
- `SYNTHETIC_FIXTURE=true`, `zero_phi_attestation=true`, source identity, and `fixture_content_sha256` over canonical JSON without the seal.
- Immutable semantic snapshot digest, entity `entity.rws.subject_episode@1.0.0` with `subject_id × index_date`, verified modeled `metric.rws.syn_os_survival@1.0.0`, and a draft rejection example.
- Locked generation contract with fixed integer seed, `confirmatory`, `INTERNAL_SIMULATION_ONLY`, synthetic enforcement, zero LLM sampling, dependence assumption, mandatory watermarks, and explicit `semantic_snapshot_sha256` / `fixture_content_sha256` bindings.

## Outputs and gates

The CLI produces `syn_ipd.csv`, `.vd_dataset_manifest.json`, `backcalc_receipt.json`, three frozen input JSON files, `bundle_manifest.json`, and a detached `bundle_manifest.sha256`. Creation is all-or-nothing and refuses existing or symlinked output paths. The back calculator independently reads the CSV, rejects invalid event/time/covariate values or duplicate IDs, then recomputes sample size, event totals, Number-at-Risk, KM at every declared point, first median crossing, baseline means/SDs, categorical frequencies/proportions, and pairwise covariate and outcome correlations. Any excess is a structured `HALT`; no passing bundle is written. Replay checks regular in-bundle paths without symlinks and all raw byte hashes before synthetic boundary validation and re-execution. The successful verdict is `REPLAY_EXACT`.

## Proposed acceptance thresholds

`BC-01a`: `N` and each Number-at-Risk exact; `BC-01b`: event difference ≤ `max(2, ceil(0.02 E))`; `BC-02a`: survival absolute difference ≤ `0.02`; `BC-02b`: median difference ≤ `max(0.03 M, 0.5 months)`; `BC-04a`: mean difference ≤ `max(0.02|μ|, 0.05σ)` and SD relative difference ≤ 5%; `BC-04c`: binary frequency sum exactly `N` and proportion difference ≤ `0.015`; `BC-05a`: pairwise covariate sample `|Pearson r| <= 0.15`; `BC-05b`: each covariate versus survival time and event indicator sample `|Pearson r| <= 0.15`. **拟议设计门槛，非临床效力声称** (proposed design thresholds, not a clinical efficacy claim). These correlation rules are the declared Slice 1 simplification of the fuller VD-MVP-03 specification.

## Acceptance

AC-01 complete positive generation and exact offline replay; AC-02 absent and draft metric halt; AC-03 missing/false synthetic flag and signature tampering halt; AC-04 survival and Table 1 back calculation excess halt; AC-05 single byte tampering of frozen input, output, and bundle manifest halts before recomputation. CI must run existing backend and frontend jobs on one HEAD, with no existing file modified and no upload artifact.
