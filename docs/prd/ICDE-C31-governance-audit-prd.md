# PIS-C31 · Project governance audit trail

Status: implemented on the `qitong/icde-c31-audit-trail` Draft PR. Refs #59.

## Problem and outcome

The project needs a reviewable history of RAW lock, codebook correction, cohort adjudication and confirmation, re-derivation, Table 1 confirmation, and report verification/export. A PI or quality reviewer can inspect a project timeline, filter by event type or asset UUID, verify the complete chain, and export a closed-metadata JSON summary. An optional project-scoped small-frequency scan warns on `0 < count < k` without changing existing analysis or the C26/F08 `n=1` rule.

## Scope and boundaries

- Each event contains only canonical UUIDs, a closed event enum, an asset SHA-256 digest, UTC timestamp, project sequence, predecessor hash, and event hash. No notes, raw cell values, patient identifiers, or keys are stored in this table or exported.
- Append happens inside the corresponding business transaction, before its commit. SQLite serializes the project head read after a writer lock; `(project_id, sequence)` is unique. The hash is SHA-256 of sorted, compact UTF-8 JSON containing all fields except `event_hash`.
- The genesis predecessor is 64 zero hex characters. Verification walks the entire project in sequence and stops at the first mismatch or missing sequence.
- The scan is disabled by default and requires `enabled: true` on each call. It accepts bounded nested integer counts, then returns warning count and zero-based positional indexes. It does not return small-cell values or labels, mutate data, or block export/analysis.
- No API edits or deletes an individual event. Whole-project deletion clears every event in the three-phase deletion transaction.

## Honest assurance statement

The application-layer hash chain detects changes to a stored event if the attacker does not also rewrite the chain. It is not a regulator-certified 21 CFR Part 11 electronic signature or a guarantee of actual patient anonymization. A privileged database administrator can rewrite the full chain or truncate its tail; external anchoring and independent retention are outside this delivery.

## Acceptance

See [synthetic acceptance](../acceptance/ICDE-C31-governance-audit-syn-acceptance.md) and the [HTML feature and API guide](../features/PIS-C31-governance-audit.html).
