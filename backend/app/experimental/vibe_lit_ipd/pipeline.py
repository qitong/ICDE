"""Deterministic, synthetic-only T147 Slice 1 generation and sealed replay."""

from __future__ import annotations

import csv
import io
import json
import os
import platform
import shutil
import socket
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from . import DISCLAIMER, WATERMARKS
from .backcalc import verify_csv
from .common import GateError, content_hash, json_file_bytes, sha256_bytes

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "syn_pseudo_lit_001.json"
VERIFIED_METRIC = "metric.rws.syn_os_survival@1.0.0"
SYNTHETIC_TITLE = "SYN-PSEUDO-LIT-001 — self-authored simulated two-arm survival pseudo-literature"
SYNTHETIC_SOURCE = "Self-authored simulated pseudo-literature only; no published paper, DOI, PMID, registry entry, hospital, or patient source."
SNAPSHOT_BASE = {
    "schema_version": "vd.semantic/0.1", "registry_id": "reg.syn_lit_ipd", "snapshot_version": "1.0.0",
    "offline_only": True,
    "governance_policy": {"modeled_overrides_learned": True, "block_draft_in_generation": True, "rbac_approvers": ["synthetic_fixture_author"]},
    "logical_entities": [{"entity_id": "entity.rws.subject_episode@1.0.0", "grain": ["subject_id", "index_date"]}],
    "metrics": [
        {"metric_id": VERIFIED_METRIC, "status": "verified", "knowledge_origin": "modeled", "verified_by": "synthetic_fixture_author", "verified_at": "2026-12-26T00:00:00Z", "entity_ref": "entity.rws.subject_episode@1.0.0"},
        {"metric_id": "metric.rws.syn_os_survival_draft@0.1.0", "status": "draft", "knowledge_origin": "learned", "verified_by": None, "verified_at": None, "entity_ref": "entity.rws.subject_episode@1.0.0"},
    ],
}


def semantic_snapshot() -> dict:
    snapshot = dict(SNAPSHOT_BASE)
    snapshot["snapshot_sha256"] = content_hash(snapshot, "snapshot_sha256")
    return snapshot


def load_fixture(path: Path = FIXTURE_PATH) -> dict:
    try:
        fixture = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "inputs/pseudo_literature.json", "valid signed synthetic fixture JSON", str(exc), "Supply the self-authored signed synthetic fixture.") from exc
    validate_fixture(fixture)
    return fixture


