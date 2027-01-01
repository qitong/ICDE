"""R1b SYN black-box replay, binding, bytes and source drift gates."""

import hashlib
import io
import re
import stat
import zipfile
import uuid
from pathlib import Path
import sqlite3
import warnings

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject, NameObject

from app.services.report_renderer import ReportRenderError, build_docx, build_pdf, verify_exported_bytes
from app.services.report_format import format_survival_number
from tests.test_c26_baseline_preview import sqlite_state, syn_env  # noqa: F401
from tests.test_f09_survival_results import (
    _sap_payload, _syn16_rows, _syn120_rows, _syn_cross_rows, _upload_survival_table,
)


def _chain(client, rows=None, name="SYN_F10_SURV_16", risk_times=None, min_time=1):
    pid, source_ds, source_fid, _, raw = _upload_survival_table(
        client, rows if rows is not None else _syn16_rows(), name=name)
    draft = client.post(f"/api/datasets/{source_ds}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": source_fid, "subject_key": "USUBJID",
        "name": "SYN full survival cohort", "criteria": [
            {"step_id": "inc_time", "criterion_type": "inclusion", "column_name": "AVAL",
             "operator": "gte", "value": min_time},
        ],
    })
    assert draft.status_code == 201, draft.text
    draft_id = draft.json()["id"]
    confirmed = client.post(f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}")
    assert confirmed.status_code == 201, confirmed.text
    ds = confirmed.json()["derived_dataset"]
    ds_id, fid = ds["id"], ds["files"][0]["id"]
    patch = client.patch(f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={fid}", json={
        "variables": [
            {"column_name": "USUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AVAL", "effective_data_type": "numeric"},
            {"column_name": "CNSR", "effective_data_type": "categorical"},
            {"column_name": "X", "effective_data_type": "numeric"},
        ],
    })
    assert patch.status_code == 200, patch.text
    table_request = {"project_id": pid, "dataset_id": ds_id, "file_id": fid,
                     "study_design": "RWS", "group_column": "ARM", "variables": [
                         {"column_name": "AVAL", "p_enabled": True, "p_method": "welch_t",
                          "method_confirmed": True}]}
    survival_request = _sap_payload(pid, ds_id, fid, cohort_draft_id=draft_id,
                                    risk_table_times=risk_times or [0, 2, 4, 8])
    return pid, draft_id, table_request, survival_request, raw


def _create(client, pid, draft_id, table_request, survival_request, locale="zh"):
    return client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft_id, "table1_request": table_request,
        "survival_request": survival_request, "locale": locale,
        "title": "SYN survival report",
    })


def _source_state(db_path):
    with sqlite3.connect(db_path) as db:
        return {name: db.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall()
                for name in ("datasets", "dataset_files", "dataset_variables",
                             "cohort_drafts", "cohort_date_adjudications")}


def test_r1b_decimal_display_oracle():
    assert format_survival_number(2.445, "time") == "2.45"
    assert format_survival_number(0.641816074002191, "hr") == "0.642"
    assert format_survival_number(0.0004, "hr") == "4.00e-4"
    assert format_survival_number(0.000000123, "time") == "1.23e-7"
    assert format_survival_number(0.0004, "p") == "<0.001"
    assert format_survival_number(0, "p") == "0.000"


