"""F09-R1 SYN-only black-box acceptance tests aligned with frozen contract and R survival 3.8-12 oracle."""

import hashlib
import io
import json
import math
import stat

import pandas as pd
import pytest

from tests.test_c26_baseline_preview import sqlite_state, syn_env  # noqa: F401


def _csv_bytes_exact(rows: list[dict], columns: list[str]) -> bytes:
    df = pd.DataFrame(rows, columns=columns)
    return df.to_csv(index=False, lineterminator="\n").encode("utf-8")


def _syn16_rows() -> list[dict]:
    arms = {
        "A": [(1, 1, 0), (2, 1, 1), (2, 0, 0), (3, 1, 1), (4, 0, 1), (5, 1, 0), (6, 0, 1), (8, 1, 0)],
        "B": [(1, 0, 1), (2, 1, 0), (3, 0, 0), (4, 1, 1), (4, 0, 0), (6, 1, 1), (7, 1, 1), (8, 0, 0)],
    }
    rows = []
    for arm, vals in arms.items():
        for idx, (t, ev, x) in enumerate(vals, start=1):
            rows.append(
                {
                    "USUBJID": f"SYN-{arm}-{idx:02d}",
                    "ARM": arm,
                    "AVAL": str(t),
                    "CNSR": str(1 - ev),
                    "X": str(x),
                }
            )
    return rows


def _syn120_rows() -> list[dict]:
    rows = []
    for arm in ("A", "B"):
        for i in range(1, 61):
            t = (1 if arm == "A" else 2) + (i - 1) % 20
            ev = int(i % (5 if arm == "A" else 4) != 0)
            rows.append(
                {
                    "USUBJID": f"SYN-{arm}-{i:03d}",
                    "ARM": arm,
                    "AVAL": str(t),
                    "CNSR": str(1 - ev),
                    "X": str(i % 2),
                }
            )
    return rows


def _syn_cross_rows() -> list[dict]:
    rows = []
    for i in range(60):
        t = (1 + i % 5) if i < 30 else 12
        ev = 1 if i < 30 else 0
        rows.append({"USUBJID": f"SYN-A-{i+1:03d}", "ARM": "A", "AVAL": str(t), "CNSR": str(1 - ev), "X": str(i % 2)})
    for i in range(60):
        t = 12 if i < 20 else (7 + (i - 20) % 5)
        ev = 0 if i < 20 else 1
        rows.append({"USUBJID": f"SYN-B-{i+1:03d}", "ARM": "B", "AVAL": str(t), "CNSR": str(1 - ev), "X": str(i % 2)})
    return rows


