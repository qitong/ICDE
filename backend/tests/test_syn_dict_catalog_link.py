"""SYN-DICT joint check: same-project dictionary reads stay stable across catalog display edits.

Synthetic data only. Covers two tables, a second file on the CDISC table, project isolation,
and RAW hash / 0o444 invariance after a catalog metadata PATCH.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
import stat

from app.models.dataset import DatasetFile
from app.models.dataset_variable import DatasetVariable
from tests.test_f13_cdisc_import_pagination import (
    _build_syn_250_dataframe,
    _create_and_upload_dataset,
    _create_project,
    _generate_syn_xpt_bytes,
    f13_env,
)


def _age_label(body: dict) -> str | None:
    return next(row["label"] for row in body["variables"] if row["column_name"] == "AGE")


def _variable_snapshot(db) -> list[tuple]:
    return [
        (row.dataset_id, row.file_id, row.column_name, row.label, row.unit, row.clinical_role)
        for row in db.query(DatasetVariable).order_by(DatasetVariable.id).all()
    ]


def test_syn_dict_catalog_metadata_keeps_dictionary_and_raw(f13_env):
    client = f13_env["client"]
    p1 = _create_project(client, "SYN-DICT-P1")["id"]
    p2 = _create_project(client, "SYN-DICT-P2")["id"]
    frame = _build_syn_250_dataframe()
    xpt = _generate_syn_xpt_bytes(f13_env["gen_dir"], frame, {"AGE": "Age in years"})
    csv = frame.to_csv(index=False).encode("utf-8")

    base, base_file = _create_and_upload_dataset(
        client,
        project_id=p1,
        dataset_name="SYN-DICT-BASE",
        filename="base.xpt",
        raw_bytes=xpt,
    )
    second = client.post(
        f"/api/datasets/{base['id']}/files?project_id={p1}",
        files=[("files", ("base-table.csv", io.BytesIO(csv), "text/csv"))],
    )
    assert second.status_code == 200, second.text
    second_file = second.json()[0]
    assert second_file["id"] != base_file["id"]

    current, _current_file = _create_and_upload_dataset(
        client,
        project_id=p1,
        dataset_name="SYN-DICT-CURRENT",
        filename="current.csv",
        raw_bytes=csv,
    )
    other, _other_file = _create_and_upload_dataset(
        client,
        project_id=p2,
        dataset_name="SYN-DICT-OTHER",
        filename="other.csv",
        raw_bytes=csv,
    )

    disk = {}
    with f13_env["SessionFactory"]() as db:
        for file_id in (base_file["id"], second_file["id"]):
            row = db.query(DatasetFile).filter(DatasetFile.id == file_id).one()
            path = Path(row.file_path)
            disk[file_id] = (
                path,
                hashlib.sha256(path.read_bytes()).hexdigest(),
                stat.S_IMODE(path.stat().st_mode),
            )
        before_variables = _variable_snapshot(db)

    xpt_read = client.get(
        f"/api/datasets/{base['id']}/variables?project_id={p1}&file_id={base_file['id']}"
    )
    csv_file_read = client.get(
        f"/api/datasets/{base['id']}/variables?project_id={p1}&file_id={second_file['id']}"
    )
    current_read = client.get(f"/api/datasets/{current['id']}/variables?project_id={p1}")
    assert xpt_read.status_code == csv_file_read.status_code == current_read.status_code == 200
    assert _age_label(xpt_read.json()) == "Age in years"
    assert _age_label(csv_file_read.json()) is None
    assert _age_label(current_read.json()) is None
    assert xpt_read.json()["file_id"] == base_file["id"]
    assert csv_file_read.json()["file_id"] == second_file["id"]

    patched = client.patch(
        f"/api/datasets/{base['id']}?project_id={p1}",
        json={
            "name": "SYN-DICT-BASE-RENAMED",
            "study_name": "SYN-DICT-STUDY-2",
            "version_name": "SYN-LOCK-2",
            "crf_version": "SYN-CRF-2",
            "description": "Synthetic catalog display edit",
        },
    )
    assert patched.status_code == 200, patched.text
    catalog = patched.json()
    assert catalog["id"] == base["id"]
    assert catalog["name"] == "SYN-DICT-BASE-RENAMED"
    assert catalog["study_name"] == "SYN-DICT-STUDY-2"
    assert catalog["version_name"] == "SYN-LOCK-2"
    assert catalog["crf_version"] == "SYN-CRF-2"
    assert catalog["description"] == "Synthetic catalog display edit"

    xpt_after = client.get(
        f"/api/datasets/{base['id']}/variables?project_id={p1}&file_id={base_file['id']}"
    )
    csv_after = client.get(
        f"/api/datasets/{base['id']}/variables?project_id={p1}&file_id={second_file['id']}"
    )
    current_after = client.get(f"/api/datasets/{current['id']}/variables?project_id={p1}")
    assert xpt_after.status_code == csv_after.status_code == current_after.status_code == 200
    assert _age_label(xpt_after.json()) == "Age in years"
    assert _age_label(csv_after.json()) is None
    assert _age_label(current_after.json()) is None
    assert xpt_after.json()["variables"] == xpt_read.json()["variables"]
    assert csv_after.json()["variables"] == csv_file_read.json()["variables"]

    assert client.get(f"/api/datasets/{other['id']}/variables?project_id={p1}").status_code == 404
    assert client.get(f"/api/datasets/{base['id']}/variables?project_id={p2}").status_code == 404
    assert client.get(f"/api/datasets/{base['id']}/variables").status_code == 422
    assert client.get(f"/api/datasets/not-a-dataset/variables?project_id={p1}").status_code == 404

    with f13_env["SessionFactory"]() as db:
        assert _variable_snapshot(db) == before_variables
    for path, digest, mode in disk.values():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        assert stat.S_IMODE(path.stat().st_mode) == mode == 0o444

    assert client.delete(f"/api/datasets/{current['id']}?project_id={p1}").status_code == 204
    assert client.get(f"/api/datasets/{current['id']}/variables?project_id={p1}").status_code == 404