def validate_fixture(fixture: dict) -> None:
    if not isinstance(fixture, dict):
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "SYNTHETIC_FIXTURE", True, "missing non-object input", "Provide a signed, explicitly synthetic JSON fixture.")
    if fixture.get("SYNTHETIC_FIXTURE") is not True:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "SYNTHETIC_FIXTURE", True, fixture.get("SYNTHETIC_FIXTURE"), "Provide a signed, explicitly synthetic fixture; never use real patient data.")
    allowed_keys = {"schema_version", "literature_id", "title", "source_type", "source_statement", "SYNTHETIC_FIXTURE", "zero_phi_attestation", "time_unit", "dependence_spec", "arms", "fixture_content_sha256"}
    if set(fixture) != allowed_keys or fixture.get("schema_version") != "vd.lit_ipd/0.1" or fixture.get("title") != SYNTHETIC_TITLE or fixture.get("source_statement") != SYNTHETIC_SOURCE:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "literature_source_manifest", "exact self-authored synthetic source and allowed fields only", sorted(fixture), "Remove unreviewed source or patient fields and use the self-authored pseudo-literature fixture.")
    if fixture.get("zero_phi_attestation") is not True or fixture.get("literature_id") != "SYN-PSEUDO-LIT-001" or fixture.get("source_type") != "synthetic_benchmark_fixture":
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "zero_phi_attestation/literature_id/source_type", "true / SYN-PSEUDO-LIT-001 / synthetic_benchmark_fixture", [fixture.get("zero_phi_attestation"), fixture.get("literature_id"), fixture.get("source_type")], "Use the signed self-authored pseudo-literature fixture only.")
    expected = content_hash(fixture, "fixture_content_sha256")
    if fixture.get("fixture_content_sha256") != expected:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "fixture_content_sha256", expected, fixture.get("fixture_content_sha256"), "Restore the signed fixture or re-sign an independently reviewed synthetic fixture.")
    if fixture.get("dependence_spec", {}).get("mode") != "explicit_independent" or fixture["dependence_spec"].get("max_abs_pearson_r") != .15:
        raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R09", "dependence_spec", "explicit_independent; max_abs_pearson_r=0.15", fixture.get("dependence_spec"), "Declare the supported Slice 1 independent covariate model.")
    if fixture.get("time_unit") != "months" or len(fixture.get("arms", [])) != 2:
        raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-01", "arms/time_unit", "two arms; months", [len(fixture.get("arms", [])), fixture.get("time_unit")], "Review the synthetic KM and risk-table inputs.")
    if [arm.get("arm_id") for arm in fixture["arms"]] != ["arm_exp", "arm_ctrl"] or any(set(arm.get("table1", {})) != {"age_years", "sex_female", "ecog_1"} for arm in fixture["arms"]):
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "arms/table1", "arm_exp and arm_ctrl with approved synthetic summary columns", [arm.get("arm_id") for arm in fixture["arms"]], "Use only the reviewed synthetic two-arm summary fixture.")
    if set(fixture["dependence_spec"]) != {"mode", "max_abs_pearson_r", "variables"} or fixture["dependence_spec"]["variables"] != ["age_years", "sex_female", "ecog_1"]:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", "dependence_spec", "approved synthetic variable list only", fixture["dependence_spec"], "Remove unreviewed fields and use the signed synthetic dependence specification.")
    for arm in fixture["arms"]:
        expected_arm_fields = {"arm_id", "n", "number_at_risk", "km_points", "event_times", "reported_events", "reported_median", "table1"}
        if set(arm) != expected_arm_fields or any(set(point) != {"time", "survival"} for point in arm["km_points"]) or any(set(point) != {"time", "n"} for point in arm["number_at_risk"]) or set(arm["table1"]["age_years"]) != {"mean", "sd"} or any(set(arm["table1"][name]) != {"proportion"} for name in ("sex_female", "ecog_1")):
            raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-02", "CTR-R03", f"arms.{arm['arm_id']}", "approved aggregate-only synthetic fields", sorted(arm), "Remove unreviewed row or source fields; use the signed aggregate-only fixture.")
        points, risk = arm["km_points"], arm["number_at_risk"]
        if len(points) != len(risk) or points[0] != {"time": 0, "survival": 1} or risk[0] != {"time": 0, "n": arm["n"]} or len(arm["event_times"]) != len(points) - 1:
            raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-01", f"arms.{arm['arm_id']}.km_points", "aligned KM/risk grids from t=0", points, "Correct the synthetic KM and Number-at-Risk grid.")
        for index in range(1, len(points)):
            if not (points[index - 1]["time"] < arm["event_times"][index - 1] < points[index]["time"] and points[index]["time"] == risk[index]["time"] and 0 <= points[index]["survival"] <= points[index - 1]["survival"] and 0 <= risk[index]["n"] <= risk[index - 1]["n"]):
                raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-02", f"arms.{arm['arm_id']}.km_points[{index}]", "strictly ordered, nonincreasing KM/risk values", points[index], "Correct the synthetic interval values and re-sign the fixture.")


def generation_contract(fixture: dict, metric_id: str, seed: int) -> dict:
    snapshot_hash = semantic_snapshot()["snapshot_sha256"]
    contract = {
        "schema_version": "vd.contract/0.1", "contract_id": "ctr.syn_lit_ipd.slice1", "contract_version": "1.0.0",
        "state": "LOCKED", "mode": "generation", "rigor": "confirmatory", "regulatory_scope": "INTERNAL_SIMULATION_ONLY",
        "synthetic_only_enforcement": True, "zero_llm_in_sampling": True,
        "metric_ref": metric_id, "seed": seed, "dependence_spec": fixture["dependence_spec"],
        "semantic_snapshot_sha256": snapshot_hash, "fixture_content_sha256": fixture["fixture_content_sha256"],
        "watermarks": WATERMARKS, "disclaimer": DISCLAIMER,
    }
    contract["contract_sha256"] = content_hash(contract, "contract_sha256")
    return contract


