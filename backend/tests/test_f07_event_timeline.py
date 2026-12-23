"""SYN-TIME-01/02 white-box interval order and black-box read-only timeline preview."""

from __future__ import annotations

import ast
import datetime
import io
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.cohort import CohortDraft
from app.models.dataset import Dataset
from app.models.dataset_variable import DatasetVariable
from app.services.cohort_compiler import (
    ResolvedColumnSpec,
    classify_clinical_date_cell,
    possible_clinical_date_span,
)
from app.services.event_timeline import judge_event_strictly_after


def _date_spec() -> ResolvedColumnSpec:
    return ResolvedColumnSpec(
        column_name="STARTDT",
        effective_data_type="date",
        clinical_role="visit_time",
        label="开始日",
        unit=None,
        value_labels=None,
        missing_codes=(),
        exact_sentinels=frozenset(),
        stripped_sentinels=frozenset(),
        finite_num_sentinels=(),
    )


def _classified(raw: str) -> Tuple[str, str, Optional[str]]:
    return classify_clinical_date_cell(raw, _date_spec())


class TestTimelineDateOrder:
    def test_exact_and_partial_intervals_follow_the_locked_rule(self):
        same = judge_event_strictly_after(_classified("2025-03-10"), _classified("2025-03-10"))
        earlier = judge_event_strictly_after(_classified("2025-03-10"), _classified("2025-03-01"))
        later = judge_event_strictly_after(_classified("2025-03-10"), _classified("2025-03-15"))
        assert (same, earlier, later) == ("miss", "miss", "hit")

        anchor = _classified("2025-03")
        assert judge_event_strictly_after(anchor, _classified("2025-04-02")) == "hit"
        assert judge_event_strictly_after(anchor, _classified("2025-02-28")) == "miss"
        assert judge_event_strictly_after(anchor, _classified("2025-03-15")) == "manual"
        assert judge_event_strictly_after(anchor, _classified("2025-03-31")) == "manual"

        year = _classified("2025")
        assert possible_clinical_date_span(*year) == (
            datetime.date(2025, 1, 1),
            datetime.date(2025, 12, 31),
        )
        assert judge_event_strictly_after(year, _classified("2026-01-02")) == "hit"
        assert judge_event_strictly_after(year, _classified("2024-12-31")) == "miss"
        assert judge_event_strictly_after(year, _classified("2025-06-01")) == "manual"

        assert judge_event_strictly_after(_classified(""), _classified("2025-04-01")) == "missing_date"
        assert judge_event_strictly_after(_classified("2025-03-10"), _classified("")) == "missing_date"
        assert judge_event_strictly_after(_classified("2025-02-30"), _classified("2025-04-01")) == "invalid_date"
        assert judge_event_strictly_after(_classified("2025-03-10"), _classified("not-a-date")) == "invalid_date"
        assert possible_clinical_date_span(*_classified("")) is None
        assert possible_clinical_date_span(*_classified("2025-02-30")) is None

    def test_new_modules_do_not_call_eval_exec_or_dataframe_query(self):
        app_root = Path(__file__).resolve().parent.parent / "app"
        target_files = [
            app_root / "services" / "event_timeline.py",
            app_root / "routers" / "event_timeline.py",
            app_root / "schemas" / "event_timeline.py",
        ]
        for py_file in target_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    assert node.func.id not in {"eval", "exec"}
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "query"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    raise AssertionError(f"Forbidden DataFrame.query string call in {py_file}")


@pytest.fixture
def timeline_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.config as app_config
    import app.routers.datasets as datasets_router_mod
    import app.routers.projects as projects_router_mod

    db_path = tmp_path / "syn_f07_timeline.sqlite"
    upload_dir = tmp_path / "syn_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router_mod, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router_mod, "UPLOAD_DIR", upload_dir)

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    app = create_app(static_dir=tmp_path / "nonexistent_static")

    def override_get_db():
        session = session_local()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield {"client": client, "SessionLocal": session_local, "upload_dir": upload_dir}
    WorkspaceGuard.unlock_for_deletion(upload_dir)
    engine.dispose()


