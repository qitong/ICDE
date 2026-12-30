"""SYN-READINESS-01/02 HTTP contract: C25 reads existing #5/#6/#18/#21/#39 data without writes."""

from __future__ import annotations

import hashlib
import os
import stat

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.database import get_db
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.lineage import DatasetLineage
from app.models.project import Project
from app.models.script import Script


def _snapshot_all_tables(db):
    names = sorted(inspect(db.bind).get_table_names())
    assert len(names) == 19  # C31 adds project-scoped governance audit events.
    return {name: sorted(repr(row) for row in db.execute(text(f'SELECT * FROM "{name}"')).all()) for name in names}


def test_syn_c25_project_reads_preserve_raw_and_all_sqlite_tables(test_db, tmp_path):
    raw_path = tmp_path / "SYN_RAW_v2.csv"
    raw_path.write_bytes(b"SUBJID,AGE\nSYN-001,57\n")
    os.chmod(raw_path, 0o444)
    raw_hash = hashlib.sha256(raw_path.read_bytes()).hexdigest()

    test_db.add_all([
        Project(id="syn-a", name="SYN-A"),
        Project(id="syn-b", name="SYN-B"),
        Dataset(id="raw-a", name="SYN_RAW_v2", project_id="syn-a", type=DatasetType.RAW,
                study_name="SYN-STUDY", version_name="SYN-LOCK", folder_path=str(tmp_path), file_count=1),
        Dataset(id="clean-a", name="SYN_CLEAN", project_id="syn-a", type=DatasetType.DERIVED,
                study_name="SYN-STUDY", version_name="SYN-LOCK", folder_path=str(tmp_path),
                source_dataset_id="raw-a", script_id="syn-script", is_stale=True,
                stale_reason="SYN_RAW_v2 superseded"),
        Dataset(id="fas-a", name="SYN_FAS", project_id="syn-a", type=DatasetType.DERIVED,
                study_name="SYN-STUDY", version_name="SYN-LOCK", folder_path=str(tmp_path),
                source_dataset_id="clean-a", is_stale=True, stale_reason="SYN_CLEAN stale"),
        Dataset(id="sub-a", name="SYN_SUB", project_id="syn-a", type=DatasetType.DERIVED,
                study_name="SYN-STUDY", version_name="SYN-LOCK", folder_path=str(tmp_path),
                source_dataset_id="fas-a", is_stale=True, stale_reason="SYN_FAS stale"),
        Dataset(id="uncat-a", name="SYN_UNCAT", project_id="syn-a", type=DatasetType.RAW,
                folder_path=str(tmp_path)),
        Dataset(id="other-b", name="SYN_OTHER_B", project_id="syn-b", type=DatasetType.DERIVED,
                folder_path=str(tmp_path), is_stale=True),
        Dataset(id="unassigned", name="SYN_UNASSIGNED", project_id=None, type=DatasetType.DERIVED,
                folder_path=str(tmp_path), is_stale=True),
        Script(id="syn-script", project_id="syn-a", name="SYN_SCRIPT", display_name="SYN_SCRIPT",
               description="Synthetic", code="def transform(df):\n    return df\n", current_revision_number=2),
        DatasetFile(id="raw-file", dataset_id="raw-a", file_name="SYN_RAW_v2.csv",
                    original_name="SYN_RAW_v2.csv", file_path=str(raw_path), file_type="csv",
                    file_size=raw_path.stat().st_size, row_count=1, column_count=2, parse_status="parsed"),
        DatasetLineage(id="edge-1", parent_id="raw-a", child_id="clean-a", relationship="DERIVED_FROM",
                       script_id="syn-script", script_revision_number=1,
                       script_code_sha256="0" * 64),
        DatasetLineage(id="edge-2", parent_id="clean-a", child_id="fas-a", relationship="DERIVED_FROM"),
        DatasetLineage(id="edge-3", parent_id="fas-a", child_id="sub-a", relationship="DERIVED_FROM"),
    ])
    test_db.commit()

    app = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        yield test_db

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        before = _snapshot_all_tables(test_db)
        datasets = client.get("/api/datasets", params={"project_id": "syn-a"})
        scripts = client.get("/api/scripts", params={"project_id": "syn-a"})
        lineage = client.get("/api/projects/syn-a/lineage")
        drafts = client.get("/api/datasets/raw-a/cohorts/drafts", params={"project_id": "syn-a"})
        tree = client.get("/api/projects/syn-a/tree")
        forbidden = client.get("/api/datasets/other-b/cohorts/drafts", params={"project_id": "syn-a"})

        for response in (datasets, scripts, lineage, drafts, tree):
            assert response.status_code == 200, response.text
        assert forbidden.status_code == 404
        assert {item["id"] for item in datasets.json()} == {"raw-a", "clean-a", "fas-a", "sub-a", "uncat-a"}
        assert [item["id"] for item in scripts.json()] == ["syn-script"]
        assert scripts.json()[0]["current_revision_number"] == 2
        assert lineage.json()["project_id"] == "syn-a"
        assert {node["id"] for node in lineage.json()["nodes"]} == {"raw-a", "clean-a", "fas-a", "sub-a", "uncat-a"}
        assert {(edge["source_id"], edge["target_id"]) for edge in lineage.json()["edges"] if edge["relationship"] == "derived_from"} == {
            ("raw-a", "clean-a"), ("clean-a", "fas-a"), ("fas-a", "sub-a")
        }
        assert next(edge for edge in lineage.json()["edges"] if edge["target_id"] == "clean-a")["script_revision_number"] == 1
        assert drafts.json() == []
        assert tree.json()["project_id"] == "syn-a"
        assert _snapshot_all_tables(test_db) == before

    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_hash
