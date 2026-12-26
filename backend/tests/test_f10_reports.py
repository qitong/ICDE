"""F10-R1a black-box SYN cohort/Table 1 report and export gates."""

import io
import re
import sqlite3
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from pypdf import PdfReader

from tests.test_c26_baseline_preview import make_table, syn_env  # noqa: F401
from tests.test_f08_table1_results import syn_rows


def _confirmed_chain(client, rows=None, criteria=None, age_missing_codes=None):
    pid, source_ds, source_fid, _ = make_table(client, rows if rows is not None else syn_rows(), "SYN_F10_SOURCE")
    draft_response = client.post(f"/api/datasets/{source_ds}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": source_fid, "subject_key": "SUBJID",
        "name": "SYN F10 all eligible", "criteria": criteria if criteria is not None else [
            {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE",
             "operator": "gte", "value": 0},
        ],
    })
    assert draft_response.status_code == 201, draft_response.text
    draft_id = draft_response.json()["id"]
    confirmed = client.post(f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}")
    assert confirmed.status_code == 201, confirmed.text
    derived = confirmed.json()["derived_dataset"]
    derived_ds = derived["id"]
    derived_fid = derived["files"][0]["id"]
    patch = client.patch(f"/api/datasets/{derived_ds}/variables?project_id={pid}&file_id={derived_fid}", json={
        "variables": [
            {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AGE", "effective_data_type": "numeric",
             **({"missing_codes": age_missing_codes} if age_missing_codes is not None else {})},
            {"column_name": "ECOG", "effective_data_type": "categorical"},
        ],
    })
    assert patch.status_code == 200, patch.text
    request = {"project_id": pid, "dataset_id": derived_ds, "file_id": derived_fid,
               "study_design": "RWS", "group_column": "ARM", "variables": [
                   {"column_name": "AGE", "p_enabled": True, "p_method": "welch_t",
                    "method_confirmed": True},
               ]}
    return pid, draft_id, request


def _create(client, pid, draft_id, table1_request, locale="zh", title="SYN first report"):
    return client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft_id, "table1_request": table1_request,
        "locale": locale, "title": title,
    })


def test_syn_report_01_recomputes_sources_and_exports_verified_docx_pdf(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    sources = client.get(f"/api/projects/{pid}/report-sources?dataset_id={request['dataset_id']}")
    assert sources.status_code == 200, sources.text
    assert [item["draft_id"] for item in sources.json()] == [draft_id]
    created = _create(client, pid, draft_id, request)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "draft"
    assert body["cohort"]["n0"] == 8 and body["cohort"]["n_final"] == 8
    assert body["table1"]["result_id"].startswith("sha256:")
    assert body["table1"]["variables"][0]["p"]["value"] == 0.3153335962012296
    assert "SYN-001" not in created.text
    assert "0.315" in body["rendered_body"]
    assert "-0.775" in body["rendered_body"]
    smd_token = next(token for token, item in body["catalog"].items()
                     if item["source"].endswith("/smd/SYN-A_vs_SYN-B"))
    cells = client.get(f"/api/projects/{pid}/reports/{body['id']}/tokens/{smd_token}/cells")
    assert cells.status_code == 200
    assert len(cells.json()["cells"]) == 8
    assert {cell["column_name"] for cell in cells.json()["cells"]} == {"AGE"}
    report_id = body["id"]
    assert client.get(f"/api/projects/{pid}/reports/{report_id}").json()["body"] == body["body"]
    verified = client.post(f"/api/projects/{pid}/reports/{report_id}/verify")
    assert verified.status_code == 200, verified.text
    assert verified.json()["status"] == "verified"
    for fmt, prefix in (("docx", b"PK"), ("pdf", b"%PDF-")):
        exported = client.get(f"/api/projects/{pid}/reports/{report_id}/export?format={fmt}")
        assert exported.status_code == 200, exported.text
        assert exported.content.startswith(prefix)
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
                xml = archive.read("word/document.xml").decode()
                assert "0.315" in xml and "-0.775" in xml
                assert "SYN-001" not in xml
        else:
            text = "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(exported.content)).pages)
            assert "0.315" in text and "0.775" in text


def test_syn_report_02_edit_and_source_drift_block_export(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    forged = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": created["revision"], "body": created["body"] + " HR=0.51",
    })
    assert forged.status_code == 200, forged.text
    bad = client.post(f"/api/projects/{pid}/reports/{rid}/verify")
    assert bad.status_code == 422
    assert "UNBOUND_NUMBER" in bad.text
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409
    assert client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": created["revision"], "body": created["body"],
    }).status_code == 409
    repaired = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": forged.json()["revision"], "body": created["body"],
    })
    assert repaired.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    change = client.patch(f"/api/datasets/{request['dataset_id']}/variables?project_id={pid}&file_id={request['file_id']}", json={
        "variables": [{"column_name": "AGE", "label": "SYN changed label"}],
    })
    assert change.status_code == 200
    stale = client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx")
    assert stale.status_code == 409
    assert "STALE_SOURCE" in stale.text