def _upload_survival_table(
    client,
    rows: list[dict],
    *,
    name: str = "SYN_ADTTE",
    columns: list[str] | None = None,
    codebook_patch: list[dict] | None = None,
    project_id: str | None = None,
):
    pid = project_id or client.post("/api/projects", json={"name": f"SYN-F09-{name}"}).json()["id"]
    ds = client.post(
        "/api/datasets",
        json={"name": name, "project_id": pid, "patient_id_column": "USUBJID"},
    ).json()
    ds_id = ds["id"]
    cols = columns or list(rows[0].keys())
    raw_bytes = _csv_bytes_exact(rows, cols)
    uploaded = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=[("files", (f"{name}.csv", io.BytesIO(raw_bytes), "text/csv"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    file_info = uploaded.json()[0]
    fid = file_info["id"]
    if codebook_patch is None:
        codebook_patch = [
            {"column_name": col, "effective_data_type": "identifier", "clinical_role": "primary_key"}
            if col == "USUBJID"
            else {"column_name": col, "effective_data_type": "numeric"}
            if col in ("AVAL", "X")
            else {"column_name": col, "effective_data_type": "categorical"}
            for col in cols
        ]
    resp = client.patch(
        f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={fid}",
        json={"variables": codebook_patch},
    )
    assert resp.status_code == 200, resp.text
    return pid, ds_id, fid, file_info["file_name"], raw_bytes


def _sap_payload(pid: str, ds_id: str, fid: str, **overrides) -> dict:
    payload = {
        "project_id": pid,
        "dataset_id": ds_id,
        "file_id": fid,
        "analysis_population": "SYN Full Analysis Set",
        "endpoint_name": "SYN-OS",
        "time_origin": "Randomization Date",
        "time_unit": "days",
        "observation_cutoff": "2026-12-01",
        "subject_id_column": "USUBJID",
        "arm_column": "ARM",
        "reference_arm": "A",
        "comparison_arm": "B",
        "time_column": "AVAL",
        "status_column": "CNSR",
        "event_code": "0",
        "censor_code": "1",
        "zero_time_valid": False,
        "covariates": [{"column_name": "X", "kind": "numeric"}],
    }
    payload.update(overrides)
    return payload


def _assert_close(actual: float, oracle: float, rtol: float = 1e-6, atol: float = 1e-8) -> None:
    assert actual is not None
    assert abs(actual - oracle) <= atol + rtol * abs(oracle), f"actual={actual}, oracle={oracle}"


def _assert_ph_r_oracle(row: dict, r_chi2: float, r_p: float, expected_df: int, expected_warn: bool) -> None:
    assert row["status"] == "ok"
    assert row["df"] == expected_df
    assert row["warning"] is expected_warn
    assert abs(row["chi2"] - r_chi2) <= 1e-8 + 1e-6 * abs(r_chi2)
    if r_p >= 1e-10:
        assert abs(row["p_value"] - r_p) / max(abs(r_p), 1e-15) <= 1e-5
    elif r_p > 0:
        assert abs(math.log10(row["p_value"]) - math.log10(r_p)) <= 1e-4


def test_syn_surv_16_and_120_exact_oracle_and_readonly_invariance(syn_env):
    client, upload, db_path = syn_env

    # --- SYN-SURV-16 ---
    rows16 = _syn16_rows()
    pid16, ds16, fid16, fname16, bytes16 = _upload_survival_table(
        client,
        rows16,
        name="SYN_SURV_16",
        columns=["USUBJID", "ARM", "AVAL", "CNSR", "X"],
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    )
    raw16 = upload / ds16 / fname16
    sha16 = hashlib.sha256(raw16.read_bytes()).hexdigest()
    assert sha16 == "e7799efcfe2340da6229ee92652f2e7f97d5984e76442cfcba0c08bb3381c53a"
    before_db = sqlite_state(db_path)

    resp16 = client.post(
        f"/api/datasets/{ds16}/survival-results",
        json=_sap_payload(pid16, ds16, fid16, risk_table_times=[0, 2, 4, 8]),
    )
    assert resp16.status_code == 200, resp16.text
    b16 = resp16.json()
    assert b16["schema_version"] == "icde.analysis-result.v1"
    assert b16["kind"] == "survival"
    assert b16["method_spec_version"] == "f09-r1-frozen"
    assert b16["source"]["raw_sha256"] == sha16
    assert b16["source"]["analysis_set_digest"] == "sha256:d245b9ef504a9eefdfe42001909063a63abeb5f1836aeb68d1dfa475aaab9783"
    assert b16["total_n"] == 16 and b16["total_events"] == 9 and b16["total_censored"] == 7

    # Risk table N(t-) & N(t+) exact integers
    rt_a = b16["risk_table"]["arms"][0]["entries"]
    rt_b = b16["risk_table"]["arms"][1]["entries"]
    assert [e["n_at_risk"] for e in rt_a] == [8, 7, 4, 1]
    assert [e["n_at_risk_after"] for e in rt_a] == [8, 5, 3, 0]
    assert [e["n_at_risk"] for e in rt_b] == [8, 7, 5, 1]
    assert [e["n_at_risk_after"] for e in rt_b] == [8, 6, 3, 0]

    # KM points, Greenwood log-log 95% CI, medians
    arm_a, arm_b = b16["arms"]
    assert (arm_a["events"], arm_b["events"]) == (5, 4)
    pt_a2 = next(p for p in arm_a["curve"] if p["time"] == 2.0)
    _assert_close(pt_a2["survival"], 0.75)
    _assert_close(pt_a2["ci_lower"], 0.314807113705519)
    _assert_close(pt_a2["ci_upper"], 0.930898317090628)
    assert arm_a["median"]["value"] == 5.0
    assert arm_a["median"]["ci_lower"] == 1.0 and arm_a["median"]["ci_upper"] == 8.0

    pt_b4 = next(p for p in arm_b["curve"] if p["time"] == 4.0)
    _assert_close(pt_b4["survival"], 24 / 35)
    _assert_close(pt_b4["ci_lower"], 0.212797405429353)
    _assert_close(pt_b4["ci_upper"], 0.912111761205414)
    pt_b6 = next(p for p in arm_b["curve"] if p["time"] == 6.0)
    _assert_close(pt_b6["survival"], 16 / 35)
    assert arm_b["median"]["value"] == 6.0
    assert arm_b["median"]["ci_lower"] == 2.0
    assert arm_b["median"]["ci_upper"] is None and arm_b["median"]["ci_upper_status"] == "not_reached"

    # Log-rank
    lr16 = b16["logrank"]
    assert lr16["status"] == "ok"
    _assert_close(lr16["o_minus_e_comparison"], -0.867676767676768)
    _assert_close(lr16["variance"], 2.168608148305118)
    _assert_close(lr16["chi2"], 0.347164135555981)
    _assert_close(lr16["p_value"], 0.555722850742269)

    # Efron Cox + Wald 95% CI
    cox_arm, cox_x = b16["cox"]["coefficients"]
    _assert_close(cox_arm["hr"], 0.641816074002191)
    _assert_close(cox_arm["ci_lower"], 0.168096757006985)
    _assert_close(cox_arm["ci_upper"], 2.450540273245544)
    _assert_close(cox_arm["p_value"], 0.516508528139266)
    _assert_close(cox_x["hr"], 1.738583815187330)
    _assert_close(cox_x["ci_lower"], 0.401972955012593)
    _assert_close(cox_x["ci_upper"], 7.519594651179044)
    _assert_close(cox_x["p_value"], 0.459170559878331)

    # Exact R survival 3.8-12 rank PH
    _assert_ph_r_oracle(b16["ph_test"]["coefficients"][0], 0.18156518572548452, 0.67003158092213411, 1, False)
    _assert_ph_r_oracle(b16["ph_test"]["coefficients"][1], 2.1426253270701627, 0.14325654855154071, 1, False)
    _assert_ph_r_oracle(b16["ph_test"]["global_test"], 2.1937174311143579, 0.33391837050645473, 2, False)
    assert b16["ph_test"]["warning"] is False

    # Canonical result_id independent verification + no raw subject IDs leaked
    canonical = {
        k: b16[k]
        for k in (
            "schema_version", "kind", "method_spec_version", "source", "configuration",
            "subject_key", "total_n", "total_events", "total_censored",
            "arms", "risk_table", "logrank", "cox", "ph_test", "engine",
        )
    }
    expected_id = "sha256:" + hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    assert b16["result_id"] == expected_id
    assert len({m["metric_id"] for m in b16["metrics"]}) == len(b16["metrics"])
    assert "SYN-A-01" not in resp16.text

    # Read-only invariance
    assert hashlib.sha256(raw16.read_bytes()).hexdigest() == sha16
    assert stat.S_IMODE(raw16.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == before_db

    # --- SYN-SURV-120 ---
    rows120 = _syn120_rows()
    pid120, ds120, fid120, fname120, _ = _upload_survival_table(
        client,
        rows120,
        name="SYN_SURV_120",
        columns=["USUBJID", "ARM", "AVAL", "CNSR", "X"],
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    )
    raw120 = upload / ds120 / fname120
    sha120 = hashlib.sha256(raw120.read_bytes()).hexdigest()
    assert sha120 == "1e3a78a6844fb6123f5dfce3adb10f856a660a24f0ee62b6efafec928e38259b"
    resp120 = client.post(
        f"/api/datasets/{ds120}/survival-results",
        json=_sap_payload(pid120, ds120, fid120, risk_table_times=[0, 5, 10, 20]),
    )
    assert resp120.status_code == 200, resp120.text
    b120 = resp120.json()
    assert [e["n_at_risk"] for e in b120["risk_table"]["arms"][0]["entries"]] == [60, 48, 33, 3]
    assert [e["n_at_risk"] for e in b120["risk_table"]["arms"][1]["entries"]] == [60, 51, 36, 6]
    a120, b_120 = b120["arms"]
    assert (a120["events"], b_120["events"]) == (48, 45)
    assert a120["median"]["value"] == 12.0 and a120["median"]["ci_lower"] == 9.0 and a120["median"]["ci_upper"] == 14.0
    assert b_120["median"]["value"] == 14.0 and b_120["median"]["ci_lower"] == 10.0 and b_120["median"]["ci_upper"] == 16.0
    _assert_close(b120["logrank"]["o_minus_e_comparison"], -4.852606572711238)
    _assert_close(b120["logrank"]["variance"], 20.669189273555197)
    _assert_close(b120["logrank"]["chi2"], 1.139270158972712)
    _assert_close(b120["logrank"]["p_value"], 0.285806599419673)
    c120_arm, c120_x = b120["cox"]["coefficients"]
    _assert_close(c120_arm["hr"], 0.795589334120569)
    _assert_close(c120_arm["ci_lower"], 0.528883937083505)
    _assert_close(c120_arm["ci_upper"], 1.196788830564301)
    _assert_close(c120_arm["p_value"], 0.272353984669618)
    _assert_close(c120_x["hr"], 1.663611064658985)
    _assert_close(c120_x["ci_lower"], 1.098490877738516)
    _assert_close(c120_x["ci_upper"], 2.519458131644677)
    _assert_close(c120_x["p_value"], 0.016236541583967)
    _assert_ph_r_oracle(b120["ph_test"]["coefficients"][0], 0.043583779766705244, 0.83462991046737345, 1, False)
    _assert_ph_r_oracle(b120["ph_test"]["coefficients"][1], 0.83605454771278231, 0.36052761564305713, 1, False)
    _assert_ph_r_oracle(b120["ph_test"]["global_test"], 0.86110701668939182, 0.65014913214142334, 2, False)


def test_zero_sap_gate_and_half_plateau_midpoint(syn_env):
    client, upload, db_path = syn_env
    rows_zero = [
        {"USUBJID": "SYN-A-1", "ARM": "A", "AVAL": "0", "CNSR": "0"},
        {"USUBJID": "SYN-A-2", "ARM": "A", "AVAL": "1", "CNSR": "1"},
        {"USUBJID": "SYN-A-3", "ARM": "A", "AVAL": "2", "CNSR": "0"},
        {"USUBJID": "SYN-B-1", "ARM": "B", "AVAL": "0", "CNSR": "1"},
        {"USUBJID": "SYN-B-2", "ARM": "B", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-B-3", "ARM": "B", "AVAL": "2", "CNSR": "0"},
    ]
    pid, ds, fid, fname, _ = _upload_survival_table(client, rows_zero, name="SYN_ZERO")
    raw = upload / ds / fname
    before_sha = hashlib.sha256(raw.read_bytes()).hexdigest()
    before_db = sqlite_state(db_path)

    blocked = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, covariates=[], zero_time_valid=False),
    )
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "ZERO_TIME_NOT_ALLOWED"

    allowed = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, covariates=[], zero_time_valid=True, risk_table_times=[0, 1, 2]),
    )
    assert allowed.status_code == 200, allowed.text
    body = allowed.json()
    pt_a0 = next(p for p in body["arms"][0]["curve"] if p["time"] == 0.0)
    pt_b0 = next(p for p in body["arms"][1]["curve"] if p["time"] == 0.0)
    assert pt_a0["n_at_risk"] == 3 and pt_a0["n_events"] == 1 and pt_a0["n_at_risk_after"] == 2
    _assert_close(pt_a0["survival"], 2.0 / 3.0)
    assert pt_b0["n_at_risk"] == 3 and pt_b0["n_censored"] == 1 and pt_b0["n_at_risk_after"] == 2
    assert pt_b0["survival"] == 1.0
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == before_sha
    assert sqlite_state(db_path) == before_db

    # HALF-PLATEAU: Arm A has [(1,1),(1,1),(3,1),(4,0)] -> exact median 2.0
    rows_half = [
        {"USUBJID": "SYN-A-1", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-A-2", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-A-3", "ARM": "A", "AVAL": "3", "CNSR": "0"},
        {"USUBJID": "SYN-A-4", "ARM": "A", "AVAL": "4", "CNSR": "1"},
        {"USUBJID": "SYN-B-1", "ARM": "B", "AVAL": "2", "CNSR": "0"},
        {"USUBJID": "SYN-B-2", "ARM": "B", "AVAL": "5", "CNSR": "1"},
    ]
    pid2, ds2, fid2, _, _ = _upload_survival_table(client, rows_half, name="SYN_HALF")
    resp_half = client.post(
        f"/api/datasets/{ds2}/survival-results",
        json=_sap_payload(pid2, ds2, fid2, covariates=[]),
    )
    assert resp_half.status_code == 200, resp_half.text
    assert resp_half.json()["arms"][0]["median"]["value"] == 2.0


@pytest.mark.parametrize(
    "mutation,expected_code",
    [
        (lambda rows: rows[0].update({"CNSR": "2"}), "UNDECLARED_STATUS_CODE"),
        (lambda rows: rows[0].update({"CNSR": "COMPETING"}), "UNDECLARED_STATUS_CODE"),
        (lambda rows: rows[0].update({"USUBJID": rows[1]["USUBJID"]}), "DUPLICATE_SUBJECT_KEY"),
        (lambda rows: rows[0].update({"USUBJID": ""}), "MISSING_SUBJECT_KEY_VALUES"),
        (lambda rows: rows[0].update({"ARM": ""}), "MISSING_ARM_VALUE"),
        (lambda rows: rows[0].update({"ARM": "UNK"}), "MISSING_ARM_VALUE"),
        (lambda rows: rows[0].update({"ARM": "C"}), "UNDECLARED_ARM_VALUE"),
        (lambda rows: [r.update({"ARM": "A"}) for r in rows], "EMPTY_ARM"),
        (lambda rows: rows[0].update({"AVAL": ""}), "MISSING_TIME_VALUE"),
        (lambda rows: rows[0].update({"AVAL": "999"}), "MISSING_TIME_VALUE"),
        (lambda rows: rows[0].update({"AVAL": "-1"}), "NEGATIVE_TIME_VALUE"),
        (lambda rows: rows[0].update({"AVAL": "NaN"}), "MISSING_TIME_VALUE"),
        (lambda rows: rows[0].update({"AVAL": "inf"}), "INVALID_TIME_VALUE"),
        (lambda rows: rows[0].update({"AVAL": "-inf"}), "INVALID_TIME_VALUE"),
        (lambda rows: rows[0].update({"CNSR": "UNK"}), "MISSING_STATUS_VALUE"),
    ],
)
def test_input_neg_rejections_zero_echo_and_readonly(syn_env, mutation, expected_code):
    client, upload, db_path = syn_env
    rows = _syn16_rows()
    mutation(rows)
    pid, ds, fid, fname, _ = _upload_survival_table(
        client,
        rows,
        name="SYN_NEG",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical", "missing_codes": ["UNK"]},
            {"column_name": "AVAL", "effective_data_type": "numeric", "missing_codes": ["999"]},
            {"column_name": "CNSR", "effective_data_type": "categorical", "missing_codes": ["UNK"]},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    )
    raw = upload / ds / fname
    before_sha = hashlib.sha256(raw.read_bytes()).hexdigest()
    before_db = sqlite_state(db_path)

    resp = client.post(f"/api/datasets/{ds}/survival-results", json=_sap_payload(pid, ds, fid))
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == expected_code
    assert "SYN-A-02" not in resp.text
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == before_sha
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == before_db


def test_input_neg_missing_sap_fields_cross_project_and_covariate_degradation(syn_env):
    client, _, _ = syn_env
    rows = _syn16_rows()
    for r in rows:
        r["NOTE"] = "SYN free text"
    rows[0]["X"] = "999"  # #17 custom missing code on covariate ONLY
    pid, ds, fid, _, _ = _upload_survival_table(
        client,
        rows,
        name="SYN_COV_MISS",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric", "missing_codes": ["999"]},
            {"column_name": "NOTE", "effective_data_type": "text"},
        ],
    )

    # Missing SAP required field -> 422
    assert client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, time_origin="   "),
    ).status_code == 422

    # Free-text covariate -> 422
    assert client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, covariates=[{"column_name": "NOTE", "kind": "categorical", "reference_level": "SYN free text"}]),
    ).status_code == 422

    # Cross-project -> 404
    other_pid = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(other_pid, ds, fid),
    ).status_code == 404

    # Wrong file -> 404
    assert client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, "nonexistent-file-id"),
    ).status_code == 404

    # Covariate missing -> KM & Log-rank preserved on FULL N=16; Cox & PH not_estimable (no silent complete-case!)
    resp = client.post(f"/api/datasets/{ds}/survival-results", json=_sap_payload(pid, ds, fid))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_n"] == 16
    assert body["arms"][0]["n"] == 8 and body["arms"][1]["n"] == 8
    assert body["arms"][0]["median"]["value"] == 5.0
    assert body["logrank"]["status"] == "ok"
    _assert_close(body["logrank"]["chi2"], 0.347164135555981)
    assert body["cox"]["status"] == "not_estimable"
    assert body["cox"]["reason"] == "missing_covariate_values"
    assert body["cox"]["analysis_set_n"] == 16
    assert body["cox"]["model_set_n"] == 15
    assert body["cox"]["missing_covariate_count"] == 1
    assert body["cox"]["missing_covariate_columns"] == ["X"]
    assert body["source"]["model_set_digest"] is None
    assert all(c["hr"] is None and c["status"] == "not_estimable" for c in body["cox"]["coefficients"])
    assert body["ph_test"]["status"] == "not_estimable"
    assert body["ph_test"]["reason"] == "cox_not_estimable:missing_covariate_values"


