"""SYN-EVENT-TEXT-01/02: literal recall, confirmation boundary, scope and conservation."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from tests.test_f07_event_timeline import _upload_table, timeline_app_env  # noqa: F401


BASE_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier"},
    {"column_name": "STARTDT", "effective_data_type": "date"},
]
EVENT_VARS = [
    {"column_name": "SUBJID", "effective_data_type": "identifier"},
    {"column_name": "AESTDT", "effective_data_type": "date"},
    {"column_name": "AETERM", "effective_data_type": "text"},
]


def _body(project_id: str, baseline_id: str, event_id: str, **overrides):
    body = {
        "project_id": project_id,
        "baseline_dataset_id": baseline_id,
        "event_dataset_id": event_id,
        "baseline_key_column": "SUBJID",
        "event_key_column": "SUBJID",
        "baseline_date_column": "STARTDT",
        "event_date_column": "AESTDT",
        "text_column": "AETERM",
        "search_term": "发热",
        "relation": "strictly_after",
    }
    body.update(overrides)
    return body


def _syn_tables(client: TestClient, project_name: str = "SYN-EVENT-TEXT-01"):
    response = client.post("/api/projects", json={"name": project_name})
    assert response.status_code == 201, response.text
    project_id = response.json()["id"]
    baseline, baseline_file = _upload_table(
        client, project_id=project_id, name="SYN_TEXT_BASELINE",
        csv_text="SUBJID,STARTDT\nSYN-001,2025-03-10\nSYN-002,2025-03\n",
        variables=BASE_VARS,
    )
    event, event_file = _upload_table(
        client, project_id=project_id, name="SYN_TEXT_EVENTS",
        csv_text=(
            "SUBJID,AESTDT,AETERM\n"
            "SYN-001,2025-03-15,发热持续两日\n"
            "SYN-001,2025-03-16,否认发热\n"
            "SYN-001,2025-03-17,未见发热\n"
            "SYN-002,2025-03-15,发热待评估\n"
            "SYN-001,2025-03-01,发热既往事件\n"
            "SYN-999,2025-03-20,发热但无基线\n"
        ), variables=EVENT_VARS,
    )
    return project_id, baseline, baseline_file, event, event_file


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_syn_event_text_01_positive_negative_and_conservation(timeline_app_env):
    client = timeline_app_env["client"]
    project_id, baseline, baseline_file, event, event_file = _syn_tables(client)
    upload_dir = timeline_app_env["upload_dir"]
    raw_files = sorted(path for path in upload_dir.rglob("*") if path.is_file())
    before_raw = {str(path): (_sha(path), stat.S_IMODE(path.stat().st_mode)) for path in raw_files}
    db_file = upload_dir.parent / "syn_f07_timeline.sqlite"
    before_db = _sha(db_file)

    response = client.post(
        f"/api/event-timelines/text-candidates?project_id={project_id}",
        json=_body(project_id, baseline["id"], event["id"],
                   baseline_file_id=baseline_file["id"], event_file_id=event_file["id"]),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["read_only"] is True and data["synthetic_only"] is True
    assert [item["event_row_number"] for item in data["candidates"]] == [1, 2, 3, 4, 5]
    by_row = {item["event_row_number"]: item for item in data["candidates"]}
    assert by_row[1]["blocked_reason"] is None
    assert by_row[1]["date_disposition"] == "hit"
    assert by_row[1]["event_file_id"] == event_file["id"]
    assert by_row[1]["text_column"] == "AETERM"
    assert by_row[1]["baseline_file_id"] == baseline_file["id"]
    assert by_row[2]["blocked_reason"] == "negation"
    assert by_row[3]["blocked_reason"] == "negation"
    assert by_row[4]["date_disposition"] == "manual"
    assert by_row[5]["date_disposition"] == "miss"
    assert all(item["subject_id"] != "SYN-999" for item in data["candidates"])
    assert {str(path): (_sha(path), stat.S_IMODE(path.stat().st_mode)) for path in raw_files} == before_raw
    assert _sha(db_file) == before_db
    assert sorted(path for path in upload_dir.rglob("*") if path.is_file()) == raw_files


def test_syn_event_text_02_scope_type_and_syn_guards(timeline_app_env):
    client = timeline_app_env["client"]
    project_id, baseline, _, event, _ = _syn_tables(client)
    other_id, other_baseline, _, other_event, _ = _syn_tables(client, "SYN-OTHER-PROJECT")
    endpoint = f"/api/event-timelines/text-candidates?project_id={project_id}"
    base = _body(project_id, baseline["id"], event["id"])

    cross = client.post(endpoint, json=_body(project_id, baseline["id"], other_event["id"]))
    assert cross.status_code == 404
    mismatch = client.post(endpoint, json=_body(other_id, other_baseline["id"], other_event["id"]))
    assert mismatch.status_code == 422
    assert mismatch.json()["code"] == "PROJECT_SCOPE_REQUIRED"
    wrong_column = client.post(endpoint, json={**base, "text_column": "AESTDT"})
    assert wrong_column.status_code == 422
    assert wrong_column.json()["code"] == "TEXT_COLUMN_REQUIRED"
    unknown_column = client.post(endpoint, json={**base, "text_column": "SECRET"})
    assert unknown_column.status_code == 422
    assert unknown_column.json()["code"] == "UNKNOWN_COLUMN"
    blank = client.post(endpoint, json={**base, "search_term": " "})
    assert blank.status_code == 422
    assert blank.json()["code"] == "EMPTY_SEARCH_TERM"
    non_syn_project = client.post("/api/projects", json={"name": "REAL-PROJECT"}).json()["id"]
    real_base, _ = _upload_table(
        client, project_id=non_syn_project, name="SYN_BASE",
        csv_text="SUBJID,STARTDT\nSYN-001,2025-03-10\n", variables=BASE_VARS,
    )
    real_event, _ = _upload_table(
        client, project_id=non_syn_project, name="SYN_EVENT",
        csv_text="SUBJID,AESTDT,AETERM\nSYN-001,2025-03-15,发热\n", variables=EVENT_VARS,
    )
    blocked = client.post(
        f"/api/event-timelines/text-candidates?project_id={non_syn_project}",
        json=_body(non_syn_project, real_base["id"], real_event["id"]),
    )
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "SYN_ONLY_RECALL"

    non_syn_table, _ = _upload_table(
        client, project_id=project_id, name="OTHER_EVENT_NAME",
        csv_text="SUBJID,AESTDT,AETERM\nSYN-001,2025-03-15,发热\n", variables=EVENT_VARS,
    )
    rejected_table = client.post(endpoint, json=_body(project_id, baseline["id"], non_syn_table["id"]))
    assert rejected_table.status_code == 422
    assert rejected_table.json()["code"] == "SYN_ONLY_RECALL"

    non_syn_baseline, _ = _upload_table(
        client, project_id=project_id, name="SYN_BAD_BASELINE_KEY",
        csv_text="SUBJID,STARTDT\nOTHER-001,2025-03-10\n", variables=BASE_VARS,
    )
    rejected_baseline_key = client.post(endpoint, json=_body(project_id, non_syn_baseline["id"], event["id"]))
    assert rejected_baseline_key.status_code == 422
    assert rejected_baseline_key.json()["code"] == "SYN_ONLY_RECALL"

    non_syn_event_key, _ = _upload_table(
        client, project_id=project_id, name="SYN_BAD_EVENT_KEY",
        csv_text="SUBJID,AESTDT,AETERM\nOTHER-001,2025-03-15,发热\n", variables=EVENT_VARS,
    )
    rejected_event_key = client.post(endpoint, json=_body(project_id, baseline["id"], non_syn_event_key["id"]))
    assert rejected_event_key.status_code == 422
    assert rejected_event_key.json()["code"] == "SYN_ONLY_RECALL"


@pytest.mark.parametrize("match_count, expected_truncated", [(200, False), (201, True)])
def test_text_candidate_limit_reports_only_actual_omission(timeline_app_env, match_count, expected_truncated):
    client = timeline_app_env["client"]
    project_id = client.post("/api/projects", json={"name": "SYN-EVENT-TEXT-LIMIT"}).json()["id"]
    baseline, _ = _upload_table(
        client, project_id=project_id, name="SYN_LIMIT_BASELINE",
        csv_text="SUBJID,STARTDT\nSYN-001,2025-03-10\n", variables=BASE_VARS,
    )
    event_csv = "SUBJID,AESTDT,AETERM\n" + "".join(
        f"SYN-001,2025-03-15,发热记录{i}\n" for i in range(1, match_count + 1)
    )
    event, _ = _upload_table(
        client, project_id=project_id, name="SYN_LIMIT_EVENTS",
        csv_text=event_csv, variables=EVENT_VARS,
    )
    response = client.post(
        f"/api/event-timelines/text-candidates?project_id={project_id}",
        json=_body(project_id, baseline["id"], event["id"]),
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert len(data["candidates"]) == 200
    assert [item["event_row_number"] for item in data["candidates"]] == list(range(1, 201))
    assert data["truncated"] is expected_truncated