def test_r1b_create_machine_schema_is_frozen():
    import json
    from app.routers.reports import CreateReportRequest
    schema = CreateReportRequest.model_json_schema()
    schema["$id"] = "urn:icde:report:create:r1b"
    schema["title"] = "ICDE F10 report create request (R1a or R1b)"
    stored = json.loads((Path(__file__).resolve().parents[2] /
                         "docs/schemas/report-create-r1b.schema.json").read_text(encoding="utf-8"))
    assert stored == schema
    assert stored["additionalProperties"] is False


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_syn_f10_surv_01_replay_bound_values_and_export(syn_env, locale):
    client, _, db_path = syn_env
    pid, draft_id, table_request, survival_request, _ = _chain(client)
    source_before = _source_state(db_path)
    created = _create(client, pid, draft_id, table_request, survival_request, locale)
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["report_type"] == "survival"
    assert report["survival"]["total_n"] == 16
    assert [(arm["events"], arm["censored"]) for arm in report["survival"]["arms"]] == [(5, 3), (4, 4)]
    assert [arm["median"]["value"] for arm in report["survival"]["arms"]] == [5.0, 6.0]
    assert report["survival"]["arms"][1]["median"]["ci_upper_status"] == "not_reached"
    assert report["survival"]["logrank"]["chi2"] == pytest.approx(0.347164135555981)
    assert report["survival"]["ph_test"]["global_test"]["p_value"] == pytest.approx(0.33391837050645473)
    for arm, at, after in zip(report["survival"]["risk_table"]["arms"],
                              ([8, 7, 4, 1], [8, 7, 5, 1]),
                              ([8, 5, 3, 0], [8, 6, 3, 0])):
        assert [entry["n_at_risk"] for entry in arm["entries"]] == at
        assert [entry["n_at_risk_after"] for entry in arm["entries"]] == after
    assert "0.556" in report["rendered_body"]
    assert "0.642" in report["rendered_body"]
    assert "0.168" in report["rendered_body"]
    assert "2.451" in report["rendered_body"]
    assert report["survival"]["source"]["cohort_id"] == draft_id
    assert report["chart_spec"]["risk_table_times"] == [0.0, 2.0, 4.0, 8.0]
    assert report["chart_spec"]["palette"] == {
        "reference": "#1665ad", "comparison": "#dc7738"}
    assert report["chart_spec"]["axes"]["forest_reference_hr"] == 1
    assert report["chart_spec"]["legend"] == [
        {"role": "reference", "path": "arms/0/label"},
        {"role": "comparison", "path": "arms/1/label"}]
    with sqlite3.connect(db_path) as db:
        raw_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?", (
            report["cohort"]["source_file_id"],)).fetchone()[0])
    raw_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    token = next(k for k, v in report["catalog"].items()
                 if v["source"] == "survival/cox/coefficients/0/ci_lower")
    assert report["catalog"][token]["raw_value"] == pytest.approx(0.168096757006985)
    assert report["catalog"][token]["result_id"] == report["survival"]["result_id"]
    point_index = next(i for i, point in enumerate(report["survival"]["arms"][0]["curve"])
                       if point["n_events"] > 0)
    event_token = next(value for value in report["catalog"].values()
                       if value["source"] == f"survival/arms/0/curve/{point_index}/n_events")
    se_token = next(value for value in report["catalog"].values()
                    if value["source"] == f"survival/arms/0/curve/{point_index}/se")
    assert event_token["source_cell_count"] == 4 * report["survival"]["arms"][0]["curve"][point_index]["n_events"]
    assert se_token["kind"] == "statistic"
    if locale == "zh":
        ph_section = report["rendered_body"].split("PH 逐项检验：", 1)[1].split("联合 PH", 1)[0]
        for term in report["survival"]["ph_test"]["terms"]:
            assert ph_section.count(term["label"]) == 1
    cells = client.get(f"/api/projects/{pid}/reports/{report['id']}/tokens/{token}/cells")
    assert cells.status_code == 200, cells.text
    assert len(cells.json()["cells"]) == 16 * 5
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
    for fmt, magic in (("docx", b"PK"), ("pdf", b"%PDF-")):
        export = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format={fmt}")
        assert export.status_code == 200, export.text
        assert export.content.startswith(magic)
        audit = client.get(f"/api/projects/{pid}/governance-audit?asset_id={report['id']}").json()
        assert audit["events"][0]["asset_sha256"] == hashlib.sha256(export.content).hexdigest()
        assert audit["events"][0]["event_type"] == "report_verified_or_exported"
        assert set(audit["events"][0]) == {"id", "project_id", "sequence", "event_type",
                                             "asset_id", "asset_sha256", "occurred_at",
                                             "prev_hash", "event_hash"}
        assert client.get(f"/api/projects/{pid}/governance-audit/verify").json()["chain_valid"] is True
    with sqlite3.connect(db_path) as db:
        before = db.execute("SELECT status, verified_revision FROM reports WHERE id=?", (report["id"],)).fetchone()
    listed = client.get(f"/api/projects/{pid}/reports")
    assert listed.status_code == 200
    with sqlite3.connect(db_path) as db:
        after = db.execute("SELECT status, verified_revision FROM reports WHERE id=?", (report["id"],)).fetchone()
    assert before == after
    assert _source_state(db_path) == source_before
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_syn_f10_surv_05_unbound_number_and_wrong_cohort(syn_env):
    client, _, _ = syn_env
    pid, draft_id, table_request, survival_request, _ = _chain(client)
    wrong = {**survival_request, "cohort_draft_id": None}
    assert _create(client, pid, draft_id, table_request, wrong).status_code == 422
    report = _create(client, pid, draft_id, table_request, survival_request).json()
    patched = client.patch(f"/api/projects/{pid}/reports/{report['id']}", json={
        "expected_revision": 1, "body": report["body"] + " HR=0.51",
    })
    assert patched.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 422
    assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=pdf").status_code == 409
    hr_token = next(k for k, v in report["catalog"].items()
                    if v["source"] == "survival/cox/coefficients/0/hr")
    p_token = next(k for k, v in report["catalog"].items()
                   if v["source"] == "survival/cox/coefficients/0/p_value")
    swapped = client.patch(f"/api/projects/{pid}/reports/{report['id']}", json={
        "expected_revision": 2, "body": report["body"].replace("{{" + hr_token + "}}", "{{" + p_token + "}}", 1),
    })
    assert swapped.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 422


def test_syn_f10_surv_05_edit_delete_and_explicit_bind_keep_unique_sources(syn_env):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    report = _create(client, pid, draft, table, survival, "en").json()
    rid = report["id"]
    changed_body = report["body"].replace("Survival results:", "Survival analysis results:")
    assert changed_body != report["body"]
    edited = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 1, "body": changed_body,
    })
    assert edited.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").status_code == 200
    global_token = next(k for k, v in report["catalog"].items()
                        if v["source"] == "survival/ph_test/global_test/chi2")
    removed = changed_body.replace("{{" + global_token + "}}", "")
    assert removed != changed_body
    deleted = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 2, "body": removed,
    })
    assert deleted.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    token = next(k for k, v in report["catalog"].items()
                 if v["source"] == "survival/cox/coefficients/0/hr")
    inserted_body = removed + "\nSYN sourced HR: {{" + token + "}}"
    inserted = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 3, "body": inserted_body,
    })
    assert inserted.status_code == 200
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 422
    bound = client.post(f"/api/projects/{pid}/reports/{rid}/bind", json={
        "expected_revision": 4, "token_id": token,
    })
    assert bound.status_code == 200, bound.text
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{rid}/tokens/{token}/cells").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 200