def test_nr_cox_zero_event_arm_all_censored_collinear_and_separation(syn_env):
    client, _, _ = syn_env

    # 1. One-arm zero events: KM + Log-rank still estimable; Cox & PH not_estimable
    rows_one_zero = [
        {"USUBJID": "SYN-A-1", "ARM": "A", "AVAL": "1", "CNSR": "1", "X": "0"},
        {"USUBJID": "SYN-A-2", "ARM": "A", "AVAL": "2", "CNSR": "1", "X": "1"},
        {"USUBJID": "SYN-A-3", "ARM": "A", "AVAL": "3", "CNSR": "1", "X": "0"},
        {"USUBJID": "SYN-B-1", "ARM": "B", "AVAL": "1", "CNSR": "0", "X": "1"},
        {"USUBJID": "SYN-B-2", "ARM": "B", "AVAL": "2", "CNSR": "0", "X": "0"},
        {"USUBJID": "SYN-B-3", "ARM": "B", "AVAL": "3", "CNSR": "1", "X": "1"},
    ]
    pid1, ds1, fid1, _, _ = _upload_survival_table(client, rows_one_zero, name="SYN_ONE_ZERO")
    r1 = client.post(f"/api/datasets/{ds1}/survival-results", json=_sap_payload(pid1, ds1, fid1, covariates=[]))
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["arms"][0]["events"] == 0 and b1["arms"][0]["median"]["status"] == "not_reached"
    assert b1["arms"][0]["curve"][-1]["survival"] == 1.0
    assert b1["logrank"]["status"] == "ok"
    assert b1["cox"]["status"] == "not_estimable" and b1["cox"]["reason"] == "zero_events_in_arm"
    assert b1["ph_test"]["status"] == "not_estimable"

    # 2. Both arms all censored -> Log-rank, Cox, PH all not_estimable; KM S(t)=1
    rows_all_cens = [{**r, "CNSR": "1"} for r in rows_one_zero]
    pid2, ds2, fid2, _, _ = _upload_survival_table(client, rows_all_cens, name="SYN_ALL_CENS")
    r2 = client.post(f"/api/datasets/{ds2}/survival-results", json=_sap_payload(pid2, ds2, fid2, covariates=[]))
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["logrank"]["status"] == "not_estimable" and b2["logrank"]["p_value"] is None
    assert b2["cox"]["status"] == "not_estimable"
    assert b2["ph_test"]["status"] == "not_estimable"

    # 3. Collinear X == ARM -> rank_deficient_design_matrix
    rows_col = _syn16_rows()
    for r in rows_col:
        r["X"] = "1" if r["ARM"] == "B" else "0"
    pid3, ds3, fid3, _, _ = _upload_survival_table(
        client,
        rows_col,
        name="SYN_COLLINEAR",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    )
    r3 = client.post(f"/api/datasets/{ds3}/survival-results", json=_sap_payload(pid3, ds3, fid3))
    assert r3.status_code == 200, r3.text
    b3 = r3.json()
    assert b3["logrank"]["status"] == "ok"
    assert b3["cox"]["status"] == "not_estimable" and b3["cox"]["reason"] == "rank_deficient_design_matrix"
    assert b3["ph_test"]["status"] == "not_estimable"

    # 4. Complete separation (all Arm A events strictly before all Arm B observations)
    rows_sep = [
        {"USUBJID": "SYN-A-1", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-A-2", "ARM": "A", "AVAL": "2", "CNSR": "0"},
        {"USUBJID": "SYN-A-3", "ARM": "A", "AVAL": "3", "CNSR": "0"},
        {"USUBJID": "SYN-B-1", "ARM": "B", "AVAL": "10", "CNSR": "0"},
        {"USUBJID": "SYN-B-2", "ARM": "B", "AVAL": "11", "CNSR": "0"},
        {"USUBJID": "SYN-B-3", "ARM": "B", "AVAL": "12", "CNSR": "0"},
    ]
    pid4, ds4, fid4, _, _ = _upload_survival_table(client, rows_sep, name="SYN_SEP")
    r4 = client.post(f"/api/datasets/{ds4}/survival-results", json=_sap_payload(pid4, ds4, fid4, covariates=[]))
    assert r4.status_code == 200, r4.text
    b4 = r4.json()
    assert b4["logrank"]["status"] == "ok"
    assert b4["cox"]["status"] == "not_estimable"
    assert b4["cox"]["reason"] in ("complete_or_quasi_complete_separation", "singular_information_matrix")
    assert b4["ph_test"]["status"] == "not_estimable"


def test_ph_cross_120_and_multilevel_categorical_covariate(syn_env):
    client, _, _ = syn_env
    rows_cross = _syn_cross_rows()
    pid, ds, fid, _, _ = _upload_survival_table(
        client,
        rows_cross,
        name="SYN_PH_CROSS",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    )
    # Single-covariate ARM
    r_arm = client.post(f"/api/datasets/{ds}/survival-results", json=_sap_payload(pid, ds, fid, covariates=[]))
    assert r_arm.status_code == 200, r_arm.text
    b_arm = r_arm.json()
    _assert_ph_r_oracle(b_arm["ph_test"]["coefficients"][0], 56.248497678148546, 6.3866613874925372e-14, 1, True)
    _assert_ph_r_oracle(b_arm["ph_test"]["global_test"], 56.248497678148546, 6.3866613874925372e-14, 1, True)
    assert b_arm["ph_test"]["warning"] is True
    assert b_arm["ph_test"]["rmst_auto_switch"] is False
    assert "RMST" in b_arm["ph_test"]["warning_message"]

    # Two-covariate ARM+X
    r_ax = client.post(f"/api/datasets/{ds}/survival-results", json=_sap_payload(pid, ds, fid))
    assert r_ax.status_code == 200, r_ax.text
    b_ax = r_ax.json()
    _assert_ph_r_oracle(b_ax["ph_test"]["coefficients"][0], 56.248497678148546, 6.3866613874925372e-14, 1, True)
    assert b_ax["ph_test"]["coefficients"][1]["warning"] is False
    assert abs(b_ax["ph_test"]["coefficients"][1]["p_value"] - 1.0) < 1e-12
    _assert_ph_r_oracle(b_ax["ph_test"]["global_test"], 56.248497678148546, 6.1065219359266451e-13, 2, True)

    # Multi-level categorical covariate STAGE (I, II, III) -> 2 coefficient rows + 2-df term row + 3-df GLOBAL
    rows_ml = _syn120_rows()
    for idx, r in enumerate(rows_ml):
        r["STAGE"] = ["I", "II", "III"][idx % 3]
    pid2, ds2, fid2, _, _ = _upload_survival_table(
        client,
        rows_ml,
        name="SYN_MULTILEVEL",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "STAGE", "effective_data_type": "categorical"},
        ],
    )
    r_ml = client.post(
        f"/api/datasets/{ds2}/survival-results",
        json=_sap_payload(
            pid2, ds2, fid2,
            covariates=[{"column_name": "STAGE", "kind": "categorical", "reference_level": "I"}],
        ),
    )
    assert r_ml.status_code == 200, r_ml.text
    b_ml = r_ml.json()
    assert b_ml["cox"]["status"] == "ok"
    assert [c["coefficient"] for c in b_ml["cox"]["coefficients"]] == [
        "ARM[B_vs_A]", "STAGE[II_vs_I]", "STAGE[III_vs_I]"
    ]
    assert [row["df"] for row in b_ml["ph_test"]["coefficients"]] == [1, 1, 1]
    assert [(row["term"], row["df"]) for row in b_ml["ph_test"]["terms"]] == [("ARM", 1), ("STAGE", 2)]
    assert b_ml["ph_test"]["global_test"]["df"] == 3