def test_syn_report_03_project_and_chain_isolation(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert _create(client, other, draft_id, request).status_code == 404
    wrong = dict(request, dataset_id=pid)
    assert _create(client, pid, draft_id, wrong).status_code in (404, 422)
    created = _create(client, pid, draft_id, request).json()
    assert client.get(f"/api/projects/{other}/reports/{created['id']}").status_code == 404
    assert client.get(f"/api/projects/{other}/reports").json() == []
    unconfirmed = client.post(f"/api/datasets/{created['cohort']['source_dataset_id']}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": created["cohort"]["source_file_id"],
        "subject_key": "SUBJID", "name": "SYN pending confirmation", "criteria": [
            {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE",
             "operator": "gte", "value": 0},
        ],
    })
    assert unconfirmed.status_code == 201
    rejected = _create(client, pid, unconfirmed.json()["id"], request)
    assert rejected.status_code == 422 and "CONFIRMED_COHORT_REQUIRED" in rejected.text


def test_syn_report_02_copying_a_valid_binding_requires_explicit_rebind(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    rid = created["id"]
    first_token = re.search(r"\{\{([a-z][a-z0-9_]*)\}\}", created["body"]).group(1)
    duplicated = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": created["revision"],
        "body": created["body"] + f"\n复制 {{{{{first_token}}}}}。",
    })
    assert duplicated.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 422
    assert "UNAUTHORIZED_BINDING_CHANGE" in client.post(
        f"/api/projects/{pid}/reports/{rid}/verify").text
    rebound = client.post(f"/api/projects/{pid}/reports/{rid}/bind", json={
        "expected_revision": duplicated.json()["revision"], "token_id": first_token,
    })
    assert rebound.status_code == 200, rebound.text
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200


