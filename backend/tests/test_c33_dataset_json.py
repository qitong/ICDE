"""Executable C33 acceptance against the scoped upload, preview, codebook and download APIs."""
import hashlib
import json
from decimal import Decimal
from pathlib import Path
from stat import S_IMODE

import pytest

from app.models.dataset import Dataset, DatasetFile
from app.models.dataset_variable import DatasetVariable
from app.services.codebook_service import CodebookService
from app.services.cohort_engine import CohortEngine
from app.services.file_parser import FileParser
from tests.test_c35_wide_parquet_preview import api_env  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "c33"


@pytest.fixture
def scoped_upload(api_env):
    client, upload, _, session = api_env
    project = client.post("/api/projects", json={"name": "SYN-C33"}).json()["id"]
    other = client.post("/api/projects", json={"name": "SYN-C33-OTHER"}).json()["id"]
    dataset = client.post(
        "/api/datasets", json={"name": "SYN-DATASET-JSON", "project_id": project},
    ).json()["id"]
    return client, upload, session, dataset, project, other


@pytest.mark.parametrize(
    "name,offset,limit,total,first,last,mime",
    [
        ("SYN_ADLB_V11.json", 0, 50, 4, "001-001", "001-001", "application/json"),
        ("SYN_ADLB_V11.ndjson", 1000, 50, 1200, "SYN-1001", "SYN-1050", "application/x-ndjson"),
        ("SYN_EMPTY_V11.json", 0, 50, 0, None, None, "application/json"),
    ],
)
def test_syn_round_trip(scoped_upload, tmp_path, name, offset, limit, total, first, last, mime):
    client, upload, _, dataset, project, other = scoped_upload
    source = (FIXTURES / name).read_bytes()
    result = client.post(f"/api/datasets/{dataset}/files?project_id={project}", files={"files": (name, source, mime)})
    assert result.status_code == 200, result.text
    item = result.json()[0]
    assert (item["parse_status"], item["row_count"]) == ("parsed", total)
    raw = upload / dataset / item["file_name"]
    assert S_IMODE(raw.stat().st_mode) == 0o444
    assert S_IMODE(raw.parent.stat().st_mode) == 0o555
    route = f"/api/datasets/{dataset}/files/{item['id']}"
    preview_url = f"{route}/preview?project_id={project}&offset={offset}&limit={limit}"
    response = client.get(preview_url)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["dataset_json_metadata"]["records"] == total
    assert preview["total_rows"] == preview["row_count"] == total
    assert preview["offset"] == offset and preview["limit"] == limit
    assert preview["has_more"] == (offset + limit < total)
    assert not preview["metadata_only"]
    assert preview["columns"] == preview["all_columns"]
    assert preview["columns"][0]["key_sequence"] == 1
    assert len(preview["rows"]) == min(limit, total - offset)
    assert preview["rows"] == preview["sample_rows"]
    if total:
        assert preview["rows"][0]["USUBJID"] == first
        assert preview["rows"][-1]["USUBJID"] == last
    for suffix in ("preview", "download"):
        assert client.get(f"{route}/{suffix}?project_id={other}").status_code == 404
    assert client.get(preview_url + "&projected_columns=USUBJID").status_code == 422
    assert client.get(preview_url + "&metadata_only=true").status_code == 422

    download = client.get(f"{route}/download?project_id={project}")
    assert download.status_code == 200
    assert download.headers["content-type"] == mime
    assert name in download.headers["content-disposition"]
    downloaded = tmp_path / name
    downloaded.write_bytes(download.content)
    assert downloaded.read_bytes() == raw.read_bytes() == source
    digest = hashlib.sha256(downloaded.read_bytes()).hexdigest()
    print(f"C33 readback {name} SHA-256 {digest} RAW 0444/0555")
    frame = FileParser.read_file(downloaded)
    assert len(frame) == total
    if total:
        assert frame["USUBJID"].iloc[offset] == first
    if name == "SYN_ADLB_V11.json":
        assert FileParser.read_file_for_diff(downloaded)["USUBJID"].tolist() == ["001-001"] * 4
        assert CohortEngine.read_tabular_lexical(downloaded)["AVAL_HIGH_PRECISION"].tolist() == frame["AVAL_HIGH_PRECISION"].tolist()
        values = [Decimal(value) for value in frame["AVAL_HIGH_PRECISION"]]
        assert sum(values) == Decimal("0.001000")
        assert sum(values) / len(values) == Decimal("0.000250")
        assert preview["rows"][0]["AVAL_HIGH_PRECISION"] == "0.000125"
        label = json.loads(source)["columns"][2]["label"]
        assert preview["column_labels"]["AVAL_HIGH_PRECISION"].encode() == label.encode()
        variables = f"/api/datasets/{dataset}/variables?project_id={project}&file_id={item['id']}"
        code = "AVAL_HIGH_PRECISION"
        profile = next(v for v in client.get(variables).json()["variables"] if v["column_name"] == code)
        assert profile["label"] == label and profile["inferred_data_type"] == "numeric"
        override = "SYN 人工覆盖标签"
        patched = client.patch(variables, json={"variables": [{"column_name": code, "label": override}]})
        assert patched.status_code == 200, patched.text
        assert client.get(preview_url).json()["column_labels"][code] == override
        assert raw.read_bytes() == source


