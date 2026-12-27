"""C31 synthetic acceptance: closed audit chain, isolation, tamper and disclosure scan."""

import hashlib
import sqlite3
import stat
import uuid
from concurrent.futures import ThreadPoolExecutor

from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.governance_audit import GovernanceAuditEvent
from app.schemas.dataset_variable import DatasetVariableUpdateItem
from app.services.codebook_service import CodebookService
from app.services.governance_audit_service import append_event, digest_structured
from tests.test_c26_baseline_preview import make_table, syn_env  # noqa: F401
from tests.test_f08_table1_results import syn_rows


def _path(pid):
    return f"/api/projects/{pid}/governance-audit"


def test_syn_audit_01_real_upload_codebook_and_cohort_with_chain_and_scan(syn_env):
    client, upload, db_path = syn_env
    rows = syn_rows()
    rows[0]["NOTE"] = "SYN-CANARY-PATIENT-SAMPLE"
    pid, ds, fid, filename = make_table(client, rows, "SYN_ADSL")
    raw = upload / ds / filename
    raw_sha = hashlib.sha256(raw.read_bytes()).hexdigest()
    draft = client.post(f"/api/datasets/{ds}/cohorts/drafts?project_id={pid}", json={
        "project_id": pid, "file_id": fid, "subject_key": "SUBJID",
        "name": "SYN eligible", "criteria": [{
            "step_id": "age", "criterion_type": "inclusion", "column_name": "AGE",
            "operator": "gte", "value": 0,
        }],
    })
    assert draft.status_code == 201, draft.text
    confirmed = client.post(f"/api/cohorts/drafts/{draft.json()['id']}/confirm?project_id={pid}")
    assert confirmed.status_code == 201, confirmed.text
    page = client.get(_path(pid)).json()
    assert [event["event_type"] for event in reversed(page["events"])] == [
        "raw_upload_locked", "codebook_updated", "cohort_confirmed",
    ]
    assert page["total"] == 3
    assert page["events"][0]["sequence"] == 3

    # Table 1 confirmation is persisted through report creation, once source data is ready.
    derived = confirmed.json()["derived_dataset"]
    d_id, d_fid = derived["id"], derived["files"][0]["id"]
    patch = client.patch(f"/api/datasets/{d_id}/variables?project_id={pid}&file_id={d_fid}", json={
        "variables": [
            {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
            {"column_name": "ARM", "effective_data_type": "categorical"},
            {"column_name": "AGE", "effective_data_type": "numeric"},
        ],
    })
    assert patch.status_code == 200, patch.text
    table1 = {"project_id": pid, "dataset_id": d_id, "file_id": d_fid,
              "study_design": "RWS", "group_column": "ARM", "variables": [
                  {"column_name": "AGE", "p_enabled": True, "p_method": "welch_t",
                   "method_confirmed": True},
              ]}
    report = client.post(f"/api/projects/{pid}/reports", json={
        "cohort_draft_id": draft.json()["id"], "table1_request": table1,
        "locale": "zh", "title": "SYN report",
    })
    assert report.status_code == 201, report.text
    page = client.get(_path(pid)).json()
    assert [e["event_type"] for e in reversed(page["events"])] == [
        "raw_upload_locked", "codebook_updated", "cohort_confirmed",
        "codebook_updated", "table1_confirmed",
    ]
    assert client.get(f"{_path(pid)}/verify").json() == {
        "chain_valid": True, "checked_events": 5, "first_broken_event_id": None,
    }
    exported = client.get(f"{_path(pid)}/export")
    assert exported.status_code == 200, exported.text
    assert exported.json()["verification"]["chain_valid"] is True
    assert set(exported.json()["events"][0]) == {
        "id", "project_id", "sequence", "event_type", "asset_id", "asset_sha256",
        "occurred_at", "prev_hash", "event_hash",
    }
    assert "SYN-CANARY" not in exported.text and "SYN-001" not in exported.text
    assert "21 CFR Part 11" in exported.text
    off = client.post(f"{_path(pid)}/disclosure-scan", json={"cells": [[3, 8]]}).json()
    assert off["enabled"] is False and off["small_cell_warning_count"] == 0
    scan = client.post(f"{_path(pid)}/disclosure-scan", json={
        "enabled": True, "k": 5, "cells": [[3, 8], [0, 5]],
    }).json()
    assert scan["small_cell_warning_count"] == 1 and scan["positions"] == [[0, 0]]
    assert "3" not in str(scan["positions"])
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == raw_sha


def test_syn_audit_02_empty_export_and_project_deletion(syn_env):
    client, _, db_path = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-GOV-EMPTY"}).json()["id"]
    assert client.get(f"{_path(pid)}/verify").json() == {
        "chain_valid": True, "checked_events": 0, "first_broken_event_id": None,
    }
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE projects SET description = ? WHERE id = ?", ("SYN-CANARY-SECRET-KEY", pid))
    assert "SYN-CANARY" not in client.get(f"{_path(pid)}/export").text
    assert client.delete(f"/api/projects/{pid}").status_code == 204
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM governance_audit_events WHERE project_id = ?", (pid,)).fetchone()[0] == 0


def test_syn_audit_rederive_commits_event_with_script_hash_and_valid_chain(syn_env):
    client, _, db_path = syn_env
    pid, source_id, _, _ = make_table(client, syn_rows(), "SYN_AUDIT_SOURCE")
    script_response = client.post("/api/scripts", json={
        "project_id": pid,
        "name": "syn_audit_copy",
        "display_name": "SYN audit copy",
        "description": "Copy synthetic source rows",
        "code": "import pandas as pd\ndef transform(df: pd.DataFrame) -> pd.DataFrame:\n    return df.copy()\n",
    })
    assert script_response.status_code == 201, script_response.text
    script_id = script_response.json()["id"]
    derived = client.post(f"/api/datasets/{source_id}/derive?project_id={pid}", json={
        "project_id": pid, "script_id": script_id, "output_name": "SYN_AUDIT_DERIVED",
    })
    assert derived.status_code == 201, derived.text
    derived_id = derived.json()["id"]

    rederived = client.post(f"/api/datasets/{derived_id}/re-derive?project_id={pid}")
    assert rederived.status_code == 200, rederived.text
    assert rederived.json()["id"] == derived_id
    with sqlite3.connect(db_path) as db:
        script_sha = db.execute(
            "SELECT code_sha256 FROM scripts WHERE id = ?", (script_id,)
        ).fetchone()[0]
        events = db.execute(
            "SELECT asset_id, asset_sha256 FROM governance_audit_events "
            "WHERE project_id = ? AND event_type = 'dataset_rederived'", (pid,)
        ).fetchall()
    assert len(script_sha) == 64
    assert events == [(derived_id, digest_structured({
        "dataset_id": derived_id, "source_id": source_id, "script_sha256": script_sha,
    }))]
    assert client.get(f"{_path(pid)}/verify").json()["chain_valid"] is True


def test_syn_audit_03_tamper_precise_break_and_cross_project_404(syn_env):
    client, _, db_path = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-GOV-P1"}).json()["id"]
    other = client.post("/api/projects", json={"name": "SYN-GOV-P2"}).json()["id"]
    with sqlite3.connect(db_path) as connection:
        for event_type in ("raw_upload_locked", "codebook_updated", "cohort_confirmed", "table1_confirmed"):
            # Direct service invocation tests the canonical four-link sequence independently of upstream fixtures.
            from sqlalchemy import create_engine
            from sqlalchemy.orm import Session
            engine = create_engine(f"sqlite:///{db_path}")
            with Session(engine) as db:
                append_event(db, project_id=pid, event_type=event_type,
                             asset_id=str(uuid.uuid4()), asset_sha256="a" * 64)
                db.commit()
            engine.dispose()
        assert client.get(f"{_path(pid)}/verify").json() == {
            "chain_valid": True, "checked_events": 4, "first_broken_event_id": None,
        }
        middle_id = connection.execute(
            "SELECT id FROM governance_audit_events WHERE project_id = ? AND sequence = 2", (pid,)
        ).fetchone()[0]
        connection.execute("UPDATE governance_audit_events SET occurred_at = ? WHERE id = ?",
                           ("2026-01-01T00:00:00.000Z", middle_id))
    broken = client.get(f"{_path(pid)}/verify").json()
    assert broken == {"chain_valid": False, "checked_events": 2,
                      "first_broken_event_id": middle_id}
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE governance_audit_events SET event_type = ? WHERE id = ?",
                   ("SYN-CANARY-SECRET-KEY", middle_id))
    assert client.get(f"{_path(pid)}/export").status_code == 409
    assert "SYN-CANARY" not in client.get(f"{_path(pid)}/export").text
    assert client.get(f"{_path(other)}/verify").json()["chain_valid"] is True
    assert client.get(_path(str(uuid.uuid4()))).status_code == 404
    for method in (client.patch, client.put, client.delete):
        assert method(f"{_path(pid)}/{middle_id}").status_code in (404, 405)
    assert client.delete(f"/api/projects/{pid}").status_code == 204
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM governance_audit_events WHERE project_id = ?", (pid,)).fetchone()[0] == 0


