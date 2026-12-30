"""S2-AC-01..06: wholly synthetic, offline Slice 2 acceptance gates."""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.experimental.vibe_lit_ipd.common import GateError, canonical_json, content_hash, json_file_bytes, sha256_bytes
from app.experimental.vibe_lit_ipd.contracts import DEFAULT_DATA_CUTOFF_DATE, ForkLedger, _schema_check, check_report, pre_audit, strict_object, temporal_audit, validate_schema, validate_semantics
from app.experimental.vibe_lit_ipd.redteam import EXPECTED, run
from app.experimental.vibe_lit_ipd.slice2 import FIXTURE_002, FIXTURE_003, _matrix_gate, backcalc_002, backcalc_003, build_outputs, generate, load_fixture, read_input_bytes, replay

ROOT = Path(__file__).parents[2]
BACKEND = ROOT / "backend"


def cli(*args: object) -> tuple[subprocess.CompletedProcess[str], dict]:
    result = subprocess.run([sys.executable, "-m", "app.experimental.vibe_lit_ipd", *(str(item) for item in args)], cwd=BACKEND, capture_output=True, text=True, check=False)
    payload = json.loads(result.stdout)
    assert payload["SYNTHETIC_FIXTURE"] is True
    assert payload["watermarks"] == ["SYNTHETIC_ONLY", "NOT_FOR_CLINICAL_DECISION"]
    if result.returncode:
        assert json.loads(result.stderr) == payload
        assert "Traceback" not in result.stderr
        assert all(payload["diagnostic"][key] for key in ("error_code", "field_path", "detail", "recommended_human_action"))
    return result, payload


def _reseal(bundle: Path) -> None:
    path = bundle / "bundle_manifest.json"
    manifest = json.loads(path.read_bytes())
    for name in manifest["files"]:
        manifest["files"][name] = sha256_bytes((bundle / name).read_bytes())
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    data = json_file_bytes(manifest)
    path.write_bytes(data)
    (bundle / "bundle_manifest.sha256").write_bytes((sha256_bytes(data) + "\n").encode())


def _mutated_fixture(tmp_path: Path, fixture_path: Path, mutate) -> Path:
    fixture = json.loads(fixture_path.read_bytes())
    mutate(fixture)
    fixture["fixture_content_sha256"] = content_hash(fixture, "fixture_content_sha256")
    target = tmp_path / "mutated_fixture.json"
    target.write_bytes(json_file_bytes(fixture))
    return target