def validate_locks(snapshot: dict, contract: dict, fixture: dict) -> None:
    if snapshot.get("snapshot_sha256") != content_hash(snapshot, "snapshot_sha256"):
        raise GateError("HASH_TAMPERED", "VD-MVP-01", "SEM-HASH", "inputs/semantic_snapshot.json", content_hash(snapshot, "snapshot_sha256"), snapshot.get("snapshot_sha256"), "Restore the frozen semantic snapshot.")
    metric = next((metric for metric in snapshot["metrics"] if metric["metric_id"] == contract.get("metric_ref")), None)
    if not metric or metric["status"] != "verified" or metric["knowledge_origin"] != "modeled":
        raise GateError("SEM_UNREGISTERED_METRIC", "VD-MVP-01", "SEM-R01", "generation_contract.metric_ref", VERIFIED_METRIC, contract.get("metric_ref"), "Register and verify the requested metric, or select the existing verified metric.", affected_refs=[snapshot["snapshot_sha256"]])
    expected_fields = {
        "schema_version": "vd.contract/0.1", "state": "LOCKED", "mode": "generation", "rigor": "confirmatory",
        "regulatory_scope": "INTERNAL_SIMULATION_ONLY", "synthetic_only_enforcement": True,
        "zero_llm_in_sampling": True, "dependence_spec": fixture["dependence_spec"], "watermarks": WATERMARKS,
        "semantic_snapshot_sha256": snapshot["snapshot_sha256"], "fixture_content_sha256": fixture["fixture_content_sha256"],
    }
    for key, expected in expected_fields.items():
        if contract.get(key) != expected:
            raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", f"generation_contract.{key}", expected, contract.get(key), "Restore the locked synthetic-only contract and regenerate.")
    if type(contract.get("seed")) is not int or contract["seed"] < 0:
        raise GateError("LIT_SEED_NOT_FIXED", "VD-MVP-03", "LIT-SEED", "generation_contract.seed", "fixed nonnegative integer", contract.get("seed"), "Set a fixed nonnegative integer seed.")
    if contract.get("contract_sha256") != content_hash(contract, "contract_sha256"):
        raise GateError("HASH_TAMPERED", "VD-MVP-02", "CTR-HASH", "inputs/generation_contract.json", content_hash(contract, "contract_sha256"), contract.get("contract_sha256"), "Restore the locked generation contract.")


def _arm_survival_records(arm: dict) -> list[tuple[float, int]]:
    """Invert KM drops with interval NAR constraints; events precede censoring."""
    records = []
    survival = 1.0
    for index in range(len(arm["event_times"])):
        at_risk = arm["number_at_risk"][index]["n"]
        next_risk = arm["number_at_risk"][index + 1]["n"]
        target_survival = arm["km_points"][index + 1]["survival"]
        event_count = round(at_risk * (1 - target_survival / survival))
        censor_count = at_risk - next_risk - event_count
        if event_count < 0 or censor_count < 0 or at_risk == 0:
            raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-03", f"arms.{arm['arm_id']}.number_at_risk[{index + 1}]", "nonnegative event/censor count", [event_count, censor_count], "Reconcile the signed KM levels with risk counts.")
        survival *= 1 - event_count / at_risk
        if abs(survival - target_survival) > 1e-8:
            raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-04", f"arms.{arm['arm_id']}.km_points[{index + 1}].survival", target_survival, survival, "Adjust the synthetic KM target to a realizable integer event count.", tolerance=1e-8)
        event_time = arm["event_times"][index]
        censor_time = (event_time + arm["km_points"][index + 1]["time"]) / 2
        records.extend([(event_time, 1)] * event_count)
        records.extend([(censor_time, 0)] * censor_count)
    records.extend([(arm["km_points"][-1]["time"] + 1, 0)] * arm["number_at_risk"][-1]["n"])
    if len(records) != arm["n"]:
        raise GateError("LIT_KM_MONOTONICITY_VIOLATION", "VD-MVP-03", "LIT-KM-05", f"arms.{arm['arm_id']}.n", arm["n"], len(records), "Reconcile the Number-at-Risk intervals with N.")
    return records


