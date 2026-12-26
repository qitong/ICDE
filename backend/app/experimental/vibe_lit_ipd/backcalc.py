"""Independent CSV-only Kaplan-Meier and Table 1 recalculation gate."""

from __future__ import annotations

import csv
import io
import math
import statistics

from . import DISCLAIMER, TOLERANCE_STATUS, WATERMARKS
from .common import GateError


def _check(rule: str, code: str, path: str, expected: object, actual: object, tolerance: float, action: str) -> dict:
    finite_numbers = (isinstance(actual, (int, float)) and isinstance(expected, (int, float))
                      and math.isfinite(actual) and math.isfinite(expected))
    difference = abs(actual - expected) if finite_numbers else None
    safe_actual = repr(actual) if isinstance(actual, float) and not math.isfinite(actual) else actual
    result = {
        "rule_id": rule, "field_path": path, "expected": expected, "actual": safe_actual,
        "difference": difference, "tolerance": tolerance, "passed": difference is not None and difference <= tolerance + 1e-12,
    }
    if not result["passed"]:
        raise GateError(code, "VD-MVP-03", rule, path, expected, safe_actual, action, tolerance=tolerance)
    return result


def _pearson(left: list[float], right: list[float]) -> float:
    mean_left, mean_right = statistics.mean(left), statistics.mean(right)
    centered_left = [value - mean_left for value in left]
    centered_right = [value - mean_right for value in right]
    numerator = sum(a * b for a, b in zip(centered_left, centered_right))
    denominator = math.sqrt(sum(a * a for a in centered_left) * sum(b * b for b in centered_right))
    return numerator / denominator if denominator else float("nan")


