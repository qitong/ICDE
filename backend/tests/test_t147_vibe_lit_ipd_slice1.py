"""T147 AC-01..05: synthetic-only, CLI-level, temporary-output acceptance tests."""

from __future__ import annotations

import csv
import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from app.experimental.vibe_lit_ipd.common import GateError, canonical_json, content_hash, sha256_bytes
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
    assert manifest["schema_version"] == "vd.replay/0.1"
    assert set(manifest["files"]) == expected_paths
    assert manifest["manifest_sha256"] == content_hash(manifest, "manifest_sha256")
    assert (bundle / "bundle_manifest.sha256").read_text().strip() == sha256_bytes((bundle / "bundle_manifest.json").read_bytes())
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
    "inputs/pseudo_literature.json", "outputs/syn_ipd.csv", "bundle_manifest.json",
])
def test_ac05_single_byte_tampering_halts_before_replay(tmp_path: Path, relative_path: str) -> None:
    bundle = tmp_path / "valid"
    assert cli("generate", "--output", bundle)[0].returncode == 0
    path = bundle / relative_path
    original = path.read_bytes()
    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    result, payload = cli("replay", "--bundle", bundle)
    assert result.returncode != 0
    diagnostic = payload["diagnostic"]
    assert diagnostic["error_code"] == "HASH_TAMPERED"
    assert diagnostic["field_path"] == relative_path
    assert diagnostic["evidence"]["expected"] != diagnostic["evidence"]["actual"]
    assert diagnostic["evidence"]["actual"].startswith("sha256:")


def test_t147_repo_and_upload_boundary(tmp_path: Path) -> None:
    assert str(tmp_path).startswith(("/tmp/", "/private/tmp/")) or tmp_path != ROOT
    uploads = BACKEND / "uploads"
    assert all(path.name == ".gitkeep" for path in uploads.iterdir())
    if subprocess.run(["git", "rev-parse", "--verify", "origin/main"], cwd=ROOT, capture_output=True).returncode == 0:
        changed = subprocess.check_output(["git", "diff", "--name-only", "origin/main"], cwd=ROOT, text=True).splitlines()
        allowed = ("backend/app/experimental/", "backend/tests/test_t147_vibe_lit_ipd_slice1.py", "docs/prd/T147-vibe-lit-ipd-slice1-", "docs/acceptance/T147-vibe-lit-ipd-slice1-")
        assert all(path.startswith(allowed) for path in changed)
        assert all(not subprocess.check_output(["git", "ls-tree", "--name-only", "origin/main", "--", path], cwd=ROOT, text=True).strip() for path in changed)


def test_canonical_json_normalizes_negative_zero_and_rejects_nonfinite() -> None:
    assert canonical_json({"z": -0.0, "a": 1.0, "small": 1e-6}) == b'{"a":1,"small":0.000001,"z":0}'
    with pytest.raises(ValueError, match="NaN and Infinity"):
        canonical_json({"bad": float("nan")})


def test_replay_offline_guard_denies_socket_egress() -> None:
    with _offline_guard(), socket.socket() as connection, pytest.raises(GateError) as caught:
        connection.connect(("127.0.0.1", 9))
    assert caught.value.diagnostic["error_code"] == "RPL_NETWORK_EGRESS_BLOCKED"