def test_syn_f10_surv_01_codebook_arm_labels_remain_bound(syn_env):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    patch = client.patch(f"/api/datasets/{table['dataset_id']}/variables?project_id={pid}&file_id={table['file_id']}",
                         json={"variables": [{"column_name": "ARM", "value_labels": {
                             "A": "Control A", "B": "Treatment B"}}]})
    assert patch.status_code == 200, patch.text
    created = _create(client, pid, draft, table, survival, "en")
    assert created.status_code == 201, created.text
    report = created.json()
    assert "Control A" in report["rendered_body"]
    assert "Treatment B" in report["rendered_body"]
    label = next(item for item in report["catalog"].values()
                 if item["source"] == "survival/arms/0/label")
    assert label["raw_value"] == "Control A"
    assert label["result_id"] == report["survival"]["result_id"]
    assert label["source_cell_count"] > 0
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=docx").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=pdf").status_code == 200


def test_syn_f10_surv_01_chinese_titles_unit_and_labels_render_without_missing_glyphs(syn_env, monkeypatch):
    from matplotlib.figure import Figure
    from matplotlib.text import Text

    saved_sizes = []
    original_savefig = Figure.savefig

    def capture_chart_text(figure, *args, **kwargs):
        saved_sizes.extend((text.get_text(), text.get_fontsize())
                           for text in figure.findobj(match=Text)
                           if text.get_text() in ("Kaplan–Meier 曲线与在险表", "调整 Cox 系数森林图")
                           or text.get_text().startswith("对照组 在险"))
        return original_savefig(figure, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", capture_chart_text)
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    survival["time_unit"] = "月"
    patch = client.patch(f"/api/datasets/{table['dataset_id']}/variables?project_id={pid}&file_id={table['file_id']}",
                         json={"variables": [{"column_name": "ARM", "value_labels": {
                             "A": "对照组", "B": "治疗组"}}]})
    assert patch.status_code == 200, patch.text
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        created = _create(client, pid, draft, table, survival, "zh")
        assert created.status_code == 201, created.text
        report = created.json()
        assert report["chart_titles"] == {
            "km_risk": "Kaplan–Meier 曲线与在险表",
            "cox_coefficients": "调整 Cox 系数森林图"}
        assert "对照组" in report["rendered_body"]
        assert "治疗组" in report["rendered_body"]
        assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
        assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=pdf").status_code == 200
        assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=docx").status_code == 200
    assert not [item for item in caught if "Glyph" in str(item.message)]
    assert any(text == "Kaplan–Meier 曲线与在险表" for text, _ in saved_sizes)
    assert any(text.startswith("对照组 在险") for text, _ in saved_sizes)
    assert all(size == 12 for text, size in saved_sizes
               if text in ("Kaplan–Meier 曲线与在险表", "调整 Cox 系数森林图"))
    assert all(size == 7 for text, size in saved_sizes if text.startswith("对照组 在险"))


def test_syn_f10_surv_01_macos_stheiti_font_fallback(monkeypatch):
    from matplotlib import font_manager
    from matplotlib.ft2font import FT2Font
    from app.services import report_survival_charts

    original_findfont = font_manager.findfont
    try:
        stheiti = original_findfont("STHeiti", fallback_to_default=False)
    except ValueError:
        pytest.skip("STHeiti is a macOS system font")
    assert all(FT2Font(stheiti).get_char_index(ord(char)) for char in "生–−（）")

    def without_optional_fonts(family, *args, **kwargs):
        if family in ("Noto Sans CJK SC", "PingFang SC", "Heiti SC"):
            raise ValueError(f"{family} not indexed")
        return original_findfont(family, *args, **kwargs)

    report_survival_charts._cjk_font_path.cache_clear()
    try:
        with monkeypatch.context() as patched:
            patched.setattr(font_manager, "findfont", without_optional_fonts)
            assert report_survival_charts._cjk_font_path() == stheiti
    finally:
        report_survival_charts._cjk_font_path.cache_clear()


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_syn_f10_surv_02_120_bilingual_and_r1a_compat(syn_env, locale):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client, _syn120_rows(), "SYN_F10_SURV_120", [0, 5, 10, 20])
    legacy = client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft, "table1_request": table, "locale": "en",
        "title": "SYN baseline report",
    })
    assert legacy.status_code == 201, legacy.text
    legacy = legacy.json()
    created = client.post(f"/api/projects/{pid}/reports/{legacy['id']}/survival-extension", json={
        "survival_request": survival, "locale": locale, "title": "SYN survival report",
    })
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["survival"]["total_n"] == 120
    assert [arm["events"] for arm in report["survival"]["arms"]] == [48, 45]
    assert [arm["n"] for arm in report["survival"]["arms"]] == [60, 60]
    assert [[entry["n_at_risk"] for entry in arm["entries"]]
            for arm in report["survival"]["risk_table"]["arms"]] == [
                [60, 48, 33, 3], [60, 51, 36, 6]]
    assert [arm["median"]["value"] for arm in report["survival"]["arms"]] == [12.0, 14.0]
    assert "0.286" in report["rendered_body"]
    assert "0.796" in report["rendered_body"]
    assert "1.664" in report["rendered_body"]
    assert "0.016" in report["rendered_body"]
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
    for fmt in ("docx", "pdf"):
        exported = client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format={fmt}")
        assert exported.status_code == 200, exported.text
    assert client.post(f"/api/projects/{pid}/reports/{legacy['id']}/verify").status_code == 200
    reopened = client.get(f"/api/projects/{pid}/reports/{legacy['id']}").json()
    assert reopened["status"] == "verified"
    assert reopened["format_version"] == "f10-display-v1"


