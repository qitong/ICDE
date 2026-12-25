"""F10-R1a black-box SYN cohort/Table 1 report and export gates."""

import io
import re
import sqlite3
import zipfile
from pathlib import Path

from pypdf import PdfReader

from tests.test_c26_baseline_preview import make_table, syn_env  # noqa: F401
from tests.test_f08_table1_results import syn_rows


def _confirmed_chain(client):
    pid, source_ds, source_fid, _ = make_table(client, syn_rows(), "SYN_F10_SOURCE")
    draft_response = client.post(f"/api/datasets/{source_ds}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": source_fid, "subject_key": "SUBJID",
        "name": "SYN F10 all eligible", "criteria": [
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
            {"column_name": "AGE", "effective_data_type": "numeric"},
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


def _create(client, pid, draft_id, table1_request, locale="zh"):
    return client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft_id, "table1_request": table1_request,
        "locale": locale, "title": "SYN first report",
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
