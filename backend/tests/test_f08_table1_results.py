"""F08-R1 SYN-only black-box contract with frozen independent SciPy 1.15.3 oracle."""

import hashlib
import json
import math
import stat

import pytest

from tests.test_c26_baseline_preview import make_table, rows60, sqlite_state, syn_env  # noqa: F401


def syn_rows(a=(10, 12, 14, 16), b=(12, 14, 16, 18), cats=None):
    cats = cats or (["1", "1", "0", "0"], ["1", "0", "0", "0"])
    return [dict(SUBJID=f"SYN-{i+1:03d}", ARM="SYN-A" if i < len(a) else "SYN-B",
                 AGE=str((list(a) + list(b))[i]), ALT=str(i + 1),
                 ECOG=(cats[0] + cats[1])[i], NOTE="SYN note")
            for i in range(len(a) + len(b))]


def request(client, pid, ds, fid, variables, design="RWS", group="ARM"):
    return client.post(f"/api/datasets/{ds}/table1-results", json={
        "project_id": pid, "dataset_id": ds, "file_id": fid, "study_design": design,
        "group_column": group, "variables": variables,
    })


def option(name, **other):
    return {"column_name": name, **other}


def close(actual, oracle):
    assert actual is not None
    if oracle == 0:
        assert abs(actual) < 1e-12
    else:
        assert abs(actual - oracle) / abs(oracle) < 1e-6


def test_syn_table1_01a_numeric_oracle_confirmation_and_digest(syn_env):
    client, upload, db_path = syn_env
    pid, ds, fid, filename = make_table(client, syn_rows())
    raw = upload / ds / filename
    before_sha = hashlib.sha256(raw.read_bytes()).hexdigest()
    before_db = sqlite_state(db_path)
    response = request(client, pid, ds, fid, [option("AGE")])
    assert response.status_code == 200, response.text
    body = response.json()
    age = body["variables"][0]
    assert body["schema_version"] == "icde.analysis-result.v1"
    assert body["kind"] == "table1"
    assert body["source"]["raw_sha256"] == before_sha
    assert [(s["n"], s["valid_n"], s["missing_n"]) for s in age["statistics"]] == [(8, 8, 0), (4, 4, 0), (4, 4, 0)]
    close(age["statistics"][1]["mean"], 13)
    close(age["statistics"][2]["mean"], 15)
    close(age["statistics"][1]["sd"] ** 2, 20 / 3)
    close(age["smd"]["value"], -0.7745966692414834)
    assert age["smd"]["method"] == "mean_diff_avg_sample_variance_v1"
    assert age["smd"]["valid_n"] == {"SYN-A": 4, "SYN-B": 4}
    assert age["p"]["value"] is None and age["p"]["status"] == "not_requested"
    assert len({m["metric_id"] for m in body["metrics"]}) == len(body["metrics"])
    canonical = {key: body[key] for key in (
        "schema_version", "kind", "method_spec_version", "source", "configuration",
        "subject_key", "total_n", "groups", "variables", "engine",
    )}
    independent_id = hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    assert body["result_id"] == f"sha256:{independent_id}"
    assert request(client, pid, ds, fid, [option("AGE")]).json()["result_id"] == body["result_id"]
    assert request(client, pid, ds, fid, [option("AGE")], design="RCT").json()["variables"][0]["smd"]["status"] == "not_requested"
    welch = request(client, pid, ds, fid, [option("AGE", p_enabled=True, p_method="welch_t", method_confirmed=True)]).json()
    close(welch["variables"][0]["p"]["value"], 0.3153335962012296)
    assert welch["configuration"]["confirmed_methods"] == {"AGE": "welch_t"}
    assert welch["result_id"] != body["result_id"]
    mw = request(client, pid, ds, fid, [option("AGE", p_enabled=True, p_method="mann_whitney_u", method_confirmed=True)]).json()
    close(mw["variables"][0]["p"]["value"], 0.3778216371000638)
    assert mw["engine"]["scipy"] == "1.15.3"
    assert mw["result_id"] != welch["result_id"]
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == before_sha
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == before_db
    assert '"SYN-001"' not in response.text and "SYN note" not in response.text