def test_syn_f10_r1a_original_fingerprint_shape_remains_usable_and_detects_drift(syn_env):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft, "table1_request": table,
        "locale": "en", "title": "SYN original baseline report",
    })
    assert created.status_code == 201, created.text
    rid = created.json()["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    import json
    with sqlite3.connect(db_path) as db:
        snapshot = json.loads(db.execute("SELECT snapshot FROM reports WHERE id=?", (rid,)).fetchone()[0])
        snapshot["_fingerprint"].pop("survival", None)
        db.execute("UPDATE reports SET snapshot=? WHERE id=?", (json.dumps(snapshot), rid))
        db.commit()
    listed = client.get(f"/api/projects/{pid}/reports").json()
    assert listed[0]["status"] == "verified" and listed[0]["report_type"] == "table1"
    extension = client.post(f"/api/projects/{pid}/reports/{rid}/survival-extension", json={
        "survival_request": survival, "locale": "en", "title": "SYN extension",
    })
    assert extension.status_code == 201, extension.text
    with sqlite3.connect(db_path) as db:
        path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?",
                               (table["file_id"],)).fetchone()[0])
    path.chmod(0o644)
    path.write_bytes(path.read_bytes().replace(b",1,", b",9,", 1))
    path.chmod(0o444)
    listed = client.get(f"/api/projects/{pid}/reports").json()
    assert all(item["status"] == "stale" for item in listed)


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_syn_f10_surv_03_ph_warning_scope_and_rmst_absent(syn_env, locale):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client, _syn_cross_rows(), "SYN_F10_PH_CROSS", [0, 5, 10, 12])
    created = _create(client, pid, draft, table, survival, locale)
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["survival"]["ph_test"]["warning"] is True
    assert report["survival"]["ph_test"]["rmst_auto_switch"] is False
    assert report["survival"]["ph_test"]["coefficients"][0]["chi2"] == pytest.approx(56.248497678148546)
    assert report["survival"]["ph_test"]["global_test"]["p_value"] < 0.001
    assert ("比例风险假设检验提示违背" if locale == "zh" else "possible violation") in report["rendered_body"]
    assert "<0.001" in report["rendered_body"]
    assert ("未自动计算 RMST" if locale == "zh" else "RMST was not calculated automatically") in report["rendered_body"]
    assert ("联合 PH χ²" if locale == "zh" else "Global PH chi-square") in report["rendered_body"]
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200


def test_syn_f10_surv_03_exact_ph_p_boundary_has_no_warning(syn_env, monkeypatch):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client, _syn_cross_rows(),
                                           "SYN_F10_PH_BOUNDARY", [0, 5, 10, 12])
    monkeypatch.setattr("app.services.survival_statistics.chi2.sf", lambda statistic, df: 0.05)
    created = _create(client, pid, draft, table, survival, "zh")
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["survival"]["ph_test"]["global_test"]["p_value"] == 0.05
    assert report["survival"]["ph_test"]["warning"] is False
    assert "比例风险假设检验提示违背" not in report["rendered_body"]
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200


def test_syn_f10_surv_04_zero_event_degraded_has_no_fake_hr(syn_env):
    client, _, _ = syn_env
    rows = _syn16_rows()
    for row in rows:
        if row["ARM"] == "A":
            row["CNSR"] = "1"
    pid, draft, table, survival, _ = _chain(client, rows, "SYN_F10_ZERO_EVENT")
    created = _create(client, pid, draft, table, survival)
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["survival"]["cox"]["status"] == "not_estimable"
    assert "Cox/PH 不可估计" in report["rendered_body"]
    assert "HR 为" not in report["rendered_body"]
    assert "NR" in report["rendered_body"]
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200
    assert client.get(f"/api/projects/{pid}/reports/{report['id']}/export?format=docx").status_code == 200