def _covariates(arm: dict, rng: np.random.Generator, limit: float, records: list[tuple[float, int]]) -> dict[str, np.ndarray]:
    n = arm["n"]
    age_spec = arm["table1"]["age_years"]
    base_age = rng.standard_normal(n)
    base_age = (base_age - base_age.mean()) / base_age.std(ddof=1) * age_spec["sd"] + age_spec["mean"]
    outcomes = {"time": np.array([time for time, _ in records]), "event": np.array([event for _, event in records])}
    for _ in range(10000):
        variables = {"age_years": rng.permutation(base_age)}
        for name in ("sex_female", "ecog_1"):
            positives = round(n * arm["table1"][name]["proportion"])
            values = np.array([1] * positives + [0] * (n - positives))
            variables[name] = rng.permutation(values)
        covariate_pairs_pass = all(abs(float(np.corrcoef(variables[left], variables[right])[0, 1])) <= limit - .001 for left, right in (("age_years", "sex_female"), ("age_years", "ecog_1"), ("sex_female", "ecog_1")) )
        outcome_pairs_pass = all(abs(float(np.corrcoef(values, outcome_values)[0, 1])) <= limit - .001 for values in variables.values() for outcome_values in outcomes.values())
        if covariate_pairs_pass and outcome_pairs_pass:
            return variables
    raise GateError("LIT_HALLUCINATED_CORRELATION", "VD-MVP-03", "BC-05a/BC-05b", f"arms.{arm['arm_id']}.dependence_spec", f"abs Pearson r <= {limit}", "sampling search exhausted", "Review the explicit independence and no-covariate-outcome-link assumptions or synthetic seed.")


def make_csv(fixture: dict, seed: int) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["subject_id", "arm", "index_date", "time", "event", "age_years", "sex_female", "ecog_1"])
    rng = np.random.default_rng(seed)
    for arm in fixture["arms"]:
        records = _arm_survival_records(arm)
        variables = _covariates(arm, rng, fixture["dependence_spec"]["max_abs_pearson_r"], records)
        for index, (time, event) in enumerate(records):
            writer.writerow([f"SYN-{arm['arm_id']}-{index + 1:03d}", arm["arm_id"], "2020-01-01", f"{time:.6f}", event, f"{variables['age_years'][index]:.6f}", int(variables["sex_female"][index]), int(variables["ecog_1"][index])])
    return buffer.getvalue().encode("utf-8")


def build_outputs(fixture: dict, contract: dict) -> dict[str, bytes]:
    csv_data = make_csv(fixture, contract["seed"])
    receipt = verify_csv(csv_data, fixture)
    dataset_manifest = {
        "schema_version": "vd.dataset_manifest/0.1", "SYNTHETIC_FIXTURE": True,
        "watermarks": WATERMARKS, "disclaimer": DISCLAIMER,
        "literature_id": fixture["literature_id"], "dataset_sha256": sha256_bytes(csv_data),
        "row_count": sum(arm["n"] for arm in fixture["arms"]),
    }
    return {"outputs/syn_ipd.csv": csv_data, "outputs/.vd_dataset_manifest.json": json_file_bytes(dataset_manifest), "outputs/backcalc_receipt.json": json_file_bytes(receipt)}


