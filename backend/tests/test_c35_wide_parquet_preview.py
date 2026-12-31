"""SYN-PERF-POS/NEG acceptance for wide Parquet preview."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import re
import stat
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile
import app.services.file_parser as parser_module
from app.services.file_parser import FileParser, PreviewCancelled, PreviewValidationError


@pytest.fixture
def wide_parquet(tmp_path: Path):
    rng = np.random.default_rng(3501)
    arrays = {f"SYN_C{index:03d}": pa.array(rng.integers(0, 100000, 20000, dtype=np.int32))
              for index in range(200)}
    path = tmp_path / "SYN-PERF-20K-200.parquet"
    pq.write_table(pa.table(arrays), path, row_group_size=5000, compression="NONE")
    return path


def preview(path: Path, **kwargs):
    return FileParser.read_preview_slice(
        path, file_id="SYN-FILE", file_name=path.name, offset=4990, limit=50, **kwargs
    )


def test_syn_perf_pos_01_exact_projection_metadata_values_and_arrow_bytes(wide_parquet: Path, monkeypatch):
    original_parquet_file = pq.ParquetFile
    read_calls = []
    class TracedParquetFile:
        def __init__(self, *args, **kwargs):
            self.inner = original_parquet_file(*args, **kwargs)
        def __getattr__(self, name):
            return getattr(self.inner, name)
        def read_row_group(self, index, columns=None):
            table = self.inner.read_row_group(index, columns=columns)
            read_calls.append((columns, table.nbytes))
            return table
        def close(self):
            self.inner.close()
    monkeypatch.setattr(parser_module.pq, "ParquetFile", TracedParquetFile)
    start = time.perf_counter()
    names = [f"SYN_C{index:03d}" for index in (1, 7, 19, 91, 199)]
    projected = preview(wide_parquet, projected_columns=list(reversed(names)) + [names[0]])
    projected_ms = (time.perf_counter() - start) * 1000
    projected_calls = list(read_calls)
    read_calls.clear()
    start = time.perf_counter()
    complete = preview(wide_parquet)
    full_ms = (time.perf_counter() - start) * 1000
    full_calls = list(read_calls)
    assert len(projected["rows"]) == 50
    assert [col["name"] for col in projected["columns"]] == names
    assert len(projected["all_columns"]) == projected["total_columns"] == 200
    assert len(projected["column_labels"]) == 200
    for reduced, full in zip(projected["rows"], complete["rows"]):
        assert reduced == {name: full[name] for name in names}
    assert len(projected_calls) == len(full_calls) == 2
    assert all(columns == names for columns, _ in projected_calls)
    full_bytes = sum(size for _, size in full_calls)
    projected_bytes = sum(size for _, size in projected_calls)
    assert projected_bytes <= full_bytes * 0.10, (projected_bytes, full_bytes)
    print(f"SYN-PERF-POS-01 Arrow bytes {full_bytes} -> {projected_bytes}; "
          f"wall ms projected={projected_ms:.3f}, full={full_ms:.3f} (record only)")


def test_syn_perf_neg_01_invalid_projection_and_filter_intersection(wide_parquet: Path):
    with pytest.raises(PreviewValidationError, match="Unknown"):
        preview(wide_parquet, projected_columns=["SYN_UNKNOWN"])
    with pytest.raises(PreviewValidationError, match="count"):
        preview(wide_parquet, projected_columns=["SYN_C001"] * 501)
    with pytest.raises(PreviewValidationError, match="count"):
        preview(wide_parquet, projected_columns=[])
    result = preview(wide_parquet, projected_columns=["SYN_C199", "SYN_C001"], column_filter="001")
    assert [c["name"] for c in result["columns"]] == ["SYN_C001"]
    assert all(list(row) == ["SYN_C001"] for row in result["rows"])


def test_syn_perf_pos_01_arrow_value_semantics(tmp_path: Path):
    path = tmp_path / "SYN-TYPES.parquet"
    pq.write_table(pa.table({
        "SYN_DATE": pa.array([date(2026, 1, 1), None]),
        "SYN_TS": pa.array([datetime(2026, 1, 1, 12, 3), None]),
        "SYN_DECIMAL": pa.array([Decimal("0.125"), None], type=pa.decimal128(8, 3)),
        "SYN_FLOAT": pa.array([float("nan"), float("inf")]),
        "SYN_BOOL": pa.array([True, None]),
    }), path)
    body = FileParser.read_preview_slice(path, file_id="SYN-TYPES", file_name=path.name)
    assert body["rows"][0] == {
        "SYN_DATE": "2026-01-01", "SYN_TS": "2026-01-01 12:03:00",
        "SYN_DECIMAL": 0.125, "SYN_FLOAT": None, "SYN_BOOL": True,
    }
    assert body["rows"][1] == {name: None for name in body["rows"][0]}
    assert next(col for col in body["all_columns"] if col["name"] == "SYN_BOOL")["data_type"] == "categorical"


def test_syn_perf_pos_01_nullable_integer_preserves_legacy_wire_type(tmp_path: Path):
    path = tmp_path / "SYN-NULLABLE.parquet"
    pq.write_table(pa.table({
        "SYN_I": pa.array([1, None, 3], type=pa.int64()),
        "SYN_F": pa.array([0.5, 1.5, 2.5]),
    }), path)
    actual = FileParser.read_preview_slice(path, file_id="SYN-I", file_name=path.name)
    old_frame = FileParser._read_parquet_window(path, offset=0, limit=50)[0]
    legacy = [
        {name: FileParser.convert_to_serializable(value) for name, value in row.items()}
        for _, row in old_frame.iterrows()
    ]
    assert actual["rows"] == legacy
    assert type(actual["rows"][0]["SYN_I"]) is float
    projected = FileParser.read_preview_slice(
        path, file_id="SYN-I", file_name=path.name, projected_columns=["SYN_I"]
    )
    assert projected["rows"] == [{"SYN_I": 1.0}, {"SYN_I": None}, {"SYN_I": 3.0}]
    assert type(projected["rows"][0]["SYN_I"]) is float


def test_syn_perf_neg_02_cancellation_between_groups_and_legacy_csv(tmp_path: Path, wide_parquet: Path):
    before = hashlib.sha256(wide_parquet.read_bytes()).hexdigest()
    checks = 0
    def disconnect():
        nonlocal checks
        checks += 1
        return checks == 2
    with pytest.raises(PreviewCancelled):
        preview(wide_parquet, projected_columns=["SYN_C001"], should_cancel=disconnect)
    assert checks == 2
    assert hashlib.sha256(wide_parquet.read_bytes()).hexdigest() == before
    csv_path = tmp_path / "SYN-LEGACY.csv"
    csv_path.write_bytes(b"SYN_ID,SYN_VALUE\n001,2\n002,3\n")
    old = FileParser.read_preview_slice(csv_path, file_id="SYN-CSV", file_name=csv_path.name)
    assert len(old["rows"]) == 2
    assert [c["name"] for c in old["all_columns"]] == ["SYN_ID", "SYN_VALUE"]
    assert csv_path.read_bytes() == b"SYN_ID,SYN_VALUE\n001,2\n002,3\n"
    with pytest.raises(PreviewValidationError, match="Parquet"):
        FileParser.read_preview_slice(csv_path, file_id="SYN-CSV", file_name=csv_path.name,
                                      projected_columns=["SYN_ID"])
    with pytest.raises(PreviewValidationError, match="Parquet"):
        FileParser.read_preview_slice(csv_path, file_id="SYN-CSV", file_name=csv_path.name,
                                      metadata_only=True)


@pytest.fixture
def api_env(tmp_path: Path, monkeypatch):
    import app.config as app_config
    import app.routers.datasets as datasets_router
    from app.harness.workspace_guard import WorkspaceGuard

    upload = tmp_path / "uploads"
    upload.mkdir(exist_ok=True)
    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload)
    engine = create_engine(f"sqlite:///{tmp_path / 'syn.sqlite'}", connect_args={"check_same_thread": False})
    init_db(engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    app = create_app(static_dir=tmp_path / "none")
    def db_override():
        with Session() as db:
            yield db
    app.dependency_overrides[get_db] = db_override
    with TestClient(app) as client:
        yield client, upload, datasets_router, Session
    WorkspaceGuard.unlock_for_deletion(upload)
    engine.dispose()


def test_syn_perf_api_projection_timing_busy_scope_and_raw(api_env, tmp_path: Path, monkeypatch):
    client, upload, router, _ = api_env
    project = client.post("/api/projects", json={"name": "SYN-C35"}).json()["id"]
    dataset = client.post("/api/datasets", json={"name": "SYN-WIDE", "project_id": project}).json()["id"]
    source = tmp_path / "SYN-API.parquet"
    pq.write_table(pa.table({"SYN_A": [1, 2], "SYN_B": [3, 4]}), source)
    uploaded = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files=[("files", (source.name, io.BytesIO(source.read_bytes()), "application/octet-stream"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    file_id = uploaded.json()[0]["id"]
    raw = upload / dataset / uploaded.json()[0]["file_name"]
    before = hashlib.sha256(raw.read_bytes()).hexdigest()
    url = f"/api/datasets/{dataset}/files/{file_id}/preview?project_id={project}"
    response = client.get(url + "&projected_columns=SYN_B&projected_columns=SYN_B")
    assert response.status_code == 200, response.text
    body = response.json()
    assert [col["name"] for col in body["columns"]] == ["SYN_B"]
    assert len(body["all_columns"]) == body["total_columns"] == 2
    assert body["rows"] == [{"SYN_B": 3}, {"SYN_B": 4}]
    old_request = client.get(url)
    assert old_request.status_code == 200
    assert old_request.json()["rows"] == [{"SYN_A": 1, "SYN_B": 3}, {"SYN_A": 2, "SYN_B": 4}]
    dataset_route = client.get(
        f"/api/datasets/{dataset}/preview?project_id={project}&projected_columns=SYN_A"
    )
    assert dataset_route.status_code == 200
    assert dataset_route.json()["rows"] == [{"SYN_A": 1}, {"SYN_A": 2}]
    timing = response.headers["Server-Timing"]
    assert re.fullmatch(r"scope;dur=[\d.]+, read;dur=[\d.]+, total;dur=[\d.]+", timing)
    assert all(secret not in timing for secret in (source.name, "SYN_A", "SYN_B", str(raw)))
    metadata = client.get(url + "&metadata_only=true")
    assert metadata.status_code == 200 and metadata.json()["metadata_only"]
    assert metadata.json()["rows"] == [] and len(metadata.json()["all_columns"]) == 2
    csv_upload = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files=[("files", ("SYN-LEGACY.csv", io.BytesIO(b"SYN_ID,SYN_VALUE\n001,2\n"), "text/csv"))],
    )
    assert csv_upload.status_code == 200
    csv_file_id = csv_upload.json()[0]["id"]
    csv_url = f"/api/datasets/{dataset}/files/{csv_file_id}/preview?project_id={project}"
    assert client.get(csv_url + "&metadata_only=true").status_code == 422
    assert client.get(csv_url + "&projected_columns=SYN_ID").status_code == 422
    assert client.get(url + "&projected_columns=SYN_UNKNOWN").status_code == 422
    assert client.get(url + "&" + "&".join("projected_columns=SYN_A" for _ in range(501))).status_code == 422
    assert client.get(f"/api/datasets/{dataset}/preview?project_id={project}&file_id=..%2Fsecret").status_code == 422
    other = client.post("/api/projects", json={"name": "SYN-OTHER"}).json()["id"]
    assert client.get(url.replace(project, other)).status_code == 404
    class Busy:
        def acquire(self, blocking=False):
            return False
    monkeypatch.setattr(router, "_PREVIEW_READ_SLOTS", Busy())
    busy = client.get(url)
    assert busy.status_code == 503 and busy.json()["detail"] == "PREVIEW_BUSY"
    assert busy.headers["Retry-After"] == "1"
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == before
    assert stat.S_IMODE(raw.stat().st_mode) == 0o444


def test_syn_perf_neg_01_dispatch_failure_releases_all_slots(api_env, monkeypatch):
    client, _, router, _ = api_env
    project = client.post("/api/projects", json={"name": "SYN-DISPATCH"}).json()["id"]
    dataset = client.post("/api/datasets", json={"name": "SYN-DISPATCH", "project_id": project}).json()["id"]
    data = io.BytesIO()
    pq.write_table(pa.table({"SYN_X": [1, 2]}), data)
    uploaded = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files=[("files", ("SYN-DISPATCH.parquet", io.BytesIO(data.getvalue()), "application/octet-stream"))],
    )
    assert uploaded.status_code == 200
    file_id = uploaded.json()[0]["id"]
    class RejectedExecutor:
        def submit(self, *args):
            raise RuntimeError("SYN dispatch rejection")
    slots = threading.BoundedSemaphore(4)
    monkeypatch.setattr(router, "_PREVIEW_READ_SLOTS", slots)
    monkeypatch.setattr(router, "_PREVIEW_EXECUTOR", RejectedExecutor())
    result = client.get(f"/api/datasets/{dataset}/files/{file_id}/preview?project_id={project}")
    assert result.status_code == 503 and result.json()["detail"] == "PREVIEW_BUSY"
    assert all(slots.acquire(blocking=False) for _ in range(4))
    assert not slots.acquire(blocking=False)
    for _ in range(4):
        slots.release()


def test_syn_perf_neg_01_real_four_reader_limit_and_recovery(api_env, tmp_path: Path, monkeypatch):
    client, _, router, _ = api_env
    project = client.post("/api/projects", json={"name": "SYN-CONCURRENT"}).json()["id"]
    dataset = client.post("/api/datasets", json={"name": "SYN-CONCURRENT", "project_id": project}).json()["id"]
    source = tmp_path / "SYN-CONCURRENT.parquet"
    pq.write_table(pa.table({"SYN_X": [1, 2]}), source)
    uploaded = client.post(
        f"/api/datasets/{dataset}/files?project_id={project}",
        files=[("files", (source.name, io.BytesIO(source.read_bytes()), "application/octet-stream"))],
    )
    assert uploaded.status_code == 200
    url = f"/api/datasets/{dataset}/files/{uploaded.json()[0]['id']}/preview?project_id={project}"
    original = FileParser.read_preview_slice
    gate = threading.Event()
    ready = threading.Event()
    lock = threading.Lock()
    entered = 0
    def blocking(*args, **kwargs):
        nonlocal entered
        with lock:
            entered += 1
            if entered == 4:
                ready.set()
        assert gate.wait(timeout=10)
        return original(*args, **kwargs)
    monkeypatch.setattr(FileParser, "read_preview_slice", blocking)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(client.get, url) for _ in range(4)]
        try:
            assert ready.wait(timeout=10)
            busy = client.get(url)
            assert busy.status_code == 503 and busy.headers["Retry-After"] == "1"
        finally:
            gate.set()
        assert all(future.result(timeout=10).status_code == 200 for future in futures)
    assert client.get(url).status_code == 200
    assert entered == 5


@pytest.mark.parametrize("cancel_mode", ["disconnect", "request_cancel"])
def test_syn_perf_neg_02_route_disconnect_closes_handle_and_releases_slot(api_env, tmp_path: Path, monkeypatch, cancel_mode):
    client, upload, router, Session = api_env
    project = client.post("/api/projects", json={"name": "SYN-DISCONNECT"}).json()["id"]
    dataset_id = client.post("/api/datasets", json={"name": "SYN-DISCONNECT", "project_id": project}).json()["id"]
    source = tmp_path / "SYN-DISCONNECT.parquet"
    pq.write_table(pa.table({"SYN_X": [1, 2, 3, 4]}), source, row_group_size=2)
    uploaded = client.post(
        f"/api/datasets/{dataset_id}/files?project_id={project}",
        files=[("files", (source.name, io.BytesIO(source.read_bytes()), "application/octet-stream"))],
    )
    assert uploaded.status_code == 200
    file_id = uploaded.json()[0]["id"]
    raw = upload / dataset_id / uploaded.json()[0]["file_name"]
    digest = hashlib.sha256(raw.read_bytes()).hexdigest()
    entered = threading.Event()
    release_read = threading.Event()
    close_event = threading.Event()
    closed = []
    original_parquet_file = pq.ParquetFile
    class TracedParquetFile:
        def __init__(self, *args, **kwargs):
            self.inner = original_parquet_file(*args, **kwargs)
        def __getattr__(self, name):
            return getattr(self.inner, name)
        def read_row_group(self, index, columns=None):
            entered.set()
            assert release_read.wait(timeout=10)
            return self.inner.read_row_group(index, columns=columns)
        def close(self):
            closed.append(True)
            self.inner.close()
            close_event.set()
    monkeypatch.setattr(parser_module.pq, "ParquetFile", TracedParquetFile)
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(router, "_PREVIEW_READ_SLOTS", slots)
    class DisconnectedRequest:
        async def is_disconnected(self):
            return cancel_mode == "disconnect" and entered.is_set()
    async def run():
        with Session() as db:
            dataset = db.query(Dataset).filter(Dataset.id == dataset_id).one()
            dataset_file = db.query(DatasetFile).filter(DatasetFile.id == file_id).one()
            task = asyncio.create_task(router._build_paginated_dataset_preview(
                db, request=DisconnectedRequest(), response=Response(), dataset=dataset,
                dataset_file=dataset_file, offset=1, limit=3, projected_columns=["SYN_X"],
            ))
            assert await asyncio.to_thread(entered.wait, 10)
            if cancel_mode == "request_cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                release_read.set()
            else:
                await asyncio.sleep(0.1)
                release_read.set()
                with pytest.raises(HTTPException) as exc:
                    await task
                assert exc.value.status_code == 499
    asyncio.run(run())
    assert close_event.wait(timeout=10)
    assert closed == [True]
    assert slots.acquire(blocking=False)
    slots.release()
    assert hashlib.sha256(raw.read_bytes()).hexdigest() == digest