def test_syn_f10_surv_06_list_zero_write_detail_stale_and_audit(syn_env, monkeypatch):
    client, upload, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    before_tables, before_state = sqlite_state(db_path)
    with monkeypatch.context() as context:
        context.setattr("app.services.report_sources.build_table1_result",
                        lambda *args: pytest.fail("list replayed F08"))
        context.setattr("app.services.report_survival.build_survival_result",
                        lambda *args: pytest.fail("list replayed F09"))
        assert client.get(f"/api/projects/{pid}/reports").json()[0]["status"] == "verified"
    after_tables, after_state = sqlite_state(db_path)
    assert before_tables == after_tables and before_state == after_state
    with sqlite3.connect(db_path) as db:
        path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?", (table["file_id"],)).fetchone()[0])
        raw_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?", (
            created["cohort"]["source_file_id"],)).fetchone()[0])
        audit_count = db.execute("SELECT count(*) FROM governance_audit_events WHERE project_id=?", (pid,)).fetchone()[0]
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    source_sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    old_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    # A source byte change must appear in the list without DB mutation.
    data = path.read_bytes()
    path.chmod(0o644)
    path.write_bytes(data.replace(b",1,", b",2,", 1))
    path.chmod(0o444)
    assert hashlib.sha256(path.read_bytes()).hexdigest() != old_sha
    tables_before, state_before = sqlite_state(db_path)
    listed = client.get(f"/api/projects/{pid}/reports")
    assert listed.status_code == 200 and listed.json()[0]["status"] == "stale"
    tables_after, state_after = sqlite_state(db_path)
    assert tables_before == tables_after and state_before == state_after
    detail = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert detail["status"] == "stale" and detail["verified_revision"] is None
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM governance_audit_events WHERE project_id=?", (pid,)).fetchone()[0] == audit_count
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == source_sha


@pytest.mark.parametrize("drift", ["raw_byte", "f06_adjudication"])
def test_syn_f10_surv_06_raw_and_manual_adjudication_drift(syn_env, drift):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    report = _create(client, pid, draft, table, survival).json()
    rid = report["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    if drift == "raw_byte":
        with sqlite3.connect(db_path) as db:
            raw_path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?",
                                       (report["cohort"]["source_file_id"],)).fetchone()[0])
        original = raw_path.read_bytes()
        raw_path.chmod(0o644)
        raw_path.write_bytes(original.replace(b",1,", b",9,", 1))
        raw_path.chmod(0o444)
        assert raw_path.read_bytes() != original
        assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    else:
        with sqlite3.connect(db_path) as db:
            db.execute("INSERT INTO cohort_date_adjudications "
                       "(id,draft_id,project_id,step_id,step_signature_sha256,subject_id,"
                       "column_name,raw_date_value,decision,adjudicated_at,updated_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (str(uuid.uuid4()), draft, pid, "inc_time", "0" * 64, "SYN-A-001",
                        "AVAL", "SYN manual change", "pass_step", "2026-12-31", "2026-12-31"))
            db.commit()
    before = sqlite_state(db_path)
    assert client.get(f"/api/projects/{pid}/reports").json()[0]["status"] == "stale"
    assert sqlite_state(db_path) == before
    reopened = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert reopened["status"] == "stale" and reopened["verified_revision"] is None
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409


def test_syn_f10_surv_06_cross_project_report_routes_are_404(syn_env):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    other_pid, _, _, _, _ = _chain(client, name="SYN_F10_OTHER_PROJECT")
    report = _create(client, pid, draft, table, survival).json()
    rid = report["id"]
    token = next(iter(report["catalog"]))
    for route in (f"/{rid}", f"/{rid}/charts/km-risk.png",
                  f"/{rid}/tokens/{token}/cells", f"/{rid}/export?format=pdf"):
        assert client.get(f"/api/projects/{other_pid}/reports{route}").status_code == 404
    assert client.post(f"/api/projects/{other_pid}/reports/{rid}/survival-extension", json={
        "survival_request": survival, "locale": "zh", "title": "SYN wrong project",
    }).status_code == 404


def test_syn_f10_surv_04_missing_covariate_and_all_censored(syn_env):
    client, _, _ = syn_env
    rows = _syn16_rows()
    rows[0]["X"] = ""
    pid, draft, table, survival, _ = _chain(client, rows, "SYN_F10_MISSING_COV")
    created = _create(client, pid, draft, table, survival)
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["survival"]["total_n"] == 16
    assert report["survival"]["cox"]["reason"] == "missing_covariate_values"
    assert report["survival"]["cox"]["model_set_n"] == 15
    assert "missing_covariate_values" in report["rendered_body"]
    assert client.post(f"/api/projects/{pid}/reports/{report['id']}/verify").status_code == 200

    censored = _syn16_rows()
    for row in censored:
        row["CNSR"] = "1"
    pid2, draft2, table2, survival2, _ = _chain(client, censored, "SYN_F10_ALL_CENSORED")
    result = _create(client, pid2, draft2, table2, survival2)
    assert result.status_code == 201, result.text
    body = result.json()
    assert body["survival"]["logrank"]["status"] == "not_estimable"
    assert body["survival"]["cox"]["status"] == "not_estimable"
    assert "Log-rank 不可估计" in body["rendered_body"]
    assert "HR 为" not in body["rendered_body"]
    assert client.post(f"/api/projects/{pid2}/reports/{body['id']}/verify").status_code == 200