def _registry() -> dict:
    return {"schema_version": "vd.semantic/0.1", "metrics": [
        {"metric_id": "metric.rws.survival@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
        {"metric_id": "metric.rws.draft@0.1.0", "status": "draft", "knowledge_origin": "learned"},
        {"metric_id": "metric.biz.revenue@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
        {"metric_id": "metric.biz.old@0.9.0", "status": "deprecated", "knowledge_origin": "modeled"},
    ], "aliases": {"有效患者": ["ITT", "PP"], "收入": ["contract_signed", "cash_received"]}, "vqrs": {"old_template": "metric.biz.old@0.9.0"}}


def _request(**kwargs) -> dict:
    return {"metric_ref": "metric.rws.survival@1.0.0", "mode": "analysis", "rigor": "confirmatory", "index_date": "2020-01-01"} | kwargs


@pytest.mark.parametrize("version", ["vd.semantic/0.1", "vd.contract/0.1", "vd.lit_ipd/0.1", "vd.replay/0.1", "vd.redteam/0.1"])
@pytest.mark.parametrize("value", [[], None, "scalar"])
def test_s2_ac02_complete_schema_rejects_nonobject(version: str, value: object) -> None:
    with pytest.raises(GateError) as caught:
        validate_schema(value, version)
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"


def test_s2_ac02_authoritative_schemas_are_closed_and_reject_unknown_fields() -> None:
    schema_dir = ROOT / "backend/app/experimental/vibe_lit_ipd/schema_specs"
    for name in ("semantic", "contract", "lit_ipd", "replay", "redteam"):
        schema = json.loads((schema_dir / f"{name}.json").read_bytes())
        assert schema["additionalProperties"] is False
    case = {"case_id": "RT-RWS-01", "category": "redteam_rws", "seed": 1, "synthetic_fixture_flag": True, "synthetic_input_construction": "synthetic", "injected_defect": "join", "expected_trigger_module": "VD-MVP-01", "expected_error_or_verdict_codes": ["SEM_UNDECLARED_NM_JOIN"], "pass_criteria": ["halt"], "fail_criteria": ["continue"]}
    assert validate_schema(case, "vd.redteam/0.1") == case
    with pytest.raises(GateError, match="unknown"):
        validate_schema({"unknown": 1, **case}, "vd.redteam/0.1")
    with pytest.raises(GateError):
        validate_schema(case | {"seed": "one"}, "vd.redteam/0.1")
    with pytest.raises(GateError):
        validate_schema({key: value for key, value in case.items() if key != "case_id"}, "vd.redteam/0.1")


@pytest.mark.parametrize("value,schema", [
    (1, {"const": True}), (0, {"const": False}), (True, {"enum": [1, 2]}), (False, {"enum": [0, 2]}),
    ({"guard": 1}, {"type": "object", "properties": {"guard": {"const": True}}, "additionalProperties": False}),
    ([True], {"type": "array", "items": {"enum": [1]}}),
])
def test_r1_p1_2_schema_bool_integer_distinction(value: object, schema: dict) -> None:
    with pytest.raises(GateError) as caught:
        _schema_check(value, schema, schema, "test")
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"
    _schema_check(1, {"enum": [1.0]}, {}, "test")
    _schema_check(True, {"const": True}, {}, "test")


@pytest.mark.parametrize("changes,code", [
    ({"metric_ref": "metric.rws.missing@1.0.0"}, "SEM_UNREGISTERED_METRIC"),
    ({"metric_ref": "metric.rws.draft@0.1.0"}, "SEM_DRAFT_BLOCKED_IN_CONFIRMATORY"),
    ({"metric_ref": "metric.biz.old@0.9.0"}, "SEM_DEPRECATED_VERSION"),
    ({"join": {"cardinality": "N:M", "declared": False, "source_calendar": "iso_gregorian", "target_calendar": "iso_gregorian"}}, "SEM_UNDECLARED_NM_JOIN"),
    ({"physical_column": "lab_val_raw"}, "SEM_RAW_COLUMN_BYPASS"),
    ({"term": "有效患者"}, "SEM_AMBIGUOUS_TERM"),
    ({"calendar_systems": ["calendar_month", "fiscal_month"]}, "SEM_CALENDAR_GRAIN_CONFLICT"),
    ({"vqr_id": "old_template"}, "SEM_VQR_STALE_TARGET"),
    ({"index_date": None}, "SEM_MISSING_TIME_ZERO"),
    ({"event_date": "2019-12-31"}, "SEM_MISSING_TIME_ZERO"),
    ({"context_ref": "第二个项目"}, "CTR_AMBIGUOUS_CONTEXT_REF"),
    ({"unreviewed_key": True}, "CTR_SCHEMA_INVALID"),
])
def test_s2_ac02_semantic_block_codes(changes: dict, code: str) -> None:
    with pytest.raises(GateError) as caught:
        validate_semantics(_registry(), _request(**changes))
    assert caught.value.diagnostic["error_code"] == code


def test_s2_ac02_semantic_clean_and_pre_audit() -> None:
    assert validate_semantics(_registry(), _request())["passed"]
    assert validate_semantics(_registry(), _request(metric_ref="metric.biz.revenue@1.0.0", term="收入", explicit_metric_ref="contract_signed"))["passed"]
    audit = {"sample_size": 120, "event_count": 75, "min_sample_size": 100, "min_event_count": 50, "dates_valid": True, "assumptions_passed": True, "rigor": "confirmatory", "causal_language": False}
    assert pre_audit(audit)["passed"]
    with pytest.raises(GateError) as caught:
        pre_audit(audit | {"event_count": 2})
    assert caught.value.diagnostic["error_code"] == "CTR_PRE_AUDIT_FAILED"
    with pytest.raises(GateError) as caught:
        pre_audit(audit | {"causal_language": True, "assumptions_passed": False})
    assert caught.value.diagnostic["error_code"] == "CTR_CONFIDENCE_LAUNDERING_BLOCKED"
    with pytest.raises(GateError) as caught:
        pre_audit(audit | {"method": "cox_model", "event_count": 2})
    assert caught.value.diagnostic["error_code"] == "CTR_METHOD_DATA_MISMATCH"
    with pytest.raises(GateError) as caught:
        temporal_audit("2030-01-01", "2029-01-01")
    assert caught.value.diagnostic["error_code"] == "CTR_TEMPORAL_INVERSION"


def test_s2_ac02_fork_ledger_chain_and_hidden_history(tmp_path: Path) -> None:
    root = {"window": 0}
    ledger = ForkLedger(tmp_path / "fork_ledger.jsonl", root)
    previous = root
    for index in range(1, 6):
        child = {"window": index}
        entry = ledger.append(previous, child, "exploratory synthetic window")
        assert entry["append_only_ledger_index"] == index
        assert entry["parent_contract_sha256"] == sha256_bytes(canonical_json(previous))
        previous = child
    assert ledger.verify(expected_forks=5)["fork_count"] == 5
    assert len(ledger.entries()) == 5
    with pytest.raises(GateError) as caught:
        ledger.append(root, {"window": 6}, "overwrite")
    assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"
    with pytest.raises(GateError) as caught:
        ledger.verify(expected_forks=6)
    assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"


@pytest.mark.parametrize("mutation", ["entry_array", "contract_array", "contract_null", "reason_blank", "first_previous_hash"])
def test_r1_p1_1_corrupt_fork_ledger_fails_with_one_code(tmp_path: Path, mutation: str) -> None:
    root = {"window": 0}
    ledger = ForkLedger(tmp_path / "fork_ledger.jsonl", root)
    ledger.append(root, {"window": 1}, "window exploration")
    entry = json.loads(ledger.path.read_bytes())
    if mutation == "entry_array":
        ledger.path.write_bytes(b"[]\n")
    else:
        if mutation == "contract_array":
            entry["contract"] = []
        elif mutation == "contract_null":
            entry["contract"] = None
        elif mutation == "reason_blank":
            entry["fork_reason"] = "  "
        else:
            entry["previous_entry_sha256"] = "sha256:" + "f" * 64
        entry["entry_sha256"] = content_hash(entry, "entry_sha256")
        ledger.path.write_bytes(json_file_bytes(entry))
    with pytest.raises(GateError) as caught:
        ledger.verify()
    assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"


def test_r1_p1_1_fork_ledger_rejects_traversal_and_symlink_parent(tmp_path: Path) -> None:
    with pytest.raises(GateError) as caught:
        ForkLedger(tmp_path / "child" / ".." / "fork_ledger.jsonl", {"window": 0}).entries()
    assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"
    real = tmp_path / "real"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(GateError) as caught:
        ForkLedger(alias / "fork_ledger.jsonl", {"window": 0}).entries()
    assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"


def test_r1_p1_1_append_rejects_nonobject_child_and_reason(tmp_path: Path) -> None:
    ledger = ForkLedger(tmp_path / "fork_ledger.jsonl", {"window": 0})
    for child, reason in (([], "trial"), ({"window": 1}, 123)):
        with pytest.raises(GateError) as caught:
            ledger.append({"window": 0}, child, reason)
        assert caught.value.diagnostic["error_code"] == "CTR_INVISIBLE_FORK_DETECTED"


@pytest.mark.parametrize("calendars", [123, "fiscal_month", ["fiscal_month", 1], None])
def test_r1_p1_4_calendar_systems_is_list_of_strings(calendars: object) -> None:
    with pytest.raises(GateError) as caught:
        validate_semantics(_registry(), _request(calendar_systems=calendars))
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"


def test_r1_p1_4_learned_verified_and_draft_vqr_block() -> None:
    registry = _registry()
    registry["metrics"][1] = {"metric_id": "metric.rws.draft@0.1.0", "status": "verified", "knowledge_origin": "learned"}
    with pytest.raises(GateError) as caught:
        validate_semantics(registry, _request(rigor="exploratory"))
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"
    registry = _registry()
    registry["vqrs"]["draft_template"] = "metric.rws.draft@0.1.0"
    with pytest.raises(GateError) as caught:
        validate_semantics(registry, _request(vqr_id="draft_template"))
    assert caught.value.diagnostic["error_code"] == "SEM_DRAFT_BLOCKED_IN_CONFIRMATORY"


@pytest.mark.parametrize("cardinality,declared", [("MANY_TO_MANY", "yes"), ("1:1", "yes"), ("invalid", True)])
def test_r1_p1_4_invalid_join_types_fail_closed(cardinality: object, declared: object) -> None:
    join = {"cardinality": cardinality, "declared": declared, "source_calendar": "iso_gregorian", "target_calendar": "iso_gregorian"}
    with pytest.raises(GateError) as caught:
        validate_semantics(_registry(), _request(join=join))
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"


def test_r1_p2_1_frozen_data_cutoff_is_deterministic() -> None:
    assert DEFAULT_DATA_CUTOFF_DATE.isoformat() == "2026-12-30"
    with pytest.raises(GateError) as caught:
        validate_semantics(_registry(), _request(event_date="2026-12-31"))
    assert caught.value.diagnostic["error_code"] == "SEM_MISSING_TIME_ZERO"
    assert validate_semantics(_registry(), _request(event_date="2026-12-31", data_cutoff_date="2027-01-01"))["passed"]
    with pytest.raises(GateError) as caught:
        temporal_audit("2020-01-01", "2026-12-31")
    assert caught.value.diagnostic["error_code"] == "CTR_TEMPORAL_INVERSION"
    assert temporal_audit("2020-01-01", "2026-12-31", "2027-01-01")["passed"]


def test_s2_ac02_report_backcheck_catches_manual_drift() -> None:
    metrics = {"arm_exp.events": "95", "arm_exp.event_pct": "63.3%", "arm_exp.median": "16.0"}
    report = "\n".join(f"<!-- metric:{key} -->{value}<!-- /metric -->" for key, value in metrics.items())
    assert check_report(report, metrics)["slots_checked"] == 3
    with pytest.raises(GateError) as caught:
        check_report(report.replace("-->95<", "-->96<"), metrics)
    assert caught.value.diagnostic["error_code"] == "RPL_REPORT_BACKCALC_MISMATCH"


@pytest.mark.parametrize("fixture_path", [FIXTURE_002, FIXTURE_003])
def test_s2_ac03_ac04_generate_backcalc_and_exact_replay(tmp_path: Path, fixture_path: Path) -> None:
    output = tmp_path / "bundle"
    result, generated = cli("generate", "--fixture", fixture_path, "--output", output)
    assert result.returncode == 0 and generated["backcalc_passed"]
    assert json.loads((output / "outputs/backcalc_receipt.json").read_bytes())["passed"]
    result, replayed = cli("replay", "--bundle", output)
    assert result.returncode == 0 and replayed["verdict"] == "REPLAY_EXACT"
    result, backcalculated = cli("backcalc", "--bundle", output)
    assert result.returncode == 0 and backcalculated["receipt"]["passed"]


def test_r1_p1_3_relative_fixture_routes_002_csv_backcalc(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    relative_fixture = Path("backend/app/experimental/vibe_lit_ipd/fixtures/syn_pseudo_lit_002.json")
    result = subprocess.run([sys.executable, "-m", "backend.app.experimental.vibe_lit_ipd", "backcalc", "--csv", str(bundle / "outputs/syn_ipd.csv"), "--fixture", str(relative_fixture)], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0 and json.loads(result.stdout)["receipt"]["passed"]


@pytest.mark.parametrize("arguments,code", [
    (["--metric-id", "metric.rws.syn_os_survival_draft@0.1.0"], "SEM_DRAFT_BLOCKED_IN_CONFIRMATORY"),
    (["--metric-id", "metric.rws.unregistered@1.0.0"], "SEM_UNREGISTERED_METRIC"),
    (["--seed", "-999"], "LIT_SEED_NOT_FIXED"),
    (["--seed", "12345"], "LIT_SEED_NOT_FIXED"),
])
def test_r1_p1_3_slice2_cli_does_not_ignore_metric_or_seed(tmp_path: Path, arguments: list[str], code: str) -> None:
    output = tmp_path / "rejected"
    result, payload = cli("generate", "--literature-id", "SYN-PSEUDO-LIT-002", "--output", output, *arguments)
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == code
    assert not output.exists()


def test_r1_p1_3_fixture_and_csv_symlink_rejected_before_read(tmp_path: Path) -> None:
    link = tmp_path / "fixture_link.json"
    link.symlink_to(FIXTURE_002)
    result, payload = cli("generate", "--fixture", link, "--output", tmp_path / "rejected")
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "CTR_SCHEMA_INVALID"
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    csv_link = tmp_path / "csv_link.csv"
    csv_link.symlink_to(bundle / "outputs/syn_ipd.csv")
    result, payload = cli("backcalc", "--csv", csv_link, "--fixture", FIXTURE_002)
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "CTR_SCHEMA_INVALID"


def test_r1_p1_3_slice1_bad_json_preserves_boundary_code(tmp_path: Path) -> None:
    fixture = tmp_path / "broken.json"
    fixture.write_bytes(b"not json")
    result, payload = cli("generate", "--fixture", fixture, "--output", tmp_path / "rejected")
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "CTR_SYNTHETIC_BOUNDARY_VIOLATION"


def test_r1_p2_3_input_parent_traversal_and_redteam_atomic_output(tmp_path: Path) -> None:
    copied = tmp_path / "fixture.json"
    copied.write_bytes(FIXTURE_002.read_bytes())
    with pytest.raises(GateError) as caught:
        read_input_bytes(tmp_path / "child" / ".." / "fixture.json")
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"
    target = tmp_path / "suite"
    assert run(target)["summary"]["all_passed"]
    assert (target / "redteam_scorecard.json").is_file()
    assert not list(tmp_path.glob(".t147-redteam-stage-*"))
    with pytest.raises(GateError) as caught:
        run(target)
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"


def test_r1_p2_2_replay_uses_static_file_list_and_drift_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.experimental.vibe_lit_ipd import slice2
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    monkeypatch.setattr(slice2, "_bundle_files", lambda _fixture: (_ for _ in ()).throw(AssertionError("regenerated before hash")))
    assert replay(bundle)["verdict"] == "REPLAY_EXACT"
    drift = replay(bundle, environment_override={"python_version": "synthetic-drift", "generator": "stdlib-random-v1"})
    assert drift["verdict"] == "REPLAY_WITHIN_TOLERANCE" and drift["environment_status"] == "ENV_DRIFT_WARN"


def test_r1_p2_2_resealed_real_numeric_deviation_exceeds_tolerance(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    metrics_path = bundle / "outputs/primary_metrics.json"
    metrics = json.loads(metrics_path.read_bytes())
    metrics["arm_exp.events"] = "96"
    metrics_path.write_bytes(json_file_bytes(metrics))
    report_path = bundle / "outputs/report_rendered.md"
    report_path.write_bytes(report_path.read_bytes().replace(b"arm_exp.events -->95", b"arm_exp.events -->96", 1))
    _reseal(bundle)
    with pytest.raises(GateError) as caught:
        replay(bundle)
    assert caught.value.diagnostic["error_code"] == "REPLAY_MISMATCH"
    assert caught.value.diagnostic["field_path"] == "outputs/primary_metrics.json.arm_exp.events"
    assert caught.value.diagnostic["evidence"]["tolerance"] == 0


def test_s2_ac03_declared_matrix_and_subgroup_correlation_gate(tmp_path: Path) -> None:
    fixture = load_fixture(FIXTURE_002)
    receipt = backcalc_002(build_outputs(fixture)["outputs/syn_ipd.csv"], fixture)
    assert {item["rule_id"] for item in receipt["checks"]} >= {"BC-01a", "BC-01b", "BC-02a", "BC-02b", "BC-04a", "BC-04c", "BC-05a", "BC-05b"}
    for matrix in ([[1, .6, 0], [.5, 1, 0], [0, 0, 1]], [[1, .9, .9], [.9, 1, -.9], [.9, -.9, 1]]):
        path = _mutated_fixture(tmp_path, FIXTURE_002, lambda data: data["dependence_spec"].update(correlation_matrix=matrix))
        result, payload = cli("generate", "--fixture", path, "--output", tmp_path / "rejected")
        assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "LIT_BASELINE_INCONSISTENT"
        assert not (tmp_path / "rejected").exists()


def test_s2_ac04_procova_three_table_contract_and_extra_score_column(tmp_path: Path) -> None:
    fixture = load_fixture(FIXTURE_003)
    files = build_outputs(fixture)
    assert files["outputs/scores.csv"].splitlines()[0] == b"subject_id,visit,predicted_control"
    assert backcalc_003(files, fixture)["passed"]
    text = files["outputs/scores.csv"].decode()
    files["outputs/scores.csv"] = text.replace("subject_id,visit,predicted_control", "subject_id,visit,predicted_control,leak", 1).encode()
    with pytest.raises(GateError) as caught:
        backcalc_003(files, fixture)
    assert caught.value.diagnostic["error_code"] == "CTR_SCHEMA_INVALID"


@pytest.mark.parametrize("item", ["inputs/pseudo_literature.json", "outputs/scores.csv"])
def test_s2_ac03_ac04_replay_detects_byte_tampering(tmp_path: Path, item: str) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_003)
    path = bundle / item
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "HASH_TAMPERED"


@pytest.mark.parametrize("value", [b"[]\n", b"null\n", b"7\n"])
def test_s2_ac02_resealed_nonobject_frozen_json_is_structured(tmp_path: Path, value: bytes) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    (bundle / "inputs/generation_contract.json").write_bytes(value)
    _reseal(bundle)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "REPLAY_MISMATCH"


def test_s2_ac02_replay_rejects_symlink_escape(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    path = bundle / "outputs/syn_ipd.csv"
    outside = tmp_path / "outside.csv"
    outside.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(outside)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode == 2 and payload["diagnostic"]["error_code"] == "HASH_TAMPERED"


def test_s2_ac02_resealed_report_drift_is_mismatch_with_subcode(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    generate(bundle, FIXTURE_002)
    path = bundle / "outputs/report_rendered.md"
    path.write_bytes(path.read_bytes().replace(b"arm_exp.events -->95", b"arm_exp.events -->96", 1))
    _reseal(bundle)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode == 2
    assert payload["diagnostic"]["error_code"] == "REPLAY_MISMATCH"
    assert payload["diagnostic"]["rule_id"] == "RPL_REPORT_BACKCALC_MISMATCH"


def test_s2_ac05_15_case_redteam_scorecard(tmp_path: Path) -> None:
    result, payload = cli("redteam", "--output", tmp_path / "suite")
    assert result.returncode == 0
    scorecard = json.loads((tmp_path / "suite/redteam_scorecard.json").read_bytes())
    assert len(scorecard["cases"]) == 15
    assert [item["case_id"] for item in scorecard["cases"]] == list(EXPECTED)
    assert all(item["passed"] and item["expected_codes"] == item["observed_codes"] for item in scorecard["cases"])
    assert payload["summary"] == scorecard["summary"]
    assert scorecard["summary"]["negative_passed"] == 13
    assert scorecard["summary"]["clean_passed"] == 2
    assert scorecard["summary"]["false_positives"] == 0


def test_slice2a_repo_and_upload_boundary() -> None:
    branch = os.environ.get("GITHUB_HEAD_REF") or subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip()
    if "vibe-data-slice2a" in branch.lower() and subprocess.run(["git", "rev-parse", "--verify", "origin/main"], cwd=ROOT, capture_output=True).returncode == 0:
        changed = subprocess.check_output(["git", "diff", "--name-only", "origin/main"], cwd=ROOT, text=True).splitlines()
        allowed = ("backend/app/experimental/vibe_lit_ipd/", "backend/tests/test_t147_vibe_lit_ipd_slice2.py", "docs/prd/T147-vibe-lit-ipd-slice2-", "docs/acceptance/T147-vibe-lit-ipd-slice2-")
        assert all(path.startswith(allowed) for path in changed)
        assert subprocess.run(["git", "diff", "--quiet", "origin/main", "--", "backend/tests/test_t147_vibe_lit_ipd_slice1.py"], cwd=ROOT).returncode == 0
    assert {path.name for path in (BACKEND / "uploads").iterdir()} == {".gitkeep"}