def test_syn_report_02_swapped_metric_bindings_fail_even_with_equal_token_counts(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    first, second = re.findall(r"\{\{([a-z][a-z0-9_]*)\}\}", created["body"])[:2]
    assert first != second
    swapped = (created["body"].replace(f"{{{{{first}}}}}", "SYNPLACEHOLDER", 1)
               .replace(f"{{{{{second}}}}}", f"{{{{{first}}}}}", 1)
               .replace("SYNPLACEHOLDER", f"{{{{{second}}}}}", 1))
    changed = client.patch(f"/api/projects/{pid}/reports/{created['id']}", json={
        "expected_revision": created["revision"], "body": swapped,
    })
    assert changed.status_code == 200
    failed = client.post(f"/api/projects/{pid}/reports/{created['id']}/verify")
    assert failed.status_code == 422 and "UNAUTHORIZED_BINDING_CHANGE" in failed.text


def test_syn_report_03_project_delete_cascades_reports(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    report_id = _create(client, pid, draft_id, request).json()["id"]
    deleted = client.delete(f"/api/projects/{pid}")
    assert deleted.status_code in (200, 204), deleted.text
    assert client.get(f"/api/projects/{pid}/reports/{report_id}").status_code == 404


def test_syn_report_03_dataset_delete_cascades_reports(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    report_id = _create(client, pid, draft_id, request).json()["id"]
    deleted = client.delete(f"/api/datasets/{request['dataset_id']}?project_id={pid}")
    assert deleted.status_code == 204, deleted.text
    assert client.get(f"/api/projects/{pid}/reports/{report_id}").status_code == 404


def test_syn_report_03_same_subjects_changed_raw_bytes_fail_closed(syn_env):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    report_id = _create(client, pid, draft_id, request).json()["id"]
    assert client.post(f"/api/projects/{pid}/reports/{report_id}/verify").status_code == 200
    with sqlite3.connect(db_path) as db:
        raw_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id = ?",
                                   (request["file_id"],)).fetchone()[0])
    data = raw_path.read_bytes()
    assert b"SYN-001" in data
    altered = data.replace(b",10,", b",11,", 1)
    assert altered != data
    raw_path.chmod(0o644)
    raw_path.write_bytes(altered)
    raw_path.chmod(0o444)
    failure = client.get(f"/api/projects/{pid}/reports/{report_id}/export?format=pdf")
    assert failure.status_code == 409 and "STALE_SOURCE" in failure.text


def test_syn_report_01_english_template_has_same_lineage(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    zh = _create(client, pid, draft_id, request).json()
    en = _create(client, pid, draft_id, request, locale="en").json()
    assert en["template_version"] == "en-academic-v1"
    assert en["cohort"]["snapshot_id"] == zh["cohort"]["snapshot_id"]
    assert en["table1"]["result_id"] == zh["table1"]["result_id"]
    assert en["rendered_body"].startswith("Methods:")
    assert client.post(f"/api/projects/{pid}/reports/{en['id']}/verify").status_code == 200


def test_syn_report_03_categorical_denominator_and_not_estimable_reason(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    request["variables"] = [{"column_name": "ECOG", "show_smd": True,
                             "p_enabled": False, "p_method": None, "method_confirmed": False}]
    created = _create(client, pid, draft_id, request)
    assert created.status_code == 201, created.text
    report = created.json()
    percent_tokens = [(key, token) for key, token in report["catalog"].items()
                      if token["kind"] == "percent" and token["denominator_cell_set_digest"]]
    assert percent_tokens
    key, token = percent_tokens[0]
    cell_details = client.get(f"/api/projects/{pid}/reports/{report['id']}/tokens/{key}/cells")
    assert cell_details.status_code == 200
    assert cell_details.json()["denominator_cell_set_digest"] == token["denominator_cell_set_digest"]
    assert len(cell_details.json()["denominator_cells"]) >= len(cell_details.json()["cells"])
    assert any("N/A" in cell and "{{l_" in cell for row in report["table"]["rows"]
               for cell in row["cells"])
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200


@pytest.mark.parametrize("mutation", ["codebook", "raw"])
@pytest.mark.parametrize("entry", ["detail", "list"])
def test_syn_report_03_reopen_immediately_marks_source_drift_stale(syn_env, mutation, entry):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    if mutation == "codebook":
        changed = client.patch(f"/api/datasets/{request['dataset_id']}/variables?project_id={pid}&file_id={request['file_id']}", json={
            "variables": [{"column_name": "AGE", "label": "SYN reopened label"}],
        })
        assert changed.status_code == 200
    else:
        with sqlite3.connect(db_path) as db:
            raw_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id = ?",
                                       (request["file_id"],)).fetchone()[0])
        original = raw_path.read_bytes()
        changed = original.replace(b",10,", b",11,", 1)
        assert changed != original
        raw_path.chmod(0o644)
        raw_path.write_bytes(changed)
        raw_path.chmod(0o444)
    if entry == "list":
        listed = client.get(f"/api/projects/{pid}/reports")
        assert listed.status_code == 200
        assert listed.json()[0]["status"] == "stale"
    reopened = client.get(f"/api/projects/{pid}/reports/{rid}")
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "stale"
    assert reopened.json()["verified_revision"] is None
    assert reopened.headers["Cache-Control"] == "no-store"
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409
    other = client.post("/api/projects", json={"name": "SYN-OTHER-REOPEN"}).json()["id"]
    assert client.get(f"/api/projects/{other}/reports/{rid}").status_code == 404
    assert client.get(f"/api/projects/{other}/reports").json() == []


def test_syn_report_03_stale_reopen_cannot_be_revived_by_concurrent_edit(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    report = _create(client, pid, draft_id, request).json()
    rid = report["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    changed = client.patch(f"/api/datasets/{request['dataset_id']}/variables?project_id={pid}&file_id={request['file_id']}", json={
        "variables": [{"column_name": "AGE", "label": "SYN stale concurrent"}],
    })
    assert changed.status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{rid}").json()["status"] == "stale"
    edited = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": report["revision"], "body": report["body"] + "\nSYN text edit.",
    })
    assert edited.status_code == 200
    assert edited.json()["status"] == "stale" and edited.json()["verified_revision"] is None
    conflict = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": report["revision"], "body": report["body"],
    })
    assert conflict.status_code == 409
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").status_code == 409