def test_syn_f10_surv_04_zero_time_gate_and_half_plateau(syn_env):
    client, _, _ = syn_env
    rows = [
        {"USUBJID": f"SYN-A-{i}", "ARM": "A", "AVAL": str(t), "CNSR": str(c), "X": "0"}
        for i, (t, c) in enumerate(((0, 0), (1, 1), (2, 0)), 1)
    ] + [
        {"USUBJID": f"SYN-B-{i}", "ARM": "B", "AVAL": str(t), "CNSR": str(c), "X": "1"}
        for i, (t, c) in enumerate(((0, 1), (1, 0), (2, 0)), 1)
    ]
    pid, draft, table, survival, _ = _chain(client, rows, "SYN_F10_ZERO_SAP", [0, 1, 2], 0)
    survival["covariates"] = []
    blocked = _create(client, pid, draft, table, survival)
    assert blocked.status_code == 422
    survival["zero_time_valid"] = True
    allowed = _create(client, pid, draft, table, survival)
    assert allowed.status_code == 201, allowed.text
    body = allowed.json()
    assert body["survival"]["arms"][0]["curve"][0]["survival"] == pytest.approx(2/3)
    assert body["survival"]["risk_table"]["arms"][0]["entries"][0]["n_at_risk_after"] == 2
    assert client.post(f"/api/projects/{pid}/reports/{body['id']}/verify").status_code == 200

    half = [
        {"USUBJID": f"SYN-A-{i}", "ARM": "A", "AVAL": str(t), "CNSR": str(c), "X": "0"}
        for i, (t, c) in enumerate(((1, 0), (1, 0), (3, 0), (4, 1)), 1)
    ] + [
        {"USUBJID": f"SYN-B-{i}", "ARM": "B", "AVAL": str(t), "CNSR": str(c), "X": "1"}
        for i, (t, c) in enumerate(((2, 0), (5, 1)), 1)
    ]
    pid2, draft2, table2, survival2, _ = _chain(client, half, "SYN_F10_HALF_PLATEAU", [0, 1, 2, 4])
    survival2["covariates"] = []
    result = _create(client, pid2, draft2, table2, survival2)
    assert result.status_code == 201, result.text
    assert result.json()["survival"]["arms"][0]["median"]["value"] == 2.0
    assert "2.00" in result.json()["rendered_body"]


def test_syn_f10_surv_06_style_revision_and_saved_request_drift(syn_env):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    chart = client.get(f"/api/projects/{pid}/reports/{rid}/charts/km-risk.png")
    assert chart.status_code == 200
    assert chart.headers["X-Chart-Source-Digest"] == created["chart_spec"]["digest"]
    assert Image.open(io.BytesIO(chart.content)).width >= 1800
    changed = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 1, "body": created["body"], "chart_style": "accessible",
    })
    assert changed.status_code == 200, changed.text
    after = changed.json()
    assert after["revision"] == 2 and after["status"] == "draft"
    assert after["verified_revision"] is None
    assert after["source_digest"] != created["source_digest"]
    assert after["chart_spec"]["digest"] != created["chart_spec"]["digest"]
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    bad_title = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 2, "body": created["body"],
        "chart_titles": {"km_risk": "HR=0.51", "cox_coefficients": "Adjusted Cox coefficients"},
    })
    assert bad_title.status_code == 422
    renamed = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 2, "body": created["body"],
        "chart_titles": {"km_risk": "SYN Kaplan–Meier risk table",
                         "cox_coefficients": "Adjusted Cox coefficients"},
    })
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["revision"] == 3
    assert renamed.json()["chart_spec"]["digest"] != after["chart_spec"]["digest"]
    assert renamed.json()["verified_revision"] is None
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    with sqlite3.connect(db_path) as db:
        stored = db.execute("SELECT snapshot FROM reports WHERE id=?", (rid,)).fetchone()[0]
    import json
    snapshot = json.loads(stored)
    assert snapshot["survival_request"]["risk_table_times"] == [0.0, 2.0, 4.0, 8.0]
    assert snapshot["chart_style"] == "accessible"
    # Report storage is the F09 request authority. A silent edit to its grid changes result_id.
    snapshot["survival_request"]["risk_table_times"] = [0, 4, 8]
    rerun = client.post(f"/api/datasets/{survival['dataset_id']}/survival-results",
                        json={**survival, "risk_table_times": [0, 4, 8]})
    assert rerun.status_code == 200
    assert rerun.json()["result_id"] != created["survival"]["result_id"]
    assert rerun.json()["arms"] == created["survival"]["arms"]
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE reports SET snapshot=? WHERE id=?", (json.dumps(snapshot), rid))
        db.commit()
    assert client.get(f"/api/projects/{pid}/reports").json()[0]["status"] == "stale"
    reopened = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert reopened["status"] == "stale" and reopened["verified_revision"] is None
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").status_code == 409


