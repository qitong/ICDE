"""
100% SYN-* tests for PIS-C23 zero-execution AST contract inspection and
downstream derived revision impact manifest.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
from typing import Dict

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.config as app_config
from app.database import get_db, init_db
from app.main import create_app
from app.models.base import Base
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.lineage import DatasetLineage
from app.models.script import Script, ScriptRevision, compute_code_sha256
from app.services.script_ast_inspector import inspect_script_source

SYN_RAW_CSV = """SUBJID,AGE,ARM
SYN-SUBJ-0001,58,SYN-A
SYN-SUBJ-0002,41,SYN-B
"""

SYN_SCRIPT_R1 = '''import pandas as pd


def derive_syn_fas(df: pd.DataFrame, min_age: int = 18, arm: str = "SYN-A") -> pd.DataFrame:
    """Derive synthetic FAS interim.

    Args:
        df: Input analysis dataframe
        min_age: Minimum subject age
        arm: Treatment arm code

    Returns:
        Interim FAS dataframe
    """
    return df
'''

SYN_SCRIPT_R2 = '''import pandas as pd


def derive_syn_fas(df: pd.DataFrame, min_age: int = 18, arm: str = "SYN-A") -> pd.DataFrame:
    """Derive synthetic FAS final.

    Parameters
    ----------
    df : pd.DataFrame
        Input analysis dataframe
    min_age : int
        Minimum subject age
    arm : str
        Treatment arm code

    Returns
    -------
    pd.DataFrame
        Final FAS dataframe
    """
    return df[df["AGE"] >= min_age]
'''

SYN_TRAP_SCRIPT = '''raise RuntimeError("SYN_TRAP_EXECUTED")
import os
os.system("echo TRAP")
SIDE_EFFECT_MARKER = "SYN_TRAP_MARKER"

def transform(df):
    return df
'''


@pytest.fixture
def c23_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    upload_dir = tmp_path / "c23_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    import app.routers.datasets as datasets_router
    import app.routers.projects as projects_router

    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router, "UPLOAD_DIR", upload_dir)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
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
            "client": client,
            "engine": engine,
            "SessionFactory": SessionFactory,
            "upload_dir": upload_dir,
        }

    application.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def _create_project(client: TestClient, name: str) -> Dict:
    resp = client.post("/api/projects", json={"name": name, "description": "SYN C23 study"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_script(client: TestClient, project_id: str, name: str, code: str) -> Dict:
    resp = client.post(
        "/api/scripts",
        json={
            "project_id": project_id,
            "name": name,
            "display_name": name,
            "description": "SYN C23 script",
            "code": code,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _upload_raw(client: TestClient, project_id: str) -> Dict:
    created = client.post(
        "/api/datasets",
        json={
            "name": "SYN_DM_RAW",
            "project_id": project_id,
            "study_name": "SYN-C23-STUDY",
            "version_name": "v1.0",
        },
    )
    assert created.status_code == 201, created.text
    ds = created.json()
    uploaded = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files={"files": ("SYN_DM_RAW.csv", io.BytesIO(SYN_RAW_CSV.encode("utf-8")), "text/csv")},
    )
    assert uploaded.status_code == 200, uploaded.text
    return ds


def _insert_derived(
    SessionFactory,
    *,
    project_id: str,
    raw_id: str,
    script_id: str,
    name: str,
    locked_revision: int | None,
    locked_sha: str | None,
    is_stale: bool = False,
    stale_reason: str | None = None,
    use_legacy_script_fk_only: bool = False,
) -> str:
    with SessionFactory() as db:
        dataset = Dataset(
            name=name,
            type=DatasetType.DERIVED,
            project_id=project_id,
            study_name="SYN-C23-STUDY",
            version_name="v1.0",
            source_dataset_id=raw_id,
            parent_dataset_id=raw_id,
            script_id=script_id,
            folder_path="",
            is_stale=is_stale,
            stale_reason=stale_reason,
        )
        db.add(dataset)
        db.flush()
        if not use_legacy_script_fk_only:
            db.add(
                DatasetLineage(
                    parent_id=raw_id,
                    child_id=dataset.id,
                    relationship="DERIVED_FROM",
                    script_id=script_id,
                    script_revision_number=locked_revision,
                    script_code_sha256=locked_sha,
                )
            )
        db.commit()
        return dataset.id


class TestC23AstInspectorUnit:
    def test_google_and_numpy_contract_extraction(self):
        payload = inspect_script_source(SYN_SCRIPT_R2, "derive_syn_fas")
        assert payload["parse_status"] == "ok"
        assert payload["entry_function"] == "derive_syn_fas"
        names = [item["name"] for item in payload["parameters"]]
        assert names == ["df", "min_age", "arm"]
        df_param = payload["parameters"][0]
        assert df_param["required"] is True
        assert df_param["type_annotation"] == "pd.DataFrame"
        min_age = payload["parameters"][1]
        assert min_age["required"] is False
        assert min_age["default_repr"] == "18"
        arm = payload["parameters"][2]
        assert arm["default_repr"] == "'SYN-A'"
        assert payload["returns"]["return_annotation"] == "pd.DataFrame"
        assert "FAS" in (payload["returns"]["description"] or payload["summary"])

    def test_adversarial_top_level_code_is_never_executed(self, tmp_path: Path):
        marker = tmp_path / "syn_trap_marker.txt"
        source = SYN_TRAP_SCRIPT + f"\nopen({str(marker)!r}, 'w').write('TRAP')\n"
        payload = inspect_script_source(source, "transform")
        assert payload["parse_status"] == "ok"
        assert payload["entry_function"] == "transform"
        assert not marker.exists()

    def test_syntax_error_returns_line_and_column(self):
        payload = inspect_script_source("def broken(:\n    return 1\n", "broken")
        assert payload["parse_status"] == "syntax_error"
        assert payload["syntax_error"]["lineno"] == 1
        assert payload["syntax_error"]["offset"] >= 1
        assert payload["proposed_parameters_schema"] is None


class TestC23ContractInspectionApi:
    def test_syn_script_ast_01_positive_contract_and_downstream_manifest(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project = _create_project(client, "SYN-C23-AST-01")
        pid = project["id"]
        raw = _upload_raw(client, pid)
        script = _create_script(client, pid, "derive_syn_fas", SYN_SCRIPT_R1)
        sid = script["id"]
        sha_r1 = script["code_sha256"]

        edit = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={"code": SYN_SCRIPT_R2},
        )
        assert edit.status_code == 200, edit.text
        sha_r2 = edit.json()["code_sha256"]
        assert edit.json()["current_revision_number"] == 2

        ia1_id = _insert_derived(
            SessionFactory,
            project_id=pid,
            raw_id=raw["id"],
            script_id=sid,
            name="SYN_FAS_IA1",
            locked_revision=1,
            locked_sha=sha_r1,
        )
        final_id = _insert_derived(
            SessionFactory,
            project_id=pid,
            raw_id=raw["id"],
            script_id=sid,
            name="SYN_FAS_FINAL",
            locked_revision=2,
            locked_sha=sha_r2,
        )
        stale_id = _insert_derived(
            SessionFactory,
            project_id=pid,
            raw_id=raw["id"],
            script_id=sid,
            name="SYN_FAS_STALE",
            locked_revision=1,
            locked_sha=sha_r1,
            is_stale=True,
            stale_reason="SYN script revised",
        )

        inspect = client.get(f"/api/scripts/{sid}/contract-inspection?project_id={pid}")
        assert inspect.status_code == 200, inspect.text
        body = inspect.json()
        assert body["parse_status"] == "ok"
        params = {item["name"]: item for item in body["parameters"]}
        assert params["df"]["required"] is True
        assert params["df"]["type_annotation"] == "pd.DataFrame"
        assert params["min_age"]["default_repr"] == "18"
        assert params["arm"]["default_repr"] == "'SYN-A'"
        assert body["returns"]["return_annotation"] == "pd.DataFrame"
        assert body["downstream_total"] == 3
        by_name = {item["dataset_name"]: item for item in body["downstream_datasets"]}
        assert by_name["SYN_FAS_IA1"]["alignment_status"] == "locked_older_revision"
        assert by_name["SYN_FAS_FINAL"]["alignment_status"] == "aligned_latest"
        assert by_name["SYN_FAS_STALE"]["alignment_status"] == "stale"
        assert body["downstream_datasets"][0]["dataset_id"] == stale_id

        saved_schema = body["proposed_parameters_schema"]
        saved_returns = body["proposed_returns_schema"]
        confirm = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={
                "parameters_schema": saved_schema,
                "returns_schema": saved_returns,
                "expected_revision_number": 2,
                "expected_code_sha256": sha_r2,
            },
        )
        assert confirm.status_code == 200, confirm.text
        confirmed = confirm.json()
        assert confirmed["current_revision_number"] == 2
        assert confirmed["code_sha256"] == sha_r2
        assert confirmed["parameters_schema"]["required"] == ["df"]
        with SessionFactory() as db:
            assert db.query(ScriptRevision).filter(ScriptRevision.script_id == sid).count() == 2
        assert ia1_id and final_id

        historical = client.get(
            f"/api/scripts/{sid}/contract-inspection?project_id={pid}&revision_number=1"
        )
        assert historical.status_code == 200
        assert historical.json()["inspected_revision_number"] == 1
        assert historical.json()["is_current_revision"] is False

    def test_syn_script_ast_02_security_scope_syntax_and_readonly_invariance(self, c23_env, monkeypatch):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project_a = _create_project(client, "SYN-C23-AST-02A")
        project_b = _create_project(client, "SYN-C23-AST-02B")
        pid_a = project_a["id"]
        pid_b = project_b["id"]
        raw = _upload_raw(client, pid_a)

        with SessionFactory() as db:
            raw_file = db.query(DatasetFile).filter(DatasetFile.dataset_id == raw["id"]).one()
            raw_path = Path(raw_file.file_path)
        raw_mode_before = stat.S_IMODE(os.lstat(raw_path).st_mode)
        raw_sha_before = hashlib.sha256(raw_path.read_bytes()).hexdigest()
        assert raw_mode_before == 0o444

        trap = _create_script(client, pid_a, "syn_trap_script", SYN_TRAP_SCRIPT)
        trap_inspect = client.get(
            f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_a}"
        )
        assert trap_inspect.status_code == 200, trap_inspect.text
        assert trap_inspect.json()["parse_status"] == "ok"
        assert trap_inspect.json()["entry_function"] == "transform"

        intact = _create_script(client, pid_a, "syn_intact_script", SYN_SCRIPT_R1)
        seed_schema = client.put(
            f"/api/scripts/{intact['id']}?project_id={pid_a}",
            json={
                "parameters_schema": {
                    "type": "object",
                    "properties": {
                        "df": {"type": "DataFrame", "description": "saved intact"}
                    },
                    "required": ["df"],
                },
                "returns_schema": {"type": "DataFrame", "description": "saved return"},
            },
        )
        assert seed_schema.status_code == 200, seed_schema.text
        broken = client.put(
            f"/api/scripts/{intact['id']}?project_id={pid_a}",
            json={"code": "def broken(:\n    return 1\n"},
        )
        assert broken.status_code == 200, broken.text
        broken_inspect = client.get(
            f"/api/scripts/{intact['id']}/contract-inspection?project_id={pid_a}"
        )
        assert broken_inspect.status_code == 200, broken_inspect.text
        broken_body = broken_inspect.json()
        assert broken_body["parse_status"] == "syntax_error"
        assert broken_body["syntax_error"]["lineno"] == 1
        after = client.get(f"/api/scripts/{intact['id']}?project_id={pid_a}")
        assert after.status_code == 200
        assert after.json()["parameters_schema"]["properties"]["df"]["description"] == "saved intact"
        assert after.json()["returns_schema"]["description"] == "saved return"

        missing = client.get(f"/api/scripts/{trap['id']}/contract-inspection")
        assert missing.status_code == 422
        cross = client.get(
            f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_b}"
        )
        assert cross.status_code == 404
        unknown_rev = client.get(
            f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_a}&revision_number=99"
        )
        assert unknown_rev.status_code == 404

        with SessionFactory() as db:
            legacy = Script(
                name="syn_legacy_unassigned",
                display_name="SYN legacy",
                description="legacy unassigned",
                code=SYN_SCRIPT_R1,
                project_id=None,
            )
            db.add(legacy)
            db.commit()
            legacy_id = legacy.id
        legacy_resp = client.get(
            f"/api/scripts/{legacy_id}/contract-inspection?project_id={pid_a}"
        )
        assert legacy_resp.status_code == 404

        other = _create_script(client, pid_b, "syn_other_project", SYN_SCRIPT_R1)
        _insert_derived(
            SessionFactory,
            project_id=pid_b,
            raw_id=raw["id"],
            script_id=other["id"],
            name="SYN_LEAK_CANDIDATE",
            locked_revision=1,
            locked_sha=other["code_sha256"],
        )
        scoped = client.get(f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_a}")
        leaked = [item["dataset_name"] for item in scoped.json()["downstream_datasets"]]
        assert "SYN_LEAK_CANDIDATE" not in leaked

        with SessionFactory() as db:
            rev_count_before = db.query(ScriptRevision).count()
            script_sha_before = {
                row.id: (row.current_revision_number, row.code_sha256, row.parameters_schema)
                for row in db.query(Script).all()
            }

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-trial-c23-token")
        unauth = client.get(f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_a}")
        assert unauth.status_code == 401
        monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
        monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

        readonly = client.get(f"/api/scripts/{trap['id']}/contract-inspection?project_id={pid_a}")
        assert readonly.status_code == 200
        with SessionFactory() as db:
            assert db.query(ScriptRevision).count() == rev_count_before
            for row in db.query(Script).all():
                assert script_sha_before[row.id] == (
                    row.current_revision_number,
                    row.code_sha256,
                    row.parameters_schema,
                )

        raw_mode_after = stat.S_IMODE(os.lstat(raw_path).st_mode)
        raw_sha_after = hashlib.sha256(raw_path.read_bytes()).hexdigest()
        assert raw_mode_after == 0o444
        assert raw_sha_after == raw_sha_before
        assert compute_code_sha256(SYN_TRAP_SCRIPT) == trap["code_sha256"]


SYN_C23_BASELINE_CSV = """SUBJID,STARTDT,ARM
SYN-001,2025-03-10,SYN-A
SYN-002,2025-03-10,SYN-B
"""

SYN_C23_EVENT_CSV = """SUBJID,AESTDT,AEDECOD,AETERM
SYN-001,2025-03-15,SYN-ALT,synthetic note
SYN-002,2025-03-01,SYN-EARLY,synthetic earlier
"""

SYN_C23_BASELINE_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key", "label": "SYN subject"},
    {"column_name": "STARTDT", "effective_data_type": "date", "clinical_role": "visit_time", "label": "SYN start"},
    {"column_name": "ARM", "effective_data_type": "categorical", "clinical_role": "general", "label": "SYN arm"},
]

SYN_C23_EVENT_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key", "label": "SYN subject"},
    {"column_name": "AESTDT", "effective_data_type": "date", "clinical_role": "visit_time", "label": "SYN event date"},
    {"column_name": "AEDECOD", "effective_data_type": "categorical", "clinical_role": "general", "label": "SYN event"},
    {"column_name": "AETERM", "effective_data_type": "text", "clinical_role": "general", "label": "SYN event text"},
]


def _upload_syn_table(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    csv_text: str,
    variables: list,
    study_name: str = "SYN-C23-STUDY",
) -> tuple:
    created = client.post(
        "/api/datasets",
        json={
            "name": name,
            "project_id": project_id,
            "study_name": study_name,
            "version_name": "v1.0",
            "patient_id_column": "SUBJID",
        },
    )
    assert created.status_code == 201, created.text
    dataset = created.json()
    uploaded = client.post(
        f"/api/datasets/{dataset['id']}/files?project_id={project_id}",
        files={"files": (f"{name}.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert uploaded.status_code == 200, uploaded.text
    file_row = uploaded.json()[0]
    patched = client.patch(
        f"/api/datasets/{dataset['id']}/variables?project_id={project_id}&file_id={file_row['id']}",
        json={"variables": variables},
    )
    assert patched.status_code == 200, patched.text
    return dataset, file_row


def _raw_disk_snapshot(SessionFactory, dataset_id: str) -> tuple:
    with SessionFactory() as db:
        raw_file = db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).one()
        raw_path = Path(raw_file.file_path)
    digest = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    mode = stat.S_IMODE(os.lstat(raw_path).st_mode)
    return raw_path, digest, mode


def _upload_lock_csv(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    filename: str,
    csv_text: str,
    study_name: str,
    version_name: str,
) -> Dict:
    created = client.post(
        "/api/datasets",
        json={
            "name": name,
            "project_id": project_id,
            "study_name": study_name,
            "version_name": version_name,
            "patient_id_column": "SUBJID",
        },
    )
    assert created.status_code == 201, created.text
    dataset = created.json()
    uploaded = client.post(
        f"/api/datasets/{dataset['id']}/files?project_id={project_id}",
        files={"files": (filename, io.BytesIO(csv_text.encode("utf-8")), "text/csv")},
    )
    assert uploaded.status_code == 200, uploaded.text
    fetched = client.get(f"/api/datasets/{dataset['id']}?project_id={project_id}")
    assert fetched.status_code == 200, fetched.text
    return fetched.json()


def _inventory_filenames(datasets: list, study: str, version: str) -> list:
    found = []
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


def _variable_snapshot(SessionFactory) -> list:
    with SessionFactory() as db:
        return [
            (
                row.dataset_id,
                row.file_id,
                row.column_name,
                row.effective_data_type,
                row.clinical_role,
                row.label,
            )
            for row in db.query(DatasetVariable).order_by(DatasetVariable.id).all()
        ]


class TestC23CrossCardSynAndRawReadonly:
    def test_syn_c23_cross_card_positive_catalog_dictionary_revisions_timeline(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project = _create_project(client, "SYN-C23-CROSS-POS")
        pid = project["id"]
        raw = _upload_raw(client, pid)
        baseline, baseline_file = _upload_syn_table(
            client,
            project_id=pid,
            name="SYN_C23_BASELINE",
            csv_text=SYN_C23_BASELINE_CSV,
            variables=SYN_C23_BASELINE_VARS,
        )
        event, event_file = _upload_syn_table(
            client,
            project_id=pid,
            name="SYN_C23_EVENTS",
            csv_text=SYN_C23_EVENT_CSV,
            variables=SYN_C23_EVENT_VARS,
        )
        script = _create_script(client, pid, "derive_syn_fas", SYN_SCRIPT_R1)
        sid = script["id"]
        sha_r1 = script["code_sha256"]
        edit = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={"code": SYN_SCRIPT_R2},
        )
        assert edit.status_code == 200, edit.text
        sha_r2 = edit.json()["code_sha256"]
        _insert_derived(
            SessionFactory,
            project_id=pid,
            raw_id=raw["id"],
            script_id=sid,
            name="SYN_FAS_IA1",
            locked_revision=1,
            locked_sha=sha_r1,
        )
        _insert_derived(
            SessionFactory,
            project_id=pid,
            raw_id=raw["id"],
            script_id=sid,
            name="SYN_FAS_FINAL",
            locked_revision=2,
            locked_sha=sha_r2,
        )

        raw_path, raw_sha, raw_mode = _raw_disk_snapshot(SessionFactory, raw["id"])
        baseline_path, baseline_sha, baseline_mode = _raw_disk_snapshot(SessionFactory, baseline["id"])
        event_path, event_sha, event_mode = _raw_disk_snapshot(SessionFactory, event["id"])
        assert raw_mode == baseline_mode == event_mode == 0o444
        variables_before = _variable_snapshot(SessionFactory)

        dictionary = client.get(
            f"/api/datasets/{raw['id']}/variables?project_id={pid}"
        )
        assert dictionary.status_code == 200, dictionary.text
        dict_columns = {item["column_name"] for item in dictionary.json()["variables"]}
        assert dict_columns == {"SUBJID", "AGE", "ARM"}

        tree = client.get(f"/api/projects/{pid}/tree")
        assert tree.status_code == 200, tree.text
        catalog_names = {
            item["name"]
            for study in tree.json()["studies"]
            for version in study["versions"]
            for item in version["datasets"]
        }
        assert {"SYN_DM_RAW", "SYN_C23_BASELINE", "SYN_C23_EVENTS", "SYN_FAS_IA1", "SYN_FAS_FINAL"} <= catalog_names

        revisions = client.get(f"/api/scripts/{sid}/revisions?project_id={pid}")
        assert revisions.status_code == 200, revisions.text
        assert [item["revision_number"] for item in revisions.json()] == [2, 1]

        lineage = client.get(f"/api/projects/{pid}/lineage")
        assert lineage.status_code == 200, lineage.text
        lineage_ids = {item["id"] for item in lineage.json()["nodes"]}
        assert raw["id"] in lineage_ids

        preview = client.post(
            f"/api/event-timelines/preview?project_id={pid}",
            json={
                "project_id": pid,
                "baseline_dataset_id": baseline["id"],
                "event_dataset_id": event["id"],
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "STARTDT",
                "event_date_column": "AESTDT",
                "event_label_column": "AEDECOD",
                "relation": "strictly_after",
            },
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["read_only"] is True
        assert [item["event_label_raw"] for item in preview.json()["hit_pairs"]] == ["SYN-ALT"]
        assert [item["event_label_raw"] for item in preview.json()["miss_pairs"]] == ["SYN-EARLY"]

        inspect = client.get(f"/api/scripts/{sid}/contract-inspection?project_id={pid}")
        assert inspect.status_code == 200, inspect.text
        body = inspect.json()
        assert body["parse_status"] == "ok"
        assert body["entry_function"] == "derive_syn_fas"
        by_name = {item["dataset_name"]: item for item in body["downstream_datasets"]}
        assert by_name["SYN_FAS_IA1"]["alignment_status"] == "locked_older_revision"
        assert by_name["SYN_FAS_FINAL"]["alignment_status"] == "aligned_latest"

        dictionary_after = client.get(
            f"/api/datasets/{raw['id']}/variables?project_id={pid}"
        )
        assert dictionary_after.status_code == 200, dictionary_after.text
        assert dictionary_after.json()["variables"] == dictionary.json()["variables"]
        tree_after = client.get(f"/api/projects/{pid}/tree")
        assert tree_after.status_code == 200, tree_after.text
        preview_after = client.post(
            f"/api/event-timelines/preview?project_id={pid}",
            json={
                "project_id": pid,
                "baseline_dataset_id": baseline["id"],
                "event_dataset_id": event["id"],
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "STARTDT",
                "event_date_column": "AESTDT",
                "event_label_column": "AEDECOD",
                "relation": "strictly_after",
            },
        )
        assert preview_after.status_code == 200, preview_after.text
        assert preview_after.json()["hit_pairs"] == preview.json()["hit_pairs"]
        revisions_after = client.get(f"/api/scripts/{sid}/revisions?project_id={pid}")
        assert revisions_after.json() == revisions.json()

        with SessionFactory() as db:
            assert db.query(ScriptRevision).filter(ScriptRevision.script_id == sid).count() == 2
        assert _variable_snapshot(SessionFactory) == variables_before
        for path, digest, mode in (
            (raw_path, raw_sha, raw_mode),
            (baseline_path, baseline_sha, baseline_mode),
            (event_path, event_sha, event_mode),
        ):
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            assert stat.S_IMODE(os.lstat(path).st_mode) == mode == 0o444
        assert baseline_file["id"] and event_file["id"]

    def test_syn_c23_cross_card_negative_isolation_and_raw_readonly(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project_a = _create_project(client, "SYN-C23-CROSS-NEGA")
        project_b = _create_project(client, "SYN-C23-CROSS-NEGB")
        pid_a = project_a["id"]
        pid_b = project_b["id"]
        raw_a = _upload_raw(client, pid_a)
        baseline_a, _ = _upload_syn_table(
            client,
            project_id=pid_a,
            name="SYN_C23_BASELINE_A",
            csv_text=SYN_C23_BASELINE_CSV,
            variables=SYN_C23_BASELINE_VARS,
        )
        event_b, _ = _upload_syn_table(
            client,
            project_id=pid_b,
            name="SYN_C23_EVENTS_B",
            csv_text=SYN_C23_EVENT_CSV,
            variables=SYN_C23_EVENT_VARS,
            study_name="SYN-C23-OTHER",
        )
        script_a = _create_script(client, pid_a, "derive_syn_fas", SYN_SCRIPT_R1)
        script_b = _create_script(client, pid_b, "derive_syn_fas", SYN_SCRIPT_R2)
        _insert_derived(
            SessionFactory,
            project_id=pid_b,
            raw_id=event_b["id"],
            script_id=script_b["id"],
            name="SYN_LEAK_CROSS_CARD",
            locked_revision=1,
            locked_sha=script_b["code_sha256"],
        )

        raw_path, raw_sha, raw_mode = _raw_disk_snapshot(SessionFactory, raw_a["id"])
        assert raw_mode == 0o444
        with SessionFactory() as db:
            rev_count_before = db.query(ScriptRevision).count()
            dataset_count_before = db.query(Dataset).count()
            script_meta_before = {
                row.id: (row.current_revision_number, row.code_sha256, row.parameters_schema, row.returns_schema)
                for row in db.query(Script).all()
            }
            catalog_before = {
                row.id: (row.name, row.study_name, row.version_name, row.project_id)
                for row in db.query(Dataset).all()
            }

        missing = client.get(f"/api/scripts/{script_a['id']}/contract-inspection")
        assert missing.status_code == 422
        cross_script = client.get(
            f"/api/scripts/{script_a['id']}/contract-inspection?project_id={pid_b}"
        )
        assert cross_script.status_code == 404
        cross_dict = client.get(f"/api/datasets/{raw_a['id']}/variables?project_id={pid_b}")
        assert cross_dict.status_code == 404
        cross_tree = client.get(f"/api/projects/{pid_a}/tree?project_id={pid_b}")
        assert cross_tree.status_code == 404
        cross_timeline = client.post(
            f"/api/event-timelines/preview?project_id={pid_a}",
            json={
                "project_id": pid_a,
                "baseline_dataset_id": baseline_a["id"],
                "event_dataset_id": event_b["id"],
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "STARTDT",
                "event_date_column": "AESTDT",
                "event_label_column": "AEDECOD",
                "relation": "strictly_after",
            },
        )
        assert cross_timeline.status_code == 404
        assert "CROSS_PROJECT_DATASET_ACCESS_DENIED" in cross_timeline.text

        inspect_a = client.get(
            f"/api/scripts/{script_a['id']}/contract-inspection?project_id={pid_a}"
        )
        assert inspect_a.status_code == 200, inspect_a.text
        leaked = [item["dataset_name"] for item in inspect_a.json()["downstream_datasets"]]
        assert "SYN_LEAK_CROSS_CARD" not in leaked

        free_text = client.post(
            f"/api/event-timelines/preview?project_id={pid_a}",
            json={
                "project_id": pid_a,
                "baseline_dataset_id": baseline_a["id"],
                "event_dataset_id": baseline_a["id"],
                "baseline_key_column": "SUBJID",
                "event_key_column": "SUBJID",
                "baseline_date_column": "STARTDT",
                "event_date_column": "STARTDT",
                "event_label_column": "ARM",
                "relation": "strictly_after",
                "recall_text": "SYN free text must be rejected",
            },
        )
        assert free_text.status_code == 422

        with SessionFactory() as db:
            assert db.query(ScriptRevision).count() == rev_count_before
            assert db.query(Dataset).count() == dataset_count_before
            for row in db.query(Script).all():
                assert script_meta_before[row.id] == (
                    row.current_revision_number,
                    row.code_sha256,
                    row.parameters_schema,
                    row.returns_schema,
                )
            for row in db.query(Dataset).all():
                assert catalog_before[row.id] == (
                    row.name,
                    row.study_name,
                    row.version_name,
                    row.project_id,
                )
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha
        assert stat.S_IMODE(os.lstat(raw_path).st_mode) == 0o444

    def test_syn_c23_cross_card_positive_lock_inventory_readonly(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project = _create_project(client, "SYN-C23-INVENTORY-POS")
        pid = project["id"]
        raw = _upload_raw(client, pid)
        ia1_both = _upload_lock_csv(
            client,
            project_id=pid,
            name="SYN_ADSL_IA1",
            filename="SYN_ADSL.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="IA1",
        )
        ia1_old = _upload_lock_csv(
            client,
            project_id=pid,
            name="SYN_OLD_IA1",
            filename="SYN_OLD.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="IA1",
        )
        final_both = _upload_lock_csv(
            client,
            project_id=pid,
            name="SYN_ADSL_FINAL",
            filename="SYN_ADSL.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="FINAL",
        )
        final_new = _upload_lock_csv(
            client,
            project_id=pid,
            name="SYN_NEW_FINAL",
            filename="SYN_NEW.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="FINAL",
        )
        script = _create_script(client, pid, "derive_syn_fas", SYN_SCRIPT_R2)
        snapshots = [
            _raw_disk_snapshot(SessionFactory, dataset_id)
            for dataset_id in (raw["id"], ia1_both["id"], ia1_old["id"], final_both["id"], final_new["id"])
        ]
        listed_before = client.get(f"/api/datasets?project_id={pid}")
        tree_before = client.get(f"/api/projects/{pid}/tree")
        assert listed_before.status_code == 200, listed_before.text
        assert tree_before.status_code == 200, tree_before.text

        inspect = client.get(
            f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
        )
        assert inspect.status_code == 200, inspect.text
        assert inspect.json()["parse_status"] == "ok"
        assert inspect.json()["entry_function"] == "derive_syn_fas"

        listed_after = client.get(f"/api/datasets?project_id={pid}")
        tree_after = client.get(f"/api/projects/{pid}/tree")
        assert listed_after.status_code == 200, listed_after.text
        assert tree_after.status_code == 200, tree_after.text
        assert listed_after.json() == listed_before.json()
        assert tree_after.json() == tree_before.json()

        datasets = listed_after.json()
        if isinstance(datasets, dict):
            datasets = datasets.get("datasets") or datasets.get("items") or []
        ia1_names = _inventory_filenames(datasets, "SYN-C23-STUDY", "IA1")
        final_names = _inventory_filenames(datasets, "SYN-C23-STUDY", "FINAL")
        assert ia1_names.count("SYN_ADSL.csv") == 1
        assert final_names.count("SYN_ADSL.csv") == 1
        assert "SYN_OLD.csv" in ia1_names and "SYN_OLD.csv" not in final_names
        assert "SYN_NEW.csv" in final_names and "SYN_NEW.csv" not in ia1_names
        tree_versions = {
            version["name"]
            for study in tree_after.json()["studies"]
            if study["name"] == "SYN-C23-STUDY"
            for version in study["versions"]
        }
        assert {"IA1", "FINAL"} <= tree_versions

        with SessionFactory() as db:
            assert db.query(ScriptRevision).filter(ScriptRevision.script_id == script["id"]).count() == 1
        for path, digest, mode in snapshots:
            assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
            assert stat.S_IMODE(os.lstat(path).st_mode) == mode == 0o444

    def test_syn_c23_cross_card_negative_lock_inventory_isolation(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project_a = _create_project(client, "SYN-C23-INVENTORY-NEGA")
        project_b = _create_project(client, "SYN-C23-INVENTORY-NEGB")
        pid_a = project_a["id"]
        pid_b = project_b["id"]
        raw_a = _upload_lock_csv(
            client,
            project_id=pid_a,
            name="SYN_ADSL_A",
            filename="SYN_ADSL.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="IA1",
        )
        raw_b = _upload_lock_csv(
            client,
            project_id=pid_b,
            name="SYN_ADSL_B",
            filename="SYN_ADSL.csv",
            csv_text=SYN_RAW_CSV,
            study_name="SYN-C23-STUDY",
            version_name="IA1",
        )
        script_a = _create_script(client, pid_a, "derive_syn_fas", SYN_SCRIPT_R1)
        raw_path, raw_sha, raw_mode = _raw_disk_snapshot(SessionFactory, raw_a["id"])
        other_path, other_sha, other_mode = _raw_disk_snapshot(SessionFactory, raw_b["id"])

        missing = client.get("/api/datasets")
        assert missing.status_code == 422
        cross_list = client.get(f"/api/datasets?project_id={pid_a}&unassigned_only=true")
        assert cross_list.status_code == 422
        listed_a = client.get(f"/api/datasets?project_id={pid_a}")
        listed_b = client.get(f"/api/datasets?project_id={pid_b}")
        assert listed_a.status_code == 200, listed_a.text
        assert listed_b.status_code == 200, listed_b.text
        names_a = {item["name"] for item in listed_a.json()}
        names_b = {item["name"] for item in listed_b.json()}
        assert "SYN_ADSL_A" in names_a and "SYN_ADSL_B" not in names_a
        assert "SYN_ADSL_B" in names_b and "SYN_ADSL_A" not in names_b
        cross_tree = client.get(f"/api/projects/{pid_a}/tree?project_id={pid_b}")
        assert cross_tree.status_code == 404
        cross_dataset = client.get(f"/api/datasets/{raw_a['id']}?project_id={pid_b}")
        assert cross_dataset.status_code == 404

        inspect = client.get(
            f"/api/scripts/{script_a['id']}/contract-inspection?project_id={pid_a}"
        )
        assert inspect.status_code == 200, inspect.text
        listed_after = client.get(f"/api/datasets?project_id={pid_a}")
        assert listed_after.json() == listed_a.json()
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha
        assert hashlib.sha256(other_path.read_bytes()).hexdigest() == other_sha
        assert stat.S_IMODE(os.lstat(raw_path).st_mode) == raw_mode == 0o444
        assert stat.S_IMODE(os.lstat(other_path).st_mode) == other_mode == 0o444


class TestC23ReviewRegressions:
    def test_json_unsafe_literal_defaults_return_http_200(self, c23_env):
        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-DEFAULTS")
        pid = project["id"]
        cases = {
            "syn_bytes_default": "def transform(x=b'\\xff'):\n    return x\n",
            "syn_ellipsis_default": "def transform(x=...):\n    return x\n",
            "syn_tuple_default": "def transform(x=(1, 2)):\n    return x\n",
            "syn_set_default": "def transform(x={1, 2}):\n    return x\n",
            "syn_complex_default": "def transform(x=1+2j):\n    return x\n",
        }
        for name, code in cases.items():
            script = _create_script(client, pid, name, code)
            inspect = client.get(
                f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
            )
            assert inspect.status_code == 200, inspect.text
            body = inspect.json()
            assert body["parse_status"] == "ok"
            param = body["parameters"][0]
            assert param["name"] == "x"
            assert param["default_repr"]
            json.dumps(body)
            if name == "syn_tuple_default":
                assert param["default_value"] == [1, 2]
            else:
                assert param["default_value"] is None

        ordinary = inspect_script_source(SYN_SCRIPT_R2, "derive_syn_fas")
        defaults = {item["name"]: item for item in ordinary["parameters"]}
        assert defaults["min_age"]["default_repr"] == "18"
        assert defaults["min_age"]["default_value"] == 18
        assert defaults["arm"]["default_repr"] == "'SYN-A'"
        assert defaults["arm"]["default_value"] == "SYN-A"

    def test_escaped_surrogate_default_returns_http_200(self, c23_env):
        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-SURROGATE")
        pid = project["id"]
        script = _create_script(
            client,
            pid,
            "transform",
            "def transform(x='\\uD800'):\n    return x\n",
        )
        inspect = client.get(
            f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
        )
        assert inspect.status_code == 200, inspect.text
        body = inspect.json()
        assert body["parse_status"] == "ok"
        param = body["parameters"][0]
        assert param["name"] == "x"
        assert param["default_value"] is None
        assert param["default_repr"]
        json.dumps(body, ensure_ascii=False).encode("utf-8")
        inspect.text.encode("utf-8")

        safe = inspect_script_source("def transform(x='SYN-A'):\n    return x\n", "transform")
        assert safe["parameters"][0]["default_value"] == "SYN-A"

    def test_stale_inspection_cannot_overwrite_newer_revision(self, c23_env):
        client: TestClient = c23_env["client"]
        SessionFactory = c23_env["SessionFactory"]
        project = _create_project(client, "SYN-C23-STALE-SAVE")
        pid = project["id"]
        script = _create_script(
            client,
            pid,
            "transform",
            "def transform(x: int) -> int:\n    return x\n",
        )
        sid = script["id"]
        first = client.get(f"/api/scripts/{sid}/contract-inspection?project_id={pid}")
        assert first.status_code == 200, first.text
        stale = first.json()
        advanced = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={"code": "def transform(y: str) -> str:\n    return y\n"},
        )
        assert advanced.status_code == 200, advanced.text
        assert advanced.json()["current_revision_number"] == 2
        rejected = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={
                "parameters_schema": stale["proposed_parameters_schema"],
                "returns_schema": stale["proposed_returns_schema"],
                "expected_revision_number": stale["inspected_revision_number"],
                "expected_code_sha256": stale["inspected_code_sha256"],
            },
        )
        assert rejected.status_code == 409, rejected.text
        assert "SCRIPT_REVISION_MISMATCH" in rejected.text
        current = client.get(f"/api/scripts/{sid}?project_id={pid}")
        assert current.status_code == 200
        assert current.json()["current_revision_number"] == 2
        assert current.json()["parameters_schema"] is None
        fresh = client.get(f"/api/scripts/{sid}/contract-inspection?project_id={pid}")
        assert fresh.status_code == 200, fresh.text
        saved = client.put(
            f"/api/scripts/{sid}?project_id={pid}",
            json={
                "parameters_schema": fresh.json()["proposed_parameters_schema"],
                "returns_schema": fresh.json()["proposed_returns_schema"],
                "expected_revision_number": fresh.json()["inspected_revision_number"],
                "expected_code_sha256": fresh.json()["inspected_code_sha256"],
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["parameters_schema"]["required"] == ["y"]
        with SessionFactory() as db:
            assert db.query(ScriptRevision).filter(ScriptRevision.script_id == sid).count() == 2

    def test_rebound_entry_does_not_publish_stale_contract(self):
        duplicate = inspect_script_source(
            "def transform(x: int) -> int:\n    return x\n\ndef transform(y: str) -> str:\n    return y\n",
            "transform",
        )
        assert duplicate["parse_status"] == "ok"
        assert duplicate["entry_function_signature"] == "def transform(y: str) -> str"
        assert [item["name"] for item in duplicate["parameters"]] == ["y"]

        rebound = inspect_script_source(
            "def alternate(y: str) -> str:\n    return y\n\n"
            "def transform(x: int) -> int:\n    return x\n\n"
            "transform = alternate\n",
            "transform",
        )
        assert rebound["parse_status"] == "no_entry_function"
        assert rebound["entry_function"] is None
        assert rebound["proposed_parameters_schema"] is None

    def test_class_local_shadow_keeps_module_entry_contract(self, c23_env):
        class_local = inspect_script_source(
            "def transform(df):\n    return df\n\n"
            "class Helper:\n    def method(self):\n        transform = 1\n",
            "transform",
        )
        assert class_local["parse_status"] == "ok"
        assert class_local["entry_function"] == "transform"
        assert class_local["entry_function_signature"] == "def transform(df)"

        method_named = inspect_script_source(
            "def transform(df):\n    return df\n\n"
            "class Helper:\n    def transform(self):\n        return 1\n",
            "transform",
        )
        assert method_named["parse_status"] == "ok"
        assert method_named["entry_function"] == "transform"

        nested_fn = inspect_script_source(
            "def transform(df):\n    return df\n\n"
            "def helper():\n    transform = 1\n    return transform\n",
            "transform",
        )
        assert nested_fn["parse_status"] == "ok"
        assert nested_fn["entry_function"] == "transform"

        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-CLASS-SHADOW")
        pid = project["id"]
        script = _create_script(
            client,
            pid,
            "transform",
            "def transform(df):\n    return df\n\n"
            "class Helper:\n    def method(self):\n        transform = 1\n",
        )
        inspect = client.get(
            f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
        )
        assert inspect.status_code == 200, inspect.text
        body = inspect.json()
        assert body["parse_status"] == "ok"
        assert body["entry_function"] == "transform"

        rebound = inspect_script_source(
            "def transform(df):\n    return df\n\n"
            "class transform:\n    pass\n",
            "transform",
        )
        assert rebound["parse_status"] == "no_entry_function"

    def test_nul_byte_diagnostic_points_to_exact_line_and_column(self, c23_env):
        payload = inspect_script_source("def transform(x):\n    pass\x00", "transform")
        assert payload["parse_status"] == "syntax_error"
        assert payload["syntax_error"]["lineno"] == 2
        assert payload["syntax_error"]["offset"] == 9
        assert "pass" in payload["syntax_error"]["text"]

        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-NUL")
        pid = project["id"]
        script = _create_script(client, pid, "transform", "def transform(x):\n    pass\x00")
        inspect = client.get(
            f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
        )
        assert inspect.status_code == 200, inspect.text
        body = inspect.json()
        assert body["parse_status"] == "syntax_error"
        assert body["syntax_error"]["lineno"] == 2
        assert body["syntax_error"]["offset"] == 9

        crlf = inspect_script_source("def transform(x):\r\n    pass\x00", "transform")
        assert crlf["syntax_error"]["lineno"] == 2
        assert crlf["syntax_error"]["offset"] == 9
        assert crlf["syntax_error"]["text"] == "    pass\x00"

        bare_cr = inspect_script_source("def transform(x):\r    pass\x00", "transform")
        assert bare_cr["parse_status"] == "syntax_error"
        assert bare_cr["syntax_error"]["lineno"] == 2
        assert bare_cr["syntax_error"]["offset"] == 9
        assert bare_cr["syntax_error"]["text"] == "    pass\x00"

        cr_project = _create_project(client, "SYN-C23-NUL-CR")
        cr_pid = cr_project["id"]
        cr_script = _create_script(
            client, cr_pid, "transform", "def transform(x):\r    pass\x00"
        )
        cr_inspect = client.get(
            f"/api/scripts/{cr_script['id']}/contract-inspection?project_id={cr_pid}"
        )
        assert cr_inspect.status_code == 200, cr_inspect.text
        cr_body = cr_inspect.json()
        assert cr_body["parse_status"] == "syntax_error"
        assert cr_body["syntax_error"]["lineno"] == 2
        assert cr_body["syntax_error"]["offset"] == 9
        assert cr_body["syntax_error"]["text"] == "    pass\x00"

    def test_surrogate_text_fields_return_http_200(self, c23_env):
        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-SURROGATE-TEXT")
        pid = project["id"]
        cases = {
            "syn_fn_doc": "def transform(df):\n    \"\"\"\\uD800\"\"\"\n    return df\n",
            "syn_mod_doc": "\"\"\"\\uD800\"\"\"\ndef transform(df):\n    return df\n",
            "syn_param_doc": (
                "def transform(df):\n"
                "    \"\"\"Doc.\n\n"
                "    Args:\n"
                "        df: \\uD800\n"
                "    \"\"\"\n"
                "    return df\n"
            ),
        }
        for name, code in cases.items():
            script = _create_script(client, pid, name, code)
            inspect = client.get(
                f"/api/scripts/{script['id']}/contract-inspection?project_id={pid}"
            )
            assert inspect.status_code == 200, inspect.text
            inspect.text.encode("utf-8")
            body = inspect.json()
            json.dumps(body, ensure_ascii=False).encode("utf-8")
            assert body["parse_status"] == "ok"
            dumped = json.dumps(body, ensure_ascii=False)
            dumped.encode("utf-8")
            if name == "syn_param_doc":
                assert "\\ud800" in (body["parameters"][0]["description"] or "")
                (body["parameters"][0]["description"] or "").encode("utf-8")
            else:
                assert "\\ud800" in (body["summary"] or "")
                assert "\\ud800" in (body["proposed_description"] or "")
                (body["summary"] or "").encode("utf-8")

        ordinary = inspect_script_source(SYN_SCRIPT_R2, "derive_syn_fas")
        assert ordinary["summary"]
        assert "Derive synthetic FAS final." in ordinary["summary"]

    def test_definition_time_module_rebind_hides_stale_entry(self, c23_env):
        stale_cases = {
            "default": (
                "def transform(df):\n    return df\n"
                "def helper(x=(transform := 1)):\n    pass\n"
            ),
            "kwonly": (
                "def transform(df):\n    return df\n"
                "def helper(*, x=(transform := 1)):\n    pass\n"
            ),
            "decorator": (
                "def transform(df):\n    return df\n"
                "@(transform := lambda f: f)\n"
                "def helper():\n    pass\n"
            ),
            "annotation": (
                "def transform(df):\n    return df\n"
                "def helper(x: (transform := int)):\n    pass\n"
            ),
            "returns": (
                "def transform(df):\n    return df\n"
                "def helper() -> (transform := int):\n    pass\n"
            ),
        }
        for label, source in stale_cases.items():
            payload = inspect_script_source(source, "transform")
            assert payload["parse_status"] == "no_entry_function", label
            assert payload["entry_function"] is None, label

        intact_cases = {
            "plain_default": (
                "def transform(df):\n    return df\n"
                "def helper(x=1):\n    pass\n"
            ),
            "plain_decorator": (
                "def transform(df):\n    return df\n"
                "@staticmethod\n"
                "def helper():\n    pass\n"
            ),
            "plain_annotation": (
                "def transform(df):\n    return df\n"
                "def helper(x: int) -> int:\n    return x\n"
            ),
            "class_local": (
                "def transform(df):\n    return df\n\n"
                "class Helper:\n    def method(self):\n        transform = 1\n"
            ),
        }
        for label, source in intact_cases.items():
            payload = inspect_script_source(source, "transform")
            assert payload["parse_status"] == "ok", label
            assert payload["entry_function"] == "transform", label

        client: TestClient = c23_env["client"]
        project = _create_project(client, "SYN-C23-DEF-REBIND")
        pid = project["id"]
        stale = _create_script(
            client,
            pid,
            "transform",
            stale_cases["default"],
        )
        stale_inspect = client.get(
            f"/api/scripts/{stale['id']}/contract-inspection?project_id={pid}"
        )
        assert stale_inspect.status_code == 200, stale_inspect.text
        assert stale_inspect.json()["parse_status"] == "no_entry_function"

        intact = _create_script(
            client,
            pid,
            "transform_plain",
            intact_cases["plain_default"].replace("def transform", "def transform_plain"),
        )
        intact_inspect = client.get(
            f"/api/scripts/{intact['id']}/contract-inspection?project_id={pid}"
        )
        assert intact_inspect.status_code == 200, intact_inspect.text
        intact_body = intact_inspect.json()
        assert intact_body["parse_status"] == "ok"
        assert intact_body["entry_function"] == "transform_plain"