def test_syn_f08_f09_same_and_drift_and_f10_serial_isolation(syn_env):
    client, _, _ = syn_env
    rows120 = _syn120_rows()
    pid, ds, fid, _, _ = _upload_survival_table(
        client,
        rows120,
        name="SYN_JOINT_120",
        columns=["USUBJID", "ARM", "AVAL", "CNSR", "X"],
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "categorical"},
        ],
    )
    # F08 Table 1 on exact same source
    t1_resp = client.post(
        f"/api/datasets/{ds}/table1-results",
        json={
            "project_id": pid,
            "dataset_id": ds,
            "file_id": fid,
            "study_design": "RWS",
            "group_column": "ARM",
            "variables": [{"column_name": "X", "show_smd": True, "positive_level": "1"}],
        },
    )
    assert t1_resp.status_code == 200, t1_resp.text
    t1 = t1_resp.json()
    assert t1["total_n"] == 120
    assert [(g["value"], g["n"]) for g in t1["groups"]] == [("A", 60), ("B", 60)]
    assert t1["variables"][0]["smd"]["value"] == 0.0
    assert t1["variables"][0]["p"]["status"] == "not_requested"

    # F09 Survival on exact same source
    f09_resp = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(
            pid, ds, fid,
            covariates=[{"column_name": "X", "kind": "categorical", "reference_level": "0"}],
            risk_table_times=[0, 5, 10, 20],
        ),
    )
    assert f09_resp.status_code == 200, f09_resp.text
    f09 = f09_resp.json()
    assert f09["total_n"] == t1["total_n"] == 120
    assert f09["risk_table"]["arms"][0]["entries"][0]["n_at_risk"] == 60
    assert f09["risk_table"]["arms"][1]["entries"][0]["n_at_risk"] == 60
    assert f09["source"]["analysis_set_digest"] == t1["source"]["analysis_set_digest"]
    assert f09["source"]["raw_sha256"] == t1["source"]["raw_sha256"]
    assert f09["kind"] == "survival" and t1["kind"] == "table1"
    assert f09["result_id"] != t1["result_id"]

    # SYN-DRIFT: changing display risk_table_times preserves KM/Log-rank/Cox/PH identically, updates result_id only
    f09_grid = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(
            pid, ds, fid,
            covariates=[{"column_name": "X", "kind": "categorical", "reference_level": "0"}],
            risk_table_times=[0, 10, 20],
        ),
    ).json()
    assert f09_grid["source"]["endpoint_config_digest"] == f09["source"]["endpoint_config_digest"]
    assert f09_grid["logrank"] == f09["logrank"]
    assert f09_grid["cox"] == f09["cox"]
    assert f09_grid["ph_test"] == f09["ph_test"]
    assert f09_grid["result_id"] != f09["result_id"]

    # SYN-DRIFT: changing SAP origin changes endpoint_config_digest and result_id even with identical analysis_set_digest
    f09_origin = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(
            pid, ds, fid,
            time_origin="First Dose Date",
            covariates=[{"column_name": "X", "kind": "categorical", "reference_level": "0"}],
            risk_table_times=[0, 5, 10, 20],
        ),
    ).json()
    assert f09_origin["source"]["analysis_set_digest"] == f09["source"]["analysis_set_digest"]
    assert f09_origin["source"]["endpoint_config_digest"] != f09["source"]["endpoint_config_digest"]
    assert f09_origin["result_id"] != f09["result_id"]

    # SYN-F08-F09-F10-SERIAL: confirmed F06 cohort -> F08 + F09 + F10-R1a regression & isolation
    draft = client.post(
        f"/api/datasets/{ds}/cohorts/drafts?project_id={pid}",
        json={
            "project_id": pid,
            "file_id": fid,
            "subject_key": "USUBJID",
            "name": "SYN Confirmed Cohort",
            "criteria": [
                {"step_id": "inc_aval", "criterion_type": "inclusion", "column_name": "AVAL", "operator": "gte", "value": 1}
            ],
        },
    )
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]
    confirmed = client.post(f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}")
    assert confirmed.status_code == 201, confirmed.text
    derived = confirmed.json()["derived_dataset"]
    d_ds = derived["id"]
    d_fid = derived["files"][0]["id"]
    client.patch(
        f"/api/datasets/{d_ds}/variables?project_id={pid}&file_id={d_fid}",
        json={
            "variables": [
                {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                {"column_name": "ARM", "effective_data_type": "categorical"},
                {"column_name": "AVAL", "effective_data_type": "numeric"},
                {"column_name": "CNSR", "effective_data_type": "categorical"},
                {"column_name": "X", "effective_data_type": "categorical"},
            ]
        },
    )
    # F09 bound to confirmed cohort succeeds and records cohort_id
    f09_cohort = client.post(
        f"/api/datasets/{d_ds}/survival-results",
        json=_sap_payload(
            pid, d_ds, d_fid,
            cohort_draft_id=draft_id,
            covariates=[{"column_name": "X", "kind": "categorical", "reference_level": "0"}],
        ),
    )
    assert f09_cohort.status_code == 200, f09_cohort.text
    assert f09_cohort.json()["source"]["cohort_id"] == draft_id

    # F10-R1a report on same confirmed cohort stays strictly F06+F08 (ZERO F09 tokens injected)
    f10 = client.post(
        f"/api/projects/{pid}/reports",
        json={
            "cohort_draft_id": draft_id,
            "table1_request": {
                "project_id": pid,
                "dataset_id": d_ds,
                "file_id": d_fid,
                "study_design": "RWS",
                "group_column": "ARM",
                "variables": [{"column_name": "AVAL", "p_enabled": True, "p_method": "welch_t", "method_confirmed": True}],
            },
            "locale": "zh",
            "title": "SYN serial isolation report",
        },
    )
    assert f10.status_code == 201, f10.text
    f10_body = f10.json()
    assert not any(item["source"].startswith("survival/") for item in f10_body["catalog"].values())
    verify = client.post(f"/api/projects/{pid}/reports/{f10_body['id']}/verify")
    assert verify.status_code == 200, verify.text
    assert verify.json()["status"] == "verified"


def test_p1_1_tail_half_plateau_blackbox_matches_r_quantile_survfit(syn_env):
    client, _, _ = syn_env
    rows_tail = [
        {"USUBJID": "SYN-A-1", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-A-2", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-A-3", "ARM": "A", "AVAL": "3", "CNSR": "1"},
        {"USUBJID": "SYN-A-4", "ARM": "A", "AVAL": "4", "CNSR": "1"},
        {"USUBJID": "SYN-B-1", "ARM": "B", "AVAL": "2", "CNSR": "0"},
        {"USUBJID": "SYN-B-2", "ARM": "B", "AVAL": "5", "CNSR": "1"},
    ]
    pid, ds, fid, _, _ = _upload_survival_table(client, rows_tail, name="SYN_TAIL_HALF")
    resp = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, covariates=[]),
    )
    assert resp.status_code == 200, resp.text
    med_a = resp.json()["arms"][0]["median"]
    # Official R survival 3.8-12 survfit(conf.type="log-log") + quantile(0.5): 2.5, CI [1, NA]
    assert med_a["status"] == "reached"
    assert med_a["value"] == 2.5
    assert med_a["ci_lower"] == 1.0 and med_a["ci_lower_status"] == "reached"
    assert med_a["ci_upper"] is None and med_a["ci_upper_status"] == "not_reached"


