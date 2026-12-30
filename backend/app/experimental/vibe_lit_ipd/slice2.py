"""Two self-authored, fixed-seed synthetic literature cohorts and replay.

Only standard-library code is used here. No real literature or patient records
are read; all tabular values are independently recalculated from serialized CSV.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import platform
import random
import re
import stat
import statistics
import tempfile
from datetime import date
from pathlib import Path

from . import DISCLAIMER, WATERMARKS
from .common import GateError, canonical_json, content_hash, json_file_bytes, sha256_bytes
from .contracts import check_report, gate, strict_object, validate_semantics
from .pipeline import VERIFIED_METRIC, _arm_survival_records, _assert_safe_output_path, _bundle_root, _offline_guard, _read_bundle_file

ROOT = Path(__file__).parent
FIXTURE_002 = ROOT / "fixtures" / "syn_pseudo_lit_002.json"
FIXTURE_003 = ROOT / "fixtures" / "syn_pseudo_lit_003.json"
FIXTURES = {"SYN-PSEUDO-LIT-002": FIXTURE_002, "SYN-PSEUDO-LIT-003": FIXTURE_003}
SCORE_COLUMNS = ["subject_id", "visit", "predicted_control"]
LIT002_COLUMNS = ["subject_id", "arm", "time", "event", "index_date", "age_years", "risk_score", "subgroup_high"]
INPUT_PATHS = {"inputs/pseudo_literature.json", "inputs/semantic_snapshot.json", "inputs/generation_contract.json"}
COMMON_OUTPUT_PATHS = {"outputs/backcalc_receipt.json", "outputs/primary_metrics.json", "outputs/report_rendered.md", "outputs/.vd_dataset_manifest.json"}
EXPECTED_PATHS = {
    "SYN-PSEUDO-LIT-002": INPUT_PATHS | COMMON_OUTPUT_PATHS | {"outputs/syn_ipd.csv"},
    "SYN-PSEUDO-LIT-003": INPUT_PATHS | COMMON_OUTPUT_PATHS | {"outputs/subjects.csv", "outputs/outcomes.csv", "outputs/scores.csv"},
}


def _check(rule: str, code: str, path: str, expected: float, actual: float, tolerance: float) -> dict:
    if not math.isfinite(actual) or abs(actual - expected) > tolerance + 1e-12:
        raise GateError(code, "VD-MVP-03", rule, path, expected, actual, "Review the signed synthetic specification and serialized CSV.", tolerance=tolerance)
    return {"rule_id": rule, "field_path": path, "expected": expected, "actual": actual, "tolerance": tolerance, "passed": True}


def _csv_bytes(columns: list[str], rows: list[list[object]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


def _read_csv(data: bytes, columns: list[str], path: str) -> list[dict[str, str]]:
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8")))
        rows = list(reader)
    except (ValueError, UnicodeError, csv.Error) as exc:
        gate("LIT_BACKCALC_TABLE1_EXCEEDED", path, "valid UTF-8 CSV", str(exc))
    if reader.fieldnames != columns or any(None in row or any(value is None for value in row.values()) for row in rows):
        gate("CTR_SCHEMA_INVALID", path + ".header", columns, reader.fieldnames)
    return rows


def _number(value: str, path: str) -> float:
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        gate("CTR_SCHEMA_INVALID", path, "finite numeric cell", str(exc))
    if not math.isfinite(number):
        gate("CTR_SCHEMA_INVALID", path, "finite numeric cell", value)
    return number


def _ranks(values: list[float]) -> list[float]:
    ordered = sorted(range(len(values)), key=values.__getitem__)
    result = [0.0] * len(values)
    start = 0
    while start < len(values):
        stop = start + 1
        while stop < len(values) and values[ordered[start]] == values[ordered[stop]]:
            stop += 1
        rank = (start + 1 + stop) / 2
        for index in ordered[start:stop]:
            result[index] = rank
        start = stop
    return result


def _corr(left: list[float], right: list[float], spearman: bool = False) -> float:
    if spearman:
        left, right = _ranks(left), _ranks(right)
    left_mean, right_mean = statistics.mean(left), statistics.mean(right)
    a, b = [x - left_mean for x in left], [x - right_mean for x in right]
    denominator = math.sqrt(sum(x * x for x in a) * sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / denominator if denominator else float("nan")


def _matrix_gate(matrix: object, variables: list[str]) -> None:
    n = len(variables)
    if not isinstance(matrix, list) or len(matrix) != n or any(not isinstance(row, list) or len(row) != n for row in matrix):
        gate("LIT_BASELINE_INCONSISTENT", "dependence_spec.correlation_matrix", f"{n}x{n} matrix", matrix)
    for i in range(n):
        for j in range(n):
            if type(matrix[i][j]) not in (int, float) or not math.isfinite(matrix[i][j]) or abs(matrix[i][j] - matrix[j][i]) > 1e-8 or abs(matrix[i][j]) > 1 + 1e-8 or (i == j and abs(matrix[i][j] - 1) > 1e-8):
                gate("LIT_BASELINE_INCONSISTENT", f"dependence_spec.correlation_matrix[{i}][{j}]", "finite symmetric correlation matrix", matrix[i][j])
    # Pivoted-free LDL decomposition allows a zero eigenvalue while rejecting
    # any quadratic-form pivot below the declared -1e-8 PSD tolerance.
    lower = [[0.0] * n for _ in range(n)]
    diagonal = [0.0] * n
    for i in range(n):
        for j in range(i):
            residual = matrix[i][j] - sum(lower[i][k] * diagonal[k] * lower[j][k] for k in range(j))
            if abs(diagonal[j]) <= 1e-8:
                if abs(residual) > 1e-8:
                    gate("LIT_BASELINE_INCONSISTENT", "dependence_spec.correlation_matrix", "positive semidefinite matrix", matrix)
            else:
                lower[i][j] = residual / diagonal[j]
        diagonal[i] = matrix[i][i] - sum(lower[i][k] ** 2 * diagonal[k] for k in range(i))
        lower[i][i] = 1.0
        if diagonal[i] < -1e-8:
            gate("LIT_BASELINE_INCONSISTENT", "dependence_spec.correlation_matrix", "positive semidefinite matrix", matrix)


def validate_fixture(fixture: object) -> dict:
    data = strict_object(fixture, {"schema_version", "literature_id", "SYNTHETIC_FIXTURE", "source_statement", "zero_phi_attestation", "seed", "fixture_content_sha256"}, {"arms", "dependence_spec", "covariate_outcome_link", "subjects_per_arm", "visits", "missing_rate", "visit_autocorrelation", "outcome_sd", "arm_effect_per_visit", "score_manifest"}, "pseudo_literature")
    if data["schema_version"] != "vd.lit_ipd/0.1" or data["literature_id"] not in FIXTURES or data["SYNTHETIC_FIXTURE"] is not True or data["zero_phi_attestation"] is not True or data["source_statement"] != "Self-authored synthetic pseudo-literature; no real paper or patient source." or type(data["seed"]) is not int or data["seed"] < 0:
        gate("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "pseudo_literature", "signed self-authored synthetic fixture", data)
    if data["fixture_content_sha256"] != content_hash(data, "fixture_content_sha256"):
        gate("CTR_SYNTHETIC_BOUNDARY_VIOLATION", "fixture_content_sha256", content_hash(data, "fixture_content_sha256"), data["fixture_content_sha256"])
    if data["literature_id"].endswith("002"):
        strict_object(data, {"schema_version", "literature_id", "SYNTHETIC_FIXTURE", "source_statement", "zero_phi_attestation", "seed", "fixture_content_sha256", "arms", "dependence_spec", "covariate_outcome_link"}, set(), "pseudo_literature")
        dependence = strict_object(data["dependence_spec"], {"mode", "variables", "correlation_matrix"}, set(), "dependence_spec")
        if dependence["mode"] != "declared_correlation_matrix" or dependence["variables"] != ["age_years", "risk_score", "subgroup_high"]:
            gate("CTR_SCHEMA_INVALID", "dependence_spec", "declared_correlation_matrix with reviewed variables", dependence)
        _matrix_gate(dependence["correlation_matrix"], dependence["variables"])
        link = strict_object(data["covariate_outcome_link"], {"mode", "subgroup", "subgroup_hr"}, set(), "covariate_outcome_link")
        if link["mode"] != "declared_subgroup_hr" or link["subgroup"] != "subgroup_high" or type(link["subgroup_hr"]) not in (int, float) or not 1 < link["subgroup_hr"] < 2:
            gate("CTR_SCHEMA_INVALID", "covariate_outcome_link", "declared subgroup effect", link)
        if not isinstance(data["arms"], list) or len(data["arms"]) != 2:
            gate("CTR_SCHEMA_INVALID", "arms", "two arms", data["arms"])
        for index, arm in enumerate(data["arms"]):
            strict_object(arm, {"arm_id", "n", "number_at_risk", "km_points", "event_times", "reported_events", "reported_median", "table1"}, set(), f"arms[{index}]")
            strict_object(arm["table1"], {"age_years", "risk_score", "subgroup_high"}, set(), f"arms[{index}].table1")
            for name in ("age_years", "risk_score"):
                strict_object(arm["table1"][name], {"mean", "sd"}, set(), f"arms[{index}].table1.{name}")
            strict_object(arm["table1"]["subgroup_high"], {"proportion"}, set(), f"arms[{index}].table1.subgroup_high")
            if any(set(point) != {"time", "survival"} for point in arm["km_points"]) or any(set(point) != {"time", "n"} for point in arm["number_at_risk"]):
                gate("CTR_SCHEMA_INVALID", f"arms[{index}]", "closed KM and risk point schema", arm)
    else:
        strict_object(data, {"schema_version", "literature_id", "SYNTHETIC_FIXTURE", "source_statement", "zero_phi_attestation", "seed", "fixture_content_sha256", "subjects_per_arm", "visits", "missing_rate", "visit_autocorrelation", "outcome_sd", "arm_effect_per_visit", "score_manifest"}, set(), "pseudo_literature")
        if type(data["subjects_per_arm"]) is not int or data["subjects_per_arm"] < 50 or data["visits"] != [0, 1, 2, 3] or type(data["missing_rate"]) not in (int, float) or not 0 <= data["missing_rate"] <= .2 or type(data["visit_autocorrelation"]) not in (int, float) or not 0 < data["visit_autocorrelation"] < 1:
            gate("CTR_SCHEMA_INVALID", "pseudo_literature", "controlled longitudinal simulation settings", data)
        manifest = strict_object(data["score_manifest"], {"source", "model_id", "training_cohort_id", "validation_cohort_id", "model_frozen_at", "target_population", "outcome_definition"}, set(), "score_manifest")
        if manifest["source"] != "synthetic" or any(re.fullmatch(r"synthetic_[a-z0-9_]{1,64}", manifest[key]) is None for key in ("model_id", "training_cohort_id", "validation_cohort_id")) or manifest["training_cohort_id"] == manifest["validation_cohort_id"]:
            gate("CTR_SCHEMA_INVALID", "score_manifest", "synthetic IDs and distinct cohorts", manifest)
    return data


def read_input_bytes(path: Path) -> bytes:
    """Read only a regular local input after rejecting traversal and symlinks."""
    if ".." in path.parts:
        gate("CTR_SCHEMA_INVALID", str(path), "path without parent traversal", str(path))
    absolute = Path(os.path.abspath(path))
    if absolute.is_symlink() or any(parent.is_symlink() and not (platform.system() == "Darwin" and str(parent) in ("/tmp", "/var") and str(parent.resolve()) == "/private" + str(parent)) for parent in absolute.parents):
        gate("CTR_SCHEMA_INVALID", str(path), "non-symlink local input", "symlink path component")
    try:
        fd = os.open(absolute, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                gate("CTR_SCHEMA_INVALID", str(path), "regular input file", "non-regular file")
            with os.fdopen(fd, "rb") as file:
                fd = -1
                return file.read()
        finally:
            if fd >= 0:
                os.close(fd)
    except OSError as exc:
        gate("CTR_SCHEMA_INVALID", str(path), "readable regular input file", str(exc))


def load_fixture(path: Path) -> dict:
    try:
        data = json.loads(read_input_bytes(path))
    except ValueError as exc:
        gate("CTR_SCHEMA_INVALID", "fixture", "valid JSON object", str(exc))
    return validate_fixture(data)


def _subgroup_cox_hr(times: list[float], events: list[int], groups: list[int]) -> float:
    """Single binary-covariate Cox partial likelihood with Breslow ties.

    This is a narrow independent back-calculation statistic, not an F09 or
    ProCova model-fitting implementation.
    """
    beta = 0.0
    for _ in range(32):
        score, information = 0.0, 0.0
        for t in sorted({time for time, event in zip(times, events) if event}):
            n0 = sum(time >= t and group == 0 for time, group in zip(times, groups))
            n1 = sum(time >= t and group == 1 for time, group in zip(times, groups))
            deaths = sum(time == t and event for time, event in zip(times, events))
            high_deaths = sum(time == t and event and group for time, event, group in zip(times, events, groups))
            weight = n1 * math.exp(beta)
            probability = weight / (n0 + weight)
            score += high_deaths - deaths * probability
            information += deaths * probability * (1 - probability)
        if information <= 0:
            gate("LIT_HALLUCINATED_CORRELATION", "covariate_outcome_link", "identifiable subgroup HR", information)
        step = max(-1.0, min(1.0, score / information))
        beta += step
        if abs(step) < 1e-10:
            break
    return math.exp(beta)


def _make_002(fixture: dict) -> bytes:
    rng = random.Random(fixture["seed"])
    rows = []
    # This signed v0.1 fixture binds the only nonzero off-diagonal pair to
    # age_years/risk_score. Additional nonzero pairs require a new sampler;
    # current BC-05a independently rejects them rather than inventing links.
    target_rho = fixture["dependence_spec"]["correlation_matrix"][0][1]
    # Gaussian copula: Pearson correlation 2 sin(pi*rho_S/6) yields the
    # declared rank correlation in the continuous bivariate normal case.
    gaussian_rho = 2 * math.sin(math.pi * target_rho / 6)
    for arm in fixture["arms"]:
        records = _arm_survival_records(arm)
        n = len(records)
        age_noise = [rng.gauss(0, 1) for _ in range(n)]
        risk_noise = [gaussian_rho * age_noise[i] + math.sqrt(1 - gaussian_rho ** 2) * rng.gauss(0, 1) for i in range(n)]
        def scale(values: list[float], mean: float, sd: float) -> list[float]:
            observed_mean, observed_sd = statistics.mean(values), statistics.stdev(values)
            return [(value - observed_mean) / observed_sd * sd + mean for value in values]
        age = scale(age_noise, arm["table1"]["age_years"]["mean"], arm["table1"]["age_years"]["sd"])
        risk = scale(risk_noise, arm["table1"]["risk_score"]["mean"], arm["table1"]["risk_score"]["sd"])
        # The subgroup assignment is fixed before writing; it deliberately
        # encodes the declared, moderate event-risk effect in both arms.
        event_indices = [i for i, (_, event) in enumerate(records) if event]
        censor_indices = [i for i, (_, event) in enumerate(records) if not event]
        high_events = round(len(event_indices) * .55)
        times = [time for time, _ in records]
        events = [event for _, event in records]
        target_hr = fixture["covariate_outcome_link"]["subgroup_hr"]
        for _ in range(10000):
            rng.shuffle(event_indices)
            rng.shuffle(censor_indices)
            high = set(event_indices[:high_events] + censor_indices[:n // 2 - high_events])
            observed_hr = _subgroup_cox_hr(times, events, [int(i in high) for i in range(n)])
            if abs(math.log(observed_hr) - math.log(target_hr)) < .055:
                break
        else:
            gate("LIT_HALLUCINATED_CORRELATION", "covariate_outcome_link", target_hr, "subgroup search exhausted")
        paired = list(zip(age, risk))
        for _ in range(1000):
            rng.shuffle(paired)
            if abs(_corr([x for x, _ in paired], [int(i in high) for i in range(n)], True)) < .18 and abs(_corr([y for _, y in paired], [int(i in high) for i in range(n)], True)) < .18:
                break
        else:
            gate("LIT_HALLUCINATED_CORRELATION", "dependence_spec", "uncorrelated undeclared pairs", "sampling exhausted")
        for i, ((time, event), (age_value, risk_value)) in enumerate(zip(records, paired)):
            rows.append([f"SYN-{arm['arm_id']}-{i + 1:03d}", arm["arm_id"], f"{time:.6f}", event, "2020-01-01", f"{age_value:.6f}", f"{risk_value:.6f}", int(i in high)])
    return _csv_bytes(LIT002_COLUMNS, rows)


def backcalc_002(data: bytes, fixture: dict) -> dict:
    rows = _read_csv(data, LIT002_COLUMNS, "outputs/syn_ipd.csv")
    if len({row["subject_id"] for row in rows}) != len(rows) or any(not row["subject_id"] for row in rows):
        gate("LIT_BACKCALC_TABLE1_EXCEEDED", "outputs/syn_ipd.csv.subject_id", "unique nonempty IDs", "duplicates or blanks")
    checks = []
    for arm in fixture["arms"]:
        arm_rows = [row for row in rows if row["arm"] == arm["arm_id"]]
        base = "arms." + arm["arm_id"]
        checks.append(_check("BC-01a", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", base + ".n", arm["n"], len(arm_rows), 0))
        events = []
        times = []
        groups = []
        variables = {name: [] for name in fixture["dependence_spec"]["variables"]}
        for index, row in enumerate(arm_rows):
            path = f"outputs/syn_ipd.csv.{arm['arm_id']}[{index}]"
            if row["event"] not in ("0", "1") or row["subgroup_high"] not in ("0", "1") or row["index_date"] != "2020-01-01":
                gate("LIT_BACKCALC_SURVIVAL_EXCEEDED", path, "binary event/subgroup and frozen time zero", row)
            event = int(row["event"])
            time = _number(row["time"], path + ".time")
            if time < 0:
                gate("LIT_BACKCALC_SURVIVAL_EXCEEDED", path + ".time", "nonnegative", time)
            events.append(event); times.append(time)
            groups.append(int(row["subgroup_high"]))
            for name in variables:
                variables[name].append(_number(row[name], path + "." + name))
        checks.append(_check("BC-01b", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", base + ".reported_events", arm["reported_events"], sum(events), max(2, math.ceil(.02 * arm["reported_events"]))))
        for point in arm["number_at_risk"]:
            checks.append(_check("BC-01a", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", base + f".number_at_risk[{point['time']}]", point["n"], sum(time >= point["time"] for time in times), 0))
        survival, median = 1.0, None
        steps = []
        for t in sorted({time for time, event in zip(times, events) if event}):
            survival *= 1 - sum(time == t and event for time, event in zip(times, events)) / sum(time >= t for time in times)
            steps.append((t, survival))
            if median is None and survival <= .5:
                median = t
        for point in arm["km_points"][1:]:
            observed = next((s for t, s in reversed(steps) if t <= point["time"]), 1.0)
            checks.append(_check("BC-02a", "LIT_BACKCALC_SURVIVAL_EXCEEDED", base + f".km_points[{point['time']}]", point["survival"], observed, .02))
        checks.append(_check("BC-02b", "LIT_BACKCALC_SURVIVAL_EXCEEDED", base + ".reported_median", arm["reported_median"], median if median is not None else float("nan"), max(.03 * arm["reported_median"], .5)))
        for name in ("age_years", "risk_score"):
            spec = arm["table1"][name]
            checks.append(_check("BC-04a", "LIT_BACKCALC_TABLE1_EXCEEDED", base + ".table1." + name + ".mean", spec["mean"], statistics.mean(variables[name]), max(.02 * abs(spec["mean"]), .05 * spec["sd"])))
            checks.append(_check("BC-04a", "LIT_BACKCALC_TABLE1_EXCEEDED", base + ".table1." + name + ".sd", spec["sd"], statistics.stdev(variables[name]), .05 * spec["sd"]))
        checks.append(_check("BC-04c", "LIT_BACKCALC_TABLE1_EXCEEDED", base + ".table1.subgroup_high.proportion", arm["table1"]["subgroup_high"]["proportion"], statistics.mean(groups), .015))
        matrix = fixture["dependence_spec"]["correlation_matrix"]
        names = fixture["dependence_spec"]["variables"]
        for i, left in enumerate(names):
            for j in range(i + 1, len(names)):
                right = names[j]
                rho = _corr(variables[left], variables[right], True)
                tolerance = max(.05, 2.5 / math.sqrt(len(arm_rows))) if matrix[i][j] else max(.10, 3 / math.sqrt(len(arm_rows)))
                checks.append(_check("BC-05a", "LIT_HALLUCINATED_CORRELATION", base + f".dependence_spec.{left}__{right}", matrix[i][j], rho, tolerance))
        observed_hr = _subgroup_cox_hr(times, events, groups)
        declared = fixture["covariate_outcome_link"]["subgroup_hr"]
        checks.append(_check("BC-05b", "LIT_HALLUCINATED_CORRELATION", base + ".covariate_outcome_link.subgroup_hr", math.log(declared), math.log(observed_hr), .08))
    if len(rows) != sum(arm["n"] for arm in fixture["arms"]):
        gate("LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", "outputs/syn_ipd.csv.arm", "only declared arms", len(rows))
    return {"schema_version": "vd.lit_ipd.backcalc/0.1", "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "disclaimer": DISCLAIMER, "literature_id": fixture["literature_id"], "passed": True, "checks": checks}


def _make_003(fixture: dict) -> dict[str, bytes]:
    rng = random.Random(fixture["seed"])
    subject_rows, outcome_rows, score_rows = [], [], []
    n = fixture["subjects_per_arm"]
    rho = fixture["visit_autocorrelation"]
    for arm in (0, 1):
        for i in range(n):
            subject_id = f"SYN-LONG-{arm}-{i + 1:03d}"
            age = 60 + 9 * rng.gauss(0, 1)
            baseline_risk = .4 * (age - 60)
            subject_rows.append([subject_id, arm, f"{age:.6f}"])
            residual = rng.gauss(0, 1)
            for visit in fixture["visits"]:
                if visit:
                    residual = rho * residual + math.sqrt(1 - rho * rho) * rng.gauss(0, 1)
                outcome = 100 + baseline_risk + 2 * visit + arm * fixture["arm_effect_per_visit"] * visit + fixture["outcome_sd"] * residual
                missing = visit > 0 and rng.random() < fixture["missing_rate"]
                outcome_rows.append([subject_id, visit, "" if missing else f"{outcome:.6f}"])
                score_rows.append([subject_id, visit, f"{100 + baseline_risk + 2 * visit:.6f}"])
    return {
        "outputs/subjects.csv": _csv_bytes(["subject_id", "arm", "age_years"], subject_rows),
        "outputs/outcomes.csv": _csv_bytes(["subject_id", "visit", "outcome"], outcome_rows),
        "outputs/scores.csv": _csv_bytes(SCORE_COLUMNS, score_rows),
    }


def backcalc_003(files: dict[str, bytes], fixture: dict) -> dict:
    subjects = _read_csv(files["outputs/subjects.csv"], ["subject_id", "arm", "age_years"], "outputs/subjects.csv")
    outcomes = _read_csv(files["outputs/outcomes.csv"], ["subject_id", "visit", "outcome"], "outputs/outcomes.csv")
    scores = _read_csv(files["outputs/scores.csv"], SCORE_COLUMNS, "outputs/scores.csv")
    n = fixture["subjects_per_arm"]
    visits = fixture["visits"]
    ids = sorted({row["subject_id"] for row in subjects})
    if len(subjects) != 2 * n or len(ids) != len(subjects) or not ids or {row["arm"] for row in subjects} != {"0", "1"} or any(not row["subject_id"].strip() or not math.isfinite(_number(row["age_years"], "outputs/subjects.csv.age_years")) for row in subjects):
        gate("LIT_BACKCALC_TABLE1_EXCEEDED", "outputs/subjects.csv", "unique two-arm subjects with finite baseline", len(subjects))
    expected = {(subject_id, str(visit)) for subject_id in ids for visit in visits}
    outcome_keys = [(row["subject_id"], row["visit"]) for row in outcomes]
    score_keys = [(row["subject_id"], row["visit"]) for row in scores]
    if len(outcome_keys) != len(set(outcome_keys)) or set(outcome_keys) != expected or len(score_keys) != len(set(score_keys)) or set(score_keys) != expected:
        gate("CTR_SCHEMA_INVALID", "outputs/scores.csv", "full unique subject x planned visit Cartesian product", {"outcomes": len(outcomes), "scores": len(scores), "expected": len(expected)})
    values: dict[tuple[str, str], float | None] = {}
    for row in outcomes:
        values[(row["subject_id"], row["visit"])] = _number(row["outcome"], "outputs/outcomes.csv.outcome") if row["outcome"] else None
    for row in scores:
        _number(row["predicted_control"], "outputs/scores.csv.predicted_control")
    if any(values[(subject_id, "0")] is None for subject_id in ids):
        gate("CTR_SCHEMA_INVALID", "outputs/outcomes.csv.visit0", "observed baseline", "missing")
    checks = []
    for visit in visits:
        present = [values[(subject_id, str(visit))] for subject_id in ids if values[(subject_id, str(visit))] is not None]
        if len(present) < n:
            gate("LIT_BACKCALC_TABLE1_EXCEEDED", f"outcomes.visit{visit}", "at least half observed", len(present))
        expected_mean = 100 + 2 * visit + fixture["arm_effect_per_visit"] * visit / 2
        checks.append(_check("BC-LONG-MEAN", "LIT_BACKCALC_TABLE1_EXCEEDED", f"outcomes.visit{visit}.mean", expected_mean, statistics.mean(present), 3.5))
        # outcome_sd is the latent residual SD (10), while marginal SD also
        # includes baseline-age and arm-shift variance (~10.6-10.9 here).
        checks.append(_check("BC-LONG-SD", "LIT_BACKCALC_TABLE1_EXCEEDED", f"outcomes.visit{visit}.sd", fixture["outcome_sd"], statistics.stdev(present), 3.5))
        if visit:
            missing = (len(ids) - len(present)) / len(ids)
            checks.append(_check("BC-LONG-MISSING", "LIT_BACKCALC_TABLE1_EXCEEDED", f"outcomes.visit{visit}.missing_rate", fixture["missing_rate"], missing, .05))
    for left, right in zip(visits, visits[1:]):
        pairs = [(values[(subject_id, str(left))], values[(subject_id, str(right))]) for subject_id in ids if values[(subject_id, str(left))] is not None and values[(subject_id, str(right))] is not None]
        correlation = _corr([a for a, _ in pairs], [b for _, b in pairs])
        # Shared age effect raises observed marginal r (~.69-.71) above the
        # latent AR(1) parameter .65; the declared .15 gate covers this gap.
        checks.append(_check("BC-LONG-CORR", "LIT_HALLUCINATED_CORRELATION", f"outcomes.visit{left}__{right}", fixture["visit_autocorrelation"], correlation, .15))
    return {"schema_version": "vd.lit_ipd.backcalc/0.1", "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "disclaimer": DISCLAIMER, "literature_id": fixture["literature_id"], "passed": True, "checks": checks, "score_manifest": fixture["score_manifest"]}


def _primary_metrics_002(data: bytes) -> dict[str, str]:
    rows = _read_csv(data, LIT002_COLUMNS, "outputs/syn_ipd.csv")
    values = {}
    for arm in ("arm_exp", "arm_ctrl"):
        group = [row for row in rows if row["arm"] == arm]
        events = sum(int(row["event"]) for row in group)
        values[f"{arm}.subjects"] = str(len(group))
        values[f"{arm}.events"] = str(events)
        values[f"{arm}.event_pct"] = f"{100 * events / len(group):.1f}%"
        steps, survival = [], 1.0
        for t in sorted({float(row["time"]) for row in group if row["event"] == "1"}):
            survival *= 1 - sum(float(row["time"]) == t and row["event"] == "1" for row in group) / sum(float(row["time"]) >= t for row in group)
            steps.append((t, survival))
        median = next((time for time, level in steps if level <= .5), None)
        values[f"{arm}.median"] = f"{median:.1f}" if median is not None else "NA"
    return values


def _primary_metrics_003(files: dict[str, bytes], fixture: dict) -> dict[str, str]:
    outcomes = _read_csv(files["outputs/outcomes.csv"], ["subject_id", "visit", "outcome"], "outputs/outcomes.csv")
    values = {"subjects": str(2 * fixture["subjects_per_arm"])}
    for visit in fixture["visits"]:
        observed = [float(row["outcome"]) for row in outcomes if row["visit"] == str(visit) and row["outcome"]]
        values[f"visit{visit}.observed"] = str(len(observed))
        values[f"visit{visit}.mean"] = f"{statistics.mean(observed):.2f}"
    return values


def _report(metrics: dict[str, str], literature_id: str) -> bytes:
    lines = [f"# {literature_id} — SYNTHETIC_ONLY / NOT_FOR_CLINICAL_DECISION", "", DISCLAIMER, "", "拟议设计门槛，非临床效力声称。", ""]
    lines += [f"- {key}: <!-- metric:{key} -->{value}<!-- /metric -->" for key, value in metrics.items()]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _snapshot() -> dict:
    snapshot = {"schema_version": "vd.semantic/0.1", "metrics": [
        {"metric_id": VERIFIED_METRIC, "status": "verified", "knowledge_origin": "modeled"},
        {"metric_id": "metric.rws.synthetic_survival@1.0.0", "status": "verified", "knowledge_origin": "modeled"},
        {"metric_id": "metric.rws.syn_os_survival_draft@0.1.0", "status": "draft", "knowledge_origin": "learned"},
    ], "aliases": {}, "vqrs": {}}
    snapshot["snapshot_sha256"] = content_hash(snapshot, "snapshot_sha256")
    return snapshot


def _contract(fixture: dict, snapshot: dict) -> dict:
    contract = {"schema_version": "vd.contract/0.1", "state": "LOCKED", "mode": "generation", "rigor": "confirmatory", "seed": fixture["seed"], "fixture_content_sha256": fixture["fixture_content_sha256"], "semantic_snapshot_sha256": snapshot["snapshot_sha256"], "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS}
    contract["contract_sha256"] = content_hash(contract, "contract_sha256")
    return contract


def build_outputs(fixture: dict) -> dict[str, bytes]:
    if fixture["literature_id"].endswith("002"):
        csv_data = _make_002(fixture)
        receipt = backcalc_002(csv_data, fixture)
        files = {"outputs/syn_ipd.csv": csv_data}
        metrics = _primary_metrics_002(csv_data)
    else:
        files = _make_003(fixture)
        receipt = backcalc_003(files, fixture)
        metrics = _primary_metrics_003(files, fixture)
    files["outputs/backcalc_receipt.json"] = json_file_bytes(receipt)
    files["outputs/primary_metrics.json"] = json_file_bytes(metrics)
    files["outputs/report_rendered.md"] = _report(metrics, fixture["literature_id"])
    files["outputs/.vd_dataset_manifest.json"] = json_file_bytes({"schema_version": "vd.dataset_manifest/0.1", "literature_id": fixture["literature_id"], "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "disclaimer": DISCLAIMER, "file_hashes": {name: sha256_bytes(data) for name, data in files.items() if name.endswith(".csv")}})
    return files


def _bundle_files(fixture: dict) -> dict[str, bytes]:
    snapshot = _snapshot()
    contract = _contract(fixture, snapshot)
    files = {"inputs/pseudo_literature.json": json_file_bytes(fixture), "inputs/semantic_snapshot.json": json_file_bytes(snapshot), "inputs/generation_contract.json": json_file_bytes(contract)}
    with _offline_guard():
        files.update(build_outputs(fixture))
    manifest = {"schema_version": "vd.replay/0.1", "fixture_id": fixture["literature_id"], "seed": fixture["seed"], "SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, "environment_fingerprint": {"python_version": platform.python_version(), "generator": "stdlib-random-v1"}, "files": {name: sha256_bytes(data) for name, data in sorted(files.items())}}
    manifest["manifest_sha256"] = content_hash(manifest, "manifest_sha256")
    manifest_bytes = json_file_bytes(manifest)
    files["bundle_manifest.json"] = manifest_bytes
    files["bundle_manifest.sha256"] = (sha256_bytes(manifest_bytes) + "\n").encode("ascii")
    return files


def generate(output: Path, fixture_path: Path, metric_id: str = VERIFIED_METRIC, seed: int | None = None) -> dict:
    fixture = load_fixture(fixture_path)
    if seed is not None and (type(seed) is not int or seed < 0 or seed != fixture["seed"]):
        gate("LIT_SEED_NOT_FIXED", "generation_contract.seed", fixture["seed"], seed)
    snapshot = _snapshot()
    validate_semantics({key: snapshot[key] for key in ("schema_version", "metrics", "aliases", "vqrs")}, {"metric_ref": metric_id, "mode": "generation", "rigor": "confirmatory", "index_date": "2020-01-01"})
    files = _bundle_files(fixture)
    target = _assert_safe_output_path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".t147-stage-", dir=target.parent))
    try:
        for name, data in files.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        os.rename(stage, target)
    finally:
        if stage.exists():
            import shutil
            shutil.rmtree(stage)
    return {"literature_id": fixture["literature_id"], "bundle": str(target), "backcalc_passed": True, "rows": sum(arm["n"] for arm in fixture["arms"]) if fixture["literature_id"].endswith("002") else 2 * fixture["subjects_per_arm"], "passed": True}


def is_slice2_bundle(bundle: Path) -> bool:
    root = _bundle_root(bundle)
    data = _read_bundle_file(root, "bundle_manifest.json", "sealed manifest")
    try:
        manifest = json.loads(data)
    except (ValueError, TypeError):
        return False
    return isinstance(manifest, dict) and isinstance(manifest.get("fixture_id"), str) and manifest["fixture_id"] in FIXTURES


def replay(bundle: Path, *, environment_override: dict | None = None, strict_environment: bool = False) -> dict:
    root = _bundle_root(bundle)
    manifest_data = _read_bundle_file(root, "bundle_manifest.json", "sealed manifest")
    seal = _read_bundle_file(root, "bundle_manifest.sha256", "detached seal")
    if seal != (sha256_bytes(manifest_data) + "\n").encode("ascii"):
        gate("HASH_TAMPERED", "bundle_manifest.sha256", sha256_bytes(manifest_data), seal.hex(), "RPL-R01")
    try:
        manifest = json.loads(manifest_data)
    except (ValueError, TypeError) as exc:
        gate("HASH_TAMPERED", "bundle_manifest.json", "valid object", str(exc), "RPL-R01")
    strict_object(manifest, {"schema_version", "fixture_id", "seed", "SYNTHETIC_FIXTURE", "watermarks", "environment_fingerprint", "files", "manifest_sha256"}, set(), "bundle_manifest.json", "REPLAY_MISMATCH")
    if manifest["manifest_sha256"] != content_hash(manifest, "manifest_sha256"):
        gate("HASH_TAMPERED", "bundle_manifest.json", content_hash(manifest, "manifest_sha256"), manifest["manifest_sha256"], "RPL-R01")
    fixture_id = manifest["fixture_id"]
    if not isinstance(fixture_id, str) or fixture_id not in FIXTURES or manifest["schema_version"] != "vd.replay/0.1" or manifest["SYNTHETIC_FIXTURE"] is not True or manifest["watermarks"] != WATERMARKS:
        gate("REPLAY_MISMATCH", "bundle_manifest.json", "supported watermarked Slice 2 bundle", manifest, "RPL-R02")
    files_manifest = strict_object(manifest["files"], EXPECTED_PATHS[fixture_id], set(), "bundle_manifest.json.files", "REPLAY_MISMATCH")
    frozen = {}
    for name, expected in files_manifest.items():
        raw = _read_bundle_file(root, name, expected)
        if sha256_bytes(raw) != expected:
            gate("HASH_TAMPERED", name, expected, sha256_bytes(raw), "RPL-R01")
        frozen[name] = raw
    def frozen_object(name: str) -> dict:
        try:
            value = json.loads(frozen[name])
        except (ValueError, TypeError) as exc:
            gate("REPLAY_MISMATCH", name, "JSON object", str(exc), "RPL-R03")
        return strict_object(value, set(), set(value) if isinstance(value, dict) else set(), name, "REPLAY_MISMATCH")
    fixture = validate_fixture(frozen_object("inputs/pseudo_literature.json"))
    snapshot = frozen_object("inputs/semantic_snapshot.json")
    strict_object(snapshot, {"schema_version", "metrics", "aliases", "vqrs", "snapshot_sha256"}, set(), "inputs/semantic_snapshot.json", "REPLAY_MISMATCH")
    if snapshot["snapshot_sha256"] != content_hash(snapshot, "snapshot_sha256"):
        gate("HASH_TAMPERED", "inputs/semantic_snapshot.json", content_hash(snapshot, "snapshot_sha256"), snapshot["snapshot_sha256"])
    contract = frozen_object("inputs/generation_contract.json")
    strict_object(contract, {"schema_version", "state", "mode", "rigor", "seed", "fixture_content_sha256", "semantic_snapshot_sha256", "SYNTHETIC_FIXTURE", "watermarks", "contract_sha256"}, set(), "inputs/generation_contract.json", "REPLAY_MISMATCH")
    if contract != _contract(fixture, snapshot) or manifest["seed"] != contract["seed"]:
        gate("CTR_SCHEMA_INVALID", "inputs/generation_contract.json", "locked signed synthetic contract", contract)
    metrics = frozen_object("outputs/primary_metrics.json")
    if not all(isinstance(value, str) for value in metrics.values()):
        gate("REPLAY_MISMATCH", "outputs/primary_metrics.json", "string-valued source result table", metrics)
    report = frozen["outputs/report_rendered.md"].decode("utf-8")
    try:
        check_report(report, metrics)
    except GateError as exc:
        raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL_REPORT_BACKCALC_MISMATCH", exc.diagnostic["field_path"], exc.diagnostic["evidence"]["expected"], exc.diagnostic["evidence"]["actual"], "Restore the rendered report from the sealed primary metrics table.") from exc
    with _offline_guard():
        regenerated = build_outputs(fixture)
    if frozen["outputs/primary_metrics.json"] != regenerated["outputs/primary_metrics.json"]:
        original_metrics = json.loads(regenerated["outputs/primary_metrics.json"])
        for name, original in original_metrics.items():
            observed = metrics.get(name)
            try:
                expected_number = float(original.rstrip("%"))
                observed_number = float(observed.rstrip("%"))
            except (AttributeError, TypeError, ValueError):
                continue
            tolerance = 0 if name.endswith((".events", ".subjects", ".observed")) or name == "subjects" else 1e-8
            if abs(observed_number - expected_number) > tolerance:
                raise GateError("REPLAY_MISMATCH", "VD-MVP-04", "RPL-R04", "outputs/primary_metrics.json." + name, expected_number, observed_number, "Restore the frozen numerical output from reviewed inputs.", tolerance=tolerance)
    for name, data in regenerated.items():
        if frozen[name] != data:
            gate("REPLAY_MISMATCH", name, sha256_bytes(data), sha256_bytes(frozen[name]), "RPL-R04")
    current = environment_override if environment_override is not None else {"python_version": platform.python_version(), "generator": "stdlib-random-v1"}
    drift = current != manifest["environment_fingerprint"]
    if strict_environment and drift:
        gate("REPLAY_MISMATCH", "environment_fingerprint", "frozen environment", current, "RPL-R04")
    return {"verdict": "REPLAY_EXACT" if not drift else "REPLAY_WITHIN_TOLERANCE", "environment_status": "MATCH" if not drift else "ENV_DRIFT_WARN", "files_verified": len(frozen), "outputs_byte_exact": True, "backcalc_passed": True, "bundle": str(root)}


def backcalc_bundle(bundle: Path) -> dict:
    root = _bundle_root(bundle)
    fixture = validate_fixture(json.loads(_read_bundle_file(root, "inputs/pseudo_literature.json", "fixture")))
    if fixture["literature_id"].endswith("002"):
        return backcalc_002(_read_bundle_file(root, "outputs/syn_ipd.csv", "CSV"), fixture)
    files = {name: _read_bundle_file(root, name, "CSV") for name in ("outputs/subjects.csv", "outputs/outcomes.csv", "outputs/scores.csv")}
    return backcalc_003(files, fixture)