def test_syn_audit_concurrent_appends_serialize_without_forks(syn_env):
    client, _, db_path = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-GOV-CONCURRENT"}).json()["id"]

    def write(index):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        engine = create_engine(f"sqlite:///{db_path}", connect_args={"timeout": 30})
        try:
            with Session(engine) as db:
                append_event(db, project_id=pid, event_type="codebook_updated",
                             asset_id=str(uuid.uuid4()), asset_sha256=f"{index:064x}")
                db.commit()
        finally:
            engine.dispose()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(12)))
    verified = client.get(f"{_path(pid)}/verify").json()
    assert verified == {"chain_valid": True, "checked_events": 12,
                        "first_broken_event_id": None}


def test_syn_audit_scan_rejects_free_text_or_negative_counts(syn_env):
    client, _, _ = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-GOV-SCAN"}).json()["id"]
    for cells in ([["SYN-CANARY-SECRET"]], [[-1]], [[True]]):
        response = client.post(f"{_path(pid)}/disclosure-scan", json={
            "enabled": True, "k": 5, "cells": cells,
        })
        assert response.status_code == 422
        assert "SYN-CANARY" not in response.text


def test_syn_audit_unassigned_codebook_updates_do_not_append(test_db, tmp_path, monkeypatch):
    import app.services.codebook_service as codebook_module

    csv_path = tmp_path / "SYN_UNASSIGNED.csv"
    csv_path.write_text("SUBJID,AGE\nSYN-001,30\nSYN-002,41\n")
    dataset = Dataset(id=str(uuid.uuid4()), name="SYN_UNASSIGNED", project_id=None,
                      type=DatasetType.DERIVED, folder_path=str(tmp_path), file_count=1)
    ds_file = DatasetFile(id=str(uuid.uuid4()), dataset_id=dataset.id,
                          file_name=csv_path.name, original_name=csv_path.name,
                          file_path=str(csv_path), file_type="csv", file_size=csv_path.stat().st_size,
                          row_count=2, column_count=2, parse_status="parsed")
    test_db.add_all([dataset, ds_file])
    test_db.commit()

    assert append_event(test_db, project_id=None, event_type="codebook_updated",
                        asset_id=dataset.id, asset_sha256="a" * 64) is None
    monkeypatch.setattr(codebook_module, "append_event",
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unassigned append")))
    profile = CodebookService.apply_batch_updates(
        test_db, dataset, [DatasetVariableUpdateItem(column_name="AGE", label="SYN age")],
        file_id=ds_file.id,
    )
    assert profile.project_id == ""
    reset = CodebookService.reset_variables(test_db, dataset, column_names=["AGE"],
                                            file_id=ds_file.id)
    assert reset.project_id == ""
    assert test_db.query(GovernanceAuditEvent).count() == 0


def test_syn_audit_no_store_headers_and_strict_scan_controls(syn_env):
    client, _, _ = syn_env
    pid = client.post("/api/projects", json={"name": "SYN-GOV-HEADERS"}).json()["id"]
    for path in (_path(pid), f"{_path(pid)}/verify", f"{_path(pid)}/export"):
        response = client.get(path)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
    response = client.post(f"{_path(pid)}/disclosure-scan", json={
        "enabled": True, "k": 5, "cells": [[3, 8]],
    })
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    for changes in ({"enabled": "true"}, {"enabled": 1}, {"k": "5"}, {"k": 5.0}):
        payload = {"enabled": True, "k": 5, "cells": [[3, 8]], **changes}
        invalid = client.post(f"{_path(pid)}/disclosure-scan", json=payload)
        assert invalid.status_code == 422, invalid.text
