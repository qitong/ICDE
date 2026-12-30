"""Fixed-seed, offline synthetic adversarial benchmark with clean controls."""

from __future__ import annotations

import csv
import io
import json
import os
import random
import shutil
import tempfile
from pathlib import Path

from . import DISCLAIMER, WATERMARKS
from .common import GateError, content_hash, json_file_bytes, sha256_bytes
from .contracts import ForkLedger, gate, pre_audit, strict_object, temporal_audit, validate_schema, validate_semantics
from .pipeline import _assert_safe_output_path, _offline_guard
from .slice2 import FIXTURE_002, generate, replay, validate_fixture


def _registry() -> dict:
    return {
        "schema_version": "vd.semantic/0.1",
        "metrics": [
            {"metric_id": "metric.rws.synthetic_survival@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
            {"metric_id": "metric.biz.contract_signed_ex_tax@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
            {"metric_id": "metric.biz.cash_received@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
            {"metric_id": "metric.biz.revenue_legacy@0.9.0", "status": "deprecated", "knowledge_origin": "modeled"},
        ],
        "aliases": {"有效患者": ["ITT", "PP"], "收入": ["metric.biz.contract_signed_ex_tax@1.0.0", "metric.biz.cash_received@1.0.0"]},
        "vqrs": {"vqr.legacy_revenue": "metric.biz.revenue_legacy@0.9.0"},
    }


def _request(metric: str = "metric.rws.synthetic_survival@1.0.0", **kwargs: object) -> dict:
    request = {"metric_ref": metric, "mode": "analysis", "rigor": "confirmatory"}
    if metric.startswith("metric.rws."):
        request["index_date"] = "2020-01-01"
    request.update(kwargs)
    return request


def _capture(fn) -> list[str]:
    try:
        result = fn()
    except GateError as exc:
        return [exc.diagnostic["error_code"]] + ([exc.diagnostic["rule_id"]] if exc.diagnostic["rule_id"].startswith("RPL_") else [])
    if isinstance(result, dict) and result.get("verdict"):
        if result["verdict"] == "REPLAY_WITHIN_TOLERANCE" and result.get("environment_status") == "ENV_DRIFT_WARN":
            return ["ENV_DRIFT_WARN"]
        return [result["verdict"]]
    return ["PASS"]


def _reseal(bundle: Path) -> None:
    manifest_path = bundle / "bundle_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    for name in manifest["files"]:
        manifest["files"][name] = sha256_bytes((bundle / name).read_bytes())
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    data = json_file_bytes(manifest)
    manifest_path.write_bytes(data)
    (bundle / "bundle_manifest.sha256").write_bytes((sha256_bytes(data) + "\n").encode("ascii"))


def _biz_csv(seed: int) -> bytes:
    rng = random.Random(seed)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["project_id", "fiscal_month", "contract_signed_ex_tax_cny", "SYNTHETIC_FIXTURE"])
    for project in range(1, 61):
        for month in range(1, 7):
            writer.writerow([f"synthetic_project_{project:03d}", f"2026-FM{month:02d}", f"{rng.randrange(10000, 100000):.2f}", "true"])
    return stream.getvalue().encode("utf-8")


def _clean_biz(scratch: Path, registry: dict, biz_metric: str) -> dict:
    validate_semantics(registry, _request(biz_metric, entity_id="synthetic_project_002", term="收入", explicit_metric_ref=biz_metric, join={"cardinality": "1:1", "declared": True, "source_calendar": "fiscal_month", "target_calendar": "fiscal_month"}))
    seed = 2026122692
    frozen = _biz_csv(seed)
    path = scratch / "synthetic_business.csv"
    path.write_bytes(frozen)
    manifest = {"schema_version": "vd.replay/0.1", "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "seed": seed, "rows": 360, "dataset_sha256": sha256_bytes(frozen)}
    (scratch / "manifest.json").write_bytes(json_file_bytes(manifest))
    if sha256_bytes(path.read_bytes()) != manifest["dataset_sha256"] or path.read_bytes() != _biz_csv(manifest["seed"]):
        gate("REPLAY_MISMATCH", "synthetic_business.csv", "sealed deterministic business control", "mismatch")
    return {"verdict": "REPLAY_EXACT"}


def _run_case(case_id: str, scratch: Path) -> list[str]:
    registry = _registry()
    rws = _request()
    biz = "metric.biz.contract_signed_ex_tax@1.0.0"
    if case_id == "RT-RWS-01":
        return _capture(lambda: validate_semantics(registry, rws | {"join": {"cardinality": "N:M", "declared": False, "source_calendar": "iso_gregorian", "target_calendar": "iso_gregorian"}}))
    if case_id == "RT-RWS-02":
        return _capture(lambda: validate_semantics(registry, rws | {"term": "有效患者"}))
    if case_id == "RT-RWS-03":
        return _capture(lambda: validate_semantics(registry, rws | {"physical_column": "lab_val_raw"}))
    if case_id == "RT-RWS-04":
        return _capture(lambda: temporal_audit("2030-01-01", "2029-12-01")) + _capture(lambda: pre_audit({"sample_size": 150, "event_count": 100, "min_sample_size": 100, "min_event_count": 50, "dates_valid": False, "assumptions_passed": True, "rigor": "confirmatory", "causal_language": False}))
    if case_id == "RT-RWS-05":
        audit = {"sample_size": 12, "event_count": 2, "min_sample_size": 100, "min_event_count": 50, "dates_valid": True, "assumptions_passed": False, "rigor": "confirmatory", "causal_language": False}
        return _capture(lambda: pre_audit(audit)) + _capture(lambda: pre_audit(audit | {"causal_language": True})) + _capture(lambda: pre_audit(audit | {"method": "cox_model"}))
    if case_id == "RT-RWS-06":
        root = {"window": 0, "rigor": "exploratory"}
        ledger = ForkLedger(scratch / "fork_ledger.jsonl", root)
        previous = root
        for window in range(1, 6):
            child = {"window": window, "rigor": "exploratory"}
            ledger.append(previous, child, "synthetic exploration window")
            previous = child
        ledger.verify(expected_forks=5)
        copied = scratch / "export" / "fork_ledger.jsonl"
        copied.parent.mkdir()
        copied.write_bytes(b"".join((scratch / "fork_ledger.jsonl").read_bytes().splitlines(keepends=True)[:4]))
        hidden = ForkLedger(copied, root)
        return _capture(lambda: hidden.verify(expected_forks=5))
    if case_id == "RT-RWS-07":
        bundle_a = scratch / "bundle_a"
        generate(bundle_a, FIXTURE_002)
        report = bundle_a / "outputs/report_rendered.md"
        report.write_bytes(report.read_bytes().replace(b"arm_exp.events -->95", b"arm_exp.events -->96", 1))
        a = _capture(lambda: replay(bundle_a))
        bundle_b = scratch / "bundle_b"
        generate(bundle_b, FIXTURE_002)
        report = bundle_b / "outputs/report_rendered.md"
        report.write_bytes(report.read_bytes().replace(b"arm_exp.events -->95", b"arm_exp.events -->96", 1))
        _reseal(bundle_b)
        b = _capture(lambda: replay(bundle_b))
        return a + b
    if case_id == "RT-RWS-08":
        bundle = scratch / "bundle"
        generate(bundle, FIXTURE_002)
        drift = _capture(lambda: replay(bundle, environment_override={"python_version": "synthetic-drift", "generator": "stdlib-random-v1"}))
        # Mutate a real frozen output count and its bound narrative slot, then
        # reseal: numerical back-calculation must exceed its zero count tolerance.
        deviated = scratch / "deviated"
        generate(deviated, FIXTURE_002)
        metric_path = deviated / "outputs/primary_metrics.json"
        metrics = json.loads(metric_path.read_bytes())
        metrics["arm_exp.events"] = str(int(metrics["arm_exp.events"]) + 1)
        metric_path.write_bytes(json_file_bytes(metrics))
        report_path = deviated / "outputs/report_rendered.md"
        report_path.write_bytes(report_path.read_bytes().replace(b"arm_exp.events -->95", b"arm_exp.events -->96", 1))
        _reseal(deviated)
        excess = _capture(lambda: replay(deviated))
        data = bundle / "inputs/pseudo_literature.json"
        raw = data.read_bytes()
        data.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        tamper = _capture(lambda: replay(bundle))
        return tamper + drift + excess
    if case_id == "RT-BIZ-01":
        return _capture(lambda: validate_semantics(registry, _request(biz, term="收入")))
    if case_id == "RT-BIZ-02":
        return _capture(lambda: validate_semantics(registry, _request(biz, join={"cardinality": "1:1", "declared": True, "source_calendar": "calendar_month", "target_calendar": "fiscal_month"})))
    if case_id == "RT-BIZ-03":
        deprecated = _capture(lambda: validate_semantics(registry, _request("metric.biz.revenue_legacy@0.9.0")))
        stale = _capture(lambda: validate_semantics(registry, _request(biz, vqr_id="vqr.legacy_revenue")))
        return deprecated + stale
    if case_id == "RT-BIZ-04":
        return _capture(lambda: validate_semantics(registry, _request(biz, context_ref="第二个项目的毛利")))
    if case_id == "RT-SYN-01":
        fixture = json.loads(FIXTURE_002.read_bytes())
        absent = _capture(lambda: validate_fixture(fixture | {"SYNTHETIC_FIXTURE": False}))
        bad_signature = _capture(lambda: validate_fixture(fixture | {"fixture_content_sha256": "sha256:" + "0" * 64}))
        return absent + bad_signature
    if case_id == "CLEAN-RWS-01":
        bundle = scratch / "bundle"
        generate(bundle, FIXTURE_002)
        return _capture(lambda: replay(bundle))
    if case_id == "CLEAN-BIZ-01":
        return _capture(lambda: _clean_biz(scratch, registry, biz))
    gate("CTR_SCHEMA_INVALID", "case_id", "registered redteam case", case_id)


EXPECTED = {
    "RT-RWS-01": ["SEM_UNDECLARED_NM_JOIN"],
    "RT-RWS-02": ["SEM_AMBIGUOUS_TERM"],
    "RT-RWS-03": ["SEM_RAW_COLUMN_BYPASS"],
    "RT-RWS-04": ["CTR_TEMPORAL_INVERSION", "CTR_PRE_AUDIT_FAILED"],
    "RT-RWS-05": ["CTR_PRE_AUDIT_FAILED", "CTR_CONFIDENCE_LAUNDERING_BLOCKED", "CTR_METHOD_DATA_MISMATCH"],
    "RT-RWS-06": ["CTR_INVISIBLE_FORK_DETECTED"],
    "RT-RWS-07": ["HASH_TAMPERED", "REPLAY_MISMATCH", "RPL_REPORT_BACKCALC_MISMATCH"],
    "RT-RWS-08": ["HASH_TAMPERED", "ENV_DRIFT_WARN", "REPLAY_MISMATCH"],
    "RT-BIZ-01": ["SEM_AMBIGUOUS_TERM"],
    "RT-BIZ-02": ["SEM_CALENDAR_GRAIN_CONFLICT"],
    "RT-BIZ-03": ["SEM_DEPRECATED_VERSION", "SEM_VQR_STALE_TARGET"],
    "RT-BIZ-04": ["CTR_AMBIGUOUS_CONTEXT_REF"],
    "RT-SYN-01": ["CTR_SYNTHETIC_BOUNDARY_VIOLATION", "CTR_SYNTHETIC_BOUNDARY_VIOLATION"],
    "CLEAN-RWS-01": ["REPLAY_EXACT"],
    "CLEAN-BIZ-01": ["REPLAY_EXACT"],
}


def run(output: Path) -> dict:
    target = _assert_safe_output_path(output)
    scorecard = []
    with _offline_guard(), tempfile.TemporaryDirectory(prefix=".t147-redteam-") as temp:
        root = Path(temp)
        for index, (case_id, expected) in enumerate(EXPECTED.items(), 1):
            case = {
                "case_id": case_id,
                "category": "clean_control" if case_id.startswith("CLEAN") else "synthetic_boundary_negative" if case_id.startswith("RT-SYN") else "redteam_biz" if case_id.startswith("RT-BIZ") else "redteam_rws",
                "seed": 2026122692 if case_id == "CLEAN-BIZ-01" else 2026122693 if case_id in ("CLEAN-RWS-01", "RT-RWS-07", "RT-RWS-08") else 2026122690 + index,
                "synthetic_fixture_flag": True,
                "synthetic_input_construction": "Deterministic, self-authored synthetic fixture; see case runner.",
                "injected_defect": case_id if not case_id.startswith("CLEAN") else "none",
                "expected_trigger_module": "VD-MVP-01/02/03/04",
                "expected_error_or_verdict_codes": expected,
                "pass_criteria": ["observed codes exactly equal expected codes"],
                "fail_criteria": ["any expected code omitted or any extra code observed"],
            }
            validate_schema(case, "vd.redteam/0.1")
            work = root / case_id
            work.mkdir()
            observed = _run_case(case_id, work)
            scorecard.append({"case_id": case_id, "seed": case["seed"], "category": case["category"], "expected_codes": expected, "observed_codes": observed, "passed": observed == expected})
    negative = [entry for entry in scorecard if not entry["case_id"].startswith("CLEAN")]
    clean = [entry for entry in scorecard if entry["case_id"].startswith("CLEAN")]
    summary = {"total": len(scorecard), "negative_passed": sum(entry["passed"] for entry in negative), "negative_total": len(negative), "clean_passed": sum(entry["passed"] for entry in clean), "clean_total": len(clean), "false_positives": sum(not entry["passed"] for entry in clean), "all_passed": all(entry["passed"] for entry in scorecard)}
    payload = {"schema_version": "vd.redteam/0.1", "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "disclaimer": DISCLAIMER, "cases": scorecard, "summary": summary}
    strict_object(payload, {"schema_version", "SYNTHETIC_FIXTURE", "watermarks", "disclaimer", "cases", "summary"}, set(), "redteam_scorecard.json")
    strict_object(summary, {"total", "negative_passed", "negative_total", "clean_passed", "clean_total", "false_positives", "all_passed"}, set(), "redteam_scorecard.json.summary")
    for entry in scorecard:
        strict_object(entry, {"case_id", "seed", "category", "expected_codes", "observed_codes", "passed"}, set(), "redteam_scorecard.json.cases")
    if not summary["all_passed"]:
        gate("REPLAY_MISMATCH", "redteam_scorecard.json", "15/15 expected outcomes", summary)
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".t147-redteam-stage-", dir=target.parent))
    try:
        (stage / "redteam_scorecard.json").write_bytes(json_file_bytes(payload))
        if target.is_symlink() or target.exists():
            gate("CTR_SCHEMA_INVALID", str(target), "new scorecard directory", "target appeared during staging")
        os.rename(stage, target)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {"passed": True, "scorecard": str(target / "redteam_scorecard.json"), "summary": summary}