def _invalid_payload(case, source):
    data = json.loads(source)
    if case == "duplicate-key":
        return source.replace(b'"records": 4', b'"records": 4, "records": 4')
    if case == "usdm":
        data = {"usdmVersion": "4.0", "study": {"name": "SYN-USDM"}}
    elif case in ("1x1", "1.1x0"):
        data["datasetJSONVersion"] = case
    elif case == "records":
        data["records"] = 999
    elif case == "missing-rows":
        del data["rows"]
    elif case == "row-width":
        data["rows"][0].pop()
    elif case == "duplicate-column":
        data["columns"][1]["name"] = data["columns"][0]["name"]
    elif case in ("NaN", "Infinity"):
        data["rows"][0][2] = case
    elif case == "depth":
        data["rows"][0][2] = "[" * 17 + "]" * 17
        return json.dumps(data).replace('"' + data["rows"][0][2] + '"', data["rows"][0][2]).encode()
    elif case == "source-system":
        data["sourceSystem"] = "SYN invalid"
    elif case == "missing-column-type":
        del data["columns"][1]["dataType"]
    return json.dumps(data).encode()


@pytest.mark.parametrize("case", [
    "1x1", "1.1x0", "usdm", "records", "missing-rows", "row-width",
    "duplicate-column", "duplicate-key", "NaN", "Infinity", "depth", "source-system",
    "missing-column-type", "ndjson-invalid-row",
])
def test_invalid_upload_leaves_no_residue(scoped_upload, case):
    client, upload, session, dataset, project, _ = scoped_upload
    source = (FIXTURES / "SYN_ADLB_V11.json").read_bytes()
    before = {path.relative_to(upload): S_IMODE(path.stat().st_mode) for path in upload.rglob("*")}
    name = "SYN-invalid.json"
    if case == "ndjson-invalid-row":
        name = "SYN-invalid.ndjson"
        payload = (FIXTURES / "SYN_ADLB_V11.ndjson").read_bytes() + b"[]\n"
    else:
        payload = _invalid_payload(case, source)
    result = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files=[("files", ("SYN-valid.json", source)), ("files", (name, payload))],
    )
    assert result.status_code == 422, result.text
    assert {path.relative_to(upload): S_IMODE(path.stat().st_mode) for path in upload.rglob("*")} == before
    with session() as db:
        assert db.query(DatasetFile).count() == db.query(DatasetVariable).count() == 0
        dataset_row = db.get(Dataset, dataset)
        assert dataset_row.row_count is None and dataset_row.column_count is None


def test_optional_metadata_and_untruncated_label(scoped_upload):
    client, _, _, dataset, project, _ = scoped_upload
    data = json.loads((FIXTURES / "SYN_ADLB_V11.json").read_bytes())
    del data["sourceSystem"], data["studyOID"]
    label = "  " + "合成测量值" * 60 + "  "
    data["columns"][2]["label"] = label
    result = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files={"files": ("SYN-optional.json", json.dumps(data, ensure_ascii=False).encode())},
    )
    assert result.status_code == 200, result.text
    item = result.json()[0]
    code = data["columns"][2]["name"]
    assert item["column_labels"][code] == label
    url = f"/api/datasets/{dataset}"
    preview = client.get(f"{url}/files/{item['id']}/preview?project_id={project}").json()
    assert preview["column_labels"][code] == label
    variables = client.get(f"{url}/variables?project_id={project}&file_id={item['id']}").json()["variables"]
    assert next(v["label"] for v in variables if v["column_name"] == code) == label