def test_p1_2_numeric_equivalent_codes_blocked_across_parquet_xpt_csv_and_literal_csv_preserved(syn_env, tmp_path):
    import pyreadstat

    client, _, _ = syn_env

    def upload_binary(filename: str, content: bytes, content_type: str, codebook_patch: list[dict] | None = None):
        pid = client.post("/api/projects", json={"name": f"SYN-{filename}"}).json()["id"]
        ds = client.post(
            "/api/datasets",
            json={"name": filename, "project_id": pid, "patient_id_column": "USUBJID"},
        ).json()["id"]
        up = client.post(
            f"/api/datasets/{ds}/files?project_id={pid}",
            files=[("files", (filename, io.BytesIO(content), content_type))],
        )
        assert up.status_code == 200, up.text
        fid = up.json()[0]["id"]
        if codebook_patch:
            patch = client.patch(
                f"/api/datasets/{ds}/variables?project_id={pid}&file_id={fid}",
                json={"variables": codebook_patch},
            )
            assert patch.status_code == 200, patch.text
        return pid, ds, fid

    # 1. Parquet numeric CNSR=[0.0, 0.0, 0.0, 0.0] with event_code="0", censor_code="0.0" -> 422!
    df_pq = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": [0.0, 0.0, 0.0, 0.0],
    })
    pq_path = tmp_path / "syn_ambig.parquet"
    df_pq.to_parquet(pq_path, index=False)
    pid_pq, ds_pq, fid_pq = upload_binary(
        "syn_ambig.parquet",
        pq_path.read_bytes(),
        "application/octet-stream",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            # Even if user overrides CNSR to categorical in #17, physical Parquet column is double!
            {"column_name": "CNSR", "effective_data_type": "categorical"},
        ],
    )
    r_pq_ambig = client.post(
        f"/api/datasets/{ds_pq}/survival-results",
        json=_sap_payload(pid_pq, ds_pq, fid_pq, event_code="0", censor_code="0.0", covariates=[]),
    )
    assert r_pq_ambig.status_code == 422, r_pq_ambig.text
    assert r_pq_ambig.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    # 2. Parquet valid distinct numeric codes (0 vs 1.0) -> 200 with exact 2 events / 2 censored
    df_pq_ok = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": [1.0, 1.0, 2.0, 2.0],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": [0.0, 1.0, 0.0, 1.0],
    })
    pq_ok_path = tmp_path / "syn_ok.parquet"
    df_pq_ok.to_parquet(pq_ok_path, index=False)
    pid_ok, ds_ok, fid_ok = upload_binary(
        "syn_ok.parquet",
        pq_ok_path.read_bytes(),
        "application/octet-stream",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
        ],
    )
    # Numerically equivalent arm codes "1" vs "1.0" on Parquet numeric ARM -> 422!
    r_arm_ambig = client.post(
        f"/api/datasets/{ds_ok}/survival-results",
        json=_sap_payload(
            pid_ok, ds_ok, fid_ok,
            reference_arm="1", comparison_arm="1.0",
            event_code="0", censor_code="1.0", covariates=[],
        ),
    )
    assert r_arm_ambig.status_code == 422, r_arm_ambig.text
    assert r_arm_ambig.json()["code"] == "AMBIGUOUS_EQUIVALENT_ARM_CODES"

    r_pq_ok = client.post(
        f"/api/datasets/{ds_ok}/survival-results",
        json=_sap_payload(
            pid_ok, ds_ok, fid_ok,
            reference_arm="1", comparison_arm="2.0",
            event_code="0", censor_code="1.0", covariates=[],
        ),
    )
    assert r_pq_ok.status_code == 200, r_pq_ok.text
    assert r_pq_ok.json()["total_events"] == 2 and r_pq_ok.json()["total_censored"] == 2

    # 3. XPT numeric CNSR with event_code="0", censor_code="0.0" -> 422; distinct 0/1 -> 200
    xpt_path = tmp_path / "syn_ambig.xpt"
    pyreadstat.write_xport(df_pq, str(xpt_path))
    pid_xpt, ds_xpt, fid_xpt = upload_binary(
        "syn_ambig.xpt",
        xpt_path.read_bytes(),
        "application/octet-stream",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
        ],
    )
    r_xpt_ambig = client.post(
        f"/api/datasets/{ds_xpt}/survival-results",
        json=_sap_payload(pid_xpt, ds_xpt, fid_xpt, event_code="0", censor_code="0.0", covariates=[]),
    )
    assert r_xpt_ambig.status_code == 422, r_xpt_ambig.text
    assert r_xpt_ambig.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    xpt_ok_path = tmp_path / "syn_ok.xpt"
    pyreadstat.write_xport(
        pd.DataFrame({
            "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
            "ARM": ["A", "A", "B", "B"],
            "AVAL": [1.0, 2.0, 1.0, 2.0],
            "CNSR": [0.0, 1.0, 0.0, 1.0],
        }),
        str(xpt_ok_path),
    )
    pid_xo, ds_xo, fid_xo = upload_binary(
        "syn_ok.xpt",
        xpt_ok_path.read_bytes(),
        "application/octet-stream",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ],
    )
    r_xpt_ok = client.post(
        f"/api/datasets/{ds_xo}/survival-results",
        json=_sap_payload(pid_xo, ds_xo, fid_xo, event_code="0", censor_code="1", covariates=[]),
    )
    assert r_xpt_ok.status_code == 200, r_xpt_ok.text
    assert r_xpt_ok.json()["total_events"] == 2 and r_xpt_ok.json()["total_censored"] == 2

    # 4. CSV numeric column blocks "0" vs "0.0", while CSV categorical preserves literal strings!
    csv_rows = [
        {"USUBJID": "SYN-1", "ARM": "A", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-2", "ARM": "A", "AVAL": "2", "CNSR": "0.0"},
        {"USUBJID": "SYN-3", "ARM": "B", "AVAL": "1", "CNSR": "0"},
        {"USUBJID": "SYN-4", "ARM": "B", "AVAL": "2", "CNSR": "0.0"},
    ]
    pid_cn, ds_cn, fid_cn, _, _ = _upload_survival_table(
        client,
        csv_rows,
        name="SYN_CSV_NUM",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ],
    )
    r_csv_num = client.post(
        f"/api/datasets/{ds_cn}/survival-results",
        json=_sap_payload(pid_cn, ds_cn, fid_cn, event_code="0", censor_code="0.0", covariates=[]),
    )
    assert r_csv_num.status_code == 422
    assert r_csv_num.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    pid_cc, ds_cc, fid_cc, _, _ = _upload_survival_table(
        client,
        csv_rows,
        name="SYN_CSV_CAT",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
        ],
    )
    r_csv_cat = client.post(
        f"/api/datasets/{ds_cc}/survival-results",
        json=_sap_payload(pid_cc, ds_cc, fid_cc, event_code="0", censor_code="0.0", covariates=[]),
    )
    assert r_csv_cat.status_code == 200, r_csv_cat.text
    assert r_csv_cat.json()["total_events"] == 2 and r_csv_cat.json()["total_censored"] == 2