def test_syn_report_01_typed_title_allows_table_number_only(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    titled = _create(client, pid, draft_id, request, title="Table 1 SYN baseline")
    assert titled.status_code == 201, titled.text
    rid = titled.json()["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    pdf = client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf")
    assert pdf.status_code == 200
    assert "Table 1 SYN baseline" in "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    for hostile in ("Table 1 P=0.012", "P=0.012", "Report 1 HR=0.51"):
        rejected = _create(client, pid, draft_id, request, title=hostile)
        assert rejected.status_code == 422 and "UNBOUND_NUMBER" in rejected.text


def test_syn_report_01_methods_use_confirmed_f08_method_and_preserve_unrequested(syn_env):
    client, _, _ = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    zh = _create(client, pid, draft_id, request).json()
    en = _create(client, pid, draft_id, request, locale="en").json()
    assert "Welch" in zh["rendered_body"] and "Welch" in en["rendered_body"]
    assert any(token["method"] == "welch_t" and token["source"].endswith("/method")
               for token in zh["catalog"].values())
    no_p = dict(request, variables=[{"column_name": "AGE", "p_enabled": False,
                                     "p_method": None, "method_confirmed": False}])
    unrequested = _create(client, pid, draft_id, no_p).json()
    assert unrequested["table1"]["variables"][0]["p"]["status"] == "not_requested"
    assert "未请求" in unrequested["rendered_body"]
    assert "Welch" not in unrequested["rendered_body"]


def test_syn_report_03_pending_partial_date_cannot_form_report_source(syn_env):
    client, _, _ = syn_env
    rows = syn_rows()
    for row in rows:
        row["RANDDT"] = "2025-06-01"
    rows[0]["RANDDT"] = "2025-06"
    pid, source_ds, source_fid, _ = make_table(client, rows, "SYN_F10_PENDING")
    patched = client.patch(f"/api/datasets/{source_ds}/variables?project_id={pid}&file_id={source_fid}", json={
        "variables": [{"column_name": "RANDDT", "effective_data_type": "date"}],
    })
    assert patched.status_code == 200
    draft = client.post(f"/api/datasets/{source_ds}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": source_fid, "subject_key": "SUBJID", "name": "SYN pending date",
        "criteria": [{"step_id": "inc_dt", "criterion_type": "inclusion",
                      "column_name": "RANDDT", "operator": "not_null"}],
    })
    assert draft.status_code == 201
    assert draft.json()["consort"]["total_pending_adjudication_count"] >= 1
    assert client.post(f"/api/cohorts/drafts/{draft.json()['id']}/confirm?project_id={pid}").status_code == 422
    assert client.get(f"/api/projects/{pid}/report-sources?dataset_id={source_ds}").json() == []


def test_syn_report_03_constant_and_all_missing_p_remain_unavailable(syn_env):
    client, _, _ = syn_env
    constant = syn_rows(a=(10, 10, 10, 10), b=(10, 10, 10, 10))
    pid, draft_id, request = _confirmed_chain(client, rows=constant)
    report = _create(client, pid, draft_id, request).json()
    assert report["table1"]["variables"][0]["p"]["value"] is None
    assert report["table1"]["variables"][0]["p"]["status"] == "not_estimable"
    assert "zero_variance" in report["rendered_body"] and "Welch" in report["rendered_body"]
    assert not any(token["kind"] == "p" for token in report["catalog"].values())
    missing = syn_rows()
    for row in missing:
        row["AGE"] = "999"
    criteria = [{"step_id": "inc_arm", "criterion_type": "inclusion",
                 "column_name": "ARM", "operator": "not_null"}]
    pid2, draft_id2, request2 = _confirmed_chain(client, rows=missing, criteria=criteria,
                                                  age_missing_codes=["999"])
    all_missing = _create(client, pid2, draft_id2, request2)
    assert all_missing.status_code == 201, all_missing.text
    data = all_missing.json()
    assert data["table1"]["variables"][0]["statistics"][0]["mean"] is None
    assert data["table1"]["variables"][0]["p"]["value"] is None
    assert "N/A" in str(data["table"])
    assert client.post(f"/api/projects/{pid2}/reports/{data['id']}/verify").status_code == 200


