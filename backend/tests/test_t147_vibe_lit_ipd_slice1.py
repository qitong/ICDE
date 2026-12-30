"""T147 AC-01..05: synthetic-only, CLI-level, temporary-output acceptance tests."""

from __future__ import annotations

import csv
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from app.experimental.vibe_lit_ipd.backcalc import verify_csv
from app.experimental.vibe_lit_ipd.common import GateError, canonical_json, content_hash, json_file_bytes, sha256_bytes
from app.experimental.vibe_lit_ipd.pipeline import FIXTURE_PATH, _offline_guard

BACKEND = Path(__file__).parents[1]
ROOT = BACKEND.parent
WATERMARKS = ["SYNTHETIC_ONLY", "NOT_FOR_CLINICAL_DECISION"]


def cli(*args: object) -> tuple[subprocess.CompletedProcess[str], dict]:
    result = subprocess.run([sys.executable, "-m", "app.experimental.vibe_lit_ipd", *(str(arg) for arg in args)], cwd=BACKEND, text=True, capture_output=True, check=False)
    payload = json.loads(result.stdout)
    assert payload["SYNTHETIC_FIXTURE"] is True
    assert payload["watermarks"] == WATERMARKS
    assert "拟议设计门槛，非临床效力声称" in payload["disclaimer"]
    if result.returncode:
        assert json.loads(result.stderr) == payload
        diagnostic = payload["diagnostic"]
        assert payload["status"] == "HALT" and payload["passed"] is False
        assert diagnostic["severity"] == "HALT"
        assert diagnostic["field_path"] and diagnostic["detail"] and diagnostic["recommended_human_action"]
        assert diagnostic["evidence"]["field_path"] == diagnostic["field_path"]
        assert diagnostic["timestamp_utc"].endswith("Z")
        assert diagnostic["module"] and diagnostic["rule_id"] and diagnostic["affected_refs"] is not None
    return result, payload


def write_fixture(tmp_path: Path, mutate) -> Path:
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    mutate(fixture)
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")
    return path


def csv_mutation(source: Path, target: Path, mutate) -> None:
    with source.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    mutate(rows)
    with target.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def write_sealed_manifest(bundle: Path, manifest: dict) -> None:
    manifest_path = bundle / "bundle_manifest.json"
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    manifest_data = json_file_bytes(manifest)
    manifest_path.write_bytes(manifest_data)
    (bundle / "bundle_manifest.sha256").write_bytes((sha256_bytes(manifest_data) + "\n").encode("ascii"))


def reseal_bundle(bundle: Path) -> None:
    manifest = json.loads((bundle / "bundle_manifest.json").read_bytes())
    for path in manifest["files"]:
        manifest["files"][path] = sha256_bytes((bundle / path).read_bytes())
    write_sealed_manifest(bundle, manifest)