def test_syn_table1_01b_binary_fisher_and_independent_status(syn_env):
    client, _, _ = syn_env
    pid, ds, fid, _ = make_table(client, syn_rows())
    unselected_result = request(client, pid, ds, fid, [option("ECOG")]).json()
    unselected = unselected_result["variables"][0]
    assert unselected["statistics"][0]["valid_n"] == 8
    assert unselected["smd"]["value"] is None
    assert unselected["smd"]["status"] == "not_estimable"
    assert unselected["smd"]["reason"] == "positive_level_required"
    assert unselected["smd"]["positive_level"] is None
    assert unselected_result["configuration"]["variable_options"][0]["positive_level"] is None
    assert request(client, pid, ds, fid, [option("ECOG")], design="RCT").json()["variables"][0]["smd"]["status"] == "not_requested"
    selected_result = request(client, pid, ds, fid, [option("ECOG", positive_level="1")]).json()
    binary = selected_result["variables"][0]
    close(binary["smd"]["value"], 0.5345224838248488)
    assert binary["smd"]["positive_level"] == "1"
    assert selected_result["configuration"]["variable_options"][0]["positive_level"] == "1"
    assert selected_result["result_id"] != unselected_result["result_id"]
    flipped = request(client, pid, ds, fid, [option("ECOG", positive_level="0")]).json()["variables"][0]
    close(flipped["smd"]["value"], -0.5345224838248488)
    assert binary["available_p_methods"] == ["fisher_2x2"]
    assert min(v for row in binary["expected_counts"] for v in row) < 5
    rare = syn_rows(tuple(range(30)), tuple(range(30)),
                    (["1"] + ["0"] * 29, ["0"] * 30))
    pid2, ds2, fid2, _ = make_table(client, rare, "SYN_RARE")
    result = request(client, pid2, ds2, fid2, [option("ECOG", p_enabled=True, p_method="fisher_2x2", method_confirmed=True)]).json()
    close(result["variables"][0]["p"]["value"], 1.0)
    sparse = request(client, pid2, ds2, fid2, [option("ECOG", p_enabled=True, p_method="pearson_chi2", method_confirmed=True)]).json()
    assert sparse["variables"][0]["p"]["value"] is None
    assert sparse["variables"][0]["p"]["status"] == "not_estimable_sparse_table"
    separated = syn_rows(cats=(["1"] * 4, ["0"] * 4))
    pid3, ds3, fid3, _ = make_table(client, separated, "SYN_SEPARATED")
    result3 = request(client, pid3, ds3, fid3, [option("ECOG", positive_level="1", p_enabled=True, p_method="fisher_2x2", method_confirmed=True)]).json()
    var3 = result3["variables"][0]
    close(var3["p"]["value"], 0.028571428571428567)
    assert var3["smd"]["status"] == "not_estimable" and var3["smd"]["reason"] == "zero_variance"
    assert request(client, pid3, ds3, fid3, [option("ECOG", positive_level="1")], design="RCT").json()["variables"][0]["smd"]["reason"] == "zero_variance"
    assert request(client, pid, ds, fid, [option("ECOG", positive_level="bogus")]).status_code == 422