def test_syn_report_01_small_p_export_has_three_docx_rules_and_readable_separator(syn_env):
    client, _, _ = syn_env
    rows = syn_rows(a=(10, 12, 14, 16), b=(30, 32, 34, 36))
    pid, draft_id, request = _confirmed_chain(client, rows=rows)
    for locale, title, sentence in (
        ("zh", "表1：SYN 基线特征", "P 为 <0.001"),
        ("en", "Table 1 SYN baseline", "P for AGE was <0.001"),
    ):
        created = _create(client, pid, draft_id, request, locale=locale, title=title)
        assert created.status_code == 201, created.text
        report = created.json()
        assert sentence in report["rendered_body"]
        assert "-7.746" in report["rendered_body"]
        assert "Welch" in report["rendered_body"]
        assert all("·" not in row["label"] for row in report["table"]["rows"])
        assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
        docx = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=docx")
        pdf = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=pdf")
        assert docx.status_code == pdf.status_code == 200
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        borders = root.find(".//w:tbl/w:tblPr/w:tblBorders", ns)
        assert borders is not None
        assert {side.tag.split("}")[-1]: side.attrib.get(f"{{{ns['w']}}}val") for side in borders} == {
            "top": "single", "bottom": "single", "left": "nil", "right": "nil",
            "insideH": "nil", "insideV": "nil",
        }
        header_cells = root.findall(".//w:tbl/w:tr[1]/w:tc", ns)
        assert len(header_cells) == len(report["table"]["headers"])
        assert all(cell.find("w:tcPr/w:tcBorders/w:bottom", ns) is not None
                   for cell in header_cells)
        pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf.content)).pages)
        assert sentence in pdf_text and "-7.746" in pdf_text
        expected_label = "AGE： Mean (SD)" if locale == "zh" else "AGE: Mean (SD)"
        assert expected_label in pdf_text


def test_syn_report_01_english_localizes_only_generated_f06_step_labels(syn_env):
    client, _, _ = syn_env
    generated = [
        {"step_id": "inc_age", "criterion_type": "inclusion", "logic": "AND",
         "conditions": [
             {"column_name": "AGE", "operator": "gte", "value": 0},
             {"column_name": "ECOG", "operator": "neq", "value": "9"},
         ]},
        {"step_id": "exc_age", "criterion_type": "exclusion", "column_name": "AGE",
         "operator": "lt", "value": 0},
    ]
    pid, draft_id, request = _confirmed_chain(client, criteria=generated)
    report = _create(client, pid, draft_id, request, locale="en").json()
    assert "After Inclusion: AGE >= 0 and ECOG != 9" in report["rendered_body"]
    assert "After Exclusion: AGE < 0" in report["rendered_body"]
    assert "纳入：" not in report["rendered_body"] and "排除：" not in report["rendered_body"]
    custom = [{**generated[0], "label": "纳入：SYN 自命名标签"}]
    pid2, draft_id2, request2 = _confirmed_chain(client, criteria=custom)
    preserved = _create(client, pid2, draft_id2, request2, locale="en").json()
    assert "After 纳入：SYN 自命名标签" in preserved["rendered_body"]


