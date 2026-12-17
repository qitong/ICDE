"""
Read-only SYN-INVENTORY acceptance for lock-version dataset filename inventory.

Uses the existing project-scoped catalog reads (`GET /api/datasets`, `GET /api/projects/{id}/tree`).
No dataset, codebook, or lineage writes are performed by those reads. Synthetic `.xpt`, `.parquet`,
and `.csv` bytes are generated in the test temporary directory and are never committed.
"""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db, init_db
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.lineage import DatasetLineage


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _generate_syn_xpt_bytes(gen_dir: Path, filename: str) -> bytes:
    frame = pd.DataFrame(
        {
            "SUBJID": ["SYN-0001", "SYN-0002"],
            "AVAL": [1.5, 2.5],
        }
    )
    out_path = gen_dir / filename
    pyreadstat.write_xport(
        frame,
        str(out_path),
        column_labels={"SUBJID": "Subject Identifier", "AVAL": "Analysis Value"},
        table_name="SYNINV",
    )
    raw = out_path.read_bytes()
    out_path.unlink(missing_ok=True)
    return raw


def _generate_syn_parquet_bytes() -> bytes:
    frame = pd.DataFrame(
        {
            "SUBJID": ["SYN-0001", "SYN-0002"],
            "AVAL": [3.5, 4.5],
        }
    )
    table = pa.Table.from_pandas(frame, preserve_index=False)
    fields = [
        field.with_metadata({b"label": b"Synthetic label"})
        for field in table.schema
    ]
    buf = io.BytesIO()
    pq.write_table(table.cast(pa.schema(fields)), buf, row_group_size=2)
    return buf.getvalue()