def _upload_table(
    client: TestClient,
    *,
    project_id: str,
    name: str,
    csv_text: str,
    variables: List[Dict[str, Any]],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    dataset_resp = client.post(
        "/api/datasets",
        json={
            "name": name,
            "description": "synthetic timeline table",
            "project_id": project_id,
            "patient_id_column": "SUBJID",
            "study_name": "SYN-TIME",
            "version_name": "v1",
        },
    )
    assert dataset_resp.status_code == 201, dataset_resp.text
    dataset = dataset_resp.json()
    upload_resp = client.post(
        f"/api/datasets/{dataset['id']}/files?project_id={project_id}",
        files=[("files", (f"{name}.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv"))],
    )
    assert upload_resp.status_code == 200, upload_resp.text
    uploaded = upload_resp.json()[0]
    patch_resp = client.patch(
        f"/api/datasets/{dataset['id']}/variables?project_id={project_id}&file_id={uploaded['id']}",
        json={"variables": variables},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    return dataset, uploaded


_BASELINE_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key", "label": "受试者"},
    {"column_name": "STARTDT", "effective_data_type": "date", "clinical_role": "visit_time", "label": "开始日"},
    {"column_name": "ARM", "effective_data_type": "categorical", "clinical_role": "general", "label": "组别"},
]
_EVENT_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key", "label": "受试者"},
    {"column_name": "AESTDT", "effective_data_type": "date", "clinical_role": "visit_time", "label": "事件日"},
    {"column_name": "AEDECOD", "effective_data_type": "categorical", "clinical_role": "general", "label": "事件"},
    {"column_name": "AETERM", "effective_data_type": "text", "clinical_role": "general", "label": "事件原文"},
]

_BASELINE_CSV = """SUBJID,STARTDT,ARM
SYN-001,2025-03-10,A
SYN-002,2025-03-10,A
SYN-003,2025-03,A
SYN-004,,A
SYN-011,2025,A
"""

_EVENT_CSV = """SUBJID,AESTDT,AEDECOD,AETERM
SYN-001,2025-03-15,ALT,free text must not match by itself
SYN-001,2025-03-01,EARLY,earlier event
SYN-002,2025-03-10,SAME,same calendar day
SYN-003,2025-04-02,APR,next month
SYN-003,2025-02-28,FEB,previous month
SYN-003,2025-03-15,MID,inside march
SYN-003,2025-03-31,EOM,month endpoint
SYN-004,2025-06-01,AFTER_MISS,baseline date missing
SYN-010,2025-05-01,ORPHAN,no baseline
,2025-05-02,EMPTYKEY,blank key
SYN-001,not-a-date,DIRTY,illegal event date
SYN-001,,BLANKDT,missing event date
SYN-002,2025-02-30,BADCAL,impossible day
SYN-011,2026-01-02,NEXT_YEAR,year separated
SYN-011,2025-06-01,MID_YEAR,inside year
"""


def _preview_body(project_id: str, baseline_id: str, event_id: str, **overrides: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "project_id": project_id,
        "baseline_dataset_id": baseline_id,
        "event_dataset_id": event_id,
        "baseline_key_column": "SUBJID",
        "event_key_column": "SUBJID",
        "baseline_date_column": "STARTDT",
        "event_date_column": "AESTDT",
        "event_label_column": "AEDECOD",
        "relation": "strictly_after",
    }
    body.update(overrides)
    return body