def build_bundle_files(fixture: dict, metric_id: str, seed: int) -> dict[str, bytes]:
    snapshot = semantic_snapshot()
    contract = generation_contract(fixture, metric_id, seed)
    validate_locks(snapshot, contract, fixture)
    files = {
        "inputs/pseudo_literature.json": json_file_bytes(fixture),
        "inputs/semantic_snapshot.json": json_file_bytes(snapshot),
        "inputs/generation_contract.json": json_file_bytes(contract),
    }
    files.update(build_outputs(fixture, contract))
    manifest = {
        "schema_version": "vd.replay/0.1", "SYNTHETIC_FIXTURE": True,
        "watermarks": WATERMARKS, "disclaimer": DISCLAIMER,
        "seed": seed, "environment_fingerprint": {"python_version": platform.python_version(), "numpy_version": np.__version__},
        "files": {path: sha256_bytes(data) for path, data in sorted(files.items())},
    }
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    manifest_data = json_file_bytes(manifest)
    files["bundle_manifest.json"] = manifest_data
    files["bundle_manifest.sha256"] = (sha256_bytes(manifest_data) + "\n").encode("ascii")
    return files


def _assert_safe_output_path(output: Path) -> Path:
    """Reject an existing target or a user-controlled symlink before resolving it."""
    if ".." in output.parts or output.is_symlink() or output.exists():
        raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-OUTPUT", str(output), "new nonexistent non-symlink bundle directory", "existing target, symlink, or parent traversal", "Choose a fresh output path without symlinks or parent traversal.")
    absolute = Path(os.path.abspath(output))
    for ancestor in absolute.parents:
        if ancestor.is_symlink():
            # macOS uses these fixed system aliases for its physical temp roots.
            system_alias = platform.system() == "Darwin" and str(ancestor) in ("/tmp", "/var") and str(ancestor.resolve()) == "/private" + str(ancestor)
            if not system_alias:
                raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-OUTPUT", str(ancestor), "non-symlink output ancestor", "symlink ancestor", "Choose a fresh path under a real directory, not a symlink.")
    resolved = absolute.resolve(strict=False)
    if resolved.is_symlink() or resolved.exists():
        raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-OUTPUT", str(output), "new nonexistent bundle directory", "already exists", "Choose a fresh output directory; never overwrite a frozen bundle.")
    return resolved