@pytest.fixture
def inventory_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.routers.datasets as datasets_router
    import app.routers.projects as projects_router

    db_file = tmp_path / "syn_inventory.sqlite"
    upload_dir = tmp_path / "syn_inventory_uploads"
    gen_dir = tmp_path / "syn_inventory_gen"
    secret_file = tmp_path / ".syn_inventory_secret"
    upload_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router, "UPLOAD_DIR", upload_dir)
    monkeypatch.setenv("ICDE_UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("LLM_SECRET_KEY_FILE", str(secret_file))

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn, _conn_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.close()

    init_db(engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    application = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    application.dependency_overrides[get_db] = override_get_db
    with TestClient(application) as client:
        yield {
            "client": client,
            "SessionFactory": session_factory,
            "upload_dir": upload_dir,
            "gen_dir": gen_dir,
        }

    application.dependency_overrides.clear()
    for child in upload_dir.rglob("*"):
        if child.is_symlink():
            continue
        os.chmod(child, 0o755 if child.is_dir() else 0o644)
    engine.dispose()


def _create_project(client: TestClient, name: str) -> str:
    response = client.post("/api/projects", json={"name": name, "description": f"[SYN] {name}"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _upload(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    filename: str,
    payload: bytes,
    study_name: Optional[str] = None,
    version_name: Optional[str] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"name": name, "project_id": project_id, "patient_id_column": "SUBJID"}
    if study_name is not None:
        body["study_name"] = study_name
    if version_name is not None:
        body["version_name"] = version_name
    created = client.post("/api/datasets", json=body)
    assert created.status_code == 201, created.text
    dataset_id = created.json()["id"]
    uploaded = client.post(
        f"/api/datasets/{dataset_id}/files?project_id={project_id}",
        files=[("files", (filename, payload, "application/octet-stream"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    fetched = client.get(f"/api/datasets/{dataset_id}?project_id={project_id}")
    assert fetched.status_code == 200, fetched.text
    return fetched.json()


def _names_for(datasets: List[Dict[str, Any]], study: str, version: str) -> List[str]:
    found: List[str] = []
    for dataset in datasets:
        if (dataset.get("study_name") or "").strip() != study:
            continue
        if (dataset.get("version_name") or "").strip() != version:
            continue
        files = dataset.get("files") or []
        if not files:
            found.append(dataset["name"])
            continue
        for item in files:
            original = item.get("original_name") or ""
            found.append(original if original != "" else item.get("file_name") or "")
    return found


def _category_counts(baseline: List[str], target: List[str]) -> Dict[str, int]:
    names = set(baseline) | set(target)
    counts = {"both": 0, "baseline_only": 0, "target_only": 0, "needs_review": 0}
    for name in names:
        base_count = baseline.count(name)
        target_count = target.count(name)
        if base_count > 1 or target_count > 1:
            counts["needs_review"] += base_count + target_count
        elif base_count == 1 and target_count == 1:
            counts["both"] += 1
        elif base_count == 1:
            counts["baseline_only"] += 1
        elif target_count == 1:
            counts["target_only"] += 1
    return counts


def _raw_fingerprint(upload_dir: Path) -> List[Tuple[str, str, str]]:
    rows: List[Tuple[str, str, str]] = []
    for path in sorted(upload_dir.rglob("*"), key=lambda item: str(item)):
        assert not path.is_symlink()
        mode = path.stat().st_mode & 0o777
        if path.is_dir():
            assert mode == 0o555, path
            rows.append((str(path.relative_to(upload_dir)), "dir", "0o555"))
        else:
            assert mode == 0o444, path
            rows.append((str(path.relative_to(upload_dir)), "file", _sha256_file(path)))
    return rows


def _catalog_snapshot(session_factory) -> Dict[str, Any]:
    with session_factory() as db:
        datasets = [
            {
                "id": row.id,
                "name": row.name,
                "project_id": row.project_id,
                "study_name": row.study_name,
                "version_name": row.version_name,
                "file_count": row.file_count,
                "total_size": row.total_size,
            }
            for row in db.query(Dataset).order_by(Dataset.id.asc()).all()
        ]
        files = [
            {
                "id": row.id,
                "dataset_id": row.dataset_id,
                "original_name": row.original_name,
                "file_name": row.file_name,
                "file_type": row.file_type,
                "file_size": row.file_size,
            }
            for row in db.query(DatasetFile).order_by(DatasetFile.id.asc()).all()
        ]
        variables = [
            {
                "id": row.id,
                "dataset_id": row.dataset_id,
                "file_id": row.file_id,
                "column_name": row.column_name,
                "label": row.label,
                "clinical_role": row.clinical_role,
                "effective_data_type": row.effective_data_type,
            }
            for row in db.query(DatasetVariable).order_by(DatasetVariable.id.asc()).all()
        ]
        lineage = [
            {
                "id": row.id,
                "parent_id": row.parent_id,
                "child_id": row.child_id,
                "relationship": row.relationship,
                "script_revision_number": row.script_revision_number,
                "script_code_sha256": row.script_code_sha256,
            }
            for row in db.query(DatasetLineage).order_by(DatasetLineage.id.asc()).all()
        ]
    return {
        "datasets": datasets,
        "files": files,
        "variables": variables,
        "lineage": lineage,
    }


def test_syn_inventory_01_through_03_catalog_reads_do_not_mutate(inventory_env):
    """SYN-INVENTORY-01..03: project-scoped reads expose exact filenames and leave RAW/SQLite unchanged."""
    client: TestClient = inventory_env["client"]
    session_factory = inventory_env["SessionFactory"]
    upload_dir: Path = inventory_env["upload_dir"]
    gen_dir: Path = inventory_env["gen_dir"]

    project_a = _create_project(client, "SYN-INVENTORY-A")
    project_b = _create_project(client, "SYN-INVENTORY-B")
    xpt_bytes = _generate_syn_xpt_bytes(gen_dir, "syn_adsl.xpt")
    adae_bytes = _generate_syn_xpt_bytes(gen_dir, "syn_adae.xpt")
    parquet_bytes = _generate_syn_parquet_bytes()
    old_csv = b"SUBJID,FLAG\nSYN-0001,OLD\n"
    new_note = b"SUBJID,FLAG\nSYN-0001,NEW\n"
    advs_csv = b"SUBJID,AVAL\nSYN-0001,1\n"
    extra_csv = b"SUBJID,NOTE\nSYN-0001,EXTRA\n"

    ia1_adsl = _upload(
        client,
        project_id=project_a,
        name="SYN_ADSL_IA1",
        filename="ADSL.xpt",
        payload=xpt_bytes,
        study_name="SYN-A",
        version_name="IA1",
    )
    ia1_old = _upload(
        client,
        project_id=project_a,
        name="SYN_OLD_IA1",
        filename="OLD.csv",
        payload=old_csv,
        study_name="SYN-A",
        version_name="IA1",
    )
    final_adsl = _upload(
        client,
        project_id=project_a,
        name="SYN_ADSL_FINAL",
        filename="ADSL.xpt",
        payload=xpt_bytes,
        study_name="SYN-A",
        version_name="FINAL",
    )
    final_new = _upload(
        client,
        project_id=project_a,
        name="SYN_NEW_FINAL",
        filename="NEW.parquet",
        payload=parquet_bytes,
        study_name="SYN-A",
        version_name="FINAL",
    )
    adae_one = _upload(
        client,
        project_id=project_a,
        name="SYN_ADAE_ONE",
        filename="ADAE.xpt",
        payload=adae_bytes,
        study_name="SYN-A",
        version_name="IA1",
    )
    adae_two = _upload(
        client,
        project_id=project_a,
        name="SYN_ADAE_TWO",
        filename="ADAE.xpt",
        payload=adae_bytes,
        study_name="SYN-A",
        version_name="IA1",
    )
    adae_final = _upload(
        client,
        project_id=project_a,
        name="SYN_ADAE_FINAL",
        filename="ADAE.xpt",
        payload=adae_bytes,
        study_name="SYN-A",
        version_name="FINAL",
    )
    _upload(
        client,
        project_id=project_a,
        name="SYN_ADVS_IA1",
        filename="ADVS.csv",
        payload=advs_csv,
        study_name="SYN-A",
        version_name="IA1",
    )
    _upload(
        client,
        project_id=project_a,
        name="SYN_ADVS_FINAL",
        filename="advs.csv",
        payload=advs_csv,
        study_name="SYN-A",
        version_name="FINAL",
    )
    legacy = _upload(
        client,
        project_id=project_a,
        name="SYN_LEGACY",
        filename="EXTRA.csv",
        payload=extra_csv,
    )
    project_b_adsl = _upload(
        client,
        project_id=project_b,
        name="SYN_B_ADSL",
        filename="ADSL.xpt",
        payload=xpt_bytes,
        study_name="SYN-A",
        version_name="IA1",
    )
    _upload(
        client,
        project_id=project_b,
        name="SYN_B_EXTRA",
        filename="EXTRA.csv",
        payload=extra_csv,
        study_name="SYN-A",
        version_name="FINAL",
    )

    unassigned_dir = upload_dir / "syn-unassigned-inventory"
    unassigned_dir.mkdir()
    unassigned_file = unassigned_dir / "EXTRA.csv"
    unassigned_file.write_bytes(extra_csv)
    os.chmod(unassigned_file, 0o444)
    os.chmod(unassigned_dir, 0o555)
    with session_factory() as db:
        unassigned = Dataset(
            id="syn-unassigned-inventory",
            name="SYN_UNASSIGNED",
            type=DatasetType.RAW,
            project_id=None,
            study_name="SYN-A",
            version_name="IA1",
            folder_path=str(unassigned_dir),
            file_count=1,
            total_size=len(extra_csv),
        )
        db.add(unassigned)
        db.flush()
        stored = DatasetFile(
            id="syn-unassigned-extra-file",
            dataset_id=unassigned.id,
            file_name="EXTRA.csv",
            original_name="EXTRA.csv",
            file_path=str(unassigned_file),
            file_type="csv",
            file_size=len(extra_csv),
            row_count=1,
            column_count=2,
            parse_status="parsed",
        )
        db.add(stored)
        db.flush()
        db.add(
            DatasetVariable(
                id="syn-inventory-codebook",
                dataset_id=ia1_adsl["id"],
                file_id=ia1_adsl["files"][0]["id"],
                column_name="SYN_INVENTORY_MARKER",
                column_order=0,
                inferred_data_type="identifier",
                effective_data_type="identifier",
                is_type_overridden=False,
                label="Subject Identifier for the Study",
                clinical_role="primary_key",
                missing_codes=[],
            )
        )
        db.add(
            DatasetLineage(
                id="syn-inventory-lineage",
                parent_id=ia1_adsl["id"],
                child_id=final_adsl["id"],
                relationship="VERSION_OF",
            )
        )
        db.commit()

    before_files = _raw_fingerprint(upload_dir)
    before_catalog = _catalog_snapshot(session_factory)

    listed_a = client.get(f"/api/datasets?project_id={project_a}")
    listed_b = client.get(f"/api/datasets?project_id={project_b}")
    unassigned_resp = client.get("/api/datasets?unassigned_only=true")
    tree_a = client.get(f"/api/projects/{project_a}/tree")
    tree_b = client.get(f"/api/projects/{project_b}/tree")
    assert listed_a.status_code == 200, listed_a.text
    assert listed_b.status_code == 200, listed_b.text
    assert unassigned_resp.status_code == 200, unassigned_resp.text
    assert tree_a.status_code == 200, tree_a.text
    assert tree_b.status_code == 200, tree_b.text

    rows_a = listed_a.json()
    ids_a = {row["id"] for row in rows_a}
    assert ia1_adsl["id"] in ids_a
    assert ia1_old["id"] in ids_a
    assert final_new["id"] in ids_a
    assert project_b_adsl["id"] not in ids_a
    assert "syn-unassigned-inventory" not in ids_a
    assert all(row["project_id"] == project_a for row in rows_a)

    ia1_names = _names_for(rows_a, "SYN-A", "IA1")
    final_names = _names_for(rows_a, "SYN-A", "FINAL")
    positive = _category_counts(
        [name for name in ia1_names if name in {"ADSL.xpt", "OLD.csv"}],
        [name for name in final_names if name in {"ADSL.xpt", "NEW.parquet"}],
    )
    assert positive == {"both": 1, "baseline_only": 1, "target_only": 1, "needs_review": 0}
    assert ia1_adsl["files"][0]["file_type"] == "xpt"
    assert final_new["files"][0]["file_type"] == "parquet"
    assert ia1_old["files"][0]["file_type"] == "csv"

    review = _category_counts(
        [name for name in ia1_names if name == "ADAE.xpt"],
        [name for name in final_names if name == "ADAE.xpt"],
    )
    assert review["needs_review"] == 3
    assert review["both"] == 0
    assert {adae_one["id"], adae_two["id"], adae_final["id"]} <= ids_a
    case_counts = _category_counts(
        [name for name in ia1_names if name == "ADVS.csv"],
        [name for name in final_names if name == "advs.csv"],
    )
    assert case_counts == {"both": 0, "baseline_only": 1, "target_only": 1, "needs_review": 0}

    assert "EXTRA.csv" not in ia1_names
    assert "EXTRA.csv" not in final_names
    assert legacy["study_name"] in (None, "")
    tree_studies = {study["name"]: study for study in tree_a.json()["studies"]}
    assert "Uncategorized" in tree_studies
    syn_versions = {version["name"] for version in tree_studies["SYN-A"]["versions"]}
    assert {"IA1", "FINAL"} <= syn_versions
    tree_ids = {
        dataset["id"]
        for study in tree_a.json()["studies"]
        for version in study["versions"]
        for dataset in version["datasets"]
    }
    assert project_b_adsl["id"] not in tree_ids
    assert "syn-unassigned-inventory" not in tree_ids

    rows_b = listed_b.json()
    extra_b_id = next(row["id"] for row in rows_b if row["name"] == "SYN_B_EXTRA")
    assert {row["id"] for row in rows_b} == {project_b_adsl["id"], extra_b_id}
    assert _names_for(rows_b, "SYN-A", "IA1") == ["ADSL.xpt"]
    assert _names_for(rows_b, "SYN-A", "FINAL") == ["EXTRA.csv"]
    assert [row["id"] for row in unassigned_resp.json()] == ["syn-unassigned-inventory"]
    assert unassigned_resp.json()[0]["files"][0]["original_name"] == "EXTRA.csv"
    assert {study["name"] for study in tree_b.json()["studies"]} == {"SYN-A"}
    assert project_b_adsl["id"] not in ids_a

    repeated = client.get(f"/api/datasets?project_id={project_a}")
    assert repeated.status_code == 200
    assert repeated.json() == rows_a

    after_files = _raw_fingerprint(upload_dir)
    after_catalog = _catalog_snapshot(session_factory)
    assert after_files == before_files
    assert after_catalog == before_catalog
    assert any(row["relationship"] == "VERSION_OF" for row in after_catalog["lineage"])
    assert any(row["column_name"] == "SYN_INVENTORY_MARKER" for row in after_catalog["variables"])