def test_syn_table1_01c_chi2_and_01d_three_groups(syn_env):
    client, _, _ = syn_env
    rows = syn_rows(tuple(range(30)), tuple(range(30)),
                    (["1"] * 12 + ["0"] * 18, ["1"] * 18 + ["0"] * 12))
    pid, ds, fid, _ = make_table(client, rows)
    outcome = request(client, pid, ds, fid, [option("ECOG", p_enabled=True, p_method="pearson_chi2", method_confirmed=True)]).json()
    var = outcome["variables"][0]
    assert var["expected_counts"] == [[15, 15], [15, 15]]
    close(var["p"]["value"], 0.12133525035848208)
    rows = rows60()
    for i, row in enumerate(rows):
        row["ARM"] = ["SYN-A", "SYN-B", "SYN-C"][i // 20]
        row["ECOG"] = "UNK" if i in (0, 1, 20, 21, 40) else str(i % 2)
    pid2, ds2, fid2, _ = make_table(client, rows, "SYN_3ARM")
    multi = request(client, pid2, ds2, fid2, [option("ECOG", p_enabled=True, p_method="pearson_chi2", method_confirmed=True)]).json()
    v = multi["variables"][0]
    assert [s["valid_n"] for s in v["statistics"]] == [55, 18, 18, 19]
    assert [s["missing_n"] for s in v["statistics"]] == [5, 2, 2, 1]
    assert [s["missing_percent"] for s in v["statistics"]] == [100*5/60, 10, 10, 5]
    assert v["smd"]["status"] == v["p"]["status"] == "deferred_multiarm"
    assert v["p"]["value"] is None and v["smd"]["value"] is None
    for row in rows:
        row["ECOG"] = "UNK"
    pid3, ds3, fid3, _ = make_table(client, rows, "SYN_3ARM_EMPTY")
    empty_multi = request(client, pid3, ds3, fid3, [option("ECOG")]).json()["variables"][0]
    assert empty_multi["smd"]["status"] == empty_multi["p"]["status"] == "not_estimable"


def test_syn_table1_02_degraded_and_rejections(syn_env):
    client, _, _ = syn_env
    rows = syn_rows()
    for row in rows:
        row["ARM"] = "SYN-A"
    pid, ds, fid, _ = make_table(client, rows)
    single = request(client, pid, ds, fid, [option("AGE")]).json()["variables"][0]
    assert single["p"]["status"] == single["smd"]["status"] == "not_estimable_single_arm"
    assert client.post(f"/api/datasets/{ds}/baseline-preview?project_id={pid}", json={
        "group_column": "ARM", "analysis_columns": ["AGE"], "file_id": fid,
    }).status_code == 422  # C26 remains 2–10 groups.
    rows = syn_rows()
    for row in rows:
        row["AGE"] = "999"
    pid2, ds2, fid2, _ = make_table(client, rows, "SYN_EMPTY")
    empty = request(client, pid2, ds2, fid2, [option("AGE", p_enabled=True, p_method="welch_t", method_confirmed=True)]).json()["variables"][0]
    assert empty["p"]["status"] == empty["smd"]["status"] == "not_estimable"
    empty_rct = request(client, pid2, ds2, fid2, [option("AGE")], design="RCT").json()["variables"][0]
    assert empty_rct["p"]["status"] == empty_rct["smd"]["status"] == "not_estimable"
    rows = syn_rows(a=(10, 10, 10, 10), b=(10, 10, 10, 10))
    pid3, ds3, fid3, _ = make_table(client, rows, "SYN_CONSTANT")
    constant = request(client, pid3, ds3, fid3, [option("AGE", p_enabled=True, p_method="mann_whitney_u", method_confirmed=True)]).json()["variables"][0]
    assert constant["p"]["reason"] == constant["smd"]["reason"] == "zero_variance"
    rows = syn_rows()
    for row in rows[:3]:
        row["AGE"] = "999"
    pid4, ds4, fid4, _ = make_table(client, rows, "SYN_ONE_VALID")
    hidden = request(client, pid4, ds4, fid4, [option("AGE", p_enabled=True, p_method="welch_t", method_confirmed=True)]).json()["variables"][0]
    assert hidden["statistics"][0]["mean"] is None
    assert hidden["statistics"][1]["mean"] is None
    assert hidden["p"]["status"] == hidden["smd"]["status"] == "suppressed"
    assert request(client, pid4, ds4, fid4, [option("NOTE")]).status_code == 422
    assert request(client, pid4, ds4, fid4, [option("SUBJID")]).status_code == 422
    assert request(client, pid4, ds4, fid4, [option("AGE"), option("AGE")]).status_code == 422
    assert request(client, pid4, ds4, fid4, [option("AGE", p_enabled=True, p_method="fisher_2x2", method_confirmed=True)]).status_code == 422
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert request(client, other, ds4, fid4, [option("AGE")]).status_code == 404
    wrong_file = request(client, pid4, ds4, fid3, [option("AGE")])
    assert wrong_file.status_code == 404
    assert "SYN-001" not in wrong_file.text


def test_syn_table1_02_sparse_2xk_and_source_revision(syn_env):
    client, _, _ = syn_env
    rows = syn_rows(cats=(["0", "1", "2", "2"], ["0", "1", "2", "2"]))
    pid, ds, fid, _ = make_table(client, rows, "SYN_2XK")
    baseline = request(client, pid, ds, fid, [option("ECOG")]).json()
    variable = baseline["variables"][0]
    assert variable["smd"]["status"] == "deferred_multicategory_smd"
    assert request(client, pid, ds, fid, [option("ECOG")], design="RCT").json()["variables"][0]["smd"]["status"] == "deferred_multicategory_smd"
    assert variable["available_p_methods"] == []
    sparse = request(client, pid, ds, fid, [option("ECOG", p_enabled=True, p_method="pearson_chi2", method_confirmed=True)]).json()
    assert sparse["variables"][0]["p"]["status"] == "not_estimable_sparse_table"
    assert sparse["variables"][0]["p"]["value"] is None
    assert sparse["result_id"] != baseline["result_id"]
    patch = client.patch(f"/api/datasets/{ds}/variables?project_id={pid}&file_id={fid}", json={
        "variables": [{"column_name": "ECOG", "label": "SYN ECOG revised"}],
    })
    assert patch.status_code == 200, patch.text
    revised = request(client, pid, ds, fid, [option("ECOG")]).json()
    assert revised["source"]["raw_sha256"] == baseline["source"]["raw_sha256"]
    assert revised["source"]["codebook_revision"] != baseline["source"]["codebook_revision"]
    assert revised["result_id"] != baseline["result_id"]


def test_syn_table1_02_lexical_nan_matches_c26_missing_policy(syn_env):
    client, _, _ = syn_env
    rows = syn_rows()
    rows[0]["AGE"] = "nan"
    rows[4]["AGE"] = "NaN"
    pid, ds, fid, _ = make_table(client, rows, "SYN_LEXICAL_NAN")
    outcome = request(client, pid, ds, fid, [option("AGE", p_enabled=True, p_method="welch_t", method_confirmed=True)])
    assert outcome.status_code == 200, outcome.text
    summaries = outcome.json()["variables"][0]["statistics"]
    assert [(s["valid_n"], s["missing_n"], s["missing_percent"]) for s in summaries] == [
        (6, 2, 25.0), (3, 1, 25.0), (3, 1, 25.0),
    ]
    assert outcome.json()["variables"][0]["p"]["valid_n"] == {"SYN-A": 3, "SYN-B": 3}
    c26 = client.post(f"/api/datasets/{ds}/baseline-preview?project_id={pid}", json={
        "group_column": "ARM", "analysis_columns": ["AGE"], "file_id": fid,
    })
    assert c26.status_code == 200, c26.text
    assert [s["valid_n"] for s in c26.json()["variables"][0]["statistics"]] == [6, 3, 3]


@pytest.mark.parametrize("column,value,code", [
    ("ARM", "", "MISSING_GROUP_VALUES"),
    ("SUBJID", "", "MISSING_SUBJECT_KEY_VALUES"),
    ("SUBJID", "SYN-002", "DUPLICATE_SUBJECT_KEY"),
    ("AGE", "inf", "INVALID_NUMERIC_VALUE"),
    ("AGE", "+inf", "INVALID_NUMERIC_VALUE"),
    ("AGE", "-inf", "INVALID_NUMERIC_VALUE"),
])
def test_syn_table1_02_bad_source_never_echoes_cells(syn_env, column, value, code):
    client, upload, db_path = syn_env
    rows = syn_rows()
    rows[0][column] = value
    pid, ds, fid, filename = make_table(client, rows)
    raw = upload / ds / filename
    before_sha = hashlib.sha256(raw.read_bytes()).hexdigest()
    before_db = sqlite_state(db_path)
    response = request(client, pid, ds, fid, [option("AGE")])
    assert response.status_code == 422, response.text
    assert response.json()["code"] == code
    assert "SYN-002" not in response.text
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == before_sha
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert sqlite_state(db_path) == before_db