class TestSynTimePreview:
    def test_joint_dictionary_cohort_and_structured_timeline(self, timeline_app_env):
        client: TestClient = timeline_app_env["client"]
        project_resp = client.post("/api/projects", json={"name": "SYN-TIME-PROJECT"})
        assert project_resp.status_code == 201, project_resp.text
        project_id = project_resp.json()["id"]
        baseline, baseline_file = _upload_table(
            client,
            project_id=project_id,
            name="SYN_TIME_BASELINE",
            csv_text=_BASELINE_CSV,
            variables=_BASELINE_VARS,
        )
        event, event_file = _upload_table(
            client,
            project_id=project_id,
            name="SYN_TIME_EVENTS",
            csv_text=_EVENT_CSV,
            variables=_EVENT_VARS,
        )

        dictionary = client.get(
            f"/api/datasets/{baseline['id']}/variables?project_id={project_id}&file_id={baseline_file['id']}"
        )
        assert dictionary.status_code == 200, dictionary.text
        by_column = {item["column_name"]: item for item in dictionary.json()["variables"]}
        assert by_column["STARTDT"]["effective_data_type"] == "date"
        assert by_column["SUBJID"]["effective_data_type"] == "identifier"
        event_dictionary = client.get(
            f"/api/datasets/{event['id']}/variables?project_id={project_id}&file_id={event_file['id']}"
        )
        assert event_dictionary.status_code == 200, event_dictionary.text
        event_columns = {item["column_name"]: item for item in event_dictionary.json()["variables"]}
        assert event_columns["AEDECOD"]["effective_data_type"] == "categorical"
        assert event_columns["AETERM"]["effective_data_type"] == "text"

        tree = client.get(f"/api/projects/{project_id}/tree")
        assert tree.status_code == 200, tree.text
        studies = {item["name"]: item for item in tree.json()["studies"]}
        assert "SYN-TIME" in studies
        versions = {item["name"]: item for item in studies["SYN-TIME"]["versions"]}
        catalog_names = {item["name"] for item in versions["v1"]["datasets"]}
        assert catalog_names == {"SYN_TIME_BASELINE", "SYN_TIME_EVENTS"}
        catalog_ids = {item["id"] for item in versions["v1"]["datasets"]}
        assert catalog_ids == {baseline["id"], event["id"]}
        baseline_meta = client.get(f"/api/datasets/{baseline['id']}?project_id={project_id}")
        assert baseline_meta.status_code == 200, baseline_meta.text
        assert baseline_meta.json()["study_name"] == "SYN-TIME"
        assert baseline_meta.json()["version_name"] == "v1"
        assert baseline_meta.json()["patient_id_column"] == "SUBJID"

        cohort = client.post(
            f"/api/datasets/{baseline['id']}/cohorts/preview?project_id={project_id}",
            json={
                "criteria": [
                    {
                        "step_id": "inc_start",
                        "criterion_type": "inclusion",
                        "column_name": "STARTDT",
                        "operator": "gte",
                        "value": "2025-03-20",
                    }
                ]
            },
        )
        assert cohort.status_code == 200, cohort.text
        consort = cohort.json()
        assert consort["n0"] == 5
        assert consort["n_final"] == 0
        assert consort["total_pending_adjudication_count"] == 2
        assert consort["total_missing_excluded_count"] == 1
        assert consort["conservation_holds"] is True
        pending_ids = {
            item["subject_id"] for item in consort["steps"][0]["partial_date_pending_subjects"]
        }
        assert pending_ids == {"SYN-003", "SYN-011"}

        baseline_path = timeline_app_env["upload_dir"] / baseline["id"] / baseline_file["file_name"]
        event_path = timeline_app_env["upload_dir"] / event["id"] / event_file["file_name"]
        baseline_sha = WorkspaceGuard.compute_sha256(baseline_path)
        event_sha = WorkspaceGuard.compute_sha256(event_path)
        assert stat.S_IMODE(baseline_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(event_path.stat().st_mode) == 0o444

        with timeline_app_env["SessionLocal"]() as db:
            drafts_before = db.query(CohortDraft).count()
            datasets_before = db.query(Dataset).count()
            variables_before = [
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

        preview = client.post(
            f"/api/event-timelines/preview?project_id={project_id}",
            json=_preview_body(project_id, baseline["id"], event["id"]),
        )
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert body["read_only"] is True
        assert body["relation"] == "strictly_after"
        assert "本结构化入口不做自由文本召回" in body["governance_notice"]
        assert "SYN 本地文本候选走独立入口" in body["governance_notice"]
        hit_labels = [item["event_label_raw"] for item in body["hit_pairs"]]
        assert hit_labels == ["ALT", "APR", "NEXT_YEAR"]
        assert "EARLY" not in hit_labels
        alt = body["hit_pairs"][0]
        assert alt["subject_id"] == "SYN-001"
        assert alt["baseline_date_raw"] == "2025-03-10"
        assert alt["event_date_raw"] == "2025-03-15"
        assert alt["baseline_file_name"] == "SYN_TIME_BASELINE.csv"
        assert alt["event_file_name"] == "SYN_TIME_EVENTS.csv"
        assert alt["baseline_row_number"] == 1
        assert alt["event_row_number"] == 1
        assert [item["event_label_raw"] for item in body["miss_pairs"]] == ["EARLY", "SAME", "FEB"]
        assert [item["event_label_raw"] for item in body["manual_pairs"]] == ["MID", "EOM", "MID_YEAR"]
        assert [item["event_date_raw"] for item in body["manual_pairs"]] == [
            "2025-03-15",
            "2025-03-31",
            "2025-06-01",
        ]
        assert {item["event_label_raw"] for item in body["missing_date_pairs"]} == {"AFTER_MISS", "BLANKDT"}
        assert {item["event_label_raw"] for item in body["invalid_date_pairs"]} == {"DIRTY", "BADCAL"}
        assert [item["raw_key"] for item in body["unlinked_events"]] == ["SYN-010"]
        assert body["empty_join_key_count"] == 1
        assert body["empty_join_key_events"][0]["row_number"] == 10
        subject_001 = next(item for item in body["subjects"] if item["subject_id"] == "SYN-001")
        assert [event_row["event_label_raw"] for event_row in subject_001["events"]] == [
            "ALT",
            "EARLY",
            "DIRTY",
            "BLANKDT",
        ]

        free_text = client.post(
            f"/api/event-timelines/preview?project_id={project_id}",
            json=_preview_body(project_id, baseline["id"], event["id"], event_label_column="AETERM"),
        )
        assert free_text.status_code == 422
        assert free_text.json()["code"] == "FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG"

        unstructured_date = client.post(
            f"/api/event-timelines/preview?project_id={project_id}",
            json=_preview_body(project_id, baseline["id"], event["id"], baseline_date_column="ARM"),
        )
        assert unstructured_date.status_code == 422
        assert unstructured_date.json()["code"] == "DATE_COLUMN_REQUIRES_STRUCTURED_FLAG"

        rejected_text = client.post(
            f"/api/event-timelines/preview?project_id={project_id}",
            json={**_preview_body(project_id, baseline["id"], event["id"]), "recall_text": "肝毒性"},
        )
        assert rejected_text.status_code == 422

        patched = client.patch(
            f"/api/datasets/{baseline['id']}?project_id={project_id}",
            json={
                "name": "SYN_TIME_BASELINE_RENAMED",
                "study_name": "SYN-TIME",
                "version_name": "v1",
                "crf_version": "SYN-CRF-1",
                "description": "Synthetic catalog display edit",
            },
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["name"] == "SYN_TIME_BASELINE_RENAMED"
        assert patched.json()["crf_version"] == "SYN-CRF-1"
        assert patched.json()["patient_id_column"] == "SUBJID"

        dictionary_after = client.get(
            f"/api/datasets/{baseline['id']}/variables?project_id={project_id}&file_id={baseline_file['id']}"
        )
        assert dictionary_after.status_code == 200, dictionary_after.text
        assert dictionary_after.json()["variables"] == dictionary.json()["variables"]
        tree_after = client.get(f"/api/projects/{project_id}/tree")
        assert tree_after.status_code == 200, tree_after.text
        renamed = {
            item["name"]
            for study in tree_after.json()["studies"]
            for version in study["versions"]
            for item in version["datasets"]
        }
        assert "SYN_TIME_BASELINE_RENAMED" in renamed
        assert "SYN_TIME_EVENTS" in renamed
        assert client.get(f"/api/projects/{project_id}/tree?project_id=other-project").status_code == 404

        preview_after = client.post(
            f"/api/event-timelines/preview?project_id={project_id}",
            json=_preview_body(project_id, baseline["id"], event["id"]),
        )
        assert preview_after.status_code == 200, preview_after.text
        assert [item["event_label_raw"] for item in preview_after.json()["hit_pairs"]] == [
            "ALT",
            "APR",
            "NEXT_YEAR",
        ]

        with timeline_app_env["SessionLocal"]() as db:
            assert db.query(CohortDraft).count() == drafts_before
            assert db.query(Dataset).count() == datasets_before
            variables_after = [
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
            assert variables_after == variables_before
        assert WorkspaceGuard.compute_sha256(baseline_path) == baseline_sha
        assert WorkspaceGuard.compute_sha256(event_path) == event_sha
        assert stat.S_IMODE(baseline_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(event_path.stat().st_mode) == 0o444

    def test_duplicate_empty_and_cross_project_are_separate_failures(self, timeline_app_env):
        client: TestClient = timeline_app_env["client"]
        project_a = client.post("/api/projects", json={"name": "SYN-TIME-A"}).json()["id"]
        project_b = client.post("/api/projects", json={"name": "SYN-TIME-B"}).json()["id"]
        clean_base, _clean_base_file = _upload_table(
            client,
            project_id=project_a,
            name="SYN_TIME_CLEAN_BASE",
            csv_text="SUBJID,STARTDT,ARM\nSYN-001,2025-03-10,A\n",
            variables=_BASELINE_VARS,
        )
        clean_event, _clean_event_file = _upload_table(
            client,
            project_id=project_a,
            name="SYN_TIME_CLEAN_EVENT",
            csv_text="SUBJID,AESTDT,AEDECOD,AETERM\nSYN-001,2025-03-15,ALT,note\n",
            variables=_EVENT_VARS,
        )
        other_event, _other_event_file = _upload_table(
            client,
            project_id=project_b,
            name="SYN_TIME_OTHER_EVENT",
            csv_text="SUBJID,AESTDT,AEDECOD,AETERM\nSYN-001,2025-04-02,ALT,note\n",
            variables=_EVENT_VARS,
        )
        duplicate, _duplicate_file = _upload_table(
            client,
            project_id=project_a,
            name="SYN_TIME_DUP_BASE",
            csv_text="SUBJID,STARTDT,ARM\nSYN-001,2025-03-10,A\nSYN-001,2025-03-11,A\n",
            variables=_BASELINE_VARS,
        )
        empty_base, _empty_file = _upload_table(
            client,
            project_id=project_a,
            name="SYN_TIME_EMPTY_BASE",
            csv_text="SUBJID,STARTDT,ARM\n,2025-03-10,A\n",
            variables=_BASELINE_VARS,
        )

        cross = client.post(
            f"/api/event-timelines/preview?project_id={project_a}",
            json=_preview_body(project_a, clean_base["id"], other_event["id"]),
        )
        assert cross.status_code == 404
        assert "CROSS_PROJECT_DATASET_ACCESS_DENIED" in cross.text

        duplicate_resp = client.post(
            f"/api/event-timelines/preview?project_id={project_a}",
            json=_preview_body(project_a, duplicate["id"], clean_event["id"]),
        )
        assert duplicate_resp.status_code == 422
        assert duplicate_resp.json()["code"] == "DUPLICATE_BASELINE_KEY"

        empty_resp = client.post(
            f"/api/event-timelines/preview?project_id={project_a}",
            json=_preview_body(project_a, empty_base["id"], clean_event["id"]),
        )
        assert empty_resp.status_code == 422
        assert empty_resp.json()["code"] == "EMPTY_BASELINE_JOIN_KEY"

        missing_scope = client.post(
            "/api/event-timelines/preview",
            json=_preview_body("  ", clean_base["id"], clean_event["id"]),
        )
        assert missing_scope.status_code == 422
        assert missing_scope.json()["code"] == "PROJECT_SCOPE_REQUIRED"
