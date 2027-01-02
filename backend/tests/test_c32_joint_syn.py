"""Same-project C35 preview, F09/F10 reporting and C32 ARS SYN acceptance."""

import hashlib
import io
from pathlib import Path
import sqlite3
import stat

import pyarrow as pa
import pyarrow.parquet as pq

from tests.test_c26_baseline_preview import syn_env  # noqa: F401
from tests.test_f10_survival_reports import _chain, _create, _source_state
from tests.test_f10_reports import _create as _create_table1_report


def test_joint_syn_source_integrity(syn_env):
    client, _, db_path = syn_env
    project, draft, table, survival, _ = _chain(client)
    other = client.post("/api/projects", json={"name": "SYN-C32-NEXT"}).json()["id"]
    dataset = client.post("/api/datasets", json={
        "project_id": project, "name": "SYN-C32-WIDE",
    }).json()["id"]
    buffer = io.BytesIO()
    pq.write_table(pa.table({
        f"SYN_C{column:03}": [row * 1000 + column for row in range(1021)]
        for column in range(200)
    }), buffer, row_group_size=400)
    upload = client.post(
        f"/api/datasets/{dataset}/files",
        params={"project_id": project},
        files={"files": ("SYN-C32-WIDE.parquet", buffer.getvalue(), "application/octet-stream")},
    )
    assert upload.status_code == 200, upload.text
    preview = f"/api/datasets/{dataset}/files/{upload.json()[0]['id']}/preview"
    before = _source_state(db_path)
    with sqlite3.connect(db_path) as db:
        paths = {Path(path): kind for path, kind in db.execute(
            "SELECT f.file_path, d.type FROM dataset_files f JOIN datasets d ON f.dataset_id = d.id"
        )}
    source_state = {
        path: (hashlib.sha256(path.read_bytes()).hexdigest(), stat.S_IMODE(path.stat().st_mode))
        for path in paths
    }
    tail = client.get(preview, params={
        "project_id": project, "offset": 1000, "limit": 500,
        "projected_columns": ["SYN_C180", "SYN_C199"],
    })
    assert tail.status_code == 200, tail.text
    page = tail.json()
    assert page["total_columns"] == 200
    assert len(page["rows"]) == 21 and not page["has_more"]
    assert page["rows"][0] == {"SYN_C180": 1000180, "SYN_C199": 1000199}
    assert page["rows"][-1] == {"SYN_C180": 1020180, "SYN_C199": 1020199}
    calculated = client.post(
        f"/api/datasets/{table['dataset_id']}/survival-results", json=survival,
    )
    assert calculated.status_code == 200, calculated.text
    f09_id = calculated.json()["result_id"]
    ars_url = f"/api/projects/{project}/ars/export"
    table_report = _create_table1_report(client, project, draft, table)
    assert table_report.status_code == 201, table_report.text
    table_report_id = table_report.json()["id"]
    assert client.post(f"/api/projects/{project}/reports/{table_report_id}/verify").status_code == 200
    ars = client.post(ars_url, json={
        "source_kind": "verified_report", "report_id": table_report_id, "revision": 1,
    })
    assert ars.status_code == 200, ars.text
    assert ars.json()["sidecar"]["result_id"] == table_report.json()["table1"]["result_id"]
    for locale in ("zh", "en"):
        created = _create(client, project, draft, table, survival, locale)
        assert created.status_code == 201, created.text
        report = created.json()
        assert report["locale"] == locale
        assert report["survival"]["result_id"] == f09_id
        report_path = f"/api/projects/{project}/reports/{report['id']}"
        verified = client.post(f"{report_path}/verify")
        assert verified.status_code == 200, verified.text
        assert client.post(ars_url, json={
            "source_kind": "verified_report", "report_id": report["id"], "revision": 1,
        }).status_code == 409
        for fmt, magic in (("docx", b"PK"), ("pdf", b"%PDF-")):
            exported = client.get(f"{report_path}/export", params={"format": fmt})
            assert exported.status_code == 200, exported.text
            assert exported.content.startswith(magic)
        assert client.get(report_path.replace(project, other)).status_code == 404
    assert client.get(preview, params={"project_id": other}).status_code == 404
    assert _source_state(db_path) == before
    for path, (expected_hash, expected_mode) in source_state.items():
        current_mode = stat.S_IMODE(path.stat().st_mode)
        assert current_mode == expected_mode
        if paths[path] == "RAW":
            assert current_mode == 0o444
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_hash