def test_p2_1_tiny_and_subnormal_positive_times_return_200_with_valid_grid(syn_env):
    client, _, _ = syn_env
    for name, t_val in [
        ("SYN_SUBNORMAL", repr(5e-324)),
        ("SYN_SUB_313", "1e-313"),
        ("SYN_SUB_311", "1e-311"),
        ("SYN_TINY_1E11", "1e-11"),
    ]:
        rows = [
            {"USUBJID": "SYN-1", "ARM": "A", "AVAL": t_val, "CNSR": "0"},
            {"USUBJID": "SYN-2", "ARM": "A", "AVAL": t_val, "CNSR": "1"},
            {"USUBJID": "SYN-3", "ARM": "B", "AVAL": t_val, "CNSR": "0"},
            {"USUBJID": "SYN-4", "ARM": "B", "AVAL": t_val, "CNSR": "1"},
        ]
        pid, ds, fid, _, _ = _upload_survival_table(client, rows, name=name)
        resp = client.post(
            f"/api/datasets/{ds}/survival-results",
            json=_sap_payload(pid, ds, fid, covariates=[]),
        )
        assert resp.status_code == 200, resp.text
        grid = resp.json()["risk_table"]["times"]
        assert len(grid) >= 2
        assert grid[0] == 0.0
        assert all(grid[i] < grid[i + 1] for i in range(len(grid) - 1))
        assert grid[-1] >= float(t_val)


def test_r2_p1_2_int64_above_2_53_precision_preserved_and_float64_unrepresentable_blocked(syn_env, tmp_path):
    client, _, _ = syn_env

    # 1. Parquet physical int64: [2^53, 2^53+1, 2^53+2, 2^53+2]; 2^53+1 is UNDECLARED -> MUST 422!
    df_int64 = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": pd.array(
            [9007199254740992, 9007199254740993, 9007199254740994, 9007199254740994],
            dtype="int64",
        ),
    })
    pq_i64 = tmp_path / "syn_int64_undeclared.parquet"
    df_int64.to_parquet(pq_i64, index=False)
    pid = client.post("/api/projects", json={"name": "SYN-INT64"}).json()["id"]
    ds = client.post("/api/datasets", json={"name": "SYN_I64", "project_id": pid, "patient_id_column": "USUBJID"}).json()["id"]
    up = client.post(
        f"/api/datasets/{ds}/files?project_id={pid}",
        files=[("files", ("syn_int64_undeclared.parquet", io.BytesIO(pq_i64.read_bytes()), "application/octet-stream"))],
    )
    assert up.status_code == 200, up.text
    fid = up.json()[0]["id"]
    client.patch(
        f"/api/datasets/{ds}/variables?project_id={pid}&file_id={fid}",
        json={"variables": [
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ]},
    )
    r_undecl = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, event_code="9007199254740992", censor_code="9007199254740994", covariates=[]),
    )
    assert r_undecl.status_code == 422, r_undecl.text
    assert r_undecl.json()["code"] == "UNDECLARED_STATUS_CODE"

    # 2. Parquet physical int64 with adjacent 2^53 vs 2^53+1 BOTH declared -> 200 with exact 2 events / 2 censors
    df_int64_adj = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": pd.array(
            [9007199254740992, 9007199254740993, 9007199254740992, 9007199254740993],
            dtype="int64",
        ),
    })
    pq_adj = tmp_path / "syn_int64_adj.parquet"
    df_int64_adj.to_parquet(pq_adj, index=False)
    ds2 = client.post("/api/datasets", json={"name": "SYN_I64_ADJ", "project_id": pid, "patient_id_column": "USUBJID"}).json()["id"]
    up2 = client.post(
        f"/api/datasets/{ds2}/files?project_id={pid}",
        files=[("files", ("syn_int64_adj.parquet", io.BytesIO(pq_adj.read_bytes()), "application/octet-stream"))],
    )
    fid2 = up2.json()[0]["id"]
    client.patch(
        f"/api/datasets/{ds2}/variables?project_id={pid}&file_id={fid2}",
        json={"variables": [
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ]},
    )
    r_adj = client.post(
        f"/api/datasets/{ds2}/survival-results",
        json=_sap_payload(pid, ds2, fid2, event_code="9007199254740992", censor_code="9007199254740993", covariates=[]),
    )
    assert r_adj.status_code == 200, r_adj.text
    assert r_adj.json()["total_events"] == 2 and r_adj.json()["total_censored"] == 2

    # 3. CSV numeric column with undeclared 2^53+1 -> 422 UNDECLARED_STATUS_CODE
    csv_rows = [
        {"USUBJID": "SYN-1", "ARM": "A", "AVAL": "1", "CNSR": "9007199254740992"},
        {"USUBJID": "SYN-2", "ARM": "A", "AVAL": "2", "CNSR": "9007199254740993"},
        {"USUBJID": "SYN-3", "ARM": "B", "AVAL": "1", "CNSR": "9007199254740994"},
        {"USUBJID": "SYN-4", "ARM": "B", "AVAL": "2", "CNSR": "9007199254740994"},
    ]
    pid_c, ds_c, fid_c, _, _ = _upload_survival_table(
        client,
        csv_rows,
        name="SYN_CSV_INT64",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ],
    )
    r_csv_undecl = client.post(
        f"/api/datasets/{ds_c}/survival-results",
        json=_sap_payload(pid_c, ds_c, fid_c, event_code="9007199254740992", censor_code="9007199254740994", covariates=[]),
    )
    assert r_csv_undecl.status_code == 422
    assert r_csv_undecl.json()["code"] == "UNDECLARED_STATUS_CODE"

    # 4. Physical float64 Parquet column declaring unrepresentable 2^53+1 -> 422 UNREPRESENTABLE_NUMERIC_CODE
    df_f64 = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": [0.0, 1.0, 0.0, 1.0],
    })
    pq_f64 = tmp_path / "syn_f64.parquet"
    df_f64.to_parquet(pq_f64, index=False)
    ds3 = client.post("/api/datasets", json={"name": "SYN_F64", "project_id": pid, "patient_id_column": "USUBJID"}).json()["id"]
    up3 = client.post(
        f"/api/datasets/{ds3}/files?project_id={pid}",
        files=[("files", ("syn_f64.parquet", io.BytesIO(pq_f64.read_bytes()), "application/octet-stream"))],
    )
    fid3 = up3.json()[0]["id"]
    client.patch(
        f"/api/datasets/{ds3}/variables?project_id={pid}&file_id={fid3}",
        json={"variables": [
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ]},
    )
    r_f64_unrep = client.post(
        f"/api/datasets/{ds3}/survival-results",
        json=_sap_payload(pid, ds3, fid3, event_code="9007199254740992", censor_code="9007199254740993", covariates=[]),
    )
    assert r_f64_unrep.status_code == 422, r_f64_unrep.text
    assert r_f64_unrep.json()["code"] == "UNREPRESENTABLE_NUMERIC_CODE"