@pytest.mark.parametrize("suffix", ["json", "ndjson", "csv"])
def test_codebook_label_updates_keep_format_limits_and_raw_protection(scoped_upload, suffix):
    client, upload, session, dataset, project, other = scoped_upload
    label = "  " + "合成测量值" * 60 + "  "
    document = json.loads((FIXTURES / "SYN_ADLB_V11.json").read_bytes())
    row_data = document.pop("rows")
    column = document["columns"][2]
    code = column["name"]
    column["label"] = label
    if suffix == "csv":
        source = f"{code}\n0.000125\n".encode()
    elif suffix == "json":
        source = json.dumps({**document, "rows": row_data}, ensure_ascii=False).encode()
    else:
        source = ("\n".join(json.dumps(row, ensure_ascii=False) for row in [document, *row_data]) + "\n").encode()
    result = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files={"files": (f"SYN-label.{suffix}", source)},
    )
    assert result.status_code == 200, result.text
    item = result.json()[0]
    raw = upload / dataset / item["file_name"]
    url = f"/api/datasets/{dataset}/variables?project_id={project}&file_id={item['id']}"

    if suffix == "csv":
        overflow = client.patch(url, json={"variables": [{"column_name": code, "label": label}]})
        assert overflow.status_code == 422 and "maximum length 255" in overflow.text
        return

    # The old client resubmitted the current label when the user edited only the unit.
    result = client.patch(url, json={"variables": [{"column_name": code, "unit": "mmol/L", "label": label}]})
    assert result.status_code == 200, result.text
    profile = next(v for v in result.json()["variables"] if v["column_name"] == code)
    assert profile["unit"] == "mmol/L" and profile["label"] == label

    changed = "合" * 4096
    result = client.patch(url, json={"variables": [{"column_name": code, "label": changed}]})
    assert result.status_code == 200, result.text
    assert next(v["label"] for v in result.json()["variables"] if v["column_name"] == code) == changed
    overflow = client.patch(url, json={"variables": [{"column_name": code, "unit": "SYN-ignored", "label": changed + "成"}]})
    assert overflow.status_code == 422 and "maximum length 4096" in overflow.text
    persisted = next(v for v in client.get(url).json()["variables"] if v["column_name"] == code)
    assert persisted["label"] == changed and persisted["unit"] == "mmol/L"
    assert client.patch(url.replace(project, other), json={"variables": [{"column_name": code, "label": "SYN-OTHER"}]}).status_code == 404

    preview = client.get(f"/api/datasets/{dataset}/files/{item['id']}/preview?project_id={project}")
    assert preview.json()["column_labels"][code] == changed
    assert raw.read_bytes() == source
    assert S_IMODE(raw.stat().st_mode) == 0o444 and S_IMODE(raw.parent.stat().st_mode) == 0o555

    with session() as db:
        ds_file = db.get(DatasetFile, item["id"])
        # Exercise metadata fallback with no overlay; all changes stay in this session.
        db.query(DatasetVariable).filter_by(file_id=item["id"]).delete()
        ds_file.file_path = str(upload / "SYN-absent")
        safe = next(c for c in CodebookService.build_llm_safe_columns(db, db.get(Dataset, dataset), ds_file) if c["name"] == code)
        assert safe["label"] == label
        assert safe["sample_values"] == [] and safe["sample_values_redacted"] is True


def test_official_decimal_text_and_temporal_integer_target(scoped_upload):
    client, _, _, dataset, project, _ = scoped_upload
    data = json.loads((FIXTURES / "SYN_ADLB_V11.json").read_bytes())
    data["columns"][2]["dataType"] = "decimal"
    data["columns"].append({
        "itemOID": "IT.SYN_ADLB.ADT", "name": "ADT", "label": "SYN date",
        "dataType": "date", "targetDataType": "integer",
    })
    value = "0.123456789012345678901234567890"
    data["rows"][0][2] = value
    for row in data["rows"]:
        row.append("2027-01-02")
    result = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files={"files": ("SYN-official-types.json", json.dumps(data).encode())},
    )
    assert result.status_code == 200, result.text
    preview = client.get(f"/api/datasets/{dataset}/preview?project_id={project}").json()
    assert preview["rows"][0]["AVAL_HIGH_PRECISION"] == value
    assert preview["rows"][0]["ADT"] == "2027-01-02"
    assert preview["columns"][-1]["data_type"] == "date"