def test_ac01_generate_and_exact_offline_replay(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    result, payload = cli("generate", "--output", bundle)
    assert result.returncode == 0 and payload["rows"] == 300 and payload["backcalc_passed"] is True
    expected_paths = {
        "inputs/pseudo_literature.json", "inputs/semantic_snapshot.json", "inputs/generation_contract.json",
        "outputs/syn_ipd.csv", "outputs/.vd_dataset_manifest.json", "outputs/backcalc_receipt.json",
    }
    manifest = json.loads((bundle / "bundle_manifest.json").read_text())
    contract = json.loads((bundle / "inputs/generation_contract.json").read_text())
    assert contract["zero_llm_in_sampling"] is True
    assert contract["state"] == "LOCKED" and contract["synthetic_only_enforcement"] is True
    assert contract["semantic_snapshot_sha256"] == json.loads((bundle / "inputs/semantic_snapshot.json").read_text())["snapshot_sha256"]
    assert contract["fixture_content_sha256"] == json.loads((bundle / "inputs/pseudo_literature.json").read_text())["fixture_content_sha256"]
    assert manifest["schema_version"] == "vd.replay/0.1"
    assert set(manifest["files"]) == expected_paths
    assert manifest["manifest_sha256"] == content_hash(manifest, "manifest_sha256")
    assert (bundle / "bundle_manifest.sha256").read_bytes() == (sha256_bytes((bundle / "bundle_manifest.json").read_bytes()) + "\n").encode("ascii")
    for path, digest in manifest["files"].items():
        assert sha256_bytes((bundle / path).read_bytes()) == digest
    assert json.loads((bundle / "outputs/backcalc_receipt.json").read_text())["passed"] is True
    assert json.loads((bundle / "outputs/.vd_dataset_manifest.json").read_text())["watermarks"] == WATERMARKS
    result, verdict = cli("replay", "--bundle", bundle)
    assert result.returncode == 0 and verdict["verdict"] == "REPLAY_EXACT"
    assert verdict["files_verified"] == 6 and verdict["outputs_byte_exact"] is True


@pytest.mark.parametrize("metric_id", ["metric.rws.not_registered@1.0.0", "metric.rws.syn_os_survival_draft@0.1.0"])
def test_ac02_unregistered_or_draft_metric_halts_before_output(tmp_path: Path, metric_id: str) -> None:
    target = tmp_path / "rejected"
    result, payload = cli("generate", "--output", target, "--metric-id", metric_id)
    assert result.returncode != 0
    assert payload["diagnostic"]["error_code"] == "SEM_UNREGISTERED_METRIC"
    assert payload["diagnostic"]["field_path"] == "generation_contract.metric_ref"
    assert not target.exists()


@pytest.mark.parametrize("mutation,field", [
    (lambda fixture: fixture.pop("SYNTHETIC_FIXTURE"), "SYNTHETIC_FIXTURE"),
    (lambda fixture: fixture.update(SYNTHETIC_FIXTURE=False), "SYNTHETIC_FIXTURE"),
    (lambda fixture: fixture["arms"][0]["km_points"][1].update(survival=.9), "fixture_content_sha256"),
])
def test_ac03_synthetic_boundary_and_signature_halt(tmp_path: Path, mutation, field: str) -> None:
    fixture = write_fixture(tmp_path, mutation)
    target = tmp_path / "rejected"
    result, payload = cli("generate", "--output", target, "--fixture", fixture)
    assert result.returncode != 0
    assert payload["diagnostic"]["error_code"] == "CTR_SYNTHETIC_BOUNDARY_VIOLATION"
    assert payload["diagnostic"]["field_path"] == field
    assert not target.exists()


@pytest.mark.parametrize("kind,expected_code,path_fragment", [
    ("survival", "LIT_BACKCALC_SURVIVAL_EXCEEDED", "km_points[6].survival"),
    ("table1", "LIT_BACKCALC_TABLE1_EXCEEDED", "table1.age_years.mean"),
])
def test_ac04_independent_backcalc_halts_on_excess(tmp_path: Path, kind: str, expected_code: str, path_fragment: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    mutated = tmp_path / "mutated.csv"
    if kind == "survival":
        def move_events_between_intervals(rows):
            first_events = [row for row in rows if row["arm"] == "arm_exp" and row["time"] == "3.000000" and row["event"] == "1"]
            later_censors = [row for row in rows if row["arm"] == "arm_exp" and row["time"] == "10.500000" and row["event"] == "0"]
            assert len(first_events) >= 10 and len(later_censors) >= 10
            for row in first_events[:10]:
                row["event"] = "0"
            for row in later_censors[:10]:
                row["event"] = "1"

        csv_mutation(bundle / "outputs/syn_ipd.csv", mutated, move_events_between_intervals)
    else:
        csv_mutation(bundle / "outputs/syn_ipd.csv", mutated, lambda rows: [row.update(age_years=f"{float(row['age_years']) + 5:.6f}") for row in rows if row["arm"] == "arm_exp"])
    result, payload = cli("backcalc", "--csv", mutated)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == expected_code
    assert path_fragment in diagnostic["field_path"]
    assert diagnostic["evidence"]["expected"] != diagnostic["evidence"]["actual"]
    assert diagnostic["evidence"]["tolerance"] is not None
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("relative_path", [
    "inputs/pseudo_literature.json", "inputs/semantic_snapshot.json", "inputs/generation_contract.json",
    "outputs/syn_ipd.csv", "outputs/.vd_dataset_manifest.json", "outputs/backcalc_receipt.json",
    "bundle_manifest.json", "bundle_manifest.sha256",
])
def test_ac05_single_byte_tampering_halts_before_replay(tmp_path: Path, relative_path: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    path = bundle / relative_path
    original = path.read_bytes()
    if relative_path == "bundle_manifest.sha256":
        assert original.endswith(b"\n")
        path.write_bytes(original[:-1] + b"\x0b")
    else:
        path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "HASH_TAMPERED"
    assert diagnostic["field_path"] == relative_path
    assert diagnostic["evidence"]["expected"] != diagnostic["evidence"]["actual"]
    if relative_path != "bundle_manifest.sha256":
        assert diagnostic["evidence"]["actual"].startswith("sha256:")


@pytest.mark.parametrize("kind,expected_field", [
    ("csv_file", "outputs/syn_ipd.csv"), ("inputs_dir", "inputs"),
    ("manifest_file", "bundle_manifest.json"), ("bundle_root", None),
    ("bundle_ancestor", None),
])
def test_replay_rejects_symlink_before_external_read(tmp_path: Path, kind: str, expected_field: str | None) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    if kind == "csv_file":
        target = bundle / "outputs/syn_ipd.csv"
        outside = tmp_path / "outside.csv"
        outside.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(outside)
        replay_path = bundle
    elif kind == "inputs_dir":
        target = bundle / "inputs"
        outside = tmp_path / "outside_inputs"
        target.rename(outside)
        target.symlink_to(outside, target_is_directory=True)
        replay_path = bundle
    elif kind == "manifest_file":
        target = bundle / "bundle_manifest.json"
        outside = tmp_path / "outside_manifest.json"
        target.rename(outside)
        target.symlink_to(outside)
        replay_path = bundle
    elif kind == "bundle_root":
        replay_path = tmp_path / "bundle_link"
        replay_path.symlink_to(bundle, target_is_directory=True)
        outside = bundle / "bundle_manifest.json"
    else:
        alias = tmp_path / "parent_link"
        alias.symlink_to(tmp_path, target_is_directory=True)
        replay_path = alias / bundle.name
        outside = bundle / "bundle_manifest.json"
    result, payload = cli("replay", "--bundle", replay_path)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "HASH_TAMPERED"
    if expected_field is not None:
        assert diagnostic["field_path"] == expected_field
    outside_file = outside / "pseudo_literature.json" if outside.is_dir() else outside
    assert diagnostic["evidence"]["actual"] != sha256_bytes(outside_file.read_bytes())


@pytest.mark.parametrize("command", ["generate", "demo"])
def test_dangling_output_symlink_halts_without_external_write(tmp_path: Path, command: str) -> None:
    target = tmp_path / "outside_dir" / "escaped_bundle"
    output = tmp_path / "dangling_link"
    output.symlink_to(target, target_is_directory=True)
    result, payload = cli(command, "--output", output)
    assert result.returncode != 0 and payload["diagnostic"]["error_code"] == "CTR_SCHEMA_INVALID"
    assert output.is_symlink() and not target.parent.exists() and not target.exists()
    assert not list(tmp_path.glob(".t147-stage-*"))


def test_output_symlink_ancestor_halts_before_write(tmp_path: Path) -> None:
    real_parent = tmp_path / "outside_parent"
    real_parent.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real_parent, target_is_directory=True)
    result, payload = cli("generate", "--output", alias / "bundle")
    assert result.returncode != 0 and payload["diagnostic"]["error_code"] == "CTR_SCHEMA_INVALID"
    assert not (real_parent / "bundle").exists()


@pytest.mark.parametrize("relative_path", ["inputs/pseudo_literature.json", "outputs/syn_ipd.csv"])
def test_missing_frozen_file_halts_at_hash_step(tmp_path: Path, relative_path: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    (bundle / relative_path).unlink()
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "HASH_TAMPERED"
    assert diagnostic["field_path"] == relative_path
    assert "missing or unreadable file" in diagnostic["evidence"]["actual"]
    assert diagnostic["evidence"]["actual"] != sha256_bytes(b"")


def test_missing_file_cannot_pass_step_one_with_resealed_empty_hash(tmp_path: Path) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    target = bundle / "outputs/syn_ipd.csv"
    target.unlink()
    manifest_path = bundle / "bundle_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"]["outputs/syn_ipd.csv"] = sha256_bytes(b"")
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    manifest_data = json_file_bytes(manifest)
    manifest_path.write_bytes(manifest_data)
    (bundle / "bundle_manifest.sha256").write_bytes((sha256_bytes(manifest_data) + "\n").encode("ascii"))
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    assert payload["diagnostic"]["error_code"] == "HASH_TAMPERED"
    assert payload["diagnostic"]["field_path"] == "outputs/syn_ipd.csv"
    assert "missing or unreadable file" in payload["diagnostic"]["evidence"]["actual"]


def test_detached_seal_rejects_appended_whitespace(tmp_path: Path) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    seal = bundle / "bundle_manifest.sha256"
    seal.write_bytes(seal.read_bytes() + b" ")
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    assert payload["diagnostic"]["error_code"] == "HASH_TAMPERED"
    assert payload["diagnostic"]["field_path"] == "bundle_manifest.sha256"


@pytest.mark.parametrize("nonobject", [[], None], ids=["array", "null"])
def test_replay_rejects_nonobject_manifest_root_with_json_diagnostic(tmp_path: Path, nonobject) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    (bundle / "bundle_manifest.json").write_bytes(json_file_bytes(nonobject))
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert json.loads(result.stdout) == json.loads(result.stderr)
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "HASH_TAMPERED"
    assert diagnostic["field_path"] == "bundle_manifest.json"
    assert all(diagnostic[key] for key in ("error_code", "field_path", "detail", "recommended_human_action"))


@pytest.mark.parametrize("nonobject", [[], None], ids=["array", "null"])
def test_replay_rejects_resealed_nonobject_files_manifest(tmp_path: Path, nonobject) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    manifest = json.loads((bundle / "bundle_manifest.json").read_bytes())
    manifest["files"] = nonobject
    write_sealed_manifest(bundle, manifest)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert json.loads(result.stdout) == json.loads(result.stderr)
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "REPLAY_MISMATCH"
    assert diagnostic["field_path"] == "bundle_manifest.json.files"
    assert all(diagnostic[key] for key in ("error_code", "field_path", "detail", "recommended_human_action"))


@pytest.mark.parametrize("relative_path", [
    "inputs/pseudo_literature.json", "inputs/semantic_snapshot.json", "inputs/generation_contract.json",
    "outputs/.vd_dataset_manifest.json", "outputs/backcalc_receipt.json",
])
def test_replay_rejects_resealed_nonobject_frozen_json(tmp_path: Path, relative_path: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    (bundle / relative_path).write_bytes(b"[]\n")
    reseal_bundle(bundle)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0 and "Traceback" not in result.stderr
    assert json.loads(result.stdout) == json.loads(result.stderr)
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "REPLAY_MISMATCH"
    assert diagnostic["field_path"] == relative_path
    assert all(diagnostic[key] for key in ("error_code", "field_path", "detail", "recommended_human_action"))


@pytest.mark.parametrize("column,value,expected_code", [
    ("event", "2", "LIT_BACKCALC_SURVIVAL_EXCEEDED"),
    ("event", "+2", "LIT_BACKCALC_SURVIVAL_EXCEEDED"),
    ("event", "-2", "LIT_BACKCALC_SURVIVAL_EXCEEDED"),
    ("time", "inf", "LIT_BACKCALC_SURVIVAL_EXCEEDED"),
    ("time", "-1", "LIT_BACKCALC_SURVIVAL_EXCEEDED"),
    ("age_years", "inf", "LIT_BACKCALC_TABLE1_EXCEEDED"),
    ("age_years", "nan", "LIT_BACKCALC_TABLE1_EXCEEDED"),
    ("sex_female", "2", "LIT_BACKCALC_TABLE1_EXCEEDED"),
    ("ecog_1", "-1", "LIT_BACKCALC_TABLE1_EXCEEDED"),
    ("subject_id", "duplicate", "LIT_BACKCALC_TABLE1_EXCEEDED"),
    ("subject_id", "blank", "LIT_BACKCALC_TABLE1_EXCEEDED"),
])
def test_backcalc_rejects_invalid_rows_with_structured_json(tmp_path: Path, column: str, value: str, expected_code: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    altered = tmp_path / "altered.csv"

    def change_row(rows):
        if column == "subject_id":
            rows[1]["subject_id"] = rows[0]["subject_id"] if value == "duplicate" else ""
        else:
            rows[0][column] = value

    csv_mutation(bundle / "outputs/syn_ipd.csv", altered, change_row)
    result, payload = cli("backcalc", "--csv", altered)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == expected_code
    assert diagnostic["field_path"].endswith(f".{column}")
    assert "NaN" not in result.stdout and "Infinity" not in result.stdout


@pytest.mark.parametrize("alignment,rule,path_fragment", [
    ("sex_female", "BC-05a", "age_years__sex_female"),
    ("time", "BC-05b", "age_years__time"),
])
def test_backcalc_rejects_hallucinated_correlations(tmp_path: Path, alignment: str, rule: str, path_fragment: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    altered = tmp_path / "correlated.csv"

    def align_age(rows):
        arm_rows = [row for row in rows if row["arm"] == "arm_exp"]
        ages = sorted((row["age_years"] for row in arm_rows), key=float)
        for row, age in zip(sorted(arm_rows, key=lambda row: float(row[alignment])), ages):
            row["age_years"] = age

    csv_mutation(bundle / "outputs/syn_ipd.csv", altered, align_age)
    result, payload = cli("backcalc", "--csv", altered)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "LIT_HALLUCINATED_CORRELATION"
    assert diagnostic["rule_id"] == rule and path_fragment in diagnostic["field_path"]


def test_generate_backcalc_excess_leaves_no_output_or_stage(tmp_path: Path) -> None:
    def wrong_median(fixture):
        fixture["arms"][0]["reported_median"] = 19
        fixture["fixture_content_sha256"] = content_hash(fixture, "fixture_content_sha256")

    fixture = write_fixture(tmp_path, wrong_median)
    target = tmp_path / "rejected"
    result, payload = cli("generate", "--output", target, "--fixture", fixture)
    assert result.returncode != 0
    assert payload["diagnostic"]["error_code"] == "LIT_BACKCALC_SURVIVAL_EXCEEDED"
    assert not target.exists() and not list(tmp_path.glob(".t147-stage-*"))


@pytest.mark.parametrize("field", ["semantic_snapshot_sha256", "fixture_content_sha256"])
def test_replay_rejects_mismatched_contract_bindings_after_reseal(tmp_path: Path, field: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    contract_path = bundle / "inputs/generation_contract.json"
    contract = json.loads(contract_path.read_bytes())
    contract[field] = "sha256:" + "0" * 64
    contract["contract_sha256"] = content_hash(contract, "contract_sha256")
    contract_path.write_bytes(json_file_bytes(contract))
    reseal_bundle(bundle)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    assert payload["diagnostic"]["field_path"] == f"generation_contract.{field}"
    assert payload["diagnostic"]["error_code"] == "CTR_SCHEMA_INVALID"


def test_replay_detects_resealed_csv_with_unchanged_summary_statistics(tmp_path: Path) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    csv_path = bundle / "outputs/syn_ipd.csv"
    altered = tmp_path / "swapped.csv"

    def swap_covariate_tuples(rows):
        assert rows[0]["arm"] == rows[1]["arm"] and rows[0]["time"] == rows[1]["time"]
        for name in ("age_years", "sex_female", "ecog_1"):
            rows[0][name], rows[1][name] = rows[1][name], rows[0][name]

    csv_mutation(csv_path, altered, swap_covariate_tuples)
    csv_path.write_bytes(altered.read_bytes())
    fixture = json.loads((bundle / "inputs/pseudo_literature.json").read_bytes())
    receipt = verify_csv(csv_path.read_bytes(), fixture)
    assert receipt["passed"] is True
    (bundle / "outputs/backcalc_receipt.json").write_bytes(json_file_bytes(receipt))
    dataset_path = bundle / "outputs/.vd_dataset_manifest.json"
    dataset = json.loads(dataset_path.read_bytes())
    dataset["dataset_sha256"] = sha256_bytes(csv_path.read_bytes())
    dataset_path.write_bytes(json_file_bytes(dataset))
    reseal_bundle(bundle)
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "REPLAY_MISMATCH"
    assert diagnostic["field_path"] == "outputs/syn_ipd.csv"


def test_t147_repo_and_upload_boundary(tmp_path: Path) -> None:
    assert str(tmp_path).startswith(("/tmp/", "/private/tmp/")) or tmp_path != ROOT
    uploads = BACKEND / "uploads"
    assert all(path.name == ".gitkeep" for path in uploads.iterdir())
    branch = os.environ.get("GITHUB_HEAD_REF") or subprocess.check_output(
        ["git", "branch", "--show-current"], cwd=ROOT, text=True).strip()
    # This delivery-scope assertion applies to T147 branches, not unrelated feature PRs.
    if ("t147" in branch.lower() or "vibe-lit-ipd" in branch.lower()) and subprocess.run(
        ["git", "rev-parse", "--verify", "origin/main"], cwd=ROOT, capture_output=True
    ).returncode == 0:
        changed = subprocess.check_output(["git", "diff", "--name-only", "origin/main"], cwd=ROOT, text=True).splitlines()
        allowed = ("backend/app/experimental/", "backend/tests/test_t147_vibe_lit_ipd_slice1.py", "docs/prd/T147-vibe-lit-ipd-slice1-", "docs/acceptance/T147-vibe-lit-ipd-slice1-")
        branch = os.environ.get("GITHUB_HEAD_REF") or subprocess.check_output(
            ["git", "branch", "--show-current"], cwd=ROOT, text=True
        ).strip()
        if "t147" in branch.lower():
            assert all(path.startswith(allowed) for path in changed)
            assert all(not subprocess.check_output(["git", "ls-tree", "--name-only", "origin/main", "--", path], cwd=ROOT, text=True).strip() for path in changed)
        else:
            # Later feature branches may change their own modules and this test file.
            # Keep T147's no-overwrite check scoped to its feature paths.
            t147_paths = ("backend/app/experimental/", "docs/prd/T147-vibe-lit-ipd-slice1-", "docs/acceptance/T147-vibe-lit-ipd-slice1-")
            t147_changed = [path for path in changed if path.startswith(t147_paths)]
            assert all(not subprocess.check_output(["git", "ls-tree", "--name-only", "origin/main", "--", path], cwd=ROOT, text=True).strip() for path in t147_changed)


def test_canonical_json_normalizes_negative_zero_and_rejects_nonfinite() -> None:
    assert canonical_json({"z": -0.0, "a": 1.0, "small": 1e-6}) == b'{"a":1,"small":0.000001,"z":0}'
    with pytest.raises(ValueError, match="NaN and Infinity"):
        canonical_json({"bad": float("nan")})


def test_replay_offline_guard_denies_socket_egress() -> None:
    with _offline_guard(), socket.socket() as connection, pytest.raises(GateError) as caught:
        connection.connect(("127.0.0.1", 9))
    assert caught.value.diagnostic["error_code"] == "RPL_NETWORK_EGRESS_BLOCKED"
