"""Frozen synthetic acceptance through the normal project upload and summary routes."""
import csv
import hashlib
import io
import json
from pathlib import Path
from stat import S_IMODE

import pytest

from tests.test_c35_wide_parquet_preview import api_env  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "c34"
ADSL = "SYN_ADSL_SAFE_40.csv"
ADAE = "SYN_ADAE_SAFE_40.csv"


def _upload(client, project, name, content):
    dataset = client.post("/api/datasets", json={"name": name, "project_id": project}).json()["id"]
    reply = client.post(f"/api/datasets/{dataset}/files", params={"project_id": project},
                        files={"files": (name, content, "application/octet-stream")})
    assert reply.status_code == 200, reply.text
    item = reply.json()[0]
    assert item["parse_status"] == "parsed", item
    return dataset, item["id"]


def _csv_rows(name):
    return list(csv.DictReader(io.StringIO((FIXTURES / name).read_text(encoding="utf-8"))))


def _csv_bytes(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode()


def _snapshot(upload, session):
    paths = {}
    for path in upload.rglob("*"):
        info = path.stat()
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        paths[path] = (S_IMODE(info.st_mode), info.st_size, info.st_mtime_ns, digest)
    with session() as db:
        sqlite = db.connection().connection.driver_connection
        return paths, tuple(sqlite.iterdump())


def _payload(adsl, adae, mode):
    config = {
        "adsl_file_id": adsl[1], "adae_dataset_id": adae[0], "adae_file_id": adae[1],
        "adsl_subject": "USUBJID", "adae_subject": "USUBJID", "arm": "ARM",
        "soc": "SOC", "pt": "PT", "grade": "AETOXGR", "teae_flag": "TRTEMFL",
        "teae_true_values": ["Y"], "sae_flag": "AESER", "sae_true_values": ["Y"],
        "eair_mode": mode,
    }
    config.update({"exposure": "PY"} if mode == "A" else {
        "start": "TRTSDT", "censor": "EOSDT", "onset": "AESTDT",
    })
    return config


def _summary(client, project, adsl, adae, mode):
    return client.post(f"/api/datasets/{adsl[0]}/safety-ae-summary",
                       params={"project_id": project}, json=_payload(adsl, adae, mode))


def _assert_equivalent(actual, expected):
    if isinstance(expected, dict):
        for key, value in expected.items():
            if key not in {"fixture_id", "synthetic_only", "method"}:
                _assert_equivalent(actual[key], value)
    elif isinstance(expected, list):
        assert len(actual) == len(expected)
        for left, right in zip(actual, expected):
            _assert_equivalent(left, right)
    elif isinstance(expected, float):
        assert actual == pytest.approx(expected, abs=1e-4)
    else:
        assert actual == expected


@pytest.fixture
def syn_env(api_env):
    client, upload, _, session = api_env
    project = client.post("/api/projects", json={"name": "SYN-C34"}).json()["id"]
    other = client.post("/api/projects", json={"name": "SYN-C34-OTHER"}).json()["id"]
    return client, upload, session, project, other


@pytest.mark.parametrize("mode", ["A", "B"])
def test_frozen_dual_mode(syn_env, mode):
    client, upload, session, project, _ = syn_env
    adsl = _upload(client, project, ADSL, (FIXTURES / ADSL).read_bytes())
    adae = _upload(client, project, ADAE, (FIXTURES / ADAE).read_bytes())
    before = _snapshot(upload, session)
    result = _summary(client, project, adsl, adae, mode)
    assert result.status_code == 200, result.text
    expected = json.loads((FIXTURES / "oracle_summary_40.json").read_text())
    _assert_summary(result.json(), next(item for item in expected if item["mode"] == mode))
    assert "SYN-A01" not in result.text
    assert _snapshot(upload, session) == before

def _by_key(summary):
    return {(row["subset"], row["level"], row["SOC"], row["PT"]): row for row in summary["rows"]}


def _assert_summary(result, expected):
    assert result["mode"] == expected["mode"]
    assert result["denominator_label"] == expected["denominator_label"]
    actual = _by_key(result)
    target = _by_key(expected)
    assert actual.keys() == target.keys()
    assert len(result["rows"]) == len(actual)
    _assert_equivalent(actual, target)


@pytest.mark.parametrize("column,value,code", [
    ("USUBJID", "SYN-ORPHAN", "ORPHAN_SAFETY_SUBJECTS"),
    ("AETOXGR", "Grade X", "INVALID_CTCAE_GRADE"),
    ("TRTEMFL", "", "INVALID_TEAE_FLAG"),
    ("AESTDT", "2026-03", "INCOMPLETE_OR_INVALID_DATE"),
    ("AESTDT", "2025-12-31", "ONSET_BEFORE_START"),
    ("AESTDT", "2027-01-01", "POST_CENSOR_TEAE_DETECTED"),
    ("EOSDT", "2025-12-31", "CENSOR_BEFORE_START"),
    ("ADSL", "duplicate", "DUPLICATE_SAFETY_SUBJECT"),
])
def test_frozen_rejections(syn_env, column, value, code):
    client, upload, session, project, _ = syn_env
    subjects, events = _csv_rows(ADSL), _csv_rows(ADAE)
    if column == "ADSL":
        subjects.append(subjects[0].copy())
    elif column == "EOSDT":
        subjects[0][column] = value
    else:
        events[0][column] = value
    adsl = _upload(client, project, ADSL, _csv_bytes(subjects))
    adae = _upload(client, project, ADAE, _csv_bytes(events))
    before = _snapshot(upload, session)
    result = _summary(client, project, adsl, adae, "B")
    assert result.status_code == 422, result.text
    body = result.json()
    assert body["code"] == code and "rows" not in body
    assert "SYN-ORPHAN" not in result.text and "SYN-A01" not in result.text
    if code == "POST_CENSOR_TEAE_DETECTED":
        assert "请核对观察截止日和事件起病日期" in body["detail"]["message"]
    assert _snapshot(upload, session) == before


@pytest.mark.parametrize("start_day", ["2026-01-01", "2026-12-31"])
def test_frozen_censor_boundary(syn_env, start_day):
    client, upload, session, project, _ = syn_env
    subjects, events = _csv_rows(ADSL), _csv_rows(ADAE)
    next(row for row in subjects if row["USUBJID"] == "SYN-B20")["EOSDT"] = start_day
    events.append({**events[0], "USUBJID": "SYN-B20", "AESTDT": start_day, "AETOXGR": "1", "AESER": "N"})
    adsl = _upload(client, project, ADSL, _csv_bytes(subjects))
    adae = _upload(client, project, ADAE, _csv_bytes(events))
    before = _snapshot(upload, session)
    result = _summary(client, project, adsl, adae, "B")
    assert result.status_code == 200, result.text
    row = _by_key(result.json())["All", "PT", "Gastrointestinal disorders", "Nausea"]["arms"]["B"]
    expected_days = 6815 if start_day == "2026-01-01" else 7179
    assert (row["n"], row["N"], row["E"], row["risk_days_B"]) == (2, 20, 2, expected_days)
    assert _snapshot(upload, session) == before


@pytest.mark.parametrize("mode", ["A", "B"])
def test_frozen_three_arm(syn_env, mode):
    client, upload, session, project, _ = syn_env
    name = "SYN_ADSL_SAFE_3ARM.csv"
    adsl = _upload(client, project, name, (FIXTURES / name).read_bytes())
    adae = _upload(client, project, ADAE, (FIXTURES / ADAE).read_bytes())
    before = _snapshot(upload, session)
    result = _summary(client, project, adsl, adae, mode)
    assert result.status_code == 200, result.text
    body = result.json()
    if mode == "B":
        _assert_summary(body, json.loads((FIXTURES / "oracle_summary_3arm.json").read_text()))
    for row in body["rows"]:
        assert row["comparison"]["reason"] == "requires_two_arms"
        arm = row["arms"]["C"]
        assert (arm["n"], arm["N"], arm["E"], arm["eair"]["lower"]) == (0, 2, 0, 0)
        assert arm["eair"]["upper"] == pytest.approx(184.4440 if mode == "A" else 184.5703, abs=1e-4)
    assert _snapshot(upload, session) == before


def test_post_censor_non_teae(syn_env):
    client, upload, session, project, _ = syn_env
    events = _csv_rows(ADAE)
    next(row for row in events if row["TRTEMFL"] == "N")["AESTDT"] = "2027-01-01"
    adsl = _upload(client, project, ADSL, (FIXTURES / ADSL).read_bytes())
    adae = _upload(client, project, ADAE, _csv_bytes(events))
    before = _snapshot(upload, session)
    result = _summary(client, project, adsl, adae, "B")
    assert result.status_code == 200, result.text
    expected = json.loads((FIXTURES / "oracle_summary_40.json").read_text())
    _assert_summary(result.json(), expected[1])
    assert _snapshot(upload, session) == before


def test_zero_exposure_and_project_scope(syn_env):
    client, upload, session, project, other = syn_env
    subjects = _csv_rows(ADSL)
    for row in subjects:
        if row["ARM"] == "A":
            row["PY"] = "0"
    adsl = _upload(client, project, ADSL, _csv_bytes(subjects))
    adae = _upload(client, project, ADAE, (FIXTURES / ADAE).read_bytes())
    foreign = _upload(client, other, ADAE, (FIXTURES / ADAE).read_bytes())
    before = _snapshot(upload, session)
    assert before[0]
    assert all(mode == (0o444 if digest else 0o555)
               for mode, _, _, digest in before[0].values())
    result = _summary(client, project, adsl, adae, "A")
    assert result.status_code == 200, result.text
    for row in result.json()["rows"]:
        rate = row["arms"]["A"]["eair"]
        assert (rate["status"], rate["reason"], rate["rate_per_100_py"]) == (
            "not_estimable", "non_positive_exposure", None,
        )
        assert row["arms"]["B"]["eair"]["status"] == "estimable"
    for left, right in [(adsl, foreign), (foreign, adae), (adsl, (adae[0], foreign[1]))]:
        rejected = _summary(client, project, left, right, "A")
        assert rejected.status_code == 404
        assert foreign[0] not in rejected.text and foreign[1] not in rejected.text
    assert _snapshot(upload, session) == before


def _dataset_json(rows, ndjson):
    names = list(rows[0])
    metadata = {
        "datasetJSONCreationDateTime": "2027-01-02T00:00:00Z", "datasetJSONVersion": "1.1",
        "itemGroupOID": "IG.SYN_C34", "records": len(rows), "name": "SYN_C34", "label": "SYN Safety AE",
        "columns": [{"itemOID": f"IT.SYN_C34.{col}", "name": col, "label": col, "dataType": "string"}
                    for col in names],
    }
    values = [[row[col] for col in names] for row in rows]
    if ndjson:
        return ("\n".join(json.dumps(item, ensure_ascii=False) for item in [metadata, *values]) + "\n").encode()
    return json.dumps({**metadata, "rows": values}, ensure_ascii=False).encode()


def test_csv_dataset_json_ndjson_parity(syn_env, tmp_path):
    client, upload, session, project, other = syn_env
    subjects, events = _csv_rows(ADSL), _csv_rows(ADAE)
    # Distinct keys that would collide if coerced to numeric, and a text sentinel that must stay private.
    ids = {subjects[0]["USUBJID"]: "001", subjects[-1]["USUBJID"]: "1"}
    for row in [*subjects, *events]:
        row["USUBJID"] = ids.get(row["USUBJID"], row["USUBJID"])
    for event in events:
        event["SOC"] = "胃肠系统疾病"
        event["PT"] = "恶心" if event["PT"] == "Nausea" else event["PT"]
        event["AETERM"] = "SYN-FREE-TEXT-SENTINEL"
    for subject in subjects:
        if subject["USUBJID"] == "1":
            subject["EOSDT"] = "2026-01-01"
    events.append({**events[0], "USUBJID": "1", "AESTDT": "2026-01-01"})
    pairs = []
    for ext in ("csv", "json", "ndjson"):
        pair = []
        for label, rows in [("ADSL", subjects), ("ADAE", events)]:
            raw = _csv_bytes(rows) if ext == "csv" else _dataset_json(rows, ext == "ndjson")
            pair.append((_upload(client, project, f"SYN-{label}.{ext}", raw), raw))
        pairs.append(pair)
    before = _snapshot(upload, session)
    reference = {}
    for pair in pairs:
        adsl, adae = [item for item, _ in pair]
        adae_route = f"/api/datasets/{adae[0]}/safety-ae-columns"
        columns = client.get(adae_route, params={"project_id": project, "file_id": adae[1]})
        assert columns.status_code == 200 and columns.json() == list(events[0])
        assert client.get(adae_route, params={"project_id": other, "file_id": adae[1]}).status_code == 404
        for mode in ("A", "B"):
            result = _summary(client, project, adsl, adae, mode)
            assert result.status_code == 200, result.text
            assert "SYN-FREE-TEXT-SENTINEL" not in result.text
            body = result.json()
            key = ("All", "PT", "胃肠系统疾病", "恶心")
            row = _by_key(body)[key]
            assert (row["arms"]["A"]["n"], row["arms"]["B"]["n"]) == (5, 2)
            if mode == "B":
                assert (row["arms"]["A"]["risk_days_B"], row["arms"]["B"]["risk_days_B"]) == (6264, 6815)
            reference.setdefault(mode, body["rows"])
            assert body["rows"] == reference[mode]
        for (dataset, file), expected in pair:
            raw = client.get(f"/api/datasets/{dataset}/files/{file}/download", params={"project_id": project})
            assert raw.status_code == 200 and raw.content == expected
            downloaded = tmp_path / f"SYN-{dataset}.bin"
            downloaded.write_bytes(raw.content)
            assert downloaded.read_bytes() == expected
    assert _snapshot(upload, session) == before

    for pair in pairs:
        adsl, adae = [item for item, _ in pair]
        variables = f"/api/datasets/{adae[0]}/variables"
        changed = client.patch(variables, params={"project_id": project, "file_id": adae[1]},
                               json={"variables": [{"column_name": "TRTEMFL", "missing_codes": ["Y"]}]})
        assert changed.status_code == 200, changed.text
        before = _snapshot(upload, session)
        rejected = _summary(client, project, adsl, adae, "B")
        assert rejected.status_code == 422 and rejected.json()["code"] == "INVALID_TEAE_FLAG"
        assert _snapshot(upload, session) == before