def verify_csv(csv_bytes: bytes, fixture: dict) -> dict:
    """Recompute from serialized CSV; no generator counts or sampled arrays are trusted."""
    columns = ["subject_id", "arm", "index_date", "time", "event", "age_years", "sex_female", "ecog_1"]
    try:
        reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
        rows = list(reader)
    except (UnicodeError, csv.Error) as exc:
        raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-CSV", "outputs/syn_ipd.csv", "valid UTF-8 CSV", str(exc), "Inspect the synthetic CSV serialization and rerun generation.") from exc
    if reader.fieldnames != columns:
        raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-CSV", "outputs/syn_ipd.csv.header", columns, reader.fieldnames, "Restore the controlled synthetic CSV columns and order.")
    subject_ids: set[str] = set()
    for index, row in enumerate(rows):
        prefix = f"outputs/syn_ipd.csv.rows[{index}]"
        if None in row:
            raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-CSV", prefix, "exactly eight CSV fields", row[None], "Remove extra CSV fields and regenerate the synthetic dataset.")
        subject_id = row.get("subject_id")
        if not subject_id or not subject_id.strip() or subject_id in subject_ids:
            raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-ID", f"{prefix}.subject_id", "nonempty globally unique subject_id", subject_id, "Assign a unique synthetic subject ID to every row and regenerate the dataset.")
        subject_ids.add(subject_id)
        if row.get("event") not in ("0", "1"):
            raise GateError("LIT_BACKCALC_SURVIVAL_EXCEEDED", "VD-MVP-03", "BC-01b", f"{prefix}.event", "strict integer 0 or 1", row.get("event"), "Correct the synthetic event encoding to 0 or 1 and rerun back calculation.")
        row["event"] = int(row["event"])
        try:
            time = float(row["time"])
        except (TypeError, ValueError) as exc:
            raise GateError("LIT_BACKCALC_SURVIVAL_EXCEEDED", "VD-MVP-03", "BC-02a", f"{prefix}.time", "finite nonnegative time", row.get("time"), "Correct the synthetic survival time and rerun back calculation.") from exc
        if not math.isfinite(time) or time < 0:
            raise GateError("LIT_BACKCALC_SURVIVAL_EXCEEDED", "VD-MVP-03", "BC-02a", f"{prefix}.time", "finite nonnegative time", row.get("time"), "Correct the synthetic survival time and rerun back calculation.")
        row["time"] = time
        try:
            age = float(row["age_years"])
        except (TypeError, ValueError) as exc:
            raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-04a", f"{prefix}.age_years", "finite age_years", row.get("age_years"), "Correct the synthetic continuous covariate and rerun back calculation.") from exc
        if not math.isfinite(age):
            raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-04a", f"{prefix}.age_years", "finite age_years", row.get("age_years"), "Correct the synthetic continuous covariate and rerun back calculation.")
        row["age_years"] = age
        for name in ("sex_female", "ecog_1"):
            if row.get(name) not in ("0", "1"):
                raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-04c", f"{prefix}.{name}", "strict binary 0 or 1", row.get(name), "Correct the synthetic binary covariate and rerun back calculation.")
            row[name] = int(row[name])
    checks: list[dict] = []
    for arm in fixture["arms"]:
        arm_id = arm["arm_id"]
        arm_rows = [row for row in rows if row.get("arm") == arm_id]
        prefix = f"arms.{arm_id}"
        checks.append(_check("BC-01a", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", f"{prefix}.n", arm["n"], len(arm_rows), 0, "Inspect arm labels and regenerate the full synthetic cohort."))
        events = sum(int(row["event"]) for row in arm_rows)
        declared_events = arm["reported_events"]
        checks.append(_check("BC-01b", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", f"{prefix}.reported_events", declared_events, events, max(2, math.ceil(.02 * declared_events)), "Review interval events and the declared synthetic total; regenerate the bundle."))
        for point in arm["number_at_risk"]:
            observed_risk = sum(float(row["time"]) >= point["time"] for row in arm_rows)
            checks.append(_check("BC-01a", "LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", f"{prefix}.number_at_risk[{point['time']}].n", point["n"], observed_risk, 0, "Reconcile the interval censoring and Number-at-Risk grid; regenerate the bundle."))
        times = sorted({float(row["time"]) for row in arm_rows if int(row["event"]) == 1})
        survival = 1.0
        median = None
        survival_steps = []
        for time in times:
            risk = sum(float(row["time"]) >= time for row in arm_rows)
            deaths = sum(float(row["time"]) == time and int(row["event"]) == 1 for row in arm_rows)
            survival *= 1 - deaths / risk
            survival_steps.append((time, survival))
            if median is None and survival <= .5:
                median = time
        for point in arm["km_points"][1:]:
            observed = next((level for time, level in reversed(survival_steps) if time <= point["time"]), 1.0)
            checks.append(_check("BC-02a", "LIT_BACKCALC_SURVIVAL_EXCEEDED", f"{prefix}.km_points[{point['time']}].survival", point["survival"], observed, .02, "Inspect KM coordinates, risk counts, and event timing; correct the synthetic summary or reconstruction."))
        expected_median = arm["reported_median"]
        checks.append(_check("BC-02b", "LIT_BACKCALC_SURVIVAL_EXCEEDED", f"{prefix}.reported_median", expected_median, median, max(.03 * expected_median, .5), "Inspect the declared median and first KM crossing of 0.5; regenerate after correction."))
        for name, spec in arm["table1"].items():
            if "mean" in spec:
                values = [float(row[name]) for row in arm_rows]
                observed_mean, observed_sd = statistics.mean(values), statistics.stdev(values)
                checks.append(_check("BC-04a", "LIT_BACKCALC_TABLE1_EXCEEDED", f"{prefix}.table1.{name}.mean", spec["mean"], observed_mean, max(.02 * abs(spec["mean"]), .05 * spec["sd"]), "Inspect the synthetic Table 1 mean, CSV values, and declared generation parameters."))
                checks.append(_check("BC-04a", "LIT_BACKCALC_TABLE1_EXCEEDED", f"{prefix}.table1.{name}.sd", spec["sd"], observed_sd, .05 * spec["sd"], "Inspect the synthetic Table 1 SD and CSV values; regenerate after correction."))
            else:
                values = [int(row[name]) for row in arm_rows]
                if any(value not in (0, 1) for value in values):
                    raise GateError("LIT_BACKCALC_TABLE1_EXCEEDED", "VD-MVP-03", "BC-04c", f"{prefix}.table1.{name}.categories", "binary 0/1", sorted(set(values)), "Correct categorical CSV coding and regenerate the synthetic bundle.")
                counts = {"0": values.count(0), "1": values.count(1)}
                checks.append(_check("BC-04c", "LIT_BACKCALC_TABLE1_EXCEEDED", f"{prefix}.table1.{name}.frequency_sum", len(arm_rows), sum(counts.values()), 0, "Correct categorical counts so every synthetic subject has one category."))
                checks.append(_check("BC-04c", "LIT_BACKCALC_TABLE1_EXCEEDED", f"{prefix}.table1.{name}.proportion", spec["proportion"], counts["1"] / len(arm_rows), .015, "Inspect the synthetic Table 1 proportion and generated binary frequency."))
        names = list(arm["table1"])
        if fixture["dependence_spec"]["mode"] != "explicit_independent":
            raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R09", "dependence_spec.mode", "explicit_independent", fixture["dependence_spec"]["mode"], "Use the declared independent Slice 1 sampling mode.")
        for left_index, left_name in enumerate(names):
            for right_name in names[left_index + 1:]:
                left = [float(row[left_name]) for row in arm_rows]
                right = [float(row[right_name]) for row in arm_rows]
                correlation = _pearson(left, right)
                checks.append(_check("BC-05a", "LIT_HALLUCINATED_CORRELATION", f"{prefix}.dependence_spec.{left_name}__{right_name}.abs_pearson_r", 0, abs(correlation), fixture["dependence_spec"]["max_abs_pearson_r"], "Review the independent sampling assumption and synthetic covariate assignment."))
        for name in names:
            covariate = [float(row[name]) for row in arm_rows]
            for outcome in ("time", "event"):
                outcomes = [float(row[outcome]) for row in arm_rows]
                correlation = _pearson(covariate, outcomes)
                checks.append(_check("BC-05b", "LIT_HALLUCINATED_CORRELATION", f"{prefix}.dependence_spec.{name}__{outcome}.abs_pearson_r", 0, abs(correlation), fixture["dependence_spec"]["max_abs_pearson_r"], "Review the no-covariate-outcome-link assumption and synthetic row assignment."))
    unknown_arms = sorted(set(row["arm"] for row in rows) - {arm["arm_id"] for arm in fixture["arms"]})
    if unknown_arms:
        raise GateError("LIT_BACKCALC_N_OR_EVENTS_EXCEEDED", "VD-MVP-03", "BC-01a", "outputs/syn_ipd.csv.arm", "registered synthetic arms", unknown_arms, "Remove unknown arm rows and regenerate the bundle.")
    return {
        "schema_version": "vd.lit_ipd.backcalc/0.1", "SYNTHETIC_FIXTURE": True,
        "watermarks": WATERMARKS, "disclaimer": DISCLAIMER,
        "tolerance_status": TOLERANCE_STATUS, "passed": True,
        "literature_id": fixture["literature_id"], "checks": checks,
    }