@pytest.mark.parametrize("version_field,obsolete", [
    ("template_version", "zh-academic-v0"),
    ("format_version", "f10-display-v0"),
])
@pytest.mark.parametrize("entry", ["list", "detail", "verify", "export"])
def test_syn_report_03_obsolete_version_fail_closes_at_normal_entry(
        syn_env, version_field, obsolete, entry):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    with sqlite3.connect(db_path) as db:
        db.execute(f"UPDATE reports SET {version_field} = ? WHERE id = ?", (obsolete, rid))
    if entry == "list":
        reopened = client.get(f"/api/projects/{pid}/reports")
        assert reopened.status_code == 200 and reopened.json()[0]["status"] == "stale"
    elif entry == "detail":
        reopened = client.get(f"/api/projects/{pid}/reports/{rid}")
        assert reopened.status_code == 200 and reopened.json()["status"] == "stale"
    elif entry == "verify":
        rejected = client.post(f"/api/projects/{pid}/reports/{rid}/verify")
        assert rejected.status_code == 409 and rejected.json()["detail"] == "STALE_REPORT_VERSION"
    else:
        rejected = client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf")
        assert rejected.status_code == 409 and rejected.json()["detail"] == "STALE_REPORT_VERSION"
    stale = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert stale["status"] == "stale" and stale["verified_revision"] is None
    assert stale["revision"] == created["revision"] and stale["body"] == created["body"]
    conflict = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": created["revision"] + 1, "body": created["body"]})
    assert conflict.status_code == 409 and conflict.json()["detail"] == "REPORT_REVISION_CONFLICT"
    edit = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": created["revision"], "body": created["body"]})
    assert edit.status_code == 409 and edit.json()["detail"] == "STALE_REPORT_VERSION"
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 409
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").status_code == 409
    rebuilt = _create(client, pid, draft_id, request)
    assert rebuilt.status_code == 201
    fresh = rebuilt.json()
    assert fresh[version_field] != obsolete
    assert client.post(f"/api/projects/{pid}/reports/{fresh['id']}/verify").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{fresh['id']}/export?format=pdf").status_code == 200


@pytest.mark.parametrize("version_field,obsolete", [
    ("template_version", "zh-academic-v0"),
    ("format_version", "f10-display-v0"),
])
def test_syn_report_03_unverified_saved_draft_also_stales_on_reopen(syn_env, version_field, obsolete):
    client, _, db_path = syn_env
    pid, draft_id, request = _confirmed_chain(client)
    created = _create(client, pid, draft_id, request).json()
    with sqlite3.connect(db_path) as db:
        db.execute(f"UPDATE reports SET {version_field} = ? WHERE id = ?", (obsolete, created["id"]))
    reopened = client.get(f"/api/projects/{pid}/reports/{created['id']}")
    assert reopened.status_code == 200
    assert reopened.json()["status"] == "stale" and reopened.json()["verified_revision"] is None
    assert reopened.json()["revision"] == created["revision"]
    assert reopened.json()["body"] == created["body"]


@pytest.mark.parametrize("group_count", [3, 6])
def test_syn_report_01_multiarm_wide_pdf_matches_docx_landscape_and_unavailable_status(syn_env, group_count):
    client, _, _ = syn_env
    rows = [dict(SUBJID=f"SYN-{index+1:03d}", ARM=f"SYN-G{index // 2 + 1}",
                 AGE=str(20 + index), ALT=str(index), ECOG=str(index % 2), NOTE="SYN note")
            for index in range(group_count * 2)]
    pid, draft_id, request = _confirmed_chain(client, rows=rows)
    created = _create(client, pid, draft_id, request, locale="en")
    assert created.status_code == 201, created.text
    report = created.json()
    variable = report["table1"]["variables"][0]
    assert variable["p"]["status"] == variable["smd"]["status"] == "deferred_multiarm"
    assert variable["p"]["value"] is None and variable["smd"]["value"] is None
    assert "P was unavailable" in report["rendered_body"]
    assert all(token["kind"] not in {"p", "smd"} for token in report["catalog"].values())
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
    pdf = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=pdf")
    docx = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=docx")
    assert pdf.status_code == docx.status_code == 200
    pdf_pages = PdfReader(io.BytesIO(pdf.content)).pages
    assert len(pdf_pages) >= 1
    assert all(float(page.mediabox.width) > float(page.mediabox.height) for page in pdf_pages)
    assert "N/A (multiarm)" in "\n".join(page.extract_text() or "" for page in pdf_pages)
    from docx import Document
    section = Document(io.BytesIO(docx.content)).sections[0]
    assert section.page_width > section.page_height