@pytest.mark.parametrize("reopen_first", [False, True])
@pytest.mark.parametrize("visual_change", ["style", "title"])
def test_syn_f10_surv_06_style_patch_cannot_rebase_drifted_source(syn_env, reopen_first, visual_change):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    report = _create(client, pid, draft, table, survival).json()
    rid = report["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    with sqlite3.connect(db_path) as db:
        path = Path(db.execute("SELECT file_path FROM dataset_files WHERE id=?",
                               (table["file_id"],)).fetchone()[0])
        original = path.read_bytes()
        audit_before = db.execute("SELECT count(*) FROM governance_audit_events WHERE project_id=?",
                                  (pid,)).fetchone()[0]
    path.chmod(0o644)
    path.write_bytes(original.replace(b",1,", b",9,", 1))
    path.chmod(0o444)
    assert client.get(f"/api/projects/{pid}/reports").json()[0]["status"] == "stale"
    if reopen_first:
        assert client.get(f"/api/projects/{pid}/reports/{rid}").json()["status"] == "stale"
    visual_payload = ({"chart_style": "accessible"} if visual_change == "style" else
                      {"chart_titles": {"km_risk": "SYN changed chart",
                                        "cox_coefficients": "调整 Cox 系数森林图"}})
    patched = client.patch(f"/api/projects/{pid}/reports/{rid}", json={
        "expected_revision": 1, "body": report["body"], **visual_payload,
    })
    assert patched.status_code == 409
    with sqlite3.connect(db_path) as db:
        row = db.execute("SELECT status, verified_revision, source_digest, snapshot FROM reports WHERE id=?",
                         (rid,)).fetchone()
        audit_after = db.execute("SELECT count(*) FROM governance_audit_events WHERE project_id=?",
                                 (pid,)).fetchone()[0]
    import json
    assert row[0] == "stale" and row[1] is None
    assert row[2] == report["source_digest"]
    assert json.loads(row[3])["chart_style"] == "standard"
    assert audit_before == audit_after
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 409
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409


def test_syn_f10_surv_05_snapshot_catalog_tamper_stales_before_preview(syn_env):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    with sqlite3.connect(db_path) as db:
        import json
        snapshot = json.loads(db.execute("SELECT snapshot FROM reports WHERE id=?", (rid,)).fetchone()[0])
        token = next(k for k, v in snapshot["catalog"].items()
                     if v["source"] == "survival/cox/coefficients/0/hr")
        snapshot["catalog"][token]["display"] = "0.012"
        db.execute("UPDATE reports SET snapshot=? WHERE id=?", (json.dumps(snapshot), rid))
        db.commit()
    assert client.get(f"/api/projects/{pid}/reports").json()[0]["status"] == "stale"
    reopened = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert reopened["status"] == "stale" and reopened["verified_revision"] is None
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").status_code == 409


def test_r1b_governance_notice_does_not_change_f09_identity(syn_env, monkeypatch):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    from app.services import report_survival
    original = report_survival.build_survival_result

    def changed_notice(*args):
        result = original(*args)
        result.governance_notice = "SYN revised disclosure notice"
        return result

    monkeypatch.setattr(report_survival, "build_survival_result", changed_notice)
    reopened = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert reopened["status"] == "verified"
    assert reopened["survival"]["result_id"] == created["survival"]["result_id"]


@pytest.mark.parametrize("drift", ["codebook", "f06_criteria", "f08_method", "f09_event_code"])
def test_syn_f10_surv_06_cross_card_drift_gates(syn_env, drift):
    client, _, db_path = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    if drift == "codebook":
        changed = client.patch(f"/api/datasets/{table['dataset_id']}/variables?project_id={pid}&file_id={table['file_id']}",
                               json={"variables": [{"column_name": "X", "label": "SYN changed X"}]})
        assert changed.status_code == 200
    else:
        import json
        with sqlite3.connect(db_path) as db:
            if drift == "f06_criteria":
                criteria = json.loads(db.execute("SELECT criteria_json FROM cohort_drafts WHERE id=?", (draft,)).fetchone()[0])
                criteria[0]["conditions"][0]["value"] = 2
                db.execute("UPDATE cohort_drafts SET criteria_json=? WHERE id=?", (json.dumps(criteria), draft))
            elif drift == "f08_method":
                request = json.loads(db.execute("SELECT table1_request FROM reports WHERE id=?", (rid,)).fetchone()[0])
                request["variables"][0]["p_method"] = "mann_whitney_u"
                db.execute("UPDATE reports SET table1_request=? WHERE id=?", (json.dumps(request), rid))
            else:
                snapshot = json.loads(db.execute("SELECT snapshot FROM reports WHERE id=?", (rid,)).fetchone()[0])
                snapshot["survival_request"]["event_code"] = "1"
                snapshot["survival_request"]["censor_code"] = "0"
                db.execute("UPDATE reports SET snapshot=? WHERE id=?", (json.dumps(snapshot), rid))
            db.commit()
    before = sqlite_state(db_path)
    listed = client.get(f"/api/projects/{pid}/reports")
    assert listed.status_code == 200 and listed.json()[0]["status"] == "stale"
    assert sqlite_state(db_path) == before
    detail = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    assert detail["status"] == "stale" and detail["verified_revision"] is None
    assert client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").status_code == 409


def test_syn_f10_surv_07_bytes_reparse_rejects_image_swap_and_low_dpi(syn_env):
    client, _, _ = syn_env
    pid, draft, table, survival, _ = _chain(client)
    created = _create(client, pid, draft, table, survival).json()
    rid = created["id"]
    assert client.post(f"/api/projects/{pid}/reports/{rid}/verify").status_code == 200
    # Reparse the actual bytes and inspect both independent image containers.
    docx = client.get(f"/api/projects/{pid}/reports/{rid}/export?format=docx").content
    pdf = client.get(f"/api/projects/{pid}/reports/{rid}/export?format=pdf").content
    with zipfile.ZipFile(io.BytesIO(docx)) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
        assert len(media) == 2
        for name in media:
            im = Image.open(io.BytesIO(archive.read(name)))
            assert im.width >= 1800
    assert len([image for page in PdfReader(io.BytesIO(pdf)).pages for image in page.images]) == 2
    # Independently exercise final-byte mismatch gates with valid source content.
    from app.services.report_renderer import render_report_content
    report = client.get(f"/api/projects/{pid}/reports/{rid}").json()
    content = render_report_content(report["title"], report["body"], report["table"],
                                    report["catalog"], report["cohort"], report["table1"],
                                    report["survival"], report["chart_spec"], report["source_digest"])
    verify_exported_bytes(docx, "docx", content)
    verify_exported_bytes(pdf, "pdf", content)
    swapped = {**content, "charts": [{**content["charts"][0],
                                      "data": content["charts"][1]["data"]},
                                     content["charts"][1]]}
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_"):
        verify_exported_bytes(build_docx(swapped), "docx", content)
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_"):
        verify_exported_bytes(build_pdf(swapped), "pdf", content)
    missing = {**content, "charts": content["charts"][:1]}
    for fmt, build in (("docx", build_docx), ("pdf", build_pdf)):
        with pytest.raises(ReportRenderError):
            verify_exported_bytes(build(missing), fmt, content)
        changed_caption = {**content, "charts": [{**content["charts"][0],
                                                  "caption": "SYN changed caption"},
                                                 content["charts"][1]]}
        with pytest.raises(ReportRenderError, match="EXPORT_TEXT_MISMATCH"):
            verify_exported_bytes(build(changed_caption), fmt, content)
        changed_footer = {**content, "footer": content["footer"] + " SYN changed"}
        with pytest.raises(ReportRenderError, match="EXPORT_TEXT_MISMATCH"):
            verify_exported_bytes(build(changed_footer), fmt, content)
    weak_image = Image.open(io.BytesIO(content["charts"][0]["data"])).convert("RGB")
    weak_image = weak_image.resize((1640, weak_image.height))
    weak_bytes = io.BytesIO()
    weak_image.save(weak_bytes, format="PNG")
    weak_chart = {**content["charts"][0], "data": weak_bytes.getvalue(),
                  "width_px": 1640, "pixel_sha256": hashlib.sha256(weak_image.tobytes()).hexdigest()}
    weak = {**content, "charts": [weak_chart, content["charts"][1]]}
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_MISMATCH"):
        verify_exported_bytes(build_docx(weak), "docx", weak)
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_DPI_MISMATCH"):
        verify_exported_bytes(build_pdf(weak), "pdf", weak)


def test_syn_f10_surv_07_pdf_uses_draw_order_and_actual_placement():
    def chart(rgb, caption):
        pixels = Image.new("RGB", (600, 360), rgb)
        output = io.BytesIO()
        pixels.save(output, format="PNG")
        return {"caption": caption, "data": output.getvalue(), "width_inches": 2.0,
                "height_inches": 1.2, "width_px": 600, "height_px": 360,
                "pixel_sha256": hashlib.sha256(pixels.tobytes()).hexdigest()}

    first = chart((220, 30, 30), "SYN first chart")
    content = None
    pdf = None
    drawn = None
    for shade in range(1, 64):
        candidate = {"title": "SYN report", "body": ["SYN results"],
                     "headers": ["Variable", "Total"], "rows": [], "footer": "sha256:SYN",
                     "charts": [first, chart((shade, 100, 210), "SYN second chart")]}
        data = build_pdf(candidate)
        page = PdfReader(io.BytesIO(data)).pages[0]
        names = [str(args[0]) for args, op in ContentStream(page.get_contents(), page.pdf).operations
                 if op == b"Do"]
        if names != list(page.images.keys()):
            content, pdf, drawn = candidate, data, names
            break
    assert content is not None and pdf is not None and drawn is not None
    verify_exported_bytes(pdf, "pdf", content)

    reader = PdfReader(io.BytesIO(pdf))
    original = reader.pages[0].get_contents().get_data()

    def rewrite(stream):
        writer = PdfWriter()
        writer.append_pages_from_reader(reader)
        replacement = DecodedStreamObject()
        replacement.set_data(stream)
        writer.pages[0][NameObject("/Contents")] = writer._add_object(replacement)
        output = io.BytesIO()
        writer.write(output)
        return output.getvalue()

    first_name, second_name = (name.encode() for name in drawn)
    assert original.count(first_name + b" Do") == original.count(second_name + b" Do") == 1
    swapped = original.replace(first_name + b" Do", b"/SYN_PLACEHOLDER Do")
    swapped = swapped.replace(second_name + b" Do", first_name + b" Do")
    swapped = swapped.replace(b"/SYN_PLACEHOLDER Do", second_name + b" Do")
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_MISMATCH"):
        verify_exported_bytes(rewrite(swapped), "pdf", content)
    moved = re.sub(rb"(2\.0|144) 0 0 (1\.2|86\.4) ([0-9.]+) ([0-9.]+) cm",
                   lambda match: match.group(0).replace(match.group(3), b"99", 1), original, count=1)
    assert moved != original
    with pytest.raises(ReportRenderError, match="EXPORT_IMAGE_PLACEMENT_MISMATCH"):
        verify_exported_bytes(rewrite(moved), "pdf", content)
