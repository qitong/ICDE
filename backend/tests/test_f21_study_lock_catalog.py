"""
100% Synthetic (`SYN-*` / `SYNTH_*`) Positive, Negative, Legacy-Compatibility, Security,
and `#21 x #13 x #17 x #22 x #18 x #5` Cross-Card Acceptance Suite for `PIS-F21` (`qitong/ICDE#21`):
- Study > Lock Version > Dataset (`GET /api/projects/{id}/tree`) deterministic grouping & refresh persistence
- Upload-time (`POST /api/datasets`) & in-place (`PATCH /api/datasets/{id}`) catalog metadata management
  (`name`, `study_name`, `version_name`, `crf_version`, single-column `patient_id_column`, `description`)
- Strict `HTTP 422` validation on blank `name`, blank/composite `patient_id_column`, non-existent header PK,
  and forbidden non-catalog fields (`extra="forbid"`) with `#17` Q2 zero-cell-value-leak discipline
- Legacy uncataloged dataset (`Uncategorized > Default`) compatibility & partial `PATCH` safety
- `RAW 0o444` permission & byte-for-byte `SHA-256` invariance, dataset `id` preservation, `#13/#17` CDISC
  variable labels / paginated preview / download SHA-256, `#22` lineage edges & `#18` locked script revision
  provenance, and `#5` lock-version diff accuracy.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db, init_db, migrate_sqlite_schema
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetType


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _build_syn_cdisc_df(
    *,
    subject_count: int = 120,
    aval_overrides: Optional[Dict[int, float]] = None,
) -> pd.DataFrame:
    overrides = aval_overrides or {}
    rows: List[Dict[str, Any]] = []
    for idx in range(1, subject_count + 1):
        rows.append(
            {
                "STUDYID": "SYNTH-NSCLC-301",
                "USUBJID": f"SYN-301-{idx:04d}",
                "SUBJID": f"{idx:04d}",
                "AGE": float(35 + (idx % 40)),
                "ARM": "SYN-ARM-EXP" if idx % 2 == 0 else "SYN-ARM-CTRL",
                "AVAL": float(overrides.get(idx, round(12.5 + idx * 0.5, 2))),
            }
        )
    return pd.DataFrame(rows)


SYN_CDISC_VAR_LABELS: Dict[str, str] = {
    "STUDYID": "Study Identifier",
    "USUBJID": "Unique Subject Identifier",
    "SUBJID": "Subject Identifier for the Study",
    "AGE": "Age (Years)",
    "ARM": "Description of Planned Arm",
    "AVAL": "Primary Analysis Value",
}


def _generate_syn_xpt_bytes(
    gen_dir: Path,
    df: pd.DataFrame,
    labels: Dict[str, str],
    filename: str = "syn_adsl.xpt",
) -> bytes:
    out_path = gen_dir / filename
    pyreadstat.write_xport(
        df,
        str(out_path),
        column_labels=labels,
        table_name="SYNADSL",
    )
    raw = out_path.read_bytes()
    out_path.unlink(missing_ok=True)
    return raw


def _generate_syn_parquet_bytes(
    df: pd.DataFrame,
    labels: Dict[str, str],
    *,
    row_group_size: int = 40,
) -> bytes:
    base_table = pa.Table.from_pandas(df, preserve_index=False)
    fields: List[pa.Field] = []
    for field in base_table.schema:
        col = str(field.name)
        if col in labels:
            fields.append(field.with_metadata({b"label": labels[col].encode("utf-8")}))
        else:
            fields.append(field.remove_metadata())
    labeled_table = base_table.cast(pa.schema(fields))
    buf = io.BytesIO()
    pq.write_table(labeled_table, buf, row_group_size=row_group_size)
    return buf.getvalue()


@pytest.fixture
def f21_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated FastAPI + SQLite (`PRAGMA foreign_keys=ON`) + tmp_path upload & secret dirs."""
    import app.routers.datasets as datasets_router
    import app.routers.projects as projects_router

    db_file = tmp_path / "syn_f21.sqlite"
    upload_dir = tmp_path / "syn_f21_uploads"
    gen_dir = tmp_path / "syn_f21_gen"
    secret_file = tmp_path / ".syn_f21_secret_key"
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
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON")
        cur.close()

    init_db(engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    application = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        yield {
            "app": application,
            "client": client,
            "engine": engine,
            "SessionFactory": SessionFactory,
            "db_file": db_file,
            "upload_dir": upload_dir,
            "gen_dir": gen_dir,
        }

    application.dependency_overrides.clear()
    for child in upload_dir.rglob("*"):
        try:
            if not child.is_symlink():
                os.chmod(child, 0o755 if child.is_dir() else 0o644)
        except OSError:
            pass
    engine.dispose()


def _create_project(client: TestClient, name: str) -> Dict[str, Any]:
    resp = client.post(
        "/api/projects",
        json={"name": name, "description": f"[SYNTHETIC F21] {name}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_and_upload_dataset(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    filename: str,
    payload_bytes: bytes,
    study_name: Optional[str] = None,
    version_name: Optional[str] = None,
    crf_version: Optional[str] = None,
    patient_id_column: Optional[str] = None,
    description: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    create_body: Dict[str, Any] = {
        "name": name,
        "project_id": project_id,
    }
    if study_name is not None:
        create_body["study_name"] = study_name
    if version_name is not None:
        create_body["version_name"] = version_name
    if crf_version is not None:
        create_body["crf_version"] = crf_version
    if patient_id_column is not None:
        create_body["patient_id_column"] = patient_id_column
    if description is not None:
        create_body["description"] = description

    ds_resp = client.post("/api/datasets", json=create_body)
    assert ds_resp.status_code == 201, ds_resp.text
    ds_id = ds_resp.json()["id"]

    up_resp = client.post(
        f"/api/datasets/{ds_id}/files?project_id={project_id}",
        files=[("files", (filename, payload_bytes, "application/octet-stream"))],
    )
    assert up_resp.status_code == 200, up_resp.text
    uploaded_file = up_resp.json()[0]

    refreshed = client.get(f"/api/datasets/{ds_id}?project_id={project_id}")
    assert refreshed.status_code == 200, refreshed.text
    return refreshed.json(), uploaded_file


def test_f21_1_upload_catalog_tree_grouping_and_inplace_lock_version_move(f21_env):
    """
    [F21-1 / F21-2 / F21-3] Upload synthetic `SYNTH_ADSL.csv` (`SYNTH-NSCLC-301 / IA1-Cut`)
    and `SYNTH_ADAE.csv` (`SYNTH-NSCLC-301 / Final-DBL`), verify `Study > Lock Version > Dataset`
    tree grouping, then PATCH `IA1-Cut -> IA2-Cut` in place and verify regrouping & persistence.
    """
    client: TestClient = f21_env["client"]
    proj = _create_project(client, "SYN-F21-CATALOG-TREE")
    pid = proj["id"]

    adsl_csv = (
        "SUBJID,USUBJID,AGE,ARM\n"
        "0001,SYN-301-0001,58,SYN-ARM-A\n"
        "0002,SYN-301-0002,63,SYN-ARM-B\n"
    ).encode("utf-8")
    adae_csv = (
        "SUBJID,AESEQ,AEDECOD,AESEV\n"
        "0001,1,SYN-NAUSEA,MILD\n"
        "0002,1,SYN-FATIGUE,MODERATE\n"
    ).encode("utf-8")

    adsl_ds, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_ADSL",
        filename="SYNTH_ADSL.csv",
        payload_bytes=adsl_csv,
        study_name="  SYNTH-NSCLC-301  ",
        version_name="  IA1-Cut  ",
        crf_version="  CRF v1.0  ",
        patient_id_column="SUBJID",
        description="Synthetic ADSL interim cut 1",
    )
    adae_ds, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_ADAE",
        filename="SYNTH_ADAE.csv",
        payload_bytes=adae_csv,
        study_name="SYNTH-NSCLC-301",
        version_name="Final-DBL",
        crf_version="CRF v2.0",
        patient_id_column="SUBJID",
        description="Synthetic ADAE final lock",
    )

    assert adsl_ds["study_name"] == "SYNTH-NSCLC-301"
    assert adsl_ds["version_name"] == "IA1-Cut"
    assert adsl_ds["crf_version"] == "CRF v1.0"
    assert adsl_ds["patient_id_column"] == "SUBJID"

    tree_before = client.get(f"/api/projects/{pid}/tree")
    assert tree_before.status_code == 200, tree_before.text
    studies_before = tree_before.json()["studies"]
    assert [s["name"] for s in studies_before] == ["SYNTH-NSCLC-301"]
    versions_before = {v["name"]: [d["name"] for d in v["datasets"]] for v in studies_before[0]["versions"]}
    assert versions_before == {
        "Final-DBL": ["SYNTH_ADAE"],
        "IA1-Cut": ["SYNTH_ADSL"],
    }

    # PATCH in place: move IA1-Cut -> IA2-Cut, update CRF version, single-column PK -> USUBJID, and description
    original_adsl_id = adsl_ds["id"]
    patch_resp = client.patch(
        f"/api/datasets/{original_adsl_id}?project_id={pid}",
        json={
            "version_name": "IA2-Cut",
            "crf_version": "CRF v1.2",
            "patient_id_column": "USUBJID",
            "description": "Updated to interim cut 2",
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    patched = patch_resp.json()
    assert patched["id"] == original_adsl_id
    assert patched["study_name"] == "SYNTH-NSCLC-301"
    assert patched["version_name"] == "IA2-Cut"
    assert patched["crf_version"] == "CRF v1.2"
    assert patched["patient_id_column"] == "USUBJID"
    assert patched["description"] == "Updated to interim cut 2"

    # Re-fetch tree & dataset (simulating page reload): IA1-Cut is gone, IA2-Cut & Final-DBL remain, zero Uncategorized
    tree_after = client.get(f"/api/projects/{pid}/tree")
    assert tree_after.status_code == 200
    studies_after = tree_after.json()["studies"]
    assert [s["name"] for s in studies_after] == ["SYNTH-NSCLC-301"]
    versions_after = {v["name"]: [d["name"] for d in v["datasets"]] for v in studies_after[0]["versions"]}
    assert versions_after == {
        "Final-DBL": ["SYNTH_ADAE"],
        "IA2-Cut": ["SYNTH_ADSL"],
    }

    ia2_summary = next(v for v in studies_after[0]["versions"] if v["name"] == "IA2-Cut")["datasets"][0]
    assert ia2_summary["id"] == original_adsl_id
    assert ia2_summary["crf_version"] == "CRF v1.2"
    assert ia2_summary["patient_id_column"] == "USUBJID"
    assert adae_ds["id"] != original_adsl_id


def test_f21_2_patch_422_validation_extra_fields_forbidden_and_raw_invariance(f21_env):
    """
    [F21-5 / F21-6] Negative 422 validation on blank `name`, non-existent `patient_id_column`,
    blank/composite `patient_id_column`, and non-catalog fields (`extra="forbid"`), plus strict
    `RAW 0o444` permission & `SHA-256` invariance and `#17` Q2 no-cell-value-leak discipline.
    """
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    proj = _create_project(client, "SYN-F21-422-GUARD")
    pid = proj["id"]

    secret_cell_token = "SYN-SENSITIVE-CELL-MARKER-9981"
    csv_bytes = (
        "SUBJID,USUBJID,SECRET_NOTE\n"
        f"0001,SYN-422-0001,{secret_cell_token}\n"
        "0002,SYN-422-0002,SYN-NORMAL-NOTE\n"
    ).encode("utf-8")
    expected_sha = _sha256_bytes(csv_bytes)

    ds, uploaded_file = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_GUARD_RAW",
        filename="SYNTH_GUARD_RAW.csv",
        payload_bytes=csv_bytes,
        study_name="SYNTH-GUARD-01",
        version_name="IA1-Cut",
        crf_version="CRF v1.0",
        patient_id_column="SUBJID",
        description="Initial catalog state",
    )
    ds_id = ds["id"]

    with SessionFactory() as db:
        file_row = db.query(DatasetFile).filter(DatasetFile.id == uploaded_file["id"]).first()
        assert file_row is not None
        disk_file = Path(file_row.file_path)
        disk_folder = disk_file.parent

    assert stat.S_IMODE(disk_file.stat().st_mode) == 0o444
    assert stat.S_IMODE(disk_folder.stat().st_mode) == 0o555
    assert _sha256_file(disk_file) == expected_sha

    # 1. Create-time 422 checks: whitespace name & composite PK
    bad_create_blank = client.post(
        "/api/datasets",
        json={"name": "   ", "project_id": pid},
    )
    assert bad_create_blank.status_code == 422

    bad_create_composite = client.post(
        "/api/datasets",
        json={"name": "SYN_COMP", "project_id": pid, "patient_id_column": "SUBJID,USUBJID"},
    )
    assert bad_create_composite.status_code == 422

    # 2. PATCH 422 checks: blank name, null name, non-existent PK, blank PK, composite PK, non-catalog extra fields
    invalid_patch_cases: List[Tuple[Dict[str, Any], Optional[str]]] = [
        ({"name": ""}, "EMPTY_DATASET_NAME"),
        ({"name": "   \t  "}, "EMPTY_DATASET_NAME"),
        ({"name": None}, "EMPTY_DATASET_NAME"),
        ({"name": "S" * 256}, "DATASET_NAME_TOO_LONG"),
        ({"patient_id_column": "NON_EXISTENT_ID"}, "PATIENT_ID_COLUMN_NOT_FOUND"),
        ({"patient_id_column": ""}, "EMPTY_PATIENT_ID_COLUMN"),
        ({"patient_id_column": "   "}, "EMPTY_PATIENT_ID_COLUMN"),
        ({"patient_id_column": "SUBJID,USUBJID"}, "COMPOSITE_PRIMARY_KEY_UNSUPPORTED"),
        ({"patient_id_column": "SUBJID+USUBJID"}, "COMPOSITE_PRIMARY_KEY_UNSUPPORTED"),
        ({"patient_id_column": "SUBJID;USUBJID"}, "COMPOSITE_PRIMARY_KEY_UNSUPPORTED"),
        ({"type": "DERIVED"}, None),
        ({"parent_dataset_id": ds_id}, None),
        ({"source_dataset_id": ds_id}, None),
        ({"folder_path": "/tmp/hijack"}, None),
        ({"is_stale": True}, None),
    ]

    for bad_payload, expected_code in invalid_patch_cases:
        resp = client.patch(
            f"/api/datasets/{ds_id}?project_id={pid}",
            json=bad_payload,
        )
        assert resp.status_code == 422, f"Expected 422 for {bad_payload}, got {resp.status_code}: {resp.text}"
        assert secret_cell_token not in resp.text, "422 payload must never leak cell values (Q2)"
        if expected_code is not None:
            assert resp.json().get("code") == expected_code

    # Confirm original SQLite metadata is 100% untouched after all rejected 422 attempts
    after_failures = client.get(f"/api/datasets/{ds_id}?project_id={pid}").json()
    assert after_failures["name"] == "SYNTH_GUARD_RAW"
    assert after_failures["study_name"] == "SYNTH-GUARD-01"
    assert after_failures["version_name"] == "IA1-Cut"
    assert after_failures["crf_version"] == "CRF v1.0"
    assert after_failures["patient_id_column"] == "SUBJID"
    assert after_failures["description"] == "Initial catalog state"
    assert after_failures["type"] == "RAW"

    # 3. Valid PATCH updating all 6 catalog fields -> HTTP 200 + RAW 0o444 & SHA-256 unchanged
    ok_resp = client.patch(
        f"/api/datasets/{ds_id}?project_id={pid}",
        json={
            "name": "SYNTH_GUARD_RAW_RENAMED",
            "study_name": "SYNTH-GUARD-02",
            "version_name": "Final-DBL",
            "crf_version": "CRF v2.0",
            "patient_id_column": "USUBJID",
            "description": "Cataloged final lock",
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    updated = ok_resp.json()
    assert updated["id"] == ds_id
    assert updated["name"] == "SYNTH_GUARD_RAW_RENAMED"
    assert updated["study_name"] == "SYNTH-GUARD-02"
    assert updated["version_name"] == "Final-DBL"
    assert updated["crf_version"] == "CRF v2.0"
    assert updated["patient_id_column"] == "USUBJID"
    assert updated["description"] == "Cataloged final lock"

    assert stat.S_IMODE(disk_file.stat().st_mode) == 0o444
    assert stat.S_IMODE(disk_folder.stat().st_mode) == 0o555
    assert _sha256_file(disk_file) == expected_sha


def test_f21_3_legacy_uncategorized_compatibility_and_partial_patch(f21_env, tmp_path: Path):
    """
    [F21-4] Verify legacy uncataloged datasets (`study_name=NULL/""`, `version_name=NULL/""`,
    non-SUBJID table header with legacy default `patient_id_column="SUBJID"`) group safely under
    `Uncategorized > Default`, allow partial `PATCH` of Study/Lock Version without tripping PK
    errors, and verify `migrate_sqlite_schema` upgrades pre-catalog SQLite `datasets` tables.
    """
    client: TestClient = f21_env["client"]
    proj = _create_project(client, "SYN-F21-LEGACY-COMPAT")
    pid = proj["id"]

    # Legacy table WITHOUT a SUBJID column (columns: PAT_KEY, BIOMARKER), created without study/version
    legacy_csv = (
        "PAT_KEY,BIOMARKER\n"
        "SYN-PAT-01,PDL1_HIGH\n"
        "SYN-PAT-02,PDL1_LOW\n"
    ).encode("utf-8")

    legacy_ds, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYN_LEGACY_BIOMARKER",
        filename="syn_legacy_biomarker.csv",
        payload_bytes=legacy_csv,
    )
    cataloged_ds, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYN_CATALOGED_ADSL",
        filename="syn_cataloged_adsl.csv",
        payload_bytes=b"SUBJID,AGE\n001,52\n",
        study_name="SYNTH-ALPHA-101",
        version_name="IA1-Cut",
    )

    assert legacy_ds["study_name"] is None
    assert legacy_ds["version_name"] is None
    assert legacy_ds["patient_id_column"] == "SUBJID"

    # Named studies sort before Uncategorized; legacy dataset sits cleanly in Uncategorized > Default
    tree_initial = client.get(f"/api/projects/{pid}/tree").json()
    assert [s["name"] for s in tree_initial["studies"]] == ["SYNTH-ALPHA-101", "Uncategorized"]
    uncat_study = tree_initial["studies"][1]
    assert len(uncat_study["versions"]) == 1
    assert uncat_study["versions"][0]["name"] == "Default"
    assert [d["id"] for d in uncat_study["versions"][0]["datasets"]] == [legacy_ds["id"]]

    # Partial PATCH of study_name + version_name ONLY (omitting patient_id_column) MUST succeed (200)
    partial_patch = client.patch(
        f"/api/datasets/{legacy_ds['id']}?project_id={pid}",
        json={
            "study_name": "SYNTH-ALPHA-101",
            "version_name": "IA1-Cut",
            "crf_version": "CRF Legacy v1",
        },
    )
    assert partial_patch.status_code == 200, partial_patch.text
    assert partial_patch.json()["study_name"] == "SYNTH-ALPHA-101"
    assert partial_patch.json()["version_name"] == "IA1-Cut"

    tree_after_catalog = client.get(f"/api/projects/{pid}/tree").json()
    assert [s["name"] for s in tree_after_catalog["studies"]] == ["SYNTH-ALPHA-101"]
    assert sorted(d["id"] for d in tree_after_catalog["studies"][0]["versions"][0]["datasets"]) == sorted(
        [legacy_ds["id"], cataloged_ds["id"]]
    )

    # Now fix patient_id_column to PAT_KEY, then test explicit null/empty clearing back to Uncategorized > Default
    fix_pk = client.patch(
        f"/api/datasets/{legacy_ds['id']}?project_id={pid}",
        json={"patient_id_column": "PAT_KEY"},
    )
    assert fix_pk.status_code == 200
    assert fix_pk.json()["patient_id_column"] == "PAT_KEY"

    clear_catalog = client.patch(
        f"/api/datasets/{legacy_ds['id']}?project_id={pid}",
        json={"study_name": "   ", "version_name": None, "crf_version": "", "patient_id_column": None},
    )
    assert clear_catalog.status_code == 200
    cleared = clear_catalog.json()
    assert cleared["study_name"] is None
    assert cleared["version_name"] is None
    assert cleared["crf_version"] is None
    assert cleared["patient_id_column"] is None

    # Also verify SQLite schema migration adds missing catalog columns on an ancient `datasets` table
    ancient_db = tmp_path / "ancient_pre_catalog.sqlite"
    ancient_engine = create_engine(f"sqlite:///{ancient_db}")
    try:
        with ancient_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE datasets ("
                    "id VARCHAR(36) NOT NULL PRIMARY KEY, "
                    "name VARCHAR(255) NOT NULL, "
                    "project_id VARCHAR(36)"
                    ")"
                )
            )
            conn.execute(
                text("INSERT INTO datasets (id, name, project_id) VALUES ('syn-old-1', 'SYN_OLD', NULL)")
            )
        migrated = migrate_sqlite_schema(ancient_engine)
        assert migrated is True
        with ancient_engine.connect() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info('datasets')")).fetchall()}
            assert {"study_name", "version_name", "crf_version", "patient_id_column"}.issubset(cols)
    finally:
        ancient_engine.dispose()


def test_f21_4_project_isolation_demo_readonly_and_trial_mode_401(
    f21_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    [F21-6] Verify `#3` project scope guards (`422` missing/conflicting `project_id`, `404`
    cross-project or unassigned dataset), `#22` `SYN-LINEAGE-DEMO` `409 DEMO_PROJECT_READ_ONLY`
    protection, and `ICDE_TRIAL_MODE=1` `401` SQLite SHA-256 invariance on `PATCH /api/datasets/{id}`.
    """
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    db_file: Path = f21_env["db_file"]

    proj_a = _create_project(client, "SYN-F21-PROJ-A")
    proj_b = _create_project(client, "SYN-F21-PROJ-B")

    ds_a, _ = _create_and_upload_dataset(
        client,
        project_id=proj_a["id"],
        name="SYN_PROJ_A_ADSL",
        filename="syn_a.csv",
        payload_bytes=b"SUBJID,AGE\n001,45\n",
        study_name="SYN-STUDY-A",
        version_name="IA1-Cut",
    )

    # Seed a legacy unassigned (`project_id IS NULL`) dataset directly in SQLite
    with SessionFactory() as db:
        unassigned = Dataset(
            id="syn-unassigned-f21",
            name="SYN_UNASSIGNED_LEGACY",
            type=DatasetType.RAW,
            project_id=None,
            folder_path="",
            file_count=0,
            total_size=0,
        )
        db.add(unassigned)
        db.commit()

    # 1. Scope guards
    no_scope = client.patch(f"/api/datasets/{ds_a['id']}", json={"study_name": "X"})
    assert no_scope.status_code == 422
    assert "PROJECT_SCOPE_REQUIRED" in no_scope.text

    conflict_scope = client.patch(
        f"/api/datasets/{ds_a['id']}?project_id={proj_a['id']}",
        json={"study_name": "X", "project_id": proj_b["id"]},
    )
    assert conflict_scope.status_code == 422
    assert "CROSS_PROJECT_CATALOG_FORBIDDEN" in conflict_scope.text

    cross_proj = client.patch(
        f"/api/datasets/{ds_a['id']}?project_id={proj_b['id']}",
        json={"study_name": "HIJACK"},
    )
    assert cross_proj.status_code == 404

    unassigned_patch = client.patch(
        f"/api/datasets/syn-unassigned-f21?project_id={proj_a['id']}",
        json={"study_name": "HIJACK"},
    )
    assert unassigned_patch.status_code == 404

    cross_tree = client.get(f"/api/projects/{proj_a['id']}/tree?project_id={proj_b['id']}")
    assert cross_tree.status_code == 404

    # 2. Official SYN-LINEAGE-DEMO canonical baseline returns 409 DEMO_PROJECT_READ_ONLY
    demo_resp = client.post("/api/projects/seed-lineage-demo")
    assert demo_resp.status_code == 200, demo_resp.text
    demo_pid = demo_resp.json()["project_id"]
    demo_datasets = client.get(f"/api/datasets?project_id={demo_pid}").json()
    demo_ds_id = demo_datasets[0]["id"]

    demo_patch = client.patch(
        f"/api/datasets/{demo_ds_id}?project_id={demo_pid}",
        json={"version_name": "TAMPER-CUT"},
    )
    assert demo_patch.status_code == 409
    assert demo_patch.json()["code"] == "DEMO_PROJECT_READ_ONLY"
    assert client.get(f"/api/projects/{demo_pid}").json()["is_verified_synthetic_lineage_demo"] is True

    # 3. ICDE_TRIAL_MODE=1 unauthenticated PATCH -> 401 with zero SQLite byte mutation
    syn_token = "syn-f21-trial-bearer-token-9901"
    monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", syn_token)

    sqlite_sha_before = _sha256_file(db_file)
    unauth_patch = client.patch(
        f"/api/datasets/{ds_a['id']}?project_id={proj_a['id']}",
        json={"version_name": "UNAUTH-CUT"},
    )
    assert unauth_patch.status_code == 401
    assert _sha256_file(db_file) == sqlite_sha_before

    auth_patch = client.patch(
        f"/api/datasets/{ds_a['id']}?project_id={proj_a['id']}",
        headers={"Authorization": f"Bearer {syn_token}"},
        json={"version_name": "IA2-Cut"},
    )
    assert auth_patch.status_code == 200
    assert auth_patch.json()["version_name"] == "IA2-Cut"


def test_f21_5_cross_card_cdisc_preview_download_lineage_script_rev_and_version_diff(f21_env):
    """
    [F21-7] Full Cross-Card Acceptance (`#21 x #13 x #17 x #22 x #18 x #5`):
    - Import synthetic CDISC `.xpt` (IA1) & `.parquet` (Final) with embedded CDISC variable labels,
      keyed uniquely on `USUBJID` (while `SUBJID` intentionally repeats across centers to prove
      cataloging `patient_id_column="USUBJID"` drives `#5` Version Diff!).
    - Bind `#22` `VERSION_OF` and `DERIVED_FROM` with `#18` locked `ScriptRevision` (rev 1), then
      evolve script to rev 2.
    - Execute `PATCH /api/datasets/{id}` across the datasets (`IA1-Cut -> IA2-Cut`, `Final-DBL`,
      `CRF v2.1`, `patient_id_column="USUBJID"`, `study_name="SYNTH-NSCLC-301"`, `description`).
    - Verify ALL invariants hold simultaneously:
      1. Dataset IDs, `RAW 0o444`/`0o555` modes, and disk `SHA-256` digests are 100% unchanged;
      2. `#13/#17` CDISC labels, paginated `/preview?offset=50&limit=40`, and `/download` SHA-256 match;
      3. `#22` lineage edges & `#18` locked script revision (`rev 1` SHA-256) + closed-set zero-free-text
         `lineage-manifest` remain 100% intact;
      4. `#5` `GET & POST /api/datasets/{final_id}/diff` uses cataloged `USUBJID`, displays updated
         `IA2-Cut` -> `Final-DBL` lock version labels and CDISC key column label, and computes exact
         added/modified subject & cell diffs.
    """
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    gen_dir: Path = f21_env["gen_dir"]

    proj = _create_project(client, "SYN-F21-CROSS-CARD-301")
    pid = proj["id"]

    # Build synthetic IA1 (120 rows) and Final (122 rows: 2 added subjects + 1 modified AVAL on idx=5).
    # Make SUBJID intentionally non-unique across sites (`0001` duplicated) while USUBJID is 100% unique,
    # proving `#5` Version Diff resolves the newly PATCHed `patient_id_column="USUBJID"`!
    df_ia1 = _build_syn_cdisc_df(subject_count=120)
    df_ia1.loc[1, "SUBJID"] = "0001"  # duplicate site-local SUBJID; USUBJID remains unique SYN-301-0002

    df_final = _build_syn_cdisc_df(subject_count=122, aval_overrides={5: 999.75})
    df_final.loc[1, "SUBJID"] = "0001"

    ia1_xpt_bytes = _generate_syn_xpt_bytes(gen_dir, df_ia1, SYN_CDISC_VAR_LABELS, "syn_ia1.xpt")
    final_pq_bytes = _generate_syn_parquet_bytes(df_final, SYN_CDISC_VAR_LABELS, row_group_size=40)
    derived_csv_bytes = df_final[df_final["ARM"] == "SYN-ARM-EXP"].to_csv(index=False).encode("utf-8")

    ia1_sha = _sha256_bytes(ia1_xpt_bytes)
    final_sha = _sha256_bytes(final_pq_bytes)

    ia1_ds, ia1_file = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_ADSL_CUT1",
        filename="SYNTH_ADSL_IA1.xpt",
        payload_bytes=ia1_xpt_bytes,
        study_name="SYNTH-NSCLC-301",
        version_name="IA1-Cut",
    )
    final_ds, final_file = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_ADSL_FINAL",
        filename="SYNTH_ADSL_FINAL.parquet",
        payload_bytes=final_pq_bytes,
    )
    derived_ds, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_ADSL_EXP_SUBSET",
        filename="SYNTH_ADSL_EXP.csv",
        payload_bytes=derived_csv_bytes,
    )

    ia1_id = ia1_ds["id"]
    final_id = final_ds["id"]
    derived_id = derived_ds["id"]

    # Create transformation script at rev 1, bind lineage, then edit script to rev 2
    code_rev1 = "def transform(df):\n    return df[df['ARM'] == 'SYN-ARM-EXP']\n"
    code_rev1_sha = _sha256_bytes(code_rev1.encode("utf-8"))
    sc_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid,
            "name": "syn_filter_exp_arm",
            "display_name": "Filter Experimental Arm (SYN)",
            "description": "Synthetic FAS experimental arm filter",
            "language": "python",
            "code": code_rev1,
        },
    )
    assert sc_resp.status_code == 201, sc_resp.text
    script_id = sc_resp.json()["id"]

    rel_ver = client.put(
        f"/api/datasets/{final_id}/relationship?project_id={pid}",
        json={
            "relationship_type": "version",
            "source_dataset_id": ia1_id,
            "project_id": pid,
        },
    )
    assert rel_ver.status_code == 200, rel_ver.text

    rel_der = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid}",
        json={
            "relationship_type": "derived",
            "source_dataset_id": final_id,
            "script_id": script_id,
            "project_id": pid,
        },
    )
    assert rel_der.status_code == 200, rel_der.text

    # Evolve script to revision 2 so locked revision 1 provenance on `derived_id` is actively tested
    code_rev2 = "def transform(df):\n    return df[(df['ARM'] == 'SYN-ARM-EXP') & (df['AGE'] >= 40)]\n"
    sc_upd = client.put(
        f"/api/scripts/{script_id}?project_id={pid}",
        json={"code": code_rev2},
    )
    assert sc_upd.status_code == 200, sc_upd.text
    assert sc_upd.json()["current_revision_number"] == 2

    # Before PATCHing patient_id_column to USUBJID, default SUBJID has a duplicate ("0001") -> diff returns 422
    diff_before_pk_fix = client.get(f"/api/datasets/{final_id}/diff?project_id={pid}")
    assert diff_before_pk_fix.status_code == 422
    assert diff_before_pk_fix.json()["code"] == "DUPLICATE_PRIMARY_KEY_VALUES"

    # Now PATCH catalog metadata across IA1, Final, and Derived datasets
    p_ia1 = client.patch(
        f"/api/datasets/{ia1_id}?project_id={pid}",
        json={
            "version_name": "IA2-Cut",
            "crf_version": "CRF v1.1",
            "patient_id_column": "USUBJID",
            "description": "SYN-SECRET-DESC-IA2",
        },
    )
    assert p_ia1.status_code == 200, p_ia1.text

    p_final = client.patch(
        f"/api/datasets/{final_id}?project_id={pid}",
        json={
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "crf_version": "CRF v2.1",
            "patient_id_column": "USUBJID",
            "description": "SYN-SECRET-DESC-FINAL",
        },
    )
    assert p_final.status_code == 200, p_final.text

    p_derived = client.patch(
        f"/api/datasets/{derived_id}?project_id={pid}",
        json={
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "crf_version": "CRF v2.1",
            "patient_id_column": "USUBJID",
        },
    )
    assert p_derived.status_code == 200, p_derived.text

    # 1. Verify Study > Lock Version > Dataset tree grouping
    tree = client.get(f"/api/projects/{pid}/tree").json()
    assert [s["name"] for s in tree["studies"]] == ["SYNTH-NSCLC-301"]
    ver_groups = {v["name"]: [d["id"] for d in v["datasets"]] for v in tree["studies"][0]["versions"]}
    assert ver_groups["IA2-Cut"] == [ia1_id]
    assert sorted(ver_groups["Final-DBL"]) == sorted([final_id, derived_id])

    # 2. Verify Dataset IDs, RAW 0o444 permissions & disk SHA-256 digests unchanged
    with SessionFactory() as db:
        ia1_f_row = db.query(DatasetFile).filter(DatasetFile.id == ia1_file["id"]).first()
        final_f_row = db.query(DatasetFile).filter(DatasetFile.id == final_file["id"]).first()
        assert ia1_f_row is not None and final_f_row is not None
        ia1_disk = Path(ia1_f_row.file_path)
        final_disk = Path(final_f_row.file_path)

    assert p_ia1.json()["id"] == ia1_id
    assert p_final.json()["id"] == final_id
    assert p_derived.json()["id"] == derived_id
    assert stat.S_IMODE(ia1_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(ia1_disk.parent.stat().st_mode) == 0o555
    assert stat.S_IMODE(final_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(final_disk.parent.stat().st_mode) == 0o555
    assert _sha256_file(ia1_disk) == ia1_sha
    assert _sha256_file(final_disk) == final_sha

    # 3. Verify `#13 / #17` CDISC labels, paginated preview (`offset=50, limit=40`), and download SHA-256
    prev_ia1 = client.get(f"/api/datasets/{ia1_id}/preview?project_id={pid}&offset=50&limit=40")
    assert prev_ia1.status_code == 200, prev_ia1.text
    prev_ia1_body = prev_ia1.json()
    assert prev_ia1_body["total_rows"] == 120
    assert prev_ia1_body["offset"] == 50
    assert prev_ia1_body["limit"] == 40
    assert prev_ia1_body["has_more"] is True
    assert len(prev_ia1_body["rows"]) == 40
    assert prev_ia1_body["rows"][0]["USUBJID"] == "SYN-301-0051"
    assert prev_ia1_body["column_labels"]["USUBJID"] == "Unique Subject Identifier"
    assert prev_ia1_body["column_labels"]["AVAL"] == "Primary Analysis Value"

    vars_final = client.get(f"/api/datasets/{final_id}/variables?project_id={pid}")
    assert vars_final.status_code == 200
    assert vars_final.json()["patient_id_column"] == "USUBJID"
    var_labels_map = {v["column_name"]: v["label"] for v in vars_final.json()["variables"]}
    assert var_labels_map["USUBJID"] == "Unique Subject Identifier"

    dl_ia1 = client.get(f"/api/datasets/{ia1_id}/download?project_id={pid}")
    assert dl_ia1.status_code == 200
    assert _sha256_bytes(dl_ia1.content) == ia1_sha

    dl_final = client.get(f"/api/datasets/{final_id}/download?project_id={pid}")
    assert dl_final.status_code == 200
    assert _sha256_bytes(dl_final.content) == final_sha

    # 4. Verify `#22` lineage edges & `#18` locked script revision (rev 1) + zero-free-text manifest
    lin_resp = client.get(f"/api/projects/{pid}/lineage")
    assert lin_resp.status_code == 200
    edges = lin_resp.json()["edges"]
    ver_edge = next(e for e in edges if e["relationship"] == "version_of")
    der_edge = next(e for e in edges if e["relationship"] == "derived_from")
    assert ver_edge["source_id"] == ia1_id and ver_edge["target_id"] == final_id
    assert der_edge["source_id"] == final_id and der_edge["target_id"] == derived_id
    assert der_edge["script_id"] == script_id
    assert der_edge["script_revision_number"] == 1
    assert der_edge["script_code_sha256"] == code_rev1_sha

    manifest_resp = client.get(f"/api/projects/{pid}/lineage-manifest")
    assert manifest_resp.status_code == 200
    manifest_text = manifest_resp.text
    assert "SYN-SECRET-DESC-IA2" not in manifest_text
    assert "SYN-SECRET-DESC-FINAL" not in manifest_text
    assert "SYNTH-NSCLC-301" not in manifest_text
    manifest_json = json.loads(manifest_text)
    ds_files_by_id = {d["dataset_id"]: d["files"][0] for d in manifest_json["datasets"]}
    assert ds_files_by_id[ia1_id]["file_format"] == "xpt"
    assert ds_files_by_id[ia1_id]["file_sha256"] == ia1_sha
    assert ds_files_by_id[final_id]["file_format"] == "parquet"
    assert ds_files_by_id[final_id]["file_sha256"] == final_sha
    assert ds_files_by_id[derived_id]["file_format"] == "csv"

    # 5. Verify `#5` Lock Version Diff uses newly PATCHed `USUBJID` & updated lock version names
    diff_resp = client.get(f"/api/datasets/{final_id}/diff?project_id={pid}")
    assert diff_resp.status_code == 200, diff_resp.text
    diff_body = diff_resp.json()
    assert diff_body["old_dataset_id"] == ia1_id
    assert diff_body["new_dataset_id"] == final_id
    assert diff_body["old_version_name"] == "IA2-Cut"
    assert diff_body["new_version_name"] == "Final-DBL"
    assert diff_body["key_column"] == "USUBJID"
    assert diff_body["key_column_label"] == "Unique Subject Identifier"
    assert diff_body["added_subjects"] == 2
    assert diff_body["removed_subjects"] == 0
    assert diff_body["modified_subjects"] == 1
    assert diff_body["unchanged_subjects"] == 119
    assert diff_body["added_subject_ids"] == ["SYN-301-0121", "SYN-301-0122"]
    assert diff_body["modified_subject_ids"] == ["SYN-301-0005"]
    assert len(diff_body["cell_changes"]) == 1
    change = diff_body["cell_changes"][0]
    assert change["subject_id"] == "SYN-301-0005"
    assert change["column"] == "AVAL"
    assert change["column_label"] == "Primary Analysis Value"
    assert change["old_value"] == 15.0
    assert change["new_value"] == 999.75

    # POST /diff also agrees and RAW hashes remain unchanged
    post_diff = client.post(f"/api/datasets/{final_id}/diff?project_id={pid}", json={})
    assert post_diff.status_code == 200
    assert post_diff.json()["key_column"] == "USUBJID"
    assert _sha256_file(ia1_disk) == ia1_sha
    assert _sha256_file(final_disk) == final_sha


def test_f21_6_patch_rejects_anomalous_raw_permissions_and_never_commits_on_raw_verify_failure(
    f21_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    [F21-6 Review Regressions P1 + P2]
    1. Pre-commit defensive RAW permission guard: if a RAW dataset's physical file (`0o444`) or
       directory (`0o555`) has anomalous/writable permissions (e.g. `0o644` file, `0o755` dir, or
       both), `PATCH /api/datasets/{id}` rejects fail-closed (`HTTP 409 RAW_READONLY_INTEGRITY_VIOLATION`)
       with zero host-path leakage and zero SQLite catalog mutation.
    2. Pre-commit RAW verification atomicity: if `WorkspaceGuard.verify_raw_files_unchanged` fails
       (whether raising `ReadOnlyDatasetViolationError` or an injected `RuntimeError`), SQLite is
       rolled back BEFORE commit so catalog metadata is NEVER persisted on verification failure.
    """
    from app.harness.workspace_guard import ReadOnlyDatasetViolationError, WorkspaceGuard

    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    upload_dir: Path = f21_env["upload_dir"]

    proj = _create_project(client, "SYN-F21-RAW-MODE-GUARD")
    pid = proj["id"]

    raw_bytes = b"SUBJID,USUBJID,AVAL\n0001,SYN-RAW-0001,42.5\n"
    expected_sha = _sha256_bytes(raw_bytes)
    ds, uploaded = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_RAW_MODE_GUARD",
        filename="SYNTH_RAW_MODE_GUARD.csv",
        payload_bytes=raw_bytes,
        study_name="SYNTH-GUARD-301",
        version_name="IA1-Cut",
        description="SYN baseline locked description",
    )
    ds_id = ds["id"]

    with SessionFactory() as db:
        file_row = db.query(DatasetFile).filter(DatasetFile.id == uploaded["id"]).one()
        file_path = Path(file_row.file_path)
        folder_path = file_path.parent

    assert stat.S_IMODE(file_path.stat().st_mode) == 0o444
    assert stat.S_IMODE(folder_path.stat().st_mode) == 0o555

    # Case 1a: Both directory (`0o755`) and file (`0o644`) writable -> fail-closed 409, zero commit
    os.chmod(folder_path, 0o755)
    os.chmod(file_path, 0o644)
    r_both = client.patch(
        f"/api/datasets/{ds_id}?project_id={pid}",
        json={"description": "SYN unlocked both probe", "version_name": "TAMPER-CUT"},
    )
    assert r_both.status_code == 409, r_both.text
    assert r_both.json()["code"] == "RAW_READONLY_INTEGRITY_VIOLATION"
    assert str(upload_dir) not in r_both.text

    # Case 1b: Directory locked (`0o555`) while file alone is writable (`0o644`) -> fail-closed 409
    os.chmod(folder_path, 0o555)
    r_file_only = client.patch(
        f"/api/datasets/{ds_id}?project_id={pid}",
        json={"description": "SYN unlocked file probe"},
    )
    assert r_file_only.status_code == 409, r_file_only.text
    assert r_file_only.json()["code"] == "RAW_READONLY_INTEGRITY_VIOLATION"

    # Case 1c: File locked (`0o444`) while directory alone is writable (`0o755`) -> fail-closed 409
    os.chmod(folder_path, 0o755)
    os.chmod(file_path, 0o444)
    r_dir_only = client.patch(
        f"/api/datasets/{ds_id}?project_id={pid}",
        json={"description": "SYN unlocked dir probe"},
    )
    assert r_dir_only.status_code == 409, r_dir_only.text
    assert r_dir_only.json()["code"] == "RAW_READONLY_INTEGRITY_VIOLATION"

    with SessionFactory() as db:
        stored_after_mode_rejects = db.query(Dataset).filter(Dataset.id == ds_id).one()
        assert stored_after_mode_rejects.description == "SYN baseline locked description"
        assert stored_after_mode_rejects.version_name == "IA1-Cut"

    # Restore strict `0o555` dir & `0o444` file -> verify normal PATCH works again
    os.chmod(file_path, 0o444)
    os.chmod(folder_path, 0o555)

    # Case 2a: `verify_raw_files_unchanged` raises `ReadOnlyDatasetViolationError` pre-commit -> 409 & zero commit
    def _fail_verify_violation(_self, _snapshot):
        raise ReadOnlyDatasetViolationError(
            "SYN injected RAW drift during pre-commit verification",
            dataset_id=ds_id,
        )

    with monkeypatch.context() as mp:
        mp.setattr(WorkspaceGuard, "verify_raw_files_unchanged", _fail_verify_violation)
        r_verify_409 = client.patch(
            f"/api/datasets/{ds_id}?project_id={pid}",
            json={"description": "SYN should rollback on violation", "version_name": "DRIFT-CUT"},
        )
        assert r_verify_409.status_code == 409, r_verify_409.text
        assert r_verify_409.json()["code"] == "RAW_READONLY_INTEGRITY_VIOLATION"

    with SessionFactory() as db:
        stored_after_violation = db.query(Dataset).filter(Dataset.id == ds_id).one()
        assert stored_after_violation.description == "SYN baseline locked description"
        assert stored_after_violation.version_name == "IA1-Cut"

    # Case 2b: `verify_raw_files_unchanged` raises unexpected `RuntimeError` -> rolls back BEFORE commit
    def _fail_verify_runtime(_self, _snapshot):
        raise RuntimeError("SYN injected post-flush pre-commit RAW verification failure")

    with monkeypatch.context() as mp:
        mp.setattr(WorkspaceGuard, "verify_raw_files_unchanged", _fail_verify_runtime)
        with pytest.raises(RuntimeError, match="SYN injected"):
            client.patch(
                f"/api/datasets/{ds_id}?project_id={pid}",
                json={"description": "SYN post-commit metadata must never persist"},
            )

    with SessionFactory() as db:
        stored_after_runtime_err = db.query(Dataset).filter(Dataset.id == ds_id).one()
        assert stored_after_runtime_err.description == "SYN baseline locked description"
        assert stored_after_runtime_err.version_name == "IA1-Cut"

    # Case 2c: Healthy RAW permissions + passing verify commits normally while keeping 0o444/0o555 & SHA-256
    r_ok = client.patch(
        f"/api/datasets/{ds_id}?project_id={pid}",
        json={"description": "SYN verified safe update", "version_name": "IA2-Cut"},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["description"] == "SYN verified safe update"
    assert r_ok.json()["version_name"] == "IA2-Cut"
    assert stat.S_IMODE(file_path.stat().st_mode) == 0o444
    assert stat.S_IMODE(folder_path.stat().st_mode) == 0o555
    assert _sha256_file(file_path) == expected_sha


def test_f21_7_upload_files_precommit_pk_validation_and_server_cleanup_compensation(
    f21_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    [F21-2 Review Regressions Round 1 P2 #4 + Round 2 P1 Ownership Protection]
    1. Pre-existing EMPTY dataset (`file_count == 0`, created without `ephemeral_upload_shell=True`,
       carrying catalog metadata & `VERSION_OF` lineage) MUST NEVER be deleted when a subsequent
       `POST /api/datasets/{id}/files?patient_id_column=NON_EXISTENT_PK` fails `422` (even if a
       forged or cross-dataset `X-ICDE-Upload-Cleanup-Token` is sent, or if compensation `DELETE`
       with `X-ICDE-Upload-Cleanup-Token` targets it -> `409 EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED`).
    2. Pre-existing POPULATED dataset (`file_count == 1`, `RAW 0o444` file + codebook labels +
       catalog metadata) MUST preserve 100% of its existing file bytes, `0o444`/`0o555` modes,
       variable labels, and metadata when an incremental upload fails `422`.
    3. Explicit temporary shell created by the current upload flow (`ephemeral_upload_shell=True`
       returning `upload_cleanup_token`) IS atomically rolled back and purged via `DeletionCoordinator`
       when presenting its matching `X-ICDE-Upload-Cleanup-Token`, supports recoverable retry cleanup
       if `DeletionCoordinator` transiently fails, and revokes `upload_cleanup_token` immediately
       upon a `200` upload commit so committed datasets cannot be deleted via token replay.
    """
    from app.models.dataset_variable import DatasetVariable
    from app.services.deletion_coordinator import DeletionCoordinator, DeletionError

    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    upload_dir: Path = f21_env["upload_dir"]

    proj = _create_project(client, "SYN-F21-OWNED-SHELL-GUARD")
    pid = proj["id"]
    csv_payload = b"SUBJID,USUBJID,AVAL\n0001,SYN-UP-0001,10.5\n0002,SYN-UP-0002,14.0\n"
    base_csv = b"SUBJID,USUBJID,AGE\n0001,SYN-BASE-0001,59\n"
    base_sha = _sha256_bytes(base_csv)

    # 0. Seed a pre-existing POPULATED parent dataset + a pre-existing EMPTY version dataset
    populated_ds, populated_file = _create_and_upload_dataset(
        client,
        project_id=pid,
        name="SYNTH_PREEXISTING_POPULATED",
        filename="SYNTH_BASE.csv",
        payload_bytes=base_csv,
        study_name="SYNTH-NSCLC-301",
        version_name="IA1-Cut",
        crf_version="CRF v1.0",
        patient_id_column="SUBJID",
        description="SYN pre-existing populated baseline",
    )
    populated_id = populated_ds["id"]
    assert populated_ds.get("upload_cleanup_token") is None

    # Seed an explicit clinical codebook variable label on `populated_ds` to verify full preservation
    seed_var_resp = client.patch(
        f"/api/datasets/{populated_id}/variables?project_id={pid}",
        json={
            "variables": [
                {
                    "column_name": "SUBJID",
                    "label": "SYN Subject Key",
                    "effective_data_type": "identifier",
                    "clinical_role": "primary_key",
                },
            ]
        },
    )
    assert seed_var_resp.status_code == 200, seed_var_resp.text

    preexisting_empty_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_PREEXISTING_EMPTY_PLANNED",
            "project_id": pid,
            "parent_dataset_id": populated_id,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA2-Cut",
            "crf_version": "CRF v2.0",
            "description": "SYN pre-existing empty planned lock shell",
        },
    )
    assert preexisting_empty_resp.status_code == 201, preexisting_empty_resp.text
    preexisting_empty = preexisting_empty_resp.json()
    preexisting_empty_id = preexisting_empty["id"]
    assert preexisting_empty.get("upload_cleanup_token") is None
    preexisting_empty_folder = upload_dir / preexisting_empty_id
    assert stat.S_IMODE(preexisting_empty_folder.stat().st_mode) == 0o555

    # Also create an unrelated ephemeral shell in the same project to test cross-dataset token misuse
    other_ephemeral = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_OTHER_FLOW_TEMP",
            "project_id": pid,
            "ephemeral_upload_shell": True,
        },
    ).json()
    other_token = other_ephemeral["upload_cleanup_token"]
    assert isinstance(other_token, str) and "." in other_token

    # 1A. Invalid PK upload to PRE-EXISTING EMPTY dataset (no token, forged token, and cross-dataset token)
    for hdrs in (
        {},
        {"X-ICDE-Upload-Cleanup-Token": "forged.invalidtoken"},
        {"X-ICDE-Upload-Cleanup-Token": other_token},
    ):
        bad_existing_empty = client.post(
            f"/api/datasets/{preexisting_empty_id}/files?project_id={pid}&patient_id_column=NON_EXISTENT_PK",
            headers=hdrs,
            files=[("files", ("SYNTH_ATTEMPT.csv", csv_payload, "text/csv"))],
        )
        assert bad_existing_empty.status_code == 422, bad_existing_empty.text
        assert bad_existing_empty.json()["code"] == "PATIENT_ID_COLUMN_NOT_FOUND"
        assert bad_existing_empty.json()["dataset_cleaned_up"] is False
        assert "cleanup_error" not in bad_existing_empty.json()

    # Compensation DELETE with forged or cross-dataset token MUST reject 409 and preserve pre-existing empty dataset
    refused_comp_del = client.delete(
        f"/api/datasets/{preexisting_empty_id}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": other_token},
    )
    assert refused_comp_del.status_code == 409, refused_comp_del.text
    assert refused_comp_del.json()["code"] == "EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED"

    # Verify pre-existing empty dataset, catalog metadata, lineage edge, and 0o555 folder are 100% preserved!
    still_there = client.get(f"/api/datasets/{preexisting_empty_id}?project_id={pid}")
    assert still_there.status_code == 200, still_there.text
    still_body = still_there.json()
    assert still_body["name"] == "SYNTH_PREEXISTING_EMPTY_PLANNED"
    assert still_body["study_name"] == "SYNTH-NSCLC-301"
    assert still_body["version_name"] == "IA2-Cut"
    assert still_body["crf_version"] == "CRF v2.0"
    assert still_body["description"] == "SYN pre-existing empty planned lock shell"
    assert still_body["parent_dataset_id"] == populated_id
    assert still_body["file_count"] == 0
    assert preexisting_empty_folder.is_dir()
    assert list(preexisting_empty_folder.iterdir()) == []
    assert stat.S_IMODE(preexisting_empty_folder.stat().st_mode) == 0o555

    lineage_check = client.get(f"/api/datasets/{preexisting_empty_id}/lineage?project_id={pid}")
    assert lineage_check.status_code == 200
    assert any(a["id"] == populated_id for a in lineage_check.json()["ancestors"])

    # Clean up `other_ephemeral` with its own legitimate token -> succeeds 204
    clean_other = client.delete(
        f"/api/datasets/{other_ephemeral['id']}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": other_token},
    )
    assert clean_other.status_code == 204

    # 1B. Invalid PK incremental upload to PRE-EXISTING POPULATED dataset -> preserves existing file, labels & metadata
    bad_populated_up = client.post(
        f"/api/datasets/{populated_id}/files?project_id={pid}&patient_id_column=NON_EXISTENT_PK",
        files=[("files", ("SYNTH_EXTRA.csv", csv_payload, "text/csv"))],
    )
    assert bad_populated_up.status_code == 422, bad_populated_up.text
    assert bad_populated_up.json()["dataset_cleaned_up"] is False

    pop_after = client.get(f"/api/datasets/{populated_id}?project_id={pid}").json()
    assert pop_after["file_count"] == 1
    assert pop_after["patient_id_column"] == "SUBJID"
    assert pop_after["description"] == "SYN pre-existing populated baseline"
    with SessionFactory() as db:
        pop_files = db.query(DatasetFile).filter(DatasetFile.dataset_id == populated_id).all()
        assert len(pop_files) == 1
        pop_disk = Path(pop_files[0].file_path)
        var_labels = {
            v.column_name: v.label
            for v in db.query(DatasetVariable).filter(DatasetVariable.dataset_id == populated_id).all()
        }
    assert var_labels == {"SUBJID": "SYN Subject Key"}
    assert stat.S_IMODE(pop_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(pop_disk.parent.stat().st_mode) == 0o555
    assert _sha256_file(pop_disk) == base_sha

    # 2. Owned temporary shell (`ephemeral_upload_shell=True` + matching `X-ICDE-Upload-Cleanup-Token`)
    #    IS atomically purged on 422 while leaving `preexisting_empty_id` completely untouched!
    shell_1 = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_OWNED_BAD_PK_UPLOAD",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA2-Cut",
            "ephemeral_upload_shell": True,
        },
    )
    assert shell_1.status_code == 201, shell_1.text
    shell_1_id = shell_1.json()["id"]
    shell_1_token = shell_1.json()["upload_cleanup_token"]
    assert isinstance(shell_1_token, str) and "." in shell_1_token

    bad_up = client.post(
        f"/api/datasets/{shell_1_id}/files?project_id={pid}&patient_id_column=NON_EXISTENT_PK",
        headers={"X-ICDE-Upload-Cleanup-Token": shell_1_token},
        files=[("files", ("SYNTH_BAD_PK.csv", csv_payload, "text/csv"))],
    )
    assert bad_up.status_code == 422, bad_up.text
    bad_body = bad_up.json()
    assert bad_body["code"] == "PATIENT_ID_COLUMN_NOT_FOUND"
    assert bad_body["dataset_cleaned_up"] is True
    assert client.get(f"/api/datasets/{shell_1_id}?project_id={pid}").status_code == 404
    assert not (upload_dir / shell_1_id).exists()
    # Sibling pre-existing empty dataset in the exact same Study > Lock Version is untouched!
    assert client.get(f"/api/datasets/{preexisting_empty_id}?project_id={pid}").status_code == 200

    # 3. Fault injection: `DeletionCoordinator.delete_dataset` fails during owned shell 422 cleanup,
    #    then recovers cleanly via token-authenticated compensation DELETE!
    shell_2 = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_CLEANUP_FAIL_SHELL",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA2-Cut",
            "ephemeral_upload_shell": True,
        },
    )
    assert shell_2.status_code == 201
    shell_2_id = shell_2.json()["id"]
    shell_2_token = shell_2.json()["upload_cleanup_token"]

    def _fail_shell_delete(_self, _dataset):
        raise DeletionError(
            status_code=409,
            code="SYN_SIMULATED_CLEANUP_CONFLICT",
            detail="SYN_SIMULATED_CLEANUP_CONFLICT: Simulated transient lock during shell cleanup",
        )

    with monkeypatch.context() as mp:
        mp.setattr(DeletionCoordinator, "delete_dataset", _fail_shell_delete)
        bad_up_2 = client.post(
            f"/api/datasets/{shell_2_id}/files?project_id={pid}&patient_id_column=NON_EXISTENT_PK",
            headers={"X-ICDE-Upload-Cleanup-Token": shell_2_token},
            files=[("files", ("SYNTH_BAD_PK_2.csv", csv_payload, "text/csv"))],
        )
        assert bad_up_2.status_code == 422, bad_up_2.text
        bad_body_2 = bad_up_2.json()
        assert bad_body_2["code"] == "PATIENT_ID_COLUMN_NOT_FOUND"
        assert bad_body_2["dataset_cleaned_up"] is False
        assert bad_body_2["cleanup_error_code"] == "SYN_SIMULATED_CLEANUP_CONFLICT"

    with SessionFactory() as db:
        file_count = db.query(DatasetFile).filter(DatasetFile.dataset_id == shell_2_id).count()
        assert file_count == 0
    assert list((upload_dir / shell_2_id).iterdir()) == []

    retry_del = client.delete(
        f"/api/datasets/{shell_2_id}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": shell_2_token},
    )
    assert retry_del.status_code == 204
    assert client.get(f"/api/datasets/{shell_2_id}?project_id={pid}").status_code == 404

    # 4. Valid upload to BOTH the preserved pre-existing empty dataset AND a new owned shell succeeds,
    #    and committed upload revokes `upload_cleanup_token` against replay!
    ok_existing_empty_up = client.post(
        f"/api/datasets/{preexisting_empty_id}/files?project_id={pid}&patient_id_column=USUBJID",
        files=[("files", ("SYNTH_PLANNED_FILLED.csv", csv_payload, "text/csv"))],
    )
    assert ok_existing_empty_up.status_code == 200, ok_existing_empty_up.text
    filled_existing = client.get(f"/api/datasets/{preexisting_empty_id}?project_id={pid}").json()
    assert filled_existing["file_count"] == 1
    assert filled_existing["patient_id_column"] == "USUBJID"
    assert filled_existing["description"] == "SYN pre-existing empty planned lock shell"

    shell_3 = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_VALID_PK_UPLOAD",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "ephemeral_upload_shell": True,
        },
    )
    assert shell_3.status_code == 201
    shell_3_id = shell_3.json()["id"]
    shell_3_token = shell_3.json()["upload_cleanup_token"]

    ok_up = client.post(
        f"/api/datasets/{shell_3_id}/files?project_id={pid}&patient_id_column=USUBJID",
        headers={"X-ICDE-Upload-Cleanup-Token": shell_3_token},
        files=[("files", ("SYNTH_VALID_PK.csv", csv_payload, "text/csv"))],
    )
    assert ok_up.status_code == 200, ok_up.text

    # Replaying `shell_3_token` on compensation DELETE after `ok_up` committed MUST fail closed 409!
    replay_after_commit = client.delete(
        f"/api/datasets/{shell_3_id}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": shell_3_token},
    )
    assert replay_after_commit.status_code == 409
    assert replay_after_commit.json()["code"] == "EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED"

    fetched_ok = client.get(f"/api/datasets/{shell_3_id}?project_id={pid}").json()
    assert fetched_ok["patient_id_column"] == "USUBJID"
    assert fetched_ok["file_count"] == 1
    with SessionFactory() as db:
        ok_f = db.query(DatasetFile).filter(DatasetFile.dataset_id == shell_3_id).one()
        ok_disk = Path(ok_f.file_path)
    assert stat.S_IMODE(ok_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(ok_disk.parent.stat().st_mode) == 0o555
    assert _sha256_file(ok_disk) == _sha256_bytes(csv_payload)


@pytest.mark.asyncio
async def test_f21_8_concurrent_commit_and_compensation_cleanup_atomic_preservation_and_rollback_contract(
    f21_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """
    F21-2 Round 3:
    1. Cleanup-eligibility verification and `DeletionCoordinator.delete_dataset` share the same
       per-dataset atomic guard as dataset commit endpoints (`upload_files`, `PATCH /api/datasets/{id}`,
       `PUT /relationship`, etc.), so a dataset completing commit concurrently with compensation
       cleanup is NEVER deleted (compensation receives `HTTP 409 EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED`
       and `RAW 0o444` files + metadata remain 100% intact).
    2. Normal concurrent request pairs across multiple shells preserve strict mutual consistency:
       either upload commits (`200` + delete `409` with full data preserved) or delete cleans the
       uncommitted shell prior to Step D (`204` + upload `404` with zero orphan disk residue),
       and idle per-dataset lock refcounts return to `0`.
    3. Commit/rollback & `DeletionCoordinator` contract preservation:
       - If `db.commit()` fails during `upload_files`, promoted files & DB rows roll back cleanly
         without revoking `upload_cleanup_token`, so compensation `DELETE` remains retryable (`204`).
       - If `DeletionCoordinator.delete_dataset` fails and rolls back (e.g. `DeletionError`),
         `upload_cleanup_token` is NOT revoked, so retry compensation `DELETE` succeeds (`204`).
    """
    import asyncio
    import threading
    import httpx
    from app.services.dataset_concurrency import active_dataset_lock_count
    from app.services.deletion_coordinator import DeletionCoordinator, DeletionError
    from app.services.file_parser import FileParser

    app = f21_env["app"]
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    upload_dir: Path = f21_env["upload_dir"]

    proj = client.post(
        "/api/projects",
        json={
            "name": "SYN-F21-CONCURRENCY-ATOMIC-PROJ",
            "description": "[SYNTHETIC] Atomic concurrency & rollback contract suite",
        },
    ).json()
    pid = proj["id"]

    csv_payload = (
        b"SUBJID,USUBJID,AGE,ARMCD\n"
        b"001,SYN-CONC-001,55,SYN_EXP\n"
        b"002,SYN-CONC-002,62,SYN_CTRL\n"
    )
    expected_sha = _sha256_bytes(csv_payload)

    # 1. Deterministic concurrent interleaving: `upload_files` is actively inside Step D committing
    #    when compensation `DELETE` arrives; shared per-dataset guard serializes `DELETE` after
    #    `upload_files` commits, returning `409` and preserving 100% of committed data & `0o444` RAW lock.
    shell_det = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_CONCURRENT_COMMIT_PRESERVED",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA1-Cut",
            "crf_version": "CRF v1.0",
            "ephemeral_upload_shell": True,
        },
    )
    assert shell_det.status_code == 201, shell_det.text
    det_id = shell_det.json()["id"]
    det_token = shell_det.json()["upload_cleanup_token"]

    entered_step_d = asyncio.Event()
    allow_commit_continue = threading.Event()
    orig_parse = FileParser.parse_file_with_labels

    def _coordinated_parse(file_path: Path):
        if str(det_id) in str(file_path):
            entered_step_d.set()
            allow_commit_continue.wait(timeout=3.0)
        return orig_parse(file_path)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        with monkeypatch.context() as mp:
            mp.setattr(FileParser, "parse_file_with_labels", staticmethod(_coordinated_parse))

            async def _run_commit_upload():
                return await async_client.post(
                    f"/api/datasets/{det_id}/files",
                    params={"project_id": pid, "patient_id_column": "USUBJID"},
                    headers={"X-ICDE-Upload-Cleanup-Token": det_token},
                    files=[("files", ("SYNTH_CONC_ADSL.csv", csv_payload, "text/csv"))],
                )

            async def _run_concurrent_compensation_delete():
                await asyncio.wait_for(entered_step_d.wait(), timeout=3.0)
                # Issue compensation DELETE while upload_files holds the shared per-dataset lock
                delete_task = asyncio.create_task(
                    async_client.delete(
                        f"/api/datasets/{det_id}",
                        params={"project_id": pid},
                        headers={"X-ICDE-Upload-Cleanup-Token": det_token},
                    )
                )
                await asyncio.sleep(0.03)
                allow_commit_continue.set()
                return await delete_task

            up_resp, del_resp = await asyncio.gather(
                _run_commit_upload(),
                _run_concurrent_compensation_delete(),
            )

        assert up_resp.status_code == 200, up_resp.text
        assert del_resp.status_code == 409, del_resp.text
        assert del_resp.json()["code"] == "EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED"

        preserved_ds = (
            await async_client.get(f"/api/datasets/{det_id}", params={"project_id": pid})
        )
        assert preserved_ds.status_code == 200, preserved_ds.text
        preserved_body = preserved_ds.json()
        assert preserved_body["file_count"] == 1
        assert preserved_body["patient_id_column"] == "USUBJID"
        assert preserved_body["study_name"] == "SYNTH-NSCLC-301"
        assert preserved_body["version_name"] == "IA1-Cut"

        with SessionFactory() as db:
            det_file = db.query(DatasetFile).filter(DatasetFile.dataset_id == det_id).one()
            det_disk = Path(det_file.file_path)
        assert det_disk.exists()
        assert stat.S_IMODE(det_disk.stat().st_mode) == 0o444
        assert stat.S_IMODE(det_disk.parent.stat().st_mode) == 0o555
        assert _sha256_file(det_disk) == expected_sha

        # 2. Unscripted concurrent upload vs compensation DELETE pairs across multiple shells:
        #    never allows (upload=200, delete=204) data loss or orphan filesystem directories.
        for idx in range(6):
            sh_resp = await async_client.post(
                "/api/datasets",
                json={
                    "name": f"SYNTH_BURST_SHELL_{idx}",
                    "project_id": pid,
                    "study_name": "SYNTH-NSCLC-301",
                    "version_name": "IA2-Cut",
                    "ephemeral_upload_shell": True,
                },
            )
            assert sh_resp.status_code == 201
            sh_id = sh_resp.json()["id"]
            sh_tok = sh_resp.json()["upload_cleanup_token"]

            u_res, d_res = await asyncio.gather(
                async_client.post(
                    f"/api/datasets/{sh_id}/files",
                    params={"project_id": pid, "patient_id_column": "USUBJID"},
                    headers={"X-ICDE-Upload-Cleanup-Token": sh_tok},
                    files=[("files", (f"SYNTH_BURST_{idx}.csv", csv_payload, "text/csv"))],
                ),
                async_client.delete(
                    f"/api/datasets/{sh_id}",
                    params={"project_id": pid},
                    headers={"X-ICDE-Upload-Cleanup-Token": sh_tok},
                ),
            )

            if u_res.status_code == 200:
                assert d_res.status_code == 409, (u_res.status_code, d_res.status_code, d_res.text)
                check = await async_client.get(f"/api/datasets/{sh_id}", params={"project_id": pid})
                assert check.status_code == 200
                assert check.json()["file_count"] == 1
                with SessionFactory() as db:
                    bf = db.query(DatasetFile).filter(DatasetFile.dataset_id == sh_id).one()
                    bp = Path(bf.file_path)
                assert bp.exists() and _sha256_file(bp) == expected_sha
                assert stat.S_IMODE(bp.stat().st_mode) == 0o444
            else:
                assert d_res.status_code == 204, (u_res.status_code, d_res.status_code, u_res.text)
                assert u_res.status_code == 404, u_res.text
                check = await async_client.get(f"/api/datasets/{sh_id}", params={"project_id": pid})
                assert check.status_code == 404
                assert not (upload_dir / sh_id).exists()

    # 3. Rollback contract A: simulated `db.commit()` failure in `upload_files` rolls back promoted
    #    files & DB rows WITHOUT revoking `upload_cleanup_token`, keeping compensation DELETE retryable.
    shell_rb = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_ROLLBACK_CONTRACT_SHELL",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "ephemeral_upload_shell": True,
        },
    )
    assert shell_rb.status_code == 201
    rb_id = shell_rb.json()["id"]
    rb_tok = shell_rb.json()["upload_cleanup_token"]

    def _faulty_get_db():
        db = SessionFactory()
        real_commit = db.commit

        def _fail_commit():
            raise RuntimeError("SYN simulated SQLite commit failure during upload_files")

        db.commit = _fail_commit  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.commit = real_commit  # type: ignore[method-assign]
            db.close()

    orig_override = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = _faulty_get_db
    try:
        with TestClient(app, raise_server_exceptions=False) as err_client:
            failed_up = err_client.post(
                f"/api/datasets/{rb_id}/files?project_id={pid}&patient_id_column=USUBJID",
                headers={"X-ICDE-Upload-Cleanup-Token": rb_tok},
                files=[("files", ("SYNTH_RB.csv", csv_payload, "text/csv"))],
            )
            assert failed_up.status_code == 500
    finally:
        app.dependency_overrides[get_db] = orig_override

    with SessionFactory() as db:
        assert db.query(DatasetFile).filter(DatasetFile.dataset_id == rb_id).count() == 0
    assert list((upload_dir / rb_id).iterdir()) == []
    assert stat.S_IMODE((upload_dir / rb_id).stat().st_mode) == 0o555

    # Rollback contract B: simulated `DeletionError` during compensation DELETE also preserves token
    def _transient_del_err(_self, _ds):
        raise DeletionError(
            status_code=503,
            code="SYN_TRANSIENT_DELETE_ROLLBACK",
            detail="SYN_TRANSIENT_DELETE_ROLLBACK: Simulated transient DeletionCoordinator rollback",
        )

    with monkeypatch.context() as mp:
        mp.setattr(DeletionCoordinator, "delete_dataset", _transient_del_err)
        failed_comp_del = client.delete(
            f"/api/datasets/{rb_id}?project_id={pid}",
            headers={"X-ICDE-Upload-Cleanup-Token": rb_tok},
        )
        assert failed_comp_del.status_code == 503
        assert failed_comp_del.json()["code"] == "SYN_TRANSIENT_DELETE_ROLLBACK"

    # Retry compensation DELETE with the exact same `rb_tok` succeeds (`204`) cleanly!
    recovered_comp_del = client.delete(
        f"/api/datasets/{rb_id}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": rb_tok},
    )
    assert recovered_comp_del.status_code == 204, recovered_comp_del.text
    assert client.get(f"/api/datasets/{rb_id}?project_id={pid}").status_code == 404
    assert not (upload_dir / rb_id).exists()
    assert not (upload_dir / ".staging").exists()
    assert not (upload_dir / ".deleting").exists()
    assert active_dataset_lock_count() == 0


def test_f21_9_upload_storage_integrity_precommit_recoverable_vs_postcommit_read_failure_preservation(
    f21_env: Dict[str, Any],
):
    """
    F21-2 Round 4 (Storage Integrity across Pre-Commit vs Post-Commit Read/Response Boundary):
    1. Pre-commit failure (prior to `db.commit()` completion): promoted staging files & DB mutations
       roll back cleanly without leaving orphan disk files, `0o555` directory lock is restored, and
       the dataset shell remains recoverable for retry upload or token-authenticated compensation cleanup.
    2. Post-commit read/response failure (`db.commit()` succeeded, then `db.refresh` raises an error):
       - Committed physical files on disk are NEVER unlinked by pre-commit rollback (`SHA-256` intact);
       - SQLite `Dataset`, `DatasetFile`, and `#17` `DatasetVariable` rows remain committed and consistent
         with `project_id` ownership;
       - `RAW` file (`0o444`) and directory (`0o555`) read-only permissions are intact even when the
         request session failed during post-commit `db.refresh`;
       - Ephemeral upload-shell deletion eligibility remains permanently revoked (`DELETE` with
         `X-ICDE-Upload-Cleanup-Token` fails closed `HTTP 409 EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED`);
       - Subsequent `GET /api/datasets/{id}`, `GET /api/projects/{id}/tree`, `/preview`, `/download`,
         and `PATCH /api/datasets/{id}` immediately re-read, preview, download (exact `SHA-256`), and
         update catalog metadata without error.
    3. `create_dataset` post-commit `db.refresh` failure: never deletes the already-committed `0o555`
       dataset directory and permanently revokes any parent shell's ephemeral deletion eligibility.
    """
    from app.models.dataset_variable import DatasetVariable
    from app.services.dataset_concurrency import _EPHEMERAL_UPLOAD_SHELLS

    app = f21_env["app"]
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    upload_dir: Path = f21_env["upload_dir"]

    proj = client.post(
        "/api/projects",
        json={
            "name": "SYN-F21-POSTCOMMIT-STORAGE-INTEGRITY",
            "description": "[SYNTHETIC] Pre-commit rollback vs post-commit read failure preservation",
        },
    ).json()
    pid = proj["id"]

    syn_df = _build_syn_cdisc_df(subject_count=16)
    syn_labels = {
        "STUDYID": "Study Identifier",
        "USUBJID": "Unique Subject Identifier",
        "SUBJID": "Subject Identifier for the Study",
        "AGE": "Age (Years)",
        "ARM": "Description of Planned Arm",
        "AVAL": "Primary Analysis Value",
    }
    parquet_bytes = _generate_syn_parquet_bytes(syn_df, syn_labels, row_group_size=8)
    parquet_sha = _sha256_bytes(parquet_bytes)

    orig_override = app.dependency_overrides[get_db]

    # 1. Pre-commit failure (`db.commit()` raises): rolls back promoted disk files cleanly and
    #    allows immediate recovery by uploading to the preserved shell (or deleting with token).
    pre_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_PRECOMMIT_FAIL_RECOVERABLE",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA1-Cut",
            "crf_version": "CRF v1.0",
            "ephemeral_upload_shell": True,
        },
    )
    assert pre_shell.status_code == 201, pre_shell.text
    pre_id = pre_shell.json()["id"]
    pre_token = pre_shell.json()["upload_cleanup_token"]

    def _precommit_fail_db():
        db = SessionFactory()
        real_commit = db.commit

        def _boom_before_commit():
            raise RuntimeError("SYN simulated pre-commit SQLite commit failure")

        db.commit = _boom_before_commit  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.commit = real_commit  # type: ignore[method-assign]
            db.close()

    app.dependency_overrides[get_db] = _precommit_fail_db
    try:
        with TestClient(app, raise_server_exceptions=False) as err_client:
            pre_fail_resp = err_client.post(
                f"/api/datasets/{pre_id}/files?project_id={pid}&patient_id_column=USUBJID",
                headers={"X-ICDE-Upload-Cleanup-Token": pre_token},
                files=[
                    (
                        "files",
                        ("SYNTH_ADSL_PRE.parquet", parquet_bytes, "application/octet-stream"),
                    )
                ],
            )
            assert pre_fail_resp.status_code == 500
    finally:
        app.dependency_overrides[get_db] = orig_override

    with SessionFactory() as db:
        assert db.query(DatasetFile).filter(DatasetFile.dataset_id == pre_id).count() == 0
    assert list((upload_dir / pre_id).iterdir()) == []
    assert stat.S_IMODE((upload_dir / pre_id).stat().st_mode) == 0o555
    assert pre_id in _EPHEMERAL_UPLOAD_SHELLS

    # Recover cleanly on the same shell once transient pre-commit error clears:
    pre_recover_resp = client.post(
        f"/api/datasets/{pre_id}/files?project_id={pid}&patient_id_column=USUBJID",
        headers={"X-ICDE-Upload-Cleanup-Token": pre_token},
        files=[
            (
                "files",
                ("SYNTH_ADSL_PRE.parquet", parquet_bytes, "application/octet-stream"),
            )
        ],
    )
    assert pre_recover_resp.status_code == 200, pre_recover_resp.text
    assert pre_id not in _EPHEMERAL_UPLOAD_SHELLS

    # 2. Post-commit read/refresh failure (`db.commit()` SUCCEEDS, then `db.refresh` raises!):
    #    Committed file, DB records, project ownership, and `RAW 0o444`/`0o555` modes MUST remain
    #    100% consistent and intact, deletion eligibility MUST stay permanently revoked, and
    #    re-read / preview / download MUST succeed byte-for-byte!
    post_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_POSTCOMMIT_READ_FAIL_PRESERVED",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA2-Cut",
            "crf_version": "CRF v2.0",
            "ephemeral_upload_shell": True,
        },
    )
    assert post_shell.status_code == 201, post_shell.text
    post_id = post_shell.json()["id"]
    post_token = post_shell.json()["upload_cleanup_token"]
    assert post_id in _EPHEMERAL_UPLOAD_SHELLS

    def _postcommit_refresh_fail_db():
        db = SessionFactory()
        real_commit = db.commit
        real_refresh = db.refresh
        state = {"committed": False}

        def _commit_and_mark():
            real_commit()
            state["committed"] = True

        def _fail_refresh_after_commit(instance, *args, **kwargs):
            if state["committed"]:
                raise RuntimeError("SYN simulated post-commit db.refresh read failure")
            return real_refresh(instance, *args, **kwargs)

        db.commit = _commit_and_mark  # type: ignore[method-assign]
        db.refresh = _fail_refresh_after_commit  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.commit = real_commit  # type: ignore[method-assign]
            db.refresh = real_refresh  # type: ignore[method-assign]
            db.close()

    app.dependency_overrides[get_db] = _postcommit_refresh_fail_db
    try:
        with TestClient(app, raise_server_exceptions=False) as err_client:
            post_fail_resp = err_client.post(
                f"/api/datasets/{post_id}/files?project_id={pid}&patient_id_column=USUBJID",
                headers={"X-ICDE-Upload-Cleanup-Token": post_token},
                files=[
                    (
                        "files",
                        ("SYNTH_ADSL_POST.parquet", parquet_bytes, "application/octet-stream"),
                    )
                ],
            )
            assert post_fail_resp.status_code == 500
    finally:
        app.dependency_overrides[get_db] = orig_override

    # 2a. Ephemeral deletion eligibility is PERMANENTLY revoked (never re-enabled after commit)
    assert post_id not in _EPHEMERAL_UPLOAD_SHELLS
    comp_del_after_postcommit_err = client.delete(
        f"/api/datasets/{post_id}?project_id={pid}",
        headers={"X-ICDE-Upload-Cleanup-Token": post_token},
    )
    assert comp_del_after_postcommit_err.status_code == 409, comp_del_after_postcommit_err.text
    assert comp_del_after_postcommit_err.json()["code"] == "EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED"

    # 2b. Physical disk file, `0o444`/`0o555` read-only permissions, and SQLite rows are 100% consistent
    with SessionFactory() as db:
        ds_row = db.query(Dataset).filter(Dataset.id == post_id).one()
        assert ds_row.project_id == pid
        assert ds_row.file_count == 1
        assert ds_row.total_size == len(parquet_bytes)
        assert ds_row.patient_id_column == "USUBJID"
        file_rows = db.query(DatasetFile).filter(DatasetFile.dataset_id == post_id).all()
        assert len(file_rows) == 1
        disk_file = Path(file_rows[0].file_path)
        var_count = db.query(DatasetVariable).filter(DatasetVariable.dataset_id == post_id).count()
        assert var_count == 6

    assert disk_file.exists(), "Committed file MUST NOT be unlinked when post-commit read fails!"
    assert not (upload_dir / ".staging").exists()
    assert stat.S_IMODE(disk_file.stat().st_mode) == 0o444
    assert stat.S_IMODE(disk_file.parent.stat().st_mode) == 0o555
    assert _sha256_file(disk_file) == parquet_sha

    # 2c. Re-read (`GET /api/datasets/{id}` & `/tree`), preview (`/preview`), download (`/download`),
    #     and catalog `PATCH` (`enforce_readonly_modes=True`) all succeed seamlessly!
    reread_resp = client.get(f"/api/datasets/{post_id}?project_id={pid}")
    assert reread_resp.status_code == 200, reread_resp.text
    reread_ds = reread_resp.json()
    assert reread_ds["id"] == post_id
    assert reread_ds["project_id"] == pid
    assert reread_ds["file_count"] == 1
    assert reread_ds["row_count"] == 16
    assert reread_ds["column_count"] == 6
    assert reread_ds["patient_id_column"] == "USUBJID"
    assert reread_ds["column_labels"]["USUBJID"] == "Unique Subject Identifier"
    assert len(reread_ds["files"]) == 1

    tree_resp = client.get(f"/api/projects/{pid}/tree")
    assert tree_resp.status_code == 200
    ia2_ids = [
        d["id"]
        for s in tree_resp.json()["studies"]
        if s["name"] == "SYNTH-NSCLC-301"
        for v in s["versions"]
        if v["name"] == "IA2-Cut"
        for d in v["datasets"]
    ]
    assert post_id in ia2_ids

    preview_resp = client.get(f"/api/datasets/{post_id}/preview?project_id={pid}&offset=0&limit=10")
    assert preview_resp.status_code == 200, preview_resp.text
    preview_body = preview_resp.json()
    assert preview_body["total_rows"] == 16
    assert preview_body["column_labels"]["AVAL"] == "Primary Analysis Value"
    assert len(preview_body["rows"]) == 10

    dl_resp = client.get(f"/api/datasets/{post_id}/download?project_id={pid}")
    assert dl_resp.status_code == 200
    assert _sha256_bytes(dl_resp.content) == parquet_sha

    patch_resp = client.patch(
        f"/api/datasets/{post_id}?project_id={pid}",
        json={"version_name": "Final-DBL", "description": "SYN verified post-commit preserved"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["version_name"] == "Final-DBL"

    # 3. `create_dataset` post-commit `db.refresh` failure: preserves committed `0o555` folder and
    #    revokes parent shell's ephemeral cleanup token.
    parent_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_PARENT_SHELL_FOR_CREATE",
            "project_id": pid,
            "ephemeral_upload_shell": True,
        },
    ).json()
    parent_shell_id = parent_shell["id"]
    assert parent_shell_id in _EPHEMERAL_UPLOAD_SHELLS

    app.dependency_overrides[get_db] = _postcommit_refresh_fail_db
    try:
        with TestClient(app, raise_server_exceptions=False) as err_client:
            create_refresh_err = err_client.post(
                "/api/datasets",
                json={
                    "name": "SYNTH_CHILD_CREATED_REFRESH_FAIL",
                    "project_id": pid,
                    "parent_dataset_id": parent_shell_id,
                },
            )
            assert create_refresh_err.status_code == 500
    finally:
        app.dependency_overrides[get_db] = orig_override

    assert parent_shell_id not in _EPHEMERAL_UPLOAD_SHELLS
    with SessionFactory() as db:
        child_row = (
            db.query(Dataset)
            .filter(Dataset.name == "SYNTH_CHILD_CREATED_REFRESH_FAIL")
            .one()
        )
        child_folder = Path(child_row.folder_path)
    assert child_folder.exists()
    assert stat.S_IMODE(child_folder.stat().st_mode) == 0o555


def test_f21_10_raw_permission_faults_and_sqlite_commit_uncertainty_contracts(
    f21_env: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
):
    """
    F21-2 Round 5 (P1 + P2 Isolated Synthetic Fault-Injection Recovery Contracts):
    1. P1 — Fail-closed pre-commit `RAW 0o444/0o555` verification without swallowing `os.walk`
       (`onerror`), `os.lstat`, or `os.chmod` failures, plus actual post-chmod POSIX mode check:
       - `os.chmod` raising `PermissionError` on a new file uploaded into an EXISTING dataset with
         a pre-existing `0o444` file fails pre-commit (`500 RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED`),
         unlinks ONLY the uncommitted new file, preserves 100% of the pre-existing `0o444` file +
         `0o555` directory + SHA-256, and recovers cleanly once the fault clears.
       - Silent `os.chmod` no-op (file remains `0o644` without raising), `os.lstat` `PermissionError`,
         and `os.walk` `onerror` traversal `PermissionError` are all caught pre-commit, rolling back
         uncommitted files/DB rows while keeping temporary shells recoverable.
    2. P2 — SQLite `db.commit()` outcome verification & uncertainty preservation:
       - When `db.commit()` raises an exception AFTER SQLite actually persisted the transaction,
         independent persistent-state verification (`_verify_persisted_upload_commit_state`) detects
         `"committed"`, preserves the `0o444` file & `0o555` directory, permanently revokes automated
         temporary-shell deletion (`409`), and returns the persisted file metadata (`200`).
       - When `db.commit()` raises an exception AND persistent-state verification cannot prove
         non-commit (`"indeterminate"`), the server NEVER deletes files that may be linked to
         persisted records, revokes automated temporary-shell deletion (`409`), and returns structured
         `500 UPLOAD_COMMIT_OUTCOME_INDETERMINATE` recovery guidance.
    """
    import app.routers.datasets as datasets_router
    from app.services.dataset_concurrency import _EPHEMERAL_UPLOAD_SHELLS

    app = f21_env["app"]
    client: TestClient = f21_env["client"]
    SessionFactory = f21_env["SessionFactory"]
    upload_dir: Path = f21_env["upload_dir"]

    proj = client.post(
        "/api/projects",
        json={
            "name": "SYN-F21-RAW-PERM-AND-COMMIT-UNCERTAINTY",
            "description": "[SYNTHETIC] P1 RAW permission faults & P2 SQLite commit uncertainty",
        },
    ).json()
    pid = proj["id"]

    csv_f1 = b"SUBJID,USUBJID,AGE\n001,SYN-P1-001,49\n002,SYN-P1-002,57\n"
    csv_f2 = b"SUBJID,USUBJID,AGE\n003,SYN-P1-003,63\n"
    sha_f1 = _sha256_bytes(csv_f1)
    sha_f2 = _sha256_bytes(csv_f2)

    # --- P1-A: Upload into dataset that ALREADY has committed file F1; `os.chmod` fails on new file F2 ---
    existing_ds = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_EXISTING_MULTI_FILE_RAW",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA1-Cut",
        },
    ).json()
    existing_ds_id = existing_ds["id"]

    up_f1 = client.post(
        f"/api/datasets/{existing_ds_id}/files?project_id={pid}&patient_id_column=USUBJID",
        files=[("files", ("SYNTH_BASE_F1.csv", csv_f1, "text/csv"))],
    )
    assert up_f1.status_code == 200, up_f1.text
    f1_id = up_f1.json()[0]["id"]
    with SessionFactory() as db:
        f1_row = db.query(DatasetFile).filter(DatasetFile.id == f1_id).one()
        f1_disk = Path(f1_row.file_path)
    assert stat.S_IMODE(f1_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(f1_disk.parent.stat().st_mode) == 0o555

    real_chmod = os.chmod

    def _chmod_fail_on_new_f2(target, mode, *args, **kwargs):
        target_str = os.fspath(target)
        if (
            str(existing_ds_id) in target_str
            and target_str != str(f1_disk)
            and target_str != str(f1_disk.parent)
            and mode == 0o444
        ):
            raise PermissionError("SYN simulated chmod 0o444 failure on new RAW file")
        return real_chmod(target, mode, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "chmod", _chmod_fail_on_new_f2)
        fail_f2 = client.post(
            f"/api/datasets/{existing_ds_id}/files?project_id={pid}",
            files=[("files", ("SYNTH_NEW_F2.csv", csv_f2, "text/csv"))],
        )
        assert fail_f2.status_code == 500, fail_f2.text
        fail_f2_body = fail_f2.json()
        assert fail_f2_body["code"] == "RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED"
        assert fail_f2_body["commit_status"] == "uncommitted"
        assert str(upload_dir) not in json.dumps(fail_f2_body)

    # Pre-existing F1 is 100% preserved (`0o444`, SHA-256 identical, folder `0o555`, 1 file only)!
    assert list(f1_disk.parent.iterdir()) == [f1_disk]
    assert stat.S_IMODE(f1_disk.stat().st_mode) == 0o444
    assert stat.S_IMODE(f1_disk.parent.stat().st_mode) == 0o555
    assert _sha256_file(f1_disk) == sha_f1
    assert client.get(f"/api/datasets/{existing_ds_id}?project_id={pid}").json()["file_count"] == 1

    # Once chmod fault clears, retrying F2 upload recovers cleanly!
    recover_f2 = client.post(
        f"/api/datasets/{existing_ds_id}/files?project_id={pid}",
        files=[("files", ("SYNTH_NEW_F2.csv", csv_f2, "text/csv"))],
    )
    assert recover_f2.status_code == 200, recover_f2.text
    assert client.get(f"/api/datasets/{existing_ds_id}?project_id={pid}").json()["file_count"] == 2

    # --- P1-B: Silent `chmod` no-op, `lstat` failure, and `os.walk` `onerror` traversal failure ---
    perm_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_PERM_FAULT_RECOVERABLE_SHELL",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "IA2-Cut",
            "ephemeral_upload_shell": True,
        },
    ).json()
    perm_shell_id = perm_shell["id"]
    perm_shell_tok = perm_shell["upload_cleanup_token"]

    # 1) Silent `os.chmod` no-op (file stays `0o644` without raising -> post-chmod `lstat` catches!)
    def _silent_noop_file_chmod(target, mode, *args, **kwargs):
        target_str = os.fspath(target)
        if str(perm_shell_id) in target_str and mode == 0o444:
            return None
        return real_chmod(target, mode, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "chmod", _silent_noop_file_chmod)
        noop_resp = client.post(
            f"/api/datasets/{perm_shell_id}/files?project_id={pid}&patient_id_column=USUBJID",
            headers={"X-ICDE-Upload-Cleanup-Token": perm_shell_tok},
            files=[("files", ("SYNTH_NOOP.csv", csv_f1, "text/csv"))],
        )
        assert noop_resp.status_code == 500
        assert noop_resp.json()["code"] == "RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED"

    assert list((upload_dir / perm_shell_id).iterdir()) == []
    assert perm_shell_id in _EPHEMERAL_UPLOAD_SHELLS

    # 2) `os.walk` `onerror` traversal failure is NOT swallowed!
    real_walk = os.walk

    def _walk_with_traversal_fault(top, *args, **kwargs):
        onerror_cb = kwargs.get("onerror")
        if str(perm_shell_id) in os.fspath(top) and onerror_cb is not None:
            onerror_cb(PermissionError("SYN simulated os.walk traversal permission error"))
            return
        yield from real_walk(top, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "walk", _walk_with_traversal_fault)
        walk_resp = client.post(
            f"/api/datasets/{perm_shell_id}/files?project_id={pid}&patient_id_column=USUBJID",
            headers={"X-ICDE-Upload-Cleanup-Token": perm_shell_tok},
            files=[("files", ("SYNTH_WALK_ERR.csv", csv_f1, "text/csv"))],
        )
        assert walk_resp.status_code == 500
        assert walk_resp.json()["code"] == "RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED"

    assert list((upload_dir / perm_shell_id).iterdir()) == []
    assert perm_shell_id in _EPHEMERAL_UPLOAD_SHELLS

    # 3) `os.lstat` failure during RAW permission verification is NOT swallowed!
    real_lstat = os.lstat

    def _lstat_fault_on_shell_file(target, *args, **kwargs):
        target_str = os.fspath(target)
        if str(perm_shell_id) in target_str and target_str.endswith(".csv"):
            raise PermissionError("SYN simulated os.lstat EACCES on promoted RAW file")
        return real_lstat(target, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(os, "lstat", _lstat_fault_on_shell_file)
        lstat_resp = client.post(
            f"/api/datasets/{perm_shell_id}/files?project_id={pid}&patient_id_column=USUBJID",
            headers={"X-ICDE-Upload-Cleanup-Token": perm_shell_tok},
            files=[("files", ("SYNTH_LSTAT_ERR.csv", csv_f1, "text/csv"))],
        )
        assert lstat_resp.status_code == 500
        assert lstat_resp.json()["code"] == "RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED"

    assert list((upload_dir / perm_shell_id).iterdir()) == []
    assert stat.S_IMODE((upload_dir / perm_shell_id).stat().st_mode) == 0o555
    assert perm_shell_id in _EPHEMERAL_UPLOAD_SHELLS

    # Recover cleanly on `perm_shell_id` once faults clear!
    perm_recover = client.post(
        f"/api/datasets/{perm_shell_id}/files?project_id={pid}&patient_id_column=USUBJID",
        headers={"X-ICDE-Upload-Cleanup-Token": perm_shell_tok},
        files=[("files", ("SYNTH_RECOVERED.csv", csv_f1, "text/csv"))],
    )
    assert perm_recover.status_code == 200, perm_recover.text
    assert perm_shell_id not in _EPHEMERAL_UPLOAD_SHELLS

    # --- P2-A: `db.commit()` raises AFTER SQLite actually persisted the transaction ---
    orig_override = app.dependency_overrides[get_db]
    persisted_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_COMMIT_THROW_AFTER_PERSIST",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "ephemeral_upload_shell": True,
        },
    ).json()
    persisted_id = persisted_shell["id"]
    persisted_tok = persisted_shell["upload_cleanup_token"]

    def _commit_persists_then_raises_db():
        db = SessionFactory()
        real_commit = db.commit

        def _persist_then_throw():
            real_commit()
            raise RuntimeError("SYN simulated post-persistence exception inside db.commit()")

        db.commit = _persist_then_throw  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.commit = real_commit  # type: ignore[method-assign]
            db.close()

    app.dependency_overrides[get_db] = _commit_persists_then_raises_db
    try:
        persisted_up = client.post(
            f"/api/datasets/{persisted_id}/files?project_id={pid}&patient_id_column=USUBJID",
            headers={"X-ICDE-Upload-Cleanup-Token": persisted_tok},
            files=[("files", ("SYNTH_PERSISTED_ON_COMMIT_ERR.csv", csv_f2, "text/csv"))],
        )
        assert persisted_up.status_code == 200, persisted_up.text
        assert len(persisted_up.json()) == 1
    finally:
        app.dependency_overrides[get_db] = orig_override

    assert persisted_id not in _EPHEMERAL_UPLOAD_SHELLS
    assert (
        client.delete(
            f"/api/datasets/{persisted_id}?project_id={pid}",
            headers={"X-ICDE-Upload-Cleanup-Token": persisted_tok},
        ).status_code
        == 409
    )
    dl_persisted = client.get(f"/api/datasets/{persisted_id}/download?project_id={pid}")
    assert dl_persisted.status_code == 200
    assert _sha256_bytes(dl_persisted.content) == sha_f2

    # --- P2-B: `db.commit()` raises AND persistent-state verification is indeterminate ---
    indet_shell = client.post(
        "/api/datasets",
        json={
            "name": "SYNTH_COMMIT_INDETERMINATE_PRESERVED",
            "project_id": pid,
            "study_name": "SYNTH-NSCLC-301",
            "version_name": "Final-DBL",
            "ephemeral_upload_shell": True,
        },
    ).json()
    indet_id = indet_shell["id"]
    indet_tok = indet_shell["upload_cleanup_token"]

    def _ambiguous_commit_fail_db():
        db = SessionFactory()
        real_commit = db.commit

        def _ambiguous_commit():
            raise RuntimeError("SYN simulated ambiguous SQLite I/O error during commit")

        db.commit = _ambiguous_commit  # type: ignore[method-assign]
        try:
            yield db
        finally:
            db.commit = real_commit  # type: ignore[method-assign]
            db.close()

    app.dependency_overrides[get_db] = _ambiguous_commit_fail_db
    try:
        with monkeypatch.context() as mp:
            mp.setattr(
                datasets_router,
                "_verify_persisted_upload_commit_state",
                lambda *_a, **_kw: ("indeterminate", None),
            )
            indet_resp = client.post(
                f"/api/datasets/{indet_id}/files?project_id={pid}&patient_id_column=USUBJID",
                headers={"X-ICDE-Upload-Cleanup-Token": indet_tok},
                files=[("files", ("SYNTH_INDETERMINATE.csv", csv_f1, "text/csv"))],
            )
            assert indet_resp.status_code == 500, indet_resp.text
            indet_body = indet_resp.json()
            assert indet_body["code"] == "UPLOAD_COMMIT_OUTCOME_INDETERMINATE"
            assert indet_body["commit_status"] == "indeterminate"
            assert indet_body["files_preserved"] is True
            assert indet_body["dataset_cleaned_up"] is False
            assert "recovery_hint" in indet_body
    finally:
        app.dependency_overrides[get_db] = orig_override

    # File MUST be preserved in `0o444`/`0o555` read-only mode on disk (never deleted when non-commit wasn't proven!),
    # and automated temporary-shell deletion token MUST be revoked (`409`)!
    indet_folder = upload_dir / indet_id
    indet_files = list(indet_folder.iterdir())
    assert len(indet_files) == 1
    assert stat.S_IMODE(indet_folder.stat().st_mode) == 0o555
    assert stat.S_IMODE(indet_files[0].stat().st_mode) == 0o444
    assert _sha256_file(indet_files[0]) == sha_f1
    assert indet_id not in _EPHEMERAL_UPLOAD_SHELLS
    assert (
        client.delete(
            f"/api/datasets/{indet_id}?project_id={pid}",
            headers={"X-ICDE-Upload-Cleanup-Token": indet_tok},
        ).status_code
        == 409
    )