@pytest.mark.parametrize("bad_zero_flag", ["false", "true", 0, 1])
def test_r2_p2_3_api_rejects_non_boolean_zero_time_valid(syn_env, bad_zero_flag):
    client, _, _ = syn_env
    pid, ds, fid, _, _ = _upload_survival_table(client, _syn16_rows(), name="SYN_STRICT_BOOL")
    resp = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, zero_time_valid=bad_zero_flag),
    )
    assert resp.status_code == 422, resp.text


def test_r3_p1_1_lossless_high_precision_decimal_csv_and_parquet_decimal128(syn_env, tmp_path):
    from decimal import Decimal
    import pyarrow as pa
    import pyarrow.parquet as pq

    client, _, _ = syn_env
    code_81 = "0.12345678901234567890123456781"
    code_82 = "0.12345678901234567890123456782"
    code_81_zeros = "0.1234567890123456789012345678100"

    # --- A. CSV numeric column (>28-digit precision) ---
    csv_undecl = [
        {"USUBJID": "SYN-1", "ARM": "A", "AVAL": "1", "CNSR": code_81},
        {"USUBJID": "SYN-2", "ARM": "A", "AVAL": "2", "CNSR": code_82},
        {"USUBJID": "SYN-3", "ARM": "B", "AVAL": "1", "CNSR": "1"},
        {"USUBJID": "SYN-4", "ARM": "B", "AVAL": "2", "CNSR": "1"},
    ]
    pid_c1, ds_c1, fid_c1, _, _ = _upload_survival_table(
        client,
        csv_undecl,
        name="SYN_CSV_DEC29_UNDECL",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ],
    )
    # 1. Undeclared 29th-digit neighbor -> 422 UNDECLARED_STATUS_CODE
    r1 = client.post(
        f"/api/datasets/{ds_c1}/survival-results",
        json=_sap_payload(pid_c1, ds_c1, fid_c1, event_code=code_81, censor_code="1", covariates=[]),
    )
    assert r1.status_code == 422, r1.text
    assert r1.json()["code"] == "UNDECLARED_STATUS_CODE"

    # 2. Trailing-zero numerically equivalent codes (...81 vs ...8100) -> 422 AMBIGUOUS_EQUIVALENT_STATUS_CODES
    r2 = client.post(
        f"/api/datasets/{ds_c1}/survival-results",
        json=_sap_payload(pid_c1, ds_c1, fid_c1, event_code=code_81, censor_code=code_81_zeros, covariates=[]),
    )
    assert r2.status_code == 422, r2.text
    assert r2.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    # 3. Both adjacent 29-digit decimals explicitly declared -> 200 with exact 2 events / 2 censors
    csv_pair = [
        {"USUBJID": "SYN-1", "ARM": "A", "AVAL": "1", "CNSR": code_81},
        {"USUBJID": "SYN-2", "ARM": "A", "AVAL": "2", "CNSR": code_82},
        {"USUBJID": "SYN-3", "ARM": "B", "AVAL": "1", "CNSR": code_81},
        {"USUBJID": "SYN-4", "ARM": "B", "AVAL": "2", "CNSR": code_82},
    ]
    pid_c2, ds_c2, fid_c2, _, _ = _upload_survival_table(
        client,
        csv_pair,
        name="SYN_CSV_DEC29_PAIR",
        codebook_patch=[
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "numeric"},
        ],
    )
    r3 = client.post(
        f"/api/datasets/{ds_c2}/survival-results",
        json=_sap_payload(pid_c2, ds_c2, fid_c2, event_code=code_81, censor_code=code_82, covariates=[]),
    )
    assert r3.status_code == 200, r3.text
    assert r3.json()["total_events"] == 2 and r3.json()["total_censored"] == 2

    # --- B. Parquet physical decimal128(38, 29) column ---
    def upload_dec128_parquet(name: str, status_decimals: list[Decimal]):
        table = pa.table({
            "USUBJID": pa.array(["SYN-1", "SYN-2", "SYN-3", "SYN-4"], type=pa.string()),
            "ARM": pa.array(["A", "A", "B", "B"], type=pa.string()),
            "AVAL": pa.array([1.0, 2.0, 1.0, 2.0], type=pa.float64()),
            "CNSR": pa.array(status_decimals, type=pa.decimal128(38, 29)),
        })
        path = tmp_path / f"{name}.parquet"
        pq.write_table(table, path)
        ds_id = client.post(
            "/api/datasets",
            json={"name": name, "project_id": pid_c1, "patient_id_column": "USUBJID"},
        ).json()["id"]
        up = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid_c1}",
            files=[("files", (f"{name}.parquet", io.BytesIO(path.read_bytes()), "application/octet-stream"))],
        )
        assert up.status_code == 200, up.text
        fid = up.json()[0]["id"]
        patch = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid_c1}&file_id={fid}",
            json={"variables": [
                {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                {"column_name": "ARM", "effective_data_type": "categorical"},
                {"column_name": "AVAL", "effective_data_type": "numeric"},
                {"column_name": "CNSR", "effective_data_type": "numeric"},
            ]},
        )
        assert patch.status_code == 200, patch.text
        return ds_id, fid

    ds_d1, fid_d1 = upload_dec128_parquet(
        "syn_dec128_undecl",
        [Decimal(code_81), Decimal(code_82), Decimal("1"), Decimal("1")],
    )
    # 1. Undeclared 29th-digit neighbor -> 422 UNDECLARED_STATUS_CODE
    rd1 = client.post(
        f"/api/datasets/{ds_d1}/survival-results",
        json=_sap_payload(pid_c1, ds_d1, fid_d1, event_code=code_81, censor_code="1", covariates=[]),
    )
    assert rd1.status_code == 422, rd1.text
    assert rd1.json()["code"] == "UNDECLARED_STATUS_CODE"

    # 2. Trailing-zero equivalent -> 422 AMBIGUOUS_EQUIVALENT_STATUS_CODES
    rd2 = client.post(
        f"/api/datasets/{ds_d1}/survival-results",
        json=_sap_payload(pid_c1, ds_d1, fid_d1, event_code=code_81, censor_code=code_81_zeros, covariates=[]),
    )
    assert rd2.status_code == 422, rd2.text
    assert rd2.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    # 3. Distinct adjacent 29-digit decimal128 codes -> 200 with exact 2 events / 2 censors
    ds_d2, fid_d2 = upload_dec128_parquet(
        "syn_dec128_pair",
        [Decimal(code_81), Decimal(code_82), Decimal(code_81), Decimal(code_82)],
    )
    rd3 = client.post(
        f"/api/datasets/{ds_d2}/survival-results",
        json=_sap_payload(pid_c1, ds_d2, fid_d2, event_code=code_81, censor_code=code_82, covariates=[]),
    )
    assert rd3.status_code == 200, rd3.text
    assert rd3.json()["total_events"] == 2 and rd3.json()["total_censored"] == 2