def generate(output: Path, fixture_path: Path = FIXTURE_PATH, metric_id: str = VERIFIED_METRIC, seed: int = 2026122691) -> dict:
    fixture = load_fixture(fixture_path)
    files = build_bundle_files(fixture, metric_id, seed)  # All gates before disk writes.
    output = _assert_safe_output_path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".t147-stage-", dir=output.parent))
    try:
        for path, data in files.items():
            destination = stage / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        if output.is_symlink() or output.exists():
            raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-OUTPUT", str(output), "new nonexistent bundle directory", "target appeared during staging", "Choose a fresh output directory; never overwrite a frozen bundle.")
        os.rename(stage, output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return {"bundle": str(output), "literature_id": fixture["literature_id"], "rows": sum(arm["n"] for arm in fixture["arms"]), "backcalc_passed": True, "manifest_sha256": json.loads(files["bundle_manifest.json"])["manifest_sha256"]}


@contextmanager
def _offline_guard():
    """Deny process-local TCP socket connects; this is not an OS network sandbox."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def forbidden(*_args, **_kwargs):
        raise GateError("RPL_NETWORK_EGRESS_BLOCKED", "VD-MVP-04", "RPL-R00", "network.egress", "no network egress", "socket connection attempted", "Remove the network call from the replay path.")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    try:
        yield
    finally:
        socket.socket.connect = original_connect
        socket.socket.connect_ex = original_connect_ex


def _bundle_root(bundle: Path) -> Path:
    if ".." in bundle.parts or bundle.is_symlink():
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", str(bundle), "real bundle directory without symlink", "symlink or parent traversal", "Use a self-contained regular Replay Bundle directory.")
    root = Path(os.path.abspath(bundle))
    for ancestor in root.parents:
        if ancestor.is_symlink():
            system_alias = platform.system() == "Darwin" and str(ancestor) in ("/tmp", "/var") and str(ancestor.resolve()) == "/private" + str(ancestor)
            if not system_alias:
                raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", str(ancestor), "non-symlink bundle ancestor", "symlink ancestor", "Use a self-contained Replay Bundle under a real directory.")
    try:
        mode = root.lstat().st_mode
    except OSError as exc:
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", str(bundle), "existing regular bundle directory", f"missing or unreadable directory: {exc}", "Restore or regenerate the complete frozen bundle.") from exc
    if not stat.S_ISDIR(mode):
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", str(bundle), "regular bundle directory", "not a regular directory", "Use a self-contained regular Replay Bundle directory.")
    return root.resolve()


def _read_bundle_file(root: Path, relative: str, expected: object) -> bytes:
    """Check every in-bundle component, then open each with O_NOFOLLOW."""
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", relative, "safe relative file path", relative, "Regenerate the bundle from trusted inputs.")
    current = root
    for index, component in enumerate(path.parts):
        current = current / component
        field = str(current.relative_to(root))
        try:
            mode = current.lstat().st_mode
        except OSError as exc:
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", relative, expected, f"missing or unreadable file: {exc}", "Restore or regenerate the complete frozen bundle.") from exc
        if stat.S_ISLNK(mode):
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", field, "regular in-bundle path without symlinks", "symlink component", "Remove the symlink and regenerate the complete frozen bundle.")
        required_type = stat.S_ISREG if index == len(path.parts) - 1 else stat.S_ISDIR
        if not required_type(mode):
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", field, "regular file" if index == len(path.parts) - 1 else "directory", "unexpected file type", "Regenerate a bundle with regular files and directories only.")
    if not current.resolve().is_relative_to(root):
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", relative, "file inside bundle", "path outside bundle", "Regenerate the complete frozen bundle.")
    directory_fd = None
    file_fd = None
    try:
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for component in path.parts[:-1]:
            next_fd = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        file_fd = os.open(path.parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError("not a regular file")
        with os.fdopen(file_fd, "rb") as file:
            file_fd = None
            return file.read()
    except OSError as exc:
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", relative, expected, f"missing or unreadable file: {exc}", "Restore or regenerate the complete frozen bundle.") from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def _parse_frozen_object(data: bytes, relative: str) -> dict:
    try:
        value = json.loads(data)
    except (ValueError, TypeError) as exc:
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R03", relative, "valid JSON object", f"invalid JSON: {exc}", "Restore or regenerate the frozen JSON file.") from exc
    if not isinstance(value, dict):
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R03", relative, "JSON object", type(value).__name__, "Restore or regenerate the frozen JSON file as an object.")
    return value


def replay(bundle: Path) -> dict:
    bundle = _bundle_root(bundle)
    manifest_data = _read_bundle_file(bundle, "bundle_manifest.json", "sealed manifest JSON")
    seal_bytes = _read_bundle_file(bundle, "bundle_manifest.sha256", "detached manifest SHA-256 bytes")
    actual_raw = sha256_bytes(manifest_data)
    try:
        manifest = json.loads(manifest_data)
        if not isinstance(manifest, dict):
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", "bundle_manifest.json", "JSON object", type(manifest).__name__, "Regenerate the frozen bundle manifest as a sealed JSON object.")
        expected_seal = content_hash(manifest, "manifest_sha256")
    except (ValueError, TypeError) as exc:
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", "bundle_manifest.json", seal_bytes.decode("ascii", errors="replace").rstrip("\n"), actual_raw, "Regenerate the frozen bundle.") from exc
    if manifest.get("manifest_sha256") != expected_seal:
        raw_expected = seal_bytes[:-1].decode("ascii", errors="replace") if seal_bytes.endswith(b"\n") else None
        if raw_expected and raw_expected.startswith("sha256:") and len(raw_expected) == 71 and raw_expected != actual_raw:
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", "bundle_manifest.json", raw_expected, actual_raw, "Regenerate the frozen bundle from reviewed inputs; do not edit it in place.")
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", "bundle_manifest.json", expected_seal, manifest.get("manifest_sha256"), "Regenerate the frozen bundle.")
    expected_seal_bytes = (actual_raw + "\n").encode("ascii")
    if seal_bytes != expected_seal_bytes:
        raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", "bundle_manifest.sha256", expected_seal_bytes.hex(), seal_bytes.hex(), "Restore the exact detached SHA-256 seal bytes; do not edit the frozen bundle.")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, dict):
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R03", "bundle_manifest.json.files", "object mapping frozen paths to SHA-256 digests", type(manifest_files).__name__, "Regenerate a complete Slice 1 Replay Bundle with an object-valued files manifest.")
    required_paths = {"inputs/pseudo_literature.json", "inputs/semantic_snapshot.json", "inputs/generation_contract.json", "outputs/syn_ipd.csv", "outputs/.vd_dataset_manifest.json", "outputs/backcalc_receipt.json"}
    if manifest.get("schema_version") != "vd.replay/0.1" or set(manifest_files) != required_paths:
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R01", "bundle_manifest.json.files", sorted(required_paths), sorted(manifest_files), "Regenerate a complete Slice 1 Replay Bundle.")
    frozen: dict[str, bytes] = {}
    for path, expected in manifest_files.items():
        data = _read_bundle_file(bundle, path, expected)
        actual = sha256_bytes(data)
        if actual != expected:
            raise GateError("HASH_TAMPERED", "VD-MVP-04", "RPL-R01", path, expected, actual, "Restore or regenerate the complete frozen bundle; do not edit files in place.")
        frozen[path] = data
    fixture = _parse_frozen_object(frozen["inputs/pseudo_literature.json"], "inputs/pseudo_literature.json")
    snapshot = _parse_frozen_object(frozen["inputs/semantic_snapshot.json"], "inputs/semantic_snapshot.json")
    contract = _parse_frozen_object(frozen["inputs/generation_contract.json"], "inputs/generation_contract.json")
    validate_fixture(fixture)
    validate_locks(snapshot, contract, fixture)
    if manifest.get("SYNTHETIC_FIXTURE") is not True or manifest.get("watermarks") != WATERMARKS:
        raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-04", "RPL-R02", "bundle_manifest.json.watermarks", WATERMARKS, manifest.get("watermarks"), "Regenerate a fully watermarked synthetic bundle.")
    dataset = _parse_frozen_object(frozen["outputs/.vd_dataset_manifest.json"], "outputs/.vd_dataset_manifest.json")
    receipt = _parse_frozen_object(frozen["outputs/backcalc_receipt.json"], "outputs/backcalc_receipt.json")
    for path, item in (("outputs/.vd_dataset_manifest.json", dataset), ("outputs/backcalc_receipt.json", receipt)):
        if item.get("SYNTHETIC_FIXTURE") is not True or item.get("watermarks") != WATERMARKS:
            raise GateError("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "VD-MVP-04", "RPL-R02", path, WATERMARKS, item.get("watermarks"), "Regenerate a fully watermarked synthetic bundle.")
    if dataset.get("dataset_sha256") != sha256_bytes(frozen["outputs/syn_ipd.csv"]) or receipt.get("passed") is not True:
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R03", "outputs/.vd_dataset_manifest.json", "CSV hash and passing receipt", dataset.get("dataset_sha256"), "Recalculate the synthetic outputs from frozen inputs.")
    if manifest.get("seed") != contract["seed"]:
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R03", "bundle_manifest.json.seed", contract["seed"], manifest.get("seed"), "Regenerate the bundle with one frozen seed.")
    with _offline_guard():
        regenerated = build_outputs(fixture, contract)
    for path, actual in regenerated.items():
        expected = frozen[path]
        if actual != expected:
            raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R04", path, sha256_bytes(expected), sha256_bytes(actual), "Investigate environment drift or algorithm changes; regenerate only after review.")
    current_environment = {"python_version": platform.python_version(), "numpy_version": np.__version__}
    drift = current_environment != manifest["environment_fingerprint"]
    return {"verdict": "REPLAY_WITHIN_TOLERANCE" if drift else "REPLAY_EXACT", "environment_status": "ENV_DRIFT_WARN" if drift else "MATCH", "bundle": str(bundle), "files_verified": len(frozen), "outputs_byte_exact": True, "backcalc_passed": True, "environment_fingerprint": manifest["environment_fingerprint"]}