def test_r3_p2_1_api_risk_table_times_finite_float64_upper_bound(syn_env):
    client, _, _ = syn_env
    pid, ds, fid, _, _ = _upload_survival_table(client, _syn16_rows(), name="SYN_RISK_MAX")

    # 10**400 (valid JSON 401-digit integer, exceeds float64 max) -> 422
    raw_overflow = json.dumps(_sap_payload(pid, ds, fid, risk_table_times=[10**400]))
    r_over = client.post(
        f"/api/datasets/{ds}/survival-results",
        content=raw_overflow,
        headers={"Content-Type": "application/json"},
    )
    assert r_over.status_code == 422, r_over.text

    # 1e308 (within finite float64 max) -> 200
    r_ok = client.post(
        f"/api/datasets/{ds}/survival-results",
        json=_sap_payload(pid, ds, fid, risk_table_times=[0, 1e308]),
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["risk_table"]["times"] == [0.0, 1e308]


def test_r4_p1_1_float64_underflow_and_non_integer_rounding_blocked_parquet_and_xpt(syn_env, tmp_path):
    import pyreadstat

    client, _, _ = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-R4-F64"}).json()["id"]

    def upload_binary(name: str, filename: str, raw_bytes: bytes, arm_type: str = "categorical"):
        ds = client.post(
            "/api/datasets",
            json={"name": name, "project_id": pid, "patient_id_column": "USUBJID"},
        ).json()["id"]
        up = client.post(
            f"/api/datasets/{ds}/files?project_id={pid}",
            files=[("files", (filename, io.BytesIO(raw_bytes), "application/octet-stream"))],
        )
        assert up.status_code == 200, up.text
        fid = up.json()[0]["id"]
        patch = client.patch(
            f"/api/datasets/{ds}/variables?project_id={pid}&file_id={fid}",
            json={"variables": [
                {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                {"column_name": "ARM", "effective_data_type": arm_type},
                {"column_name": "AVAL", "effective_data_type": "numeric"},
                {"column_name": "CNSR", "effective_data_type": "numeric"},
            ]},
        )
        assert patch.status_code == 200, patch.text
        return ds, fid

    # A. Parquet float64 status [0.0, 0.0, 1.0, 1.0]
    df_pq = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": pd.array([0.0, 0.0, 1.0, 1.0], dtype="float64"),
    })
    pq_path = tmp_path / "syn_r4_f64_status.parquet"
    df_pq.to_parquet(pq_path, index=False)
    ds_pq, fid_pq = upload_binary("SYN_R4_PQ_F64", "syn_r4_f64_status.parquet", pq_path.read_bytes())

    for bad_code in ("1e-400", "-1e-400", "9007199254740992.5", "0.10000000000000001", "1e400"):
        r_bad = client.post(
            f"/api/datasets/{ds_pq}/survival-results",
            json=_sap_payload(pid, ds_pq, fid_pq, event_code=bad_code, censor_code="1", covariates=[]),
        )
        assert r_bad.status_code == 422, f"Expected 422 for {bad_code}: {r_bad.text}"
        assert r_bad.json()["code"] == "UNREPRESENTABLE_NUMERIC_CODE"

    # Equivalent valid codes ("0" vs "0.0") still blocked with AMBIGUOUS_EQUIVALENT_STATUS_CODES
    r_eq = client.post(
        f"/api/datasets/{ds_pq}/survival-results",
        json=_sap_payload(pid, ds_pq, fid_pq, event_code="0", censor_code="0.0", covariates=[]),
    )
    assert r_eq.status_code == 422, r_eq.text
    assert r_eq.json()["code"] == "AMBIGUOUS_EQUIVALENT_STATUS_CODES"

    # Normal unambiguous float64 codes ("0.0", "1") -> 200 with exact counts
    r_ok = client.post(
        f"/api/datasets/{ds_pq}/survival-results",
        json=_sap_payload(pid, ds_pq, fid_pq, event_code="0.0", censor_code="1", covariates=[]),
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["total_events"] == 2 and r_ok.json()["total_censored"] == 2

    # B. Parquet float64 fractional unambiguous codes [0.1, 0.1, 2.5, 2.5] -> 200
    df_frac = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": ["A", "A", "B", "B"],
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": pd.array([0.1, 0.1, 2.5, 2.5], dtype="float64"),
    })
    pq_frac = tmp_path / "syn_r4_f64_frac.parquet"
    df_frac.to_parquet(pq_frac, index=False)
    ds_fr, fid_fr = upload_binary("SYN_R4_PQ_FRAC", "syn_r4_f64_frac.parquet", pq_frac.read_bytes())

    r_frac_ok = client.post(
        f"/api/datasets/{ds_fr}/survival-results",
        json=_sap_payload(pid, ds_fr, fid_fr, event_code="0.1", censor_code="2.5", covariates=[]),
    )
    assert r_frac_ok.status_code == 200, r_frac_ok.text
    assert r_frac_ok.json()["total_events"] == 2 and r_frac_ok.json()["total_censored"] == 2

    r_frac_trail = client.post(
        f"/api/datasets/{ds_fr}/survival-results",
        json=_sap_payload(pid, ds_fr, fid_fr, event_code="0.100", censor_code="2.50", covariates=[]),
    )
    assert r_frac_trail.status_code == 200, r_frac_trail.text
    assert r_frac_trail.json()["total_events"] == 2 and r_frac_trail.json()["total_censored"] == 2

    # C. Parquet float64 arm column parity (same guard on reference_arm / comparison_arm)
    df_arm = pd.DataFrame({
        "USUBJID": ["SYN-1", "SYN-2", "SYN-3", "SYN-4"],
        "ARM": pd.array([0.0, 0.0, 1.0, 1.0], dtype="float64"),
        "AVAL": [1.0, 2.0, 1.0, 2.0],
        "CNSR": pd.array([0.0, 1.0, 0.0, 1.0], dtype="float64"),
    })
    pq_arm = tmp_path / "syn_r4_f64_arm.parquet"
    df_arm.to_parquet(pq_arm, index=False)
    ds_arm, fid_arm = upload_binary("SYN_R4_PQ_ARM", "syn_r4_f64_arm.parquet", pq_arm.read_bytes(), arm_type="numeric")

    for bad_arm in ("1e-400", "9007199254740992.5"):
        r_arm_bad = client.post(
            f"/api/datasets/{ds_arm}/survival-results",
            json=_sap_payload(
                pid, ds_arm, fid_arm, reference_arm=bad_arm, comparison_arm="1",
                event_code="0", censor_code="1", covariates=[],
            ),
        )
        assert r_arm_bad.status_code == 422, r_arm_bad.text
        assert r_arm_bad.json()["code"] == "UNREPRESENTABLE_NUMERIC_CODE"

    r_arm_ok = client.post(
        f"/api/datasets/{ds_arm}/survival-results",
        json=_sap_payload(
            pid, ds_arm, fid_arm, reference_arm="0.0", comparison_arm="1",
            event_code="0", censor_code="1", covariates=[],
        ),
    )
    assert r_arm_ok.status_code == 200, r_arm_ok.text

    # D. XPT double status [0.0, 0.0, 1.0, 1.0] & [0.1, 0.1, 2.5, 2.5]
    xpt_path = tmp_path / "syn_r4_xpt_f64.xpt"
    pyreadstat.write_xport(df_pq, str(xpt_path), table_name="SYNF64")
    ds_xpt, fid_xpt = upload_binary("SYN_R4_XPT_F64", "syn_r4_xpt_f64.xpt", xpt_path.read_bytes())

    for bad_code in ("1e-400", "9007199254740992.5"):
        r_xpt_bad = client.post(
            f"/api/datasets/{ds_xpt}/survival-results",
            json=_sap_payload(pid, ds_xpt, fid_xpt, event_code=bad_code, censor_code="1", covariates=[]),
        )
        assert r_xpt_bad.status_code == 422, r_xpt_bad.text
        assert r_xpt_bad.json()["code"] == "UNREPRESENTABLE_NUMERIC_CODE"

    xpt_frac_path = tmp_path / "syn_r4_xpt_frac.xpt"
    pyreadstat.write_xport(df_frac, str(xpt_frac_path), table_name="SYNFRAC")
    ds_xf, fid_xf = upload_binary("SYN_R4_XPT_FRAC", "syn_r4_xpt_frac.xpt", xpt_frac_path.read_bytes())
    r_xpt_ok = client.post(
        f"/api/datasets/{ds_xf}/survival-results",
        json=_sap_payload(pid, ds_xf, fid_xf, event_code="0.1", censor_code="2.5", covariates=[]),
    )
    assert r_xpt_ok.status_code == 200, r_xpt_ok.text
    assert r_xpt_ok.json()["total_events"] == 2 and r_xpt_ok.json()["total_censored"] == 2


def test_r4_p2_1_api_risk_table_times_exact_int_max_float64_boundary(syn_env):
    import sys

    client, _, _ = syn_env
    pid, ds, fid, _, _ = _upload_survival_table(client, _syn16_rows(), name="SYN_RISK_INT_MAX")
    max_int = int(sys.float_info.max)

    # Exact int(sys.float_info.max) -> 200
    raw_exact_max = json.dumps(_sap_payload(pid, ds, fid, risk_table_times=[0, max_int]))
    r_max_ok = client.post(
        f"/api/datasets/{ds}/survival-results",
        content=raw_exact_max,
        headers={"Content-Type": "application/json"},
    )
    assert r_max_ok.status_code == 200, r_max_ok.text
    assert r_max_ok.json()["risk_table"]["times"] == [0.0, sys.float_info.max]

    # int(sys.float_info.max) + 1 -> 422 (must NOT round down to sys.float_info.max)
    raw_max_plus_1 = json.dumps(_sap_payload(pid, ds, fid, risk_table_times=[max_int + 1]))
    r_max_reject = client.post(
        f"/api/datasets/{ds}/survival-results",
        content=raw_max_plus_1,
        headers={"Content-Type": "application/json"},
    )
    assert r_max_reject.status_code == 422, r_max_reject.text

    # Negative integer -> 422
    raw_neg = json.dumps(_sap_payload(pid, ds, fid, risk_table_times=[-1]))
    r_neg = client.post(
        f"/api/datasets/{ds}/survival-results",
        content=raw_neg,
        headers={"Content-Type": "application/json"},
    )
    assert r_neg.status_code == 422, r_neg.text
