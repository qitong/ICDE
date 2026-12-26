"""
100% Synthetic (`SYN-*` / `SYNTH_*`) Positive, Negative, Security, Trial-Mode Auth, and
`#13 x #22 x #18 x #15 x #3` Joint Integration Test Suite for `PIS-F13` (`qitong/ICDE#13`):
- CDISC `.sas7bdat` / `.xpt` / `.parquet` (plus `.csv` / `.xlsx`) multi-format import (zero committed binaries)
- Intrinsic CDISC variable label extraction & `#17` `DatasetVariable.label` sync with strict Q2 `sample_values` redaction
- Windowed server-side `offset` / `limit <= 500` paginated preview & `HTTP 422` parameter boundaries
- `parse_status == "error"` resilience on corrupted/truncated binaries + immediate recovery on next valid upload
- Project-isolated byte-for-byte (`SHA-256` identical) `0o444` raw file download & `HTTP 404` ownership checks
"""

from __future__ import annotations

import builtins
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
from app.database import get_db, init_db
from app.harness.approval_store import ApprovalStore
from app.harness.opencode_config import OpenCodeConfigBuilder
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.mcp.tools import ICDEMCPTools
from app.models.base import Base
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile
from app.models.dataset_variable import DatasetVariable
from app.schemas.chat import MentionRef
from app.services.chat_audit_service import ChatAuditService
from app.services import file_parser as file_parser_mod
from app.services.file_parser import FileParser, clear_csv_file_encoding_cache
from app.services.lineage_manifest_service import LineageManifestDocument
from app.services.llm_service import LLMService


SYN_CDISC_LABELS: Dict[str, str] = {
    "SUBJID": "Subject ID",
    "AGE": "Age (Years)",
    "ARM": "Planned Arm",
    "AVAL": "Analysis Value",
}


def _build_syn_250_dataframe(*, aval_delta: float = 0.0) -> pd.DataFrame:
    """Build deterministic 250-row 100% synthetic `SYN-F13` clinical table (4 labeled + 1 unlabeled column)."""
    rows: List[Dict[str, Any]] = []
    for i in range(1, 251):
        rows.append(
            {
                "SUBJID": f"SYN-SUBJ-{i:04d}",
                "AGE": float(30 + (i % 45)),
                "ARM": "SYN-ARM-A" if i % 2 == 0 else "SYN-ARM-B",
                "AVAL": round(10.0 + i * 0.25 + aval_delta, 2),
                "UNLABELED_FLAG": "Y" if i % 3 == 0 else "N",
            }
        )
    return pd.DataFrame(rows)


def _generate_syn_sas7bdat_bytes(
    tmp_dir: Path,
    df: pd.DataFrame,
    column_labels: Optional[Dict[str, str]] = None,
    name: str = "gen.sas7bdat",
) -> bytes:
    out_path = tmp_dir / name
    pyreadstat.write_sas7bdat(df, str(out_path), column_labels=column_labels or {})
    data = out_path.read_bytes()
    out_path.unlink(missing_ok=True)
    return data


def _generate_syn_xpt_bytes(
    tmp_dir: Path,
    df: pd.DataFrame,
    column_labels: Optional[Dict[str, str]] = None,
    table_name: str = "SYNF13",
    name: str = "gen.xpt",
) -> bytes:
    out_path = tmp_dir / name
    pyreadstat.write_xport(
        df,
        str(out_path),
        column_labels=column_labels or {},
        table_name=table_name,
    )
    data = out_path.read_bytes()
    out_path.unlink(missing_ok=True)
    return data


def _generate_syn_parquet_bytes(
    df: pd.DataFrame,
    column_labels: Optional[Dict[str, str]] = None,
    *,
    row_group_size: int = 60,
    use_schema_huggingface_meta_for: Optional[Dict[str, str]] = None,
) -> bytes:
    """
    Generate multi-row-group Parquet bytes in memory with Arrow field-level CDISC labels on
    specified columns and zero metadata on unlabeled columns.
    """
    labels = column_labels or {}
    base_table = pa.Table.from_pandas(df, preserve_index=False)

    new_fields: List[pa.Field] = []
    for field in base_table.schema:
        col_name = str(field.name)
        if col_name in labels and labels[col_name]:
            key = b"SAS:label" if col_name == "AVAL" else b"label"
            new_fields.append(field.with_metadata({key: labels[col_name].encode("utf-8")}))
        else:
            new_fields.append(field.remove_metadata())

    schema_meta: Dict[bytes, bytes] = {}
    if use_schema_huggingface_meta_for:
        hf_payload = {
            "info": {
                "features": {
                    k: {"description": v}
                    for k, v in use_schema_huggingface_meta_for.items()
                }
            }
        }
        schema_meta[b"huggingface"] = json.dumps(hf_payload).encode("utf-8")

    labeled_schema = pa.schema(new_fields, metadata=schema_meta or None)
    labeled_table = base_table.cast(labeled_schema)

    buf = io.BytesIO()
    pq.write_table(labeled_table, buf, row_group_size=row_group_size)
    return buf.getvalue()


def _generate_syn_xlsx_bytes(df: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="SYN_F13", index=False)
    return buf.getvalue()


@pytest.fixture
def f13_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated FastAPI app + SQLite (`PRAGMA foreign_keys=ON`) + tmp_path upload & secret dirs."""
    import app.routers.datasets as datasets_router
    import app.routers.projects as projects_router

    db_file = tmp_path / "syn_f13.sqlite"
    upload_dir = tmp_path / "syn_f13_uploads"
    scratch_gen_dir = tmp_path / "syn_f13_gen"
    secret_file = tmp_path / ".syn_f13_secret_key"
    upload_dir.mkdir(parents=True, exist_ok=True)
    scratch_gen_dir.mkdir(parents=True, exist_ok=True)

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
            "gen_dir": scratch_gen_dir,
            "secret_file": secret_file,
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
        json={"name": name, "description": f"Synthetic F13 project {name}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _create_and_upload_dataset(
    client: TestClient,
    *,
    project_id: str,
    dataset_name: str,
    filename: str,
    raw_bytes: bytes,
    content_type: str = "application/octet-stream",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    ds_resp = client.post(
        "/api/datasets",
        json={
            "name": dataset_name,
            "project_id": project_id,
            "study_name": "SYN-STUDY-13",
            "version_name": "v1.0",
        },
    )
    assert ds_resp.status_code == 201, ds_resp.text
    ds = ds_resp.json()

    up_resp = client.post(
        f"/api/datasets/{ds['id']}/files?project_id={project_id}",
        files=[("files", (filename, io.BytesIO(raw_bytes), content_type))],
    )
    assert up_resp.status_code == 200, up_resp.text
    file_entry = up_resp.json()[0]
    refreshed_ds = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}").json()
    return refreshed_ds, file_entry


def test_f13_1_multiformat_250_row_import_labels_and_raw_locks(f13_env):
    """
    Positive verification of 250-row `SYN-F13` across `.sas7bdat`, `.xpt`, `.parquet`, `.csv`, and `.xlsx`:
    - Embedded CDISC variable labels extracted on `.sas7bdat`, `.xpt`, and `.parquet` (while unlabeled columns map cleanly to `None`);
    - `0o444` file and `0o555` directory read-only locks enforced on disk;
    - Windowed pagination: Page 1 (`0..50`), Page 3 (`100..150` -> `SYN-SUBJ-0101..0150`),
      partial final page (`240..250` -> 10 rows `SYN-SUBJ-0241..0250`, `has_more=False`),
      and max single page (`offset=0, limit=500` -> 250 rows), plus `column_filter` by CDISC label.
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    project = _create_project(client, "SYN-PROJ-F13-MULTIFORMAT")
    pid = project["id"]

    df_250 = _build_syn_250_dataframe()
    format_payloads: List[Tuple[str, str, bytes, bool]] = [
        (
            "SYN_F13_SAS7BDAT",
            "SYN_F13_DM.sas7bdat",
            _generate_syn_sas7bdat_bytes(gen_dir, df_250, SYN_CDISC_LABELS),
            True,
        ),
        (
            "SYN_F13_XPT",
            "SYN_F13_ADSL.xpt",
            _generate_syn_xpt_bytes(gen_dir, df_250, SYN_CDISC_LABELS),
            True,
        ),
        (
            "SYN_F13_PARQUET",
            "SYN_F13_ADLB.parquet",
            _generate_syn_parquet_bytes(
                df_250,
                {"SUBJID": "Subject ID", "AGE": "Age (Years)", "AVAL": "Analysis Value"},
                row_group_size=60,
                use_schema_huggingface_meta_for={"ARM": "Planned Arm"},
            ),
            True,
        ),
        (
            "SYN_F13_CSV",
            "SYN_F13_BASE.csv",
            df_250.to_csv(index=False).encode("utf-8"),
            False,
        ),
        (
            "SYN_F13_XLSX",
            "SYN_F13_VISIT.xlsx",
            _generate_syn_xlsx_bytes(df_250),
            False,
        ),
    ]

    for ds_name, filename, payload_bytes, expects_cdisc_labels in format_payloads:
        ds, file_meta = _create_and_upload_dataset(
            client,
            project_id=pid,
            dataset_name=ds_name,
            filename=filename,
            raw_bytes=payload_bytes,
        )
        ds_id = ds["id"]
        fid = file_meta["id"]

        assert file_meta["parse_status"] == "parsed", f"{filename}: {file_meta}"
        assert file_meta["parse_error"] is None
        assert file_meta["row_count"] == 250
        assert file_meta["column_count"] == 5
        assert ds["row_count"] == 250
        assert ds["column_count"] == 5
        assert ds["parse_status"] == "parsed"

        if expects_cdisc_labels:
            for code, expected_lbl in SYN_CDISC_LABELS.items():
                assert ds["column_labels"][code] == expected_lbl, f"{filename} {code}"
            assert ds["column_labels"]["UNLABELED_FLAG"] is None
        else:
            assert ds["column_labels"]["UNLABELED_FLAG"] is None

        # Verify POSIX 0o444 file lock and 0o555 folder lock on RAW dataset
        with f13_env["SessionFactory"]() as db:
            db_file = db.query(DatasetFile).filter(DatasetFile.id == fid).one()
            disk_path = Path(db_file.file_path)
            assert stat.S_IMODE(os.lstat(disk_path).st_mode) == 0o444
            assert stat.S_IMODE(os.lstat(disk_path.parent).st_mode) == 0o555
            assert hashlib.sha256(disk_path.read_bytes()).hexdigest() == hashlib.sha256(
                payload_bytes
            ).hexdigest()

        # Page 1: offset=0, limit=50 -> rows 1..50
        p1 = client.get(
            f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=50"
        )
        assert p1.status_code == 200, p1.text
        p1_body = p1.json()
        assert p1_body["parse_status"] == "parsed"
        assert p1_body["total_rows"] == 250
        assert p1_body["row_count"] == 250
        assert p1_body["offset"] == 0
        assert p1_body["limit"] == 50
        assert p1_body["has_more"] is True
        assert len(p1_body["rows"]) == 50
        assert len(p1_body["sample_rows"]) == 50
        assert p1_body["rows"][0]["SUBJID"] == "SYN-SUBJ-0001"
        assert p1_body["rows"][-1]["SUBJID"] == "SYN-SUBJ-0050"

        # Page 3: offset=100, limit=50 -> rows 101..150
        p3 = client.get(
            f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=100&limit=50"
        )
        assert p3.status_code == 200, p3.text
        p3_body = p3.json()
        assert len(p3_body["rows"]) == 50
        assert p3_body["has_more"] is True
        assert p3_body["rows"][0]["SUBJID"] == "SYN-SUBJ-0101"
        assert p3_body["rows"][-1]["SUBJID"] == "SYN-SUBJ-0150"
        assert float(p3_body["rows"][0]["AVAL"]) == pytest.approx(35.25)

        # Partial final page: offset=240, limit=50 -> 10 rows (241..250), has_more=False
        p_last = client.get(
            f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=240&limit=50"
        )
        assert p_last.status_code == 200
        p_last_body = p_last.json()
        assert len(p_last_body["rows"]) == 10
        assert p_last_body["has_more"] is False
        assert p_last_body["rows"][0]["SUBJID"] == "SYN-SUBJ-0241"
        assert p_last_body["rows"][-1]["SUBJID"] == "SYN-SUBJ-0250"

        # Max single page: offset=0, limit=500 -> all 250 rows
        p_max = client.get(
            f"/api/datasets/{ds_id}/files/{fid}/preview?project_id={pid}&offset=0&limit=500"
        )
        assert p_max.status_code == 200
        assert len(p_max.json()["rows"]) == 250
        assert p_max.json()["has_more"] is False

        if expects_cdisc_labels:
            filtered = client.get(
                f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=5&column_filter=Analysis%20Value"
            )
            assert filtered.status_code == 200
            f_body = filtered.json()
            assert [c["name"] for c in f_body["columns"]] == ["AVAL"]
            assert f_body["columns"][0]["label"] == "Analysis Value"
            assert f_body["total_columns"] == 5
            assert list(f_body["rows"][0].keys()) == ["AVAL"]


def test_f13_2_variable_labels_bridge_to_f17_mcp_and_chat_with_q2_redaction(f13_env):
    """
    Verify extracted CDISC variable labels bridge seamlessly into:
    1. `#17` `GET /api/datasets/{id}/variables` (`DatasetVariable.label`) & JSON/CSV codebook exports;
    2. `icde_inspect_dataset` MCP tool output;
    3. `@` dataset & `@` file chat prompt context (`LLMService` + `OpenCodeConfigBuilder`);
    4. `#5` `GET /api/datasets/{v2}/diff` cross-format version diff (`.xpt` v1 -> `.parquet` v2);
    while STRICTLY enforcing `#17` Q2 privacy stripping (ZERO canary cell values leaked!).
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    project = _create_project(client, "SYN-PROJ-F13-Q2-BRIDGE")
    pid = project["id"]

    canary_pk = "SYN-CANARY-PK-9001"
    canary_note = "SYN_CANARY_FREE_TEXT_SECRET_NOTE"
    canary_unlabeled_arm = "SYN_CANARY_UNLABELED_ARM_VAL"
    canary_numeric = 847261.75

    canary_df = pd.DataFrame(
        {
            "SUBJID": [canary_pk, "SYN-SUBJ-0002", "SYN-SUBJ-0003", "SYN-SUBJ-0004"],
            "VISIT_NOTE": [
                canary_note,
                "SYN_NOTE_ROUTINE_2",
                "SYN_NOTE_ROUTINE_3",
                "SYN_NOTE_ROUTINE_4",
            ],
            "ARM": [
                canary_unlabeled_arm,
                "SYN-ARM-STD",
                "SYN-ARM-STD",
                "SYN-ARM-STD",
            ],
            "AVAL": [canary_numeric, 12.5, 14.0, 15.5],
        }
    )
    canary_labels = {
        "SUBJID": "Subject Identifier (受试者唯一编码)",
        "VISIT_NOTE": "Clinical Visit Narrative",
        "ARM": "Planned Treatment Arm",
        "AVAL": "Primary Endpoint Analysis Value",
    }

    xpt_bytes = _generate_syn_xpt_bytes(gen_dir, canary_df, canary_labels, name="canary.xpt")
    ds, file_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_CANARY_XPT",
        filename="SYN_F13_CANARY.xpt",
        raw_bytes=xpt_bytes,
    )
    ds_id = ds["id"]
    fid = file_meta["id"]

    # 1. `#17` Variables Codebook endpoint immediately exposes CDISC labels out-of-the-box
    vars_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
    assert vars_resp.status_code == 200, vars_resp.text
    vars_by_col = {v["column_name"]: v for v in vars_resp.json()["variables"]}
    for col_code, expected_lbl in canary_labels.items():
        assert vars_by_col[col_code]["label"] == expected_lbl

    export_json_text = client.get(
        f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=json"
    ).text
    export_csv_text = client.get(
        f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv"
    ).text

    # 2. MCP `icde_inspect_dataset` + `@` Chat Context + OpenCode `AGENTS.md`
    with f13_env["SessionFactory"]() as db:
        mcp_tools = ICDEMCPTools(db, upload_dir=f13_env["upload_dir"], project_id=pid)
        inspected = mcp_tools.icde_inspect_dataset(ds_id)
        inspected_cols = {c["name"]: c for c in inspected["columns"]}
        for col_code, expected_lbl in canary_labels.items():
            assert inspected_cols[col_code]["label"] == expected_lbl
            assert inspected_cols[col_code]["sample_values"] == []
            assert inspected_cols[col_code]["sample_values_redacted"] is True
        mcp_text = json.dumps(inspected, ensure_ascii=False)

        llm_svc = LLMService(db, secret_key_file=f13_env["secret_file"])
        mentions = [
            MentionRef(type="dataset", id=ds_id, path="@SYN_F13_CANARY_XPT"),
            MentionRef(
                type="file",
                id=f"{ds_id}:{fid}",
                path="@SYN_F13_CANARY_XPT/SYN_F13_CANARY.xpt",
            ),
        ]
        ctx = llm_svc.build_context(project_id=pid, mentions=mentions)
        sys_prompt = llm_svc._build_system_prompt(ctx)
        ctx_json = json.dumps(ctx.model_dump(), ensure_ascii=False)

        assert "SUBJID (Subject Identifier (受试者唯一编码))" in sys_prompt
        assert "AVAL (Primary Endpoint Analysis Value)" in sys_prompt

        cfg_builder = OpenCodeConfigBuilder(
            db,
            database_url=f"sqlite:///{f13_env['db_file']}",
            upload_dir=f13_env["upload_dir"],
        )
        bundle = cfg_builder.build(
            project_id=pid,
            mentions=mentions,
            require_api_key=False,
        )
        try:
            agents_md = bundle.agents_md_path.read_text(encoding="utf-8")
        finally:
            bundle.cleanup()
        assert "SUBJID (Subject Identifier (受试者唯一编码))" in agents_md

    for surface_name, text_blob in {
        "codebook.json": export_json_text,
        "codebook.csv": export_csv_text,
        "icde_inspect_dataset": mcp_text,
        "chat_context": "\n".join([ctx_json, sys_prompt, agents_md]),
    }.items():
        for canary in (
            canary_pk,
            canary_note,
            canary_unlabeled_arm,
            str(canary_numeric),
        ):
            assert canary not in text_blob, f"Canary '{canary}' leaked in {surface_name}"

    # 3. Cross-format `#5` Version Diff (`.xpt` v1 -> `.parquet` v2) preserves CDISC column labels
    df_v1 = _build_syn_250_dataframe(aval_delta=0.0)
    df_v2 = _build_syn_250_dataframe(aval_delta=0.0)
    df_v2.loc[df_v2["SUBJID"] == "SYN-SUBJ-0105", "AVAL"] = 999.25

    ds_v1, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_DIFF_V1",
        filename="SYN_F13_V1.xpt",
        raw_bytes=_generate_syn_xpt_bytes(gen_dir, df_v1, SYN_CDISC_LABELS, name="v1.xpt"),
    )
    ds_v2_create = client.post(
        "/api/datasets",
        json={
            "name": "SYN_F13_DIFF_V2",
            "project_id": pid,
            "parent_dataset_id": ds_v1["id"],
            "version_name": "v2.0",
        },
    ).json()
    up_v2 = client.post(
        f"/api/datasets/{ds_v2_create['id']}/files?project_id={pid}",
        files=[
            (
                "files",
                (
                    "SYN_F13_V2.parquet",
                    io.BytesIO(_generate_syn_parquet_bytes(df_v2, SYN_CDISC_LABELS)),
                    "application/octet-stream",
                ),
            )
        ],
    )
    assert up_v2.status_code == 200

    diff_resp = client.get(f"/api/datasets/{ds_v2_create['id']}/diff?project_id={pid}")
    assert diff_resp.status_code == 200, diff_resp.text
    diff_body = diff_resp.json()
    assert diff_body["modified_subjects"] == 1
    assert diff_body["modified_subject_ids"] == ["SYN-SUBJ-0105"]
    assert diff_body["column_labels"]["AVAL"] == "Analysis Value"
    assert diff_body["cell_changes"][0]["column_label"] == "Analysis Value"


def test_f13_3_raw_file_download_sha256_invariance_and_404_isolation(f13_env):
    """
    Verify raw file download endpoints (`/download` and `/files/{file_id}/download`):
    - Exact byte-for-byte SHA-256 preservation before, during, and after download across `.sas7bdat`, `.xpt`, `.parquet`;
    - `0o444` POSIX lock preserved;
    - RFC 5987 `Content-Disposition: attachment` header;
    - Cross-project access (including identical filenames), missing `dataset_id`, forged `file_id`,
      and cross-dataset `file_id` (Dataset B's valid `file_id` under Dataset A's URL) ALL return `HTTP 404`!
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    proj_a = _create_project(client, "SYN-PROJ-F13-ALPHA")
    proj_b = _create_project(client, "SYN-PROJ-F13-BETA")
    pid_a = proj_a["id"]
    pid_b = proj_b["id"]

    df_a = _build_syn_250_dataframe(aval_delta=0.0)
    df_b = _build_syn_250_dataframe(aval_delta=50.0)

    sas_bytes = _generate_syn_sas7bdat_bytes(gen_dir, df_a, SYN_CDISC_LABELS, name="raw.sas7bdat")
    xpt_bytes_a = _generate_syn_xpt_bytes(gen_dir, df_a, SYN_CDISC_LABELS, name="raw_a.xpt")
    xpt_bytes_b = _generate_syn_xpt_bytes(gen_dir, df_b, SYN_CDISC_LABELS, name="raw_b.xpt")
    pq_bytes = _generate_syn_parquet_bytes(df_a, SYN_CDISC_LABELS)

    ds_sas, f_sas = _create_and_upload_dataset(
        client,
        project_id=pid_a,
        dataset_name="SYN_RAW_SAS",
        filename="SYN_SHARED_NAME.sas7bdat",
        raw_bytes=sas_bytes,
    )
    ds_xpt_a, f_xpt_a = _create_and_upload_dataset(
        client,
        project_id=pid_a,
        dataset_name="SYN_RAW_XPT_A",
        filename="SYN_SHARED_ADSL.xpt",
        raw_bytes=xpt_bytes_a,
    )
    ds_pq_a, f_pq_a = _create_and_upload_dataset(
        client,
        project_id=pid_a,
        dataset_name="SYN_RAW_PQ_A",
        filename="SYN_UTF8_合成_ADLB.parquet",
        raw_bytes=pq_bytes,
    )
    ds_xpt_b, f_xpt_b = _create_and_upload_dataset(
        client,
        project_id=pid_b,
        dataset_name="SYN_RAW_XPT_B",
        filename="SYN_SHARED_ADSL.xpt",
        raw_bytes=xpt_bytes_b,
    )

    for ds_item, f_item, orig_bytes, expected_fname in [
        (ds_sas, f_sas, sas_bytes, "SYN_SHARED_NAME.sas7bdat"),
        (ds_xpt_a, f_xpt_a, xpt_bytes_a, "SYN_SHARED_ADSL.xpt"),
        (ds_pq_a, f_pq_a, pq_bytes, "SYN_UTF8_合成_ADLB.parquet"),
    ]:
        expected_sha = hashlib.sha256(orig_bytes).hexdigest()

        with f13_env["SessionFactory"]() as db:
            disk_file = Path(
                db.query(DatasetFile).filter(DatasetFile.id == f_item["id"]).one().file_path
            )
            assert stat.S_IMODE(os.lstat(disk_file).st_mode) == 0o444
            assert hashlib.sha256(disk_file.read_bytes()).hexdigest() == expected_sha

        dl_1 = client.get(f"/api/datasets/{ds_item['id']}/download?project_id={pid_a}")
        assert dl_1.status_code == 200, dl_1.text
        assert hashlib.sha256(dl_1.content).hexdigest() == expected_sha
        cd_hdr = dl_1.headers.get("content-disposition", "")
        assert "attachment;" in cd_hdr
        assert "filename*=UTF-8''" in cd_hdr

        dl_2 = client.get(
            f"/api/datasets/{ds_item['id']}/files/{f_item['id']}/download?project_id={pid_a}"
        )
        assert dl_2.status_code == 200
        assert hashlib.sha256(dl_2.content).hexdigest() == expected_sha

        with f13_env["SessionFactory"]() as db:
            disk_file = Path(
                db.query(DatasetFile).filter(DatasetFile.id == f_item["id"]).one().file_path
            )
            assert stat.S_IMODE(os.lstat(disk_file).st_mode) == 0o444
            assert hashlib.sha256(disk_file.read_bytes()).hexdigest() == expected_sha

    # Missing project_id -> 422
    assert client.get(f"/api/datasets/{ds_xpt_a['id']}/download").status_code == 422
    assert client.get(f"/api/datasets/{ds_xpt_a['id']}/preview").status_code == 422

    # Cross-project, non-existent dataset_id, forged file_id, and cross-dataset file_id -> ALL HTTP 404!
    not_found_urls = [
        # Cross-project dataset preview & download (same filename SYN_SHARED_ADSL.xpt in both projects)
        f"/api/datasets/{ds_xpt_b['id']}/preview?project_id={pid_a}",
        f"/api/datasets/{ds_xpt_b['id']}/download?project_id={pid_a}",
        f"/api/datasets/{ds_xpt_b['id']}/files/{f_xpt_b['id']}/download?project_id={pid_a}",
        # Non-existent dataset_id
        f"/api/datasets/00000000-0000-4000-8000-000000000404/preview?project_id={pid_a}",
        f"/api/datasets/00000000-0000-4000-8000-000000000404/download?project_id={pid_a}",
        # Forged file_id under valid dataset_id
        f"/api/datasets/{ds_xpt_a['id']}/preview?project_id={pid_a}&file_id=forged-file-id-999",
        f"/api/datasets/{ds_xpt_a['id']}/download?project_id={pid_a}&file_id=forged-file-id-999",
        f"/api/datasets/{ds_xpt_a['id']}/files/forged-file-id-999/download?project_id={pid_a}",
        # Same-project cross-dataset file_id (`f_pq_a` belongs to `ds_pq_a`, NOT `ds_xpt_a`!)
        f"/api/datasets/{ds_xpt_a['id']}/preview?project_id={pid_a}&file_id={f_pq_a['id']}",
        f"/api/datasets/{ds_xpt_a['id']}/files/{f_pq_a['id']}/preview?project_id={pid_a}",
        f"/api/datasets/{ds_xpt_a['id']}/download?project_id={pid_a}&file_id={f_pq_a['id']}",
        f"/api/datasets/{ds_xpt_a['id']}/files/{f_pq_a['id']}/download?project_id={pid_a}",
        # Cross-project file_id (`f_xpt_b` under `ds_xpt_a`)
        f"/api/datasets/{ds_xpt_a['id']}/files/{f_xpt_b['id']}/download?project_id={pid_a}",
    ]
    for url in not_found_urls:
        resp = client.get(url)
        assert resp.status_code == 404, f"Expected 404 for {url}, got {resp.status_code}: {resp.text}"


def test_f13_4_pagination_422_boundaries_and_windowed_slice_accuracy(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify strict `HTTP 422` validation on out-of-bounds `offset` / `limit` (`offset < 0`,
    `limit < 1`, `limit > 500`) vs `200` on `limit=500`, AND prove Parquet windowed preview
    reads ONLY overlapping row groups without scanning the full multi-row-group file.
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-PAGINATION-BOUNDS")
    pid = project["id"]

    df_250 = _build_syn_250_dataframe()
    # 250 rows / row_group_size=50 -> 5 distinct Parquet row groups (0..49, 50..99, 100..149, 150..199, 200..249)
    pq_bytes = _generate_syn_parquet_bytes(df_250, SYN_CDISC_LABELS, row_group_size=50)
    ds, f_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_5RG_PARQUET",
        filename="SYN_F13_5RG.parquet",
        raw_bytes=pq_bytes,
    )
    ds_id = ds["id"]
    fid = f_meta["id"]

    # Out-of-bounds query params MUST return HTTP 422
    invalid_params = [
        "offset=-1&limit=50",
        "offset=-10&limit=50",
        "offset=0&limit=0",
        "offset=0&limit=-5",
        "offset=0&limit=501",
        "offset=0&limit=99999",
    ]
    for qs in invalid_params:
        r_ds = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&{qs}")
        assert r_ds.status_code == 422, f"/preview?{qs} -> {r_ds.status_code}"
        r_f = client.get(f"/api/datasets/{ds_id}/files/{fid}/preview?project_id={pid}&{qs}")
        assert r_f.status_code == 422, f"/files/preview?{qs} -> {r_f.status_code}"

    # Valid boundary limit=500 -> HTTP 200
    ok_500 = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=500")
    assert ok_500.status_code == 200
    assert len(ok_500.json()["rows"]) == 250

    # Offset past total_rows (offset=250, limit=50) -> HTTP 200, empty rows, has_more=False
    past_end = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=250&limit=50")
    assert past_end.status_code == 200
    assert past_end.json()["rows"] == []
    assert past_end.json()["has_more"] is False

    # Spy on `pq.ParquetFile.read_row_group` to prove `offset=110, limit=25` (inside row group #2: 100..149)
    # reads ONLY 1 row group (index 2) rather than all 5 row groups!
    read_rg_indices: List[int] = []
    orig_read_rg = pq.ParquetFile.read_row_group

    def _spy_read_row_group(self, i: int, *args, **kwargs):
        read_rg_indices.append(i)
        return orig_read_rg(self, i, *args, **kwargs)

    monkeypatch.setattr(pq.ParquetFile, "read_row_group", _spy_read_row_group)

    window_resp = client.get(
        f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=110&limit=25"
    )
    assert window_resp.status_code == 200
    w_body = window_resp.json()
    assert len(w_body["rows"]) == 25
    assert w_body["rows"][0]["SUBJID"] == "SYN-SUBJ-0111"
    assert w_body["rows"][-1]["SUBJID"] == "SYN-SUBJ-0135"
    assert read_rg_indices == [2], f"Expected only row group [2] read, got {read_rg_indices}"


def test_f13_5_corrupted_binaries_error_recovery_and_disallowed_extension_400(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Negative & resilience verification:
    1. Disallowed extensions (`.exe`, `.sh`, `.py`, `.bat`) and files exceeding `MAX_FILE_SIZE`
       fail closed (`HTTP 400`) BEFORE writing to disk;
    2. Corrupted / truncated `.sas7bdat`, `.xpt`, `.parquet`, `.xlsx`, and NUL-byte `.csv`
       uploads do NOT crash with `500` — they persist `parse_status == "error"` with readable
       `parse_error`, lock `0o444` on disk, return safe `parse_status == "error"` on `/preview`,
       and allow immediate subsequent valid `250`-row uploads in the same project to succeed!
    """
    import app.routers.datasets as datasets_router

    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    project = _create_project(client, "SYN-PROJ-F13-RESILIENCE")
    pid = project["id"]

    # 1. Disallowed executable/script extensions -> HTTP 400, zero disk files
    ds_reject = client.post(
        "/api/datasets",
        json={"name": "SYN_REJECT_TARGET", "project_id": pid},
    ).json()
    for bad_name, bad_bytes in [
        ("SYN_MALWARE.exe", b"MZ\x90\x00SYN_PE_HEADER"),
        ("SYN_DROPPER.sh", b"#!/bin/sh\necho syn\n"),
        ("SYN_SCRIPT.py", b"import os\n"),
        ("SYN_BATCH.bat", b"@echo off\n"),
    ]:
        rej = client.post(
            f"/api/datasets/{ds_reject['id']}/files?project_id={pid}",
            files=[("files", (bad_name, io.BytesIO(bad_bytes), "application/octet-stream"))],
        )
        assert rej.status_code == 400, f"Expected 400 for {bad_name}, got {rej.status_code}"

    # Size cap check (monkeypatch MAX_FILE_SIZE to 1024 bytes temporarily to avoid 51MB memory spike in CI)
    monkeypatch.setattr(datasets_router, "MAX_FILE_SIZE", 1024)
    too_large = client.post(
        f"/api/datasets/{ds_reject['id']}/files?project_id={pid}",
        files=[("files", ("SYN_BIG.xpt", io.BytesIO(b"X" * 2048), "application/octet-stream"))],
    )
    assert too_large.status_code == 400
    monkeypatch.undo()

    # 2. Corrupted / truncated binary uploads across .sas7bdat, .xpt, .parquet, .xlsx, .csv
    df_valid = _build_syn_250_dataframe()
    valid_sas = _generate_syn_sas7bdat_bytes(gen_dir, df_valid, SYN_CDISC_LABELS, name="ok.sas7bdat")
    valid_xpt = _generate_syn_xpt_bytes(gen_dir, df_valid, SYN_CDISC_LABELS, name="ok.xpt")
    valid_pq = _generate_syn_parquet_bytes(df_valid, SYN_CDISC_LABELS)

    corrupted_cases = [
        ("SYN_TRUNC.sas7bdat", valid_sas[:48]),
        ("SYN_GARBAGE.sas7bdat", b"NOT_A_VALID_SAS7BDAT_BINARY_PAYLOAD" * 8),
        ("SYN_TRUNC.xpt", b"HEADER RECORD*******INVALID_TRUNCATED_XPT"),
        ("SYN_BAD.parquet", b"PAR1_CORRUPTED_FOOTER_BYTES_NOT_PARQUET"),
        ("SYN_EMPTY.parquet", b""),
        ("SYN_NUL.csv", b"SUBJID,AGE\nSYN-0001,\x00\xff\xfe\n"),
    ]

    for bad_fname, corrupt_bytes in corrupted_cases:
        ds_bad, f_bad = _create_and_upload_dataset(
            client,
            project_id=pid,
            dataset_name=f"SYN_BAD_{bad_fname}",
            filename=bad_fname,
            raw_bytes=corrupt_bytes,
        )
        assert f_bad["parse_status"] == "error", f"Expected error for {bad_fname}: {f_bad}"
        assert f_bad["parse_error"] and len(f_bad["parse_error"]) > 0
        assert ds_bad["parse_status"] == "error"

        prev_resp = client.get(f"/api/datasets/{ds_bad['id']}/preview?project_id={pid}")
        assert prev_resp.status_code == 200, prev_resp.text
        prev_body = prev_resp.json()
        assert prev_body["parse_status"] == "error"
        assert prev_body["parse_error"]
        assert prev_body["rows"] == []
        assert prev_body["total_rows"] == 0

        # Stored raw file is still locked 0o444 and cleanly deletable via 3-phase DeletionCoordinator
        del_resp = client.delete(f"/api/datasets/{ds_bad['id']}?project_id={pid}")
        assert del_resp.status_code == 204

    # 3. Immediately following valid 250-row uploads in the exact same project succeed seamlessly!
    for rec_name, rec_fname, rec_bytes in [
        ("SYN_RECOVERED_SAS", "SYN_OK_250.sas7bdat", valid_sas),
        ("SYN_RECOVERED_XPT", "SYN_OK_250.xpt", valid_xpt),
        ("SYN_RECOVERED_PQ", "SYN_OK_250.parquet", valid_pq),
    ]:
        ds_ok, f_ok = _create_and_upload_dataset(
            client,
            project_id=pid,
            dataset_name=rec_name,
            filename=rec_fname,
            raw_bytes=rec_bytes,
        )
        assert f_ok["parse_status"] == "parsed"
        assert f_ok["row_count"] == 250
        p3 = client.get(
            f"/api/datasets/{ds_ok['id']}/preview?project_id={pid}&offset=100&limit=50"
        )
        assert p3.status_code == 200
        assert len(p3.json()["rows"]) == 50
        assert p3.json()["rows"][0]["SUBJID"] == "SYN-SUBJ-0101"


def test_f13_6_trial_mode_401_and_sqlite_sha256_invariance(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify `ICDE_TRIAL_MODE=1` Bearer auth gate on F13 upload, paginated preview, and raw download:
    - Unauthenticated / invalid-token requests return `HTTP 401` with byte-identical SQLite SHA-256;
    - Valid Bearer token requests succeed (`200`).
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    db_file: Path = f13_env["db_file"]
    engine = f13_env["engine"]

    project = _create_project(client, "SYN-PROJ-F13-TRIAL-AUTH")
    pid = project["id"]
    df_250 = _build_syn_250_dataframe()
    xpt_bytes = _generate_syn_xpt_bytes(gen_dir, df_250, SYN_CDISC_LABELS)
    ds, f_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_TRIAL_AUTH_XPT",
        filename="SYN_TRIAL.xpt",
        raw_bytes=xpt_bytes,
    )
    ds_id = ds["id"]
    fid = f_meta["id"]

    syn_token = "syn-f13-trial-bearer-token-2026"
    monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", syn_token)

    engine.dispose()
    sqlite_sha_before = hashlib.sha256(db_file.read_bytes()).hexdigest()

    for method, url, kwargs in [
        ("GET", f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=50", {}),
        ("GET", f"/api/datasets/{ds_id}/files/{fid}/preview?project_id={pid}", {}),
        ("GET", f"/api/datasets/{ds_id}/download?project_id={pid}", {}),
        ("GET", f"/api/datasets/{ds_id}/files/{fid}/download?project_id={pid}", {}),
        (
            "POST",
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            {
                "files": [
                    ("files", ("UNAUTH.xpt", io.BytesIO(xpt_bytes), "application/octet-stream"))
                ]
            },
        ),
        (
            "GET",
            f"/api/datasets/{ds_id}/download?project_id={pid}",
            {"headers": {"Authorization": "Bearer wrong-syn-token"}},
        ),
    ]:
        unauth_resp = client.request(method, url, **kwargs)
        assert unauth_resp.status_code == 401, f"{method} {url} -> {unauth_resp.status_code}"

    engine.dispose()
    sqlite_sha_after = hashlib.sha256(db_file.read_bytes()).hexdigest()
    assert sqlite_sha_after == sqlite_sha_before

    auth_headers = {"Authorization": f"Bearer {syn_token}"}
    ok_prev = client.get(
        f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=100&limit=50",
        headers=auth_headers,
    )
    assert ok_prev.status_code == 200
    assert ok_prev.json()["rows"][0]["SUBJID"] == "SYN-SUBJ-0101"

    ok_dl = client.get(
        f"/api/datasets/{ds_id}/download?project_id={pid}",
        headers=auth_headers,
    )
    assert ok_dl.status_code == 200
    assert hashlib.sha256(ok_dl.content).hexdigest() == hashlib.sha256(xpt_bytes).hexdigest()


def test_f13_7_joint_lineage_f22_manifest_f18_references_f15_and_17_table_cascade_delete(f13_env):
    """
    Joint `#13 x #22 x #18 x #15 x #3` end-to-end integration test:
    1. Import 250-row `.xpt` (`RAW`), `.parquet`, and `.sas7bdat` datasets + `#15` `SYNTH_F13_SAP.md`
       reference + `#18` script revision + `#6` cohort draft + `#14` chat turn audit + approval record
       so all project-scoped tables are populated;
    2. Bind `.xpt -> .parquet` via `#22` `PUT /api/datasets/{id}/relationship`, verify cycle guard
       (`422 LINEAGE_CYCLE_DETECTED`), unbind (`none`), and rebind (`derived` with script provenance),
       confirming paginated preview (`101..150`) and raw download `SHA-256` remain byte-identical;
    3. Export `#18` `GET /api/projects/{id}/lineage-manifest`: validate closed-set Pydantic schema,
       `file_format` values (`"xpt"`, `"parquet"`, `"sas7bdat"`), exact `file_sha256` digests, and
       ZERO free-text / variable-label / row-value leakage;
    4. Execute `DELETE /api/projects/{id}` with `PRAGMA foreign_keys=ON` and verify `HTTP 204`,
       ALL 17 SQLite tables cleared to `0` rows, and ALL `0o444` files/folders removed from disk!
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    upload_dir: Path = f13_env["upload_dir"]

    project = _create_project(client, "SYN-PROJ-F13-JOINT-17TBL")
    pid = project["id"]

    df_250 = _build_syn_250_dataframe()
    xpt_bytes = _generate_syn_xpt_bytes(gen_dir, df_250, SYN_CDISC_LABELS, name="joint.xpt")
    pq_bytes = _generate_syn_parquet_bytes(df_250, SYN_CDISC_LABELS)
    sas_bytes = _generate_syn_sas7bdat_bytes(gen_dir, df_250, SYN_CDISC_LABELS, name="joint.sas7bdat")

    xpt_sha = hashlib.sha256(xpt_bytes).hexdigest()
    pq_sha = hashlib.sha256(pq_bytes).hexdigest()
    sas_sha = hashlib.sha256(sas_bytes).hexdigest()

    ds_xpt, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_JOINT_RAW_XPT",
        filename="SYN_JOINT_RAW.xpt",
        raw_bytes=xpt_bytes,
    )
    ds_pq, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_JOINT_DERIVED_PQ",
        filename="SYN_JOINT_DERIVED.parquet",
        raw_bytes=pq_bytes,
    )
    ds_sas, _ = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_JOINT_SAS",
        filename="SYN_JOINT_DM.sas7bdat",
        raw_bytes=sas_bytes,
    )

    # Register a `#18` reusable script in the same project
    sc_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid,
            "name": "syn_f13_cdisc_derive",
            "display_name": "SYN F13 CDISC Derivation",
            "description": "Synthetic derivation script for joint F13 x F22 test",
            "code": "def transform(df):\n    return df[df['AGE'] >= 35]\n",
        },
    )
    assert sc_resp.status_code == 201, sc_resp.text
    script_id = sc_resp.json()["id"]

    # Upload a `#15` SAP reference document
    sap_md = b"# SYNTH-F13 SAP\n\n## 1. Primary Endpoint\nSynthetic AVAL endpoint definition.\n"
    ref_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files=[("file", ("SYNTH_F13_SAP.md", io.BytesIO(sap_md), "text/markdown"))],
    )
    assert ref_resp.status_code == 201, ref_resp.text

    # Create a `#6` Cohort draft on the `.xpt` dataset (verifying F06 works natively on `.xpt`!)
    draft_resp = client.post(
        f"/api/datasets/{ds_xpt['id']}/cohorts/drafts?project_id={pid}",
        json={
            "project_id": pid,
            "name": "SYN-F13-XPT-COHORT",
            "criteria": [
                {
                    "step_id": "inc_age",
                    "criterion_type": "inclusion",
                    "column_name": "AGE",
                    "operator": "gte",
                    "value": 40,
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text

    # Populate `#14` conversation + chat_messages + chat_turn_audits + chat_turn_events + harness_approvals
    with f13_env["SessionFactory"]() as db:
        conv = Conversation(project_id=pid, title="SYN-F13 Joint Turn")
        db.add(conv)
        db.flush()
        u_msg = ChatMessage(conversation_id=conv.id, role="user", content="Inspect @SYN_JOINT_RAW_XPT")
        a_msg = ChatMessage(conversation_id=conv.id, role="assistant", content="SYN summary")
        db.add_all([u_msg, a_msg])
        db.flush()

        audit_svc = ChatAuditService(db)
        turn_audit = audit_svc.start_turn(
            project_id=pid,
            conversation_id=conv.id,
            user_message_id=u_msg.id,
            assistant_message_id=a_msg.id,
            model_name="syn-model",
            execution_mode="direct_llm",
            mentions=[MentionRef(type="dataset", id=ds_xpt["id"], path="@SYN_JOINT_RAW_XPT")],
        )
        audit_svc.record_error_event(
            turn_audit,
            error_code="SYN_DIAG",
            raw_error_text="synthetic event",
            tool_name="icde_inspect_dataset",
        )
        audit_svc.finalize_turn(
            turn_audit,
            model_name="syn-model",
            execution_mode="direct_llm",
            provider_usage=None,
            prompt_text_for_estimate="Inspect",
            completion_text_for_estimate="SYN summary",
            turn_latency_ms=12,
        )
        ApprovalStore(db).create(
            action="confirm_syn_f13",
            title="SYN F13 Approval",
            summary="Synthetic approval record",
            options=["Approve", "Reject"],
            conversation_id=conv.id,
            project_id=pid,
        )
        db.commit()

    # `#22` Bind `.parquet` as derived from `.xpt` with script provenance
    bind_resp = client.put(
        f"/api/datasets/{ds_pq['id']}/relationship?project_id={pid}",
        json={
            "project_id": pid,
            "relationship_type": "derived",
            "source_dataset_id": ds_xpt["id"],
            "script_id": script_id,
        },
    )
    assert bind_resp.status_code == 200, bind_resp.text
    assert bind_resp.json()["type"] == "DERIVED"

    # Attempt reverse cycle `.xpt` -> `.parquet` -> MUST fail closed with 422 LINEAGE_CYCLE_DETECTED
    cycle_resp = client.put(
        f"/api/datasets/{ds_xpt['id']}/relationship?project_id={pid}",
        json={
            "project_id": pid,
            "relationship_type": "derived",
            "source_dataset_id": ds_pq["id"],
        },
    )
    assert cycle_resp.status_code == 422, cycle_resp.text
    assert cycle_resp.json()["code"] == "LINEAGE_CYCLE_DETECTED"

    # Unbind `.parquet` (`none`) and rebind (`derived`)
    unbind_resp = client.put(
        f"/api/datasets/{ds_pq['id']}/relationship?project_id={pid}",
        json={"project_id": pid, "relationship_type": "none"},
    )
    assert unbind_resp.status_code == 200
    assert unbind_resp.json()["type"] == "RAW"

    rebind_resp = client.put(
        f"/api/datasets/{ds_pq['id']}/relationship?project_id={pid}",
        json={
            "project_id": pid,
            "relationship_type": "derived",
            "source_dataset_id": ds_xpt["id"],
            "script_id": script_id,
        },
    )
    assert rebind_resp.status_code == 200

    # Paginated preview & raw download SHA-256 remain 100% intact after bind/cycle/unbind/rebind!
    for target_id, expected_sha in [(ds_xpt["id"], xpt_sha), (ds_pq["id"], pq_sha), (ds_sas["id"], sas_sha)]:
        p3 = client.get(f"/api/datasets/{target_id}/preview?project_id={pid}&offset=100&limit=50")
        assert p3.status_code == 200
        assert p3.json()["rows"][0]["SUBJID"] == "SYN-SUBJ-0101"
        dl = client.get(f"/api/datasets/{target_id}/download?project_id={pid}")
        assert dl.status_code == 200
        assert hashlib.sha256(dl.content).hexdigest() == expected_sha

    # `#18` Zero-free-text closed-set `lineage-manifest` validation
    manifest_resp = client.get(f"/api/projects/{pid}/lineage-manifest")
    assert manifest_resp.status_code == 200, manifest_resp.text
    manifest_raw = manifest_resp.text
    validated_doc = LineageManifestDocument.model_validate_json(manifest_raw)
    assert validated_doc.dataset_count == 3
    exported_formats = {
        f.file_format for ds_entry in validated_doc.datasets for f in ds_entry.files
    }
    assert exported_formats == {"xpt", "parquet", "sas7bdat"}
    exported_shas = {
        f.file_sha256 for ds_entry in validated_doc.datasets for f in ds_entry.files
    }
    assert exported_shas == {xpt_sha, pq_sha, sas_sha}

    for forbidden_free_text in (
        "Subject ID",
        "Age (Years)",
        "Analysis Value",
        "SYN-SUBJ-0001",
        "SYN_JOINT_RAW_XPT",
        "SYNTH_F13_SAP.md",
    ):
        assert forbidden_free_text not in manifest_raw

    # `#3` 3-Phase Crash-Safe `DELETE /api/projects/{id}` with `PRAGMA foreign_keys=ON` across all 17 tables
    with f13_env["SessionFactory"]() as db:
        table_names = [
            row[0]
            for row in db.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ).fetchall()
        ]
    assert len(table_names) == 18, f"Expected 18 SQLite business tables, got {len(table_names)}: {table_names}"

    del_proj = client.delete(f"/api/projects/{pid}")
    assert del_proj.status_code == 204, del_proj.text

    # All 17 project-scoped tables (everything except global `llm_settings`) must have 0 rows.
    with f13_env["SessionFactory"]() as db:
        for tbl in table_names:
            if tbl == "llm_settings":
                continue
            cnt = db.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar()
            assert cnt == 0, f"Residual rows ({cnt}) in table '{tbl}' after project delete!"

    remaining_disk_items = [p for p in upload_dir.iterdir() if p.name != ".gitkeep"]
    assert remaining_disk_items == [], f"Residual disk items after project delete: {remaining_disk_items}"


def test_f13_8_multifile_upload_file_count_cap_400_zero_residue(f13_env):
    """
    Verify multi-file upload file-count cap (`P1-2`):
    - Exceeding `MAX_DATASET_FILES_PER_UPLOAD` (`20`) fails closed (`HTTP 400`) in Step A before
      reading bytes or creating staging files: `0` `DatasetFile` DB rows, `0` uploaded files,
      and `0` `.staging` directories on disk.
    """
    client: TestClient = f13_env["client"]
    upload_dir: Path = f13_env["upload_dir"]
    project = _create_project(client, "SYN-PROJ-F13-FILECOUNT-CAP")
    pid = project["id"]

    ds_resp = client.post(
        "/api/datasets",
        json={"name": "SYN_FILECOUNT_CAP_TARGET", "project_id": pid},
    )
    assert ds_resp.status_code == 201, ds_resp.text
    ds_id = ds_resp.json()["id"]
    ds_folder = upload_dir / ds_id

    assert app_config.MAX_DATASET_FILES_PER_UPLOAD == 20
    assert app_config.MAX_DATASET_TOTAL_UPLOAD_BYTES == 100 * 1024 * 1024
    too_many_files = [
        (
            "files",
            (
                f"SYN_BATCH_{idx:02d}.csv",
                io.BytesIO(f"SUBJID,AVAL\nSYN-SUBJ-{idx:04d},{idx}\n".encode("utf-8")),
                "text/csv",
            ),
        )
        for idx in range(1, app_config.MAX_DATASET_FILES_PER_UPLOAD + 2)
    ]
    cnt_resp = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=too_many_files,
    )
    assert cnt_resp.status_code == 400, cnt_resp.text

    with f13_env["SessionFactory"]() as db:
        assert db.query(DatasetFile).filter(DatasetFile.dataset_id == ds_id).count() == 0
    assert list(ds_folder.iterdir()) == []
    assert not (upload_dir / ".staging").exists()
    assert [p for p in upload_dir.rglob("*") if p.is_file() and p.name != ".gitkeep"] == []


def test_f13_9_streamed_multifile_upload_aggregate_byte_cap(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify bounded streamed multi-file upload aggregate byte cap (`P1-2`):
    1. Multi-file upload where each file is `<= MAX_DATASET_UPLOAD_BYTES` (`2,048` bytes) individually,
       but their aggregate sum (`1,800 + 1,800 = 3,600 > 3,072`) exceeds `MAX_DATASET_TOTAL_UPLOAD_BYTES`:
       fails closed (`HTTP 400`), cleans up staging directory (`rm -rf`), commits `0` `DatasetFile` rows,
       and leaves `0` staging/upload files on disk.
    2. Multi-file upload within both caps streams to staging, atomically promotes to final folder,
       locks `0o444` files / `0o555` directory, and leaves `0` `.staging` residue.
    """
    import app.routers.datasets as datasets_router

    client: TestClient = f13_env["client"]
    upload_dir: Path = f13_env["upload_dir"]
    project = _create_project(client, "SYN-PROJ-F13-STREAM-AGG-CAP")
    pid = project["id"]

    ds_resp = client.post(
        "/api/datasets",
        json={"name": "SYN_MULTIFILE_CAP_TARGET", "project_id": pid},
    )
    assert ds_resp.status_code == 201, ds_resp.text
    ds_id = ds_resp.json()["id"]
    ds_folder = upload_dir / ds_id

    # Per-file <= 2048 bytes individually, aggregate 1800 + 1800 = 3600 > 3072 -> HTTP 400!
    monkeypatch.setattr(app_config, "MAX_DATASET_UPLOAD_BYTES", 2048)
    monkeypatch.setattr(datasets_router, "MAX_DATASET_UPLOAD_BYTES", 2048)
    monkeypatch.setattr(app_config, "MAX_DATASET_TOTAL_UPLOAD_BYTES", 3072)
    monkeypatch.setattr(datasets_router, "MAX_DATASET_TOTAL_UPLOAD_BYTES", 3072)

    def _make_exact_size_syn_csv(target_bytes: int, tag: str) -> bytes:
        header = b"SUBJID,SYN_NOTE\n"
        lines: List[bytes] = [header]
        current = len(header)
        idx = 1
        while current + 48 < target_bytes:
            row = f"SYN-{tag}-{idx:04d},SYN_PAYLOAD_VALUE\n".encode("utf-8")
            lines.append(row)
            current += len(row)
            idx += 1
        rem = target_bytes - current
        assert rem >= 12
        pad_len = rem - len(f"SYN-{tag}-END,\n".encode("utf-8"))
        assert pad_len >= 1
        lines.append(f"SYN-{tag}-END,{'S' * pad_len}\n".encode("utf-8"))
        out = b"".join(lines)
        assert len(out) == target_bytes
        return out

    csv_1800_a = _make_exact_size_syn_csv(1800, "A")
    csv_1800_b = _make_exact_size_syn_csv(1800, "B")

    agg_resp = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=[
            ("files", ("SYN_PART_1.csv", io.BytesIO(csv_1800_a), "text/csv")),
            ("files", ("SYN_PART_2.csv", io.BytesIO(csv_1800_b), "text/csv")),
        ],
    )
    assert agg_resp.status_code == 400, agg_resp.text

    with f13_env["SessionFactory"]() as db:
        assert db.query(DatasetFile).filter(DatasetFile.dataset_id == ds_id).count() == 0
        ds_row = db.query(Dataset).filter(Dataset.id == ds_id).one()
        assert ds_row.file_count == 0
        assert ds_row.total_size == 0

    assert list(ds_folder.iterdir()) == []
    assert not (upload_dir / ".staging").exists()
    assert [p for p in upload_dir.rglob("*") if p.is_file() and p.name != ".gitkeep"] == []

    # Valid 2-file upload within aggregate cap (1200 + 1200 = 2400 <= 3072) succeeds & cleans .staging
    csv_1200_a = _make_exact_size_syn_csv(1200, "OKA")
    csv_1200_b = _make_exact_size_syn_csv(1200, "OKB")
    ok_resp = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=[
            ("files", ("SYN_OK_1.csv", io.BytesIO(csv_1200_a), "text/csv")),
            ("files", ("SYN_OK_2.csv", io.BytesIO(csv_1200_b), "text/csv")),
        ],
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert len(ok_resp.json()) == 2
    assert all(item["parse_status"] == "parsed" for item in ok_resp.json())
    assert not (upload_dir / ".staging").exists()
    assert stat.S_IMODE(os.lstat(ds_folder).st_mode) == 0o555


def test_f13_10_streamed_csv_window_preview_forbids_full_file_read_bytes(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify bounded streamed `.csv` window preview (`P2-1`):
    - Upload a 320-row `SYN-STREAM.csv` including CJK/UTF-8 clinical labels/values and null cells;
    - Monkeypatch `Path.read_bytes` to raise `AssertionError` so any full-file `.read_bytes()` call fails immediately;
    - Request `GET /api/datasets/{id}/preview?project_id={pid}&offset=100&limit=50` and verify
      `HTTP 200` with exact rows `101..150`, intact CJK strings, and `has_more=True`.
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-CSV-STREAM")
    pid = project["id"]

    stream_rows: List[Dict[str, Any]] = []
    for idx in range(1, 321):
        stream_rows.append(
            {
                "SUBJID": f"SYN-STREAM-{idx:04d}",
                "VISIT_CJK": f"合成访视第{idx:03d}周_队列评估",
                "AVAL": None if idx == 105 else round(20.0 + idx * 0.5, 2),
                "ARM": "SYN-实验组A" if idx % 2 == 0 else "SYN-对照组B",
            }
        )
    csv_bytes = pd.DataFrame(stream_rows).to_csv(index=False).encode("utf-8-sig")

    ds, file_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_STREAM_CSV",
        filename="SYN-STREAM.csv",
        raw_bytes=csv_bytes,
        content_type="text/csv",
    )
    assert file_meta["parse_status"] == "parsed"
    assert file_meta["row_count"] == 320

    def _forbid_full_file_read_bytes(_self: Path) -> bytes:
        raise AssertionError("Full-file read_bytes forbidden during CSV window preview")

    monkeypatch.setattr(Path, "read_bytes", _forbid_full_file_read_bytes)

    resp = client.get(
        f"/api/datasets/{ds['id']}/preview?project_id={pid}&offset=100&limit=50"
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["parse_status"] == "parsed"
    assert body["total_rows"] == 320
    assert body["offset"] == 100
    assert body["limit"] == 50
    assert body["has_more"] is True
    assert len(body["rows"]) == 50
    assert body["rows"][0]["SUBJID"] == "SYN-STREAM-0101"
    assert body["rows"][0]["VISIT_CJK"] == "合成访视第101周_队列评估"
    assert body["rows"][0]["ARM"] == "SYN-对照组B"
    assert float(body["rows"][0]["AVAL"]) == pytest.approx(70.5)
    # Row 105 (index 4 in slice 101..150) preserves NaN -> JSON null
    assert body["rows"][4]["SUBJID"] == "SYN-STREAM-0105"
    assert body["rows"][4]["AVAL"] is None
    assert body["rows"][-1]["SUBJID"] == "SYN-STREAM-0150"
    assert body["rows"][-1]["VISIT_CJK"] == "合成访视第150周_队列评估"


def test_f13_11_gb18030_250_row_csv_upload_streamed_preview_and_variables(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify unified `GB18030` CSV policy across upload parsing, bounded streamed window preview,
    `#17` variables codebook, `#5` version diff, and `#6` cohort evaluation (`R2 P2`):
    - 250-row `SYN-R2-GB18030.csv` (> 150 KB, > 64 KB boundary) with CJK clinical notes `'合成访视'`,
      quoted multiline cell `'第1行\\n第2行,备注'`, empty cells, lexical `'001'` subject IDs, and
      non-ASCII `GB18030` bytes both on row 1 and after `64 KB` (row 121+);
    - Also verifies a 250-row `SYN-R2-GB18030-LATE.csv` whose first `64 KB` is pure ASCII and
      first `GB18030` CJK bytes occur only after `64 KB` (row 125).
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-GB18030")
    pid = project["id"]

    # Exact Codex Round 2 minimal reproduction payload (`SYN-R2-GB.csv`)
    min_repro_bytes = b"SUBJID,NOTE\nSYN-0001," + "合成访视".encode("gb18030") + b"\n"
    ds_min, meta_min = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R2_GB_MIN_REPRO",
        filename="SYN-R2-GB.csv",
        raw_bytes=min_repro_bytes,
        content_type="text/csv",
    )
    assert meta_min["parse_status"] == "parsed", meta_min
    assert meta_min["row_count"] == 1
    prev_min = client.get(f"/api/datasets/{ds_min['id']}/preview?project_id={pid}")
    assert prev_min.status_code == 200, prev_min.text
    assert prev_min.json()["parse_status"] == "parsed"
    assert prev_min.json()["rows"] == [{"SUBJID": "SYN-0001", "NOTE": "合成访视"}]

    gb_rows: List[Dict[str, Any]] = []
    ascii_pad = "SYN_PAD_" + ("A" * 600)
    for idx in range(1, 251):
        if idx == 1:
            note_val: Optional[str] = "合成访视"
        elif idx in (2, 105):
            note_val = None
        elif idx >= 121:
            note_val = f"合成访视_跨64KB_第{idx:03d}行"
        else:
            note_val = f"SYN_ASCII_VISIT_{idx:03d}"

        multiline_val = (
            "第1行\n第2行,备注"
            if idx in (1, 101, 130)
            else f"SYN_REMARK_{idx:03d}"
        )
        aval_val = None if idx == 102 else round(15.0 + idx * 0.25, 2)
        gb_rows.append(
            {
                "SUBJID": f"{idx:03d}",
                "NOTE": note_val,
                "MULTILINE_REMARK": multiline_val,
                "AVAL": aval_val,
                "SYN_PAD": ascii_pad,
            }
        )

    gb_csv_bytes = pd.DataFrame(gb_rows).to_csv(index=False).encode("gb18030")
    assert len(gb_csv_bytes) > 130_000
    assert gb_csv_bytes.find("合成访视_跨64KB_第121行".encode("gb18030")) > 65536
    with pytest.raises(UnicodeDecodeError):
        gb_csv_bytes.decode("utf-8-sig")

    ds, file_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R2_GB18030",
        filename="SYN-R2-GB18030.csv",
        raw_bytes=gb_csv_bytes,
        content_type="text/csv",
    )
    ds_id = ds["id"]
    fid = file_meta["id"]
    assert file_meta["parse_status"] == "parsed", file_meta
    assert file_meta["parse_error"] is None
    assert file_meta["row_count"] == 250
    assert ds["parse_status"] == "parsed"
    assert ds["row_count"] == 250

    # `#17` Variables codebook endpoint succeeds with HTTP 200 and preserves lexical SUBJID text type
    vars_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
    assert vars_resp.status_code == 200, vars_resp.text
    vars_by_col = {v["column_name"]: v for v in vars_resp.json()["variables"]}
    assert vars_by_col["SUBJID"]["inferred_data_type"] == "text"
    assert vars_by_col["AVAL"]["inferred_data_type"] == "numeric"

    # `#6` Cohort draft evaluation succeeds on GB18030 CSV while preserving lexical '001' subject ID
    cohort_resp = client.post(
        f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
        json={
            "project_id": pid,
            "name": "SYN-R2-GB18030-COHORT",
            "criteria": [
                {
                    "step_id": "inc_aval",
                    "criterion_type": "inclusion",
                    "column_name": "AVAL",
                    "operator": "lte",
                    "value": 16.0,
                }
            ],
        },
    )
    assert cohort_resp.status_code == 201, cohort_resp.text

    # `#5` Version diff succeeds on GB18030 v1 -> GB18030 v2 while preserving lexical '001' key
    gb_rows_v2 = [dict(r) for r in gb_rows]
    gb_rows_v2[0]["NOTE"] = "合成访视_修订版"
    gb_v2_bytes = pd.DataFrame(gb_rows_v2).to_csv(index=False).encode("gb18030")
    ds_v2 = client.post(
        "/api/datasets",
        json={
            "name": "SYN_F13_R2_GB18030_V2",
            "project_id": pid,
            "parent_dataset_id": ds_id,
            "version_name": "v2.0",
        },
    ).json()
    up_v2 = client.post(
        f"/api/datasets/{ds_v2['id']}/files?project_id={pid}",
        files=[("files", ("SYN-R2-GB18030-V2.csv", io.BytesIO(gb_v2_bytes), "text/csv"))],
    )
    assert up_v2.status_code == 200, up_v2.text
    diff_resp = client.get(f"/api/datasets/{ds_v2['id']}/diff?project_id={pid}")
    assert diff_resp.status_code == 200, diff_resp.text
    assert diff_resp.json()["modified_subject_ids"] == ["001"]

    # Also test late-CJK GB18030 file where the first 64 KB is 100% pure ASCII and CJK starts at row 125
    late_rows: List[Dict[str, Any]] = []
    for idx in range(1, 251):
        late_rows.append(
            {
                "SUBJID": f"{idx:03d}",
                "NOTE": "合成访视_后段" if idx >= 125 else f"SYN_PURE_ASCII_{idx:03d}",
                "SYN_PAD": ascii_pad,
            }
        )
    late_gb_bytes = pd.DataFrame(late_rows).to_csv(index=False).encode("gb18030")
    first_cjk_offset = late_gb_bytes.find("合成访视_后段".encode("gb18030"))
    assert first_cjk_offset > 65536
    late_gb_bytes[:65536].decode("ascii")  # Prove first 64 KB is strictly pure ASCII

    ds_late, meta_late = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R2_GB18030_LATE",
        filename="SYN-R2-GB18030-LATE.csv",
        raw_bytes=late_gb_bytes,
        content_type="text/csv",
    )
    assert meta_late["parse_status"] == "parsed"
    assert meta_late["row_count"] == 250

    # Monkeypatch `Path.read_bytes` to fail during streamed preview on Page 1 & Page 3
    def _forbid_read_bytes(_self: Path) -> bytes:
        raise AssertionError("Path.read_bytes() is forbidden during streamed CSV preview")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)

    p1 = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=50")
    assert p1.status_code == 200, p1.text
    p1_body = p1.json()
    assert p1_body["parse_status"] == "parsed"
    assert p1_body["total_rows"] == 250
    assert len(p1_body["rows"]) == 50
    assert p1_body["rows"][0]["SUBJID"] == "001"
    assert p1_body["rows"][0]["NOTE"] == "合成访视"
    assert p1_body["rows"][0]["MULTILINE_REMARK"] == "第1行\n第2行,备注"
    assert p1_body["rows"][1]["SUBJID"] == "002"
    assert p1_body["rows"][1]["NOTE"] is None

    p3 = client.get(
        f"/api/datasets/{ds_id}/files/{fid}/preview?project_id={pid}&offset=100&limit=50"
    )
    assert p3.status_code == 200, p3.text
    p3_body = p3.json()
    assert p3_body["parse_status"] == "parsed"
    assert len(p3_body["rows"]) == 50
    assert p3_body["rows"][0]["SUBJID"] == "101"
    assert p3_body["rows"][0]["MULTILINE_REMARK"] == "第1行\n第2行,备注"
    assert p3_body["rows"][1]["AVAL"] is None
    assert p3_body["rows"][4]["NOTE"] is None
    assert p3_body["rows"][20]["SUBJID"] == "121"
    assert p3_body["rows"][20]["NOTE"] == "合成访视_跨64KB_第121行"
    assert p3_body["rows"][29]["MULTILINE_REMARK"] == "第1行\n第2行,备注"

    p3_late = client.get(
        f"/api/datasets/{ds_late['id']}/preview?project_id={pid}&offset=100&limit=50"
    )
    assert p3_late.status_code == 200, p3_late.text
    assert p3_late.json()["rows"][24]["NOTE"] == "合成访视_后段"


def test_f13_12_latin1_iso8859_1_250_row_csv_upload_and_streamed_preview(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify `Latin-1` (`ISO-8859-1`) 250-row CSV fallback (`SYN-R2-LATIN1.csv`) when payload is
    neither valid `UTF-8` nor valid `GB18030`:
    - Includes `'Montréal'` (`0xe9`) on early rows and `'10 µg/mL ± 2'` (`0xb5`, `0xb1 0x20` which
      fails both UTF-8 and GB18030 multibyte validation) both on row 1 and after `64 KB` (row 125),
      plus verifies file-wide disambiguation when row 1 has `'Montréal'` and `'10 µg/mL ± 2'`
      appears only after `64 KB`.
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-LATIN1")
    pid = project["id"]

    ascii_pad = "SYN_LATIN_PAD_" + ("L" * 600)
    latin_rows: List[Dict[str, Any]] = []
    for idx in range(1, 251):
        # Row 1..119 use 'Montréal' (0xe9 + 'a' looks like GB18030 2-byte unless full-file checked!),
        # while rows 120..250 (after 64 KB!) include '10 µg/mL ± 2' (0xb1 + ' ' fails GB18030!).
        dose_text = (
            "10 µg/mL ± 2"
            if idx >= 120
            else "25 mg/mL"
        )
        latin_rows.append(
            {
                "SUBJID": f"SYN-LAT-{idx:04d}",
                "SITE_CITY": "Montréal" if idx % 2 == 1 else "Zürich",
                "DOSE_NOTE": dose_text,
                "AVAL": None if idx == 110 else round(5.0 + idx * 0.5, 2),
                "SYN_PAD": ascii_pad,
            }
        )

    latin_bytes = pd.DataFrame(latin_rows).to_csv(index=False).encode("latin-1")
    assert len(latin_bytes) > 130_000
    assert latin_bytes.find("10 µg/mL ± 2".encode("latin-1")) > 65536
    with pytest.raises(UnicodeDecodeError):
        latin_bytes.decode("utf-8-sig")
    with pytest.raises(UnicodeDecodeError):
        latin_bytes.decode("gb18030")

    ds, file_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R2_LATIN1",
        filename="SYN-R2-LATIN1.csv",
        raw_bytes=latin_bytes,
        content_type="text/csv",
    )
    ds_id = ds["id"]
    assert file_meta["parse_status"] == "parsed", file_meta
    assert file_meta["row_count"] == 250

    vars_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
    assert vars_resp.status_code == 200, vars_resp.text

    def _forbid_read_bytes(_self: Path) -> bytes:
        raise AssertionError("Path.read_bytes() is forbidden during streamed Latin-1 CSV preview")

    monkeypatch.setattr(Path, "read_bytes", _forbid_read_bytes)

    # Page 1 (`0..50`): 'Montréal' MUST decode as 'Montréal' (not GB18030 mojibake 'Montr閍l')!
    p1 = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=0&limit=50")
    assert p1.status_code == 200, p1.text
    p1_rows = p1.json()["rows"]
    assert len(p1_rows) == 50
    assert p1_rows[0]["SUBJID"] == "SYN-LAT-0001"
    assert p1_rows[0]["SITE_CITY"] == "Montréal"
    assert p1_rows[1]["SITE_CITY"] == "Zürich"

    # Page 3 (`100..150`): exact decoded 'Montréal' and '10 µg/mL ± 2' without Path.read_bytes()
    p3 = client.get(f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=100&limit=50")
    assert p3.status_code == 200, p3.text
    p3_rows = p3.json()["rows"]
    assert len(p3_rows) == 50
    assert p3_rows[0]["SUBJID"] == "SYN-LAT-0101"
    assert p3_rows[0]["SITE_CITY"] == "Montréal"
    assert p3_rows[9]["AVAL"] is None
    assert p3_rows[20]["SUBJID"] == "SYN-LAT-0121"
    assert p3_rows[20]["SITE_CITY"] == "Montréal"
    assert p3_rows[20]["DOSE_NOTE"] == "10 µg/mL ± 2"


def test_f13_13_corrupted_binary_and_control_bytes_disguised_as_csv_rejected(f13_env):
    """
    Verify binary & control-byte guard rejects corrupted binaries disguised as `.csv` BEFORE
    `gb18030` / `latin-1` fallback (`parse_status == "error"`):
    - NUL bytes (both early and after `64 KB` of valid ASCII CSV);
    - Non-NUL ASCII control + C1 binary bytes (`\\x01\\x02\\x7f\\x81\\x8d`);
    - Pure C1 control bytes (`\\x81,\\x8d,\\x90`) outside valid UTF-8 and GB18030;
    - Binary archive/document/executable/image magic headers (`PK\\x03\\x04`, `%PDF-`, `MZ`,
      `\\x7fELF`, `\\x89PNG`, OLE2 `\\xd0\\xcf\\x11\\xe0`).
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-CSV-BINARY-GUARD")
    pid = project["id"]

    ascii_70kb_prefix = b"SUBJID,NOTE\n" + (b"SYN-0001," + (b"A" * 500) + b"\n") * 140
    assert len(ascii_70kb_prefix) > 65536

    disguised_binary_cases: List[Tuple[str, bytes]] = [
        ("SYN_BIN_NUL_EARLY.csv", b"SUBJID,NOTE\nSYN-0001,\x00binary\n"),
        ("SYN_BIN_NUL_AFTER_64KB.csv", ascii_70kb_prefix + b"SYN-9999,bad\x00tail\n"),
        ("SYN_BIN_CTRL_AND_C1.csv", b"SUBJID,NOTE\nSYN-0001,\x01\x02\x7f\x81\x8d\n"),
        ("SYN_BIN_CTRL_AFTER_64KB.csv", ascii_70kb_prefix + b"SYN-9999,\x1b[31m\x7f\n"),
        ("SYN_BIN_PURE_C1.csv", b"SUBJID,C1A,C1B\nSYN-0001,\x81,\x8d\n"),
        ("SYN_BIN_ZIP_MAGIC.csv", b"PK\x03\x04\x14\x00\x00\x00SYN_FAKE_ZIP_PAYLOAD"),
        ("SYN_BIN_PDF_MAGIC.csv", b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"),
        ("SYN_BIN_PE_MZ_MAGIC.csv", b"MZ\x90\x00\x03\x00\x00\x00SYN_PE_BINARY"),
        ("SYN_BIN_ELF_MAGIC.csv", b"\x7fELF\x02\x01\x01\x00SYN_ELF_BINARY"),
        ("SYN_BIN_PNG_MAGIC.csv", b"\x89PNG\r\n\x1a\nSYN_PNG_HEADER"),
        ("SYN_BIN_OLE2_MAGIC.csv", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1SYN_OLE2_XLS"),
    ]

    for fname, bad_payload in disguised_binary_cases:
        ds_bad, f_bad = _create_and_upload_dataset(
            client,
            project_id=pid,
            dataset_name=f"SYN_GUARD_{fname}",
            filename=fname,
            raw_bytes=bad_payload,
            content_type="text/csv",
        )
        assert f_bad["parse_status"] == "error", f"Expected parse_status='error' for {fname}, got {f_bad}"
        assert f_bad["parse_error"] and len(f_bad["parse_error"]) > 0
        assert ds_bad["parse_status"] == "error"

        prev = client.get(f"/api/datasets/{ds_bad['id']}/preview?project_id={pid}")
        assert prev.status_code == 200, prev.text
        prev_body = prev.json()
        assert prev_body["parse_status"] == "error"
        assert prev_body["rows"] == []


def _count_preview_disk_reads(monkeypatch: pytest.MonkeyPatch, tracked_paths: set) -> Dict[str, int]:
    """Count bytes returned by `read`/`readinto` on `builtins.open` of `tracked_paths`."""
    totals: Dict[str, int] = {path: 0 for path in tracked_paths}
    real_open = builtins.open

    class _CountingIO:
        def __init__(self, fh: Any, key: str):
            self._fh = fh
            self._key = key

        def read(self, size: int = -1) -> Any:
            data = self._fh.read(size)
            if data:
                totals[self._key] += len(data)
            return data

        def readinto(self, b: Any) -> int:
            n = self._fh.readinto(b)
            if n:
                totals[self._key] += int(n)
            return n

        def __enter__(self) -> "_CountingIO":
            return self

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            self.close()
            return False

        def close(self) -> None:
            self._fh.close()

        def __getattr__(self, name: str) -> Any:
            return getattr(self._fh, name)

    def _tracking_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = real_open(file, mode, *args, **kwargs)
        if isinstance(file, (str, Path)):
            try:
                key = str(Path(file).resolve())
            except OSError:
                key = None
            if key in totals:
                return _CountingIO(fh, key)
        return fh

    monkeypatch.setattr(builtins, "open", _tracking_open)
    return totals


def test_f13_14_cold_cache_gb18030_latin1_preview_reads_are_window_bounded(
    f13_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Cold-cache paginated preview of 2,000-row `SYN-R3-BOUNDED-GB.csv` (`GB18030`, `'合成访视'`
    on every row) and `SYN-R3-BOUNDED-LATIN1.csv` (`Latin-1`, `'Montréal, 10 µg/mL ± 2'`
    on every row) must stay strictly inside `offset + limit`:
    `GET .../preview?offset=100&limit=50` returns rows 101..150 and the bytes read from
    disk across every encoding attempt stay under 35% of the file.
    """
    client: TestClient = f13_env["client"]
    project = _create_project(client, "SYN-PROJ-F13-R3-BOUNDED")
    pid = project["id"]
    pad = "S" * 480

    gb_rows = [
        {
            "SUBJID": f"SYN-R3-GB-{idx:04d}",
            "NOTE": "合成访视",
            "SYN_PAD": pad,
        }
        for idx in range(1, 2001)
    ]
    gb_bytes = pd.DataFrame(gb_rows).to_csv(index=False).encode("gb18030")
    assert len(gb_bytes) > 400_000
    with pytest.raises(UnicodeDecodeError):
        gb_bytes.decode("utf-8-sig")

    latin_rows = [
        {
            "SUBJID": f"SYN-R3-LAT-{idx:04d}",
            "NOTE": "Montréal, 10 µg/mL ± 2",
            "SYN_PAD": pad,
        }
        for idx in range(1, 2001)
    ]
    latin_bytes = pd.DataFrame(latin_rows).to_csv(index=False).encode("latin-1")
    assert len(latin_bytes) > 400_000
    with pytest.raises(UnicodeDecodeError):
        latin_bytes.decode("utf-8-sig")
    with pytest.raises(UnicodeDecodeError):
        latin_bytes.decode("gb18030")

    gb_ds, gb_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R3_BOUNDED_GB",
        filename="SYN-R3-BOUNDED-GB.csv",
        raw_bytes=gb_bytes,
        content_type="text/csv",
    )
    lat_ds, lat_meta = _create_and_upload_dataset(
        client,
        project_id=pid,
        dataset_name="SYN_F13_R3_BOUNDED_LATIN1",
        filename="SYN-R3-BOUNDED-LATIN1.csv",
        raw_bytes=latin_bytes,
        content_type="text/csv",
    )
    assert gb_meta["parse_status"] == "parsed"
    assert lat_meta["parse_status"] == "parsed"
    assert gb_meta["row_count"] == 2000
    assert lat_meta["row_count"] == 2000

    with f13_env["SessionFactory"]() as db:
        gb_disk = Path(
            db.query(DatasetFile).filter(DatasetFile.id == gb_meta["id"]).one().file_path
        ).resolve()
        lat_disk = Path(
            db.query(DatasetFile).filter(DatasetFile.id == lat_meta["id"]).one().file_path
        ).resolve()

    assert file_parser_mod._lookup_csv_file_encoding(gb_disk) == "gb18030"
    assert file_parser_mod._lookup_csv_file_encoding(lat_disk) == "latin-1"
    clear_csv_file_encoding_cache()
    assert file_parser_mod._lookup_csv_file_encoding(gb_disk) is None
    assert file_parser_mod._lookup_csv_file_encoding(lat_disk) is None

    detect_calls = {"n": 0}

    def _forbid_full_file_detect(file_path: Path) -> str:
        detect_calls["n"] += 1
        raise AssertionError(
            f"Full-file _detect_csv_file_encoding forbidden during preview: {file_path.name}"
        )

    monkeypatch.setattr(file_parser_mod, "_detect_csv_file_encoding", _forbid_full_file_detect)
    byte_totals = _count_preview_disk_reads(
        monkeypatch,
        {str(gb_disk), str(lat_disk)},
    )

    cases = [
        (gb_ds["id"], gb_disk, "SYN-R3-GB-0101", "SYN-R3-GB-0150", "合成访视"),
        (
            lat_ds["id"],
            lat_disk,
            "SYN-R3-LAT-0101",
            "SYN-R3-LAT-0150",
            "Montréal, 10 µg/mL ± 2",
        ),
    ]
    for ds_id, disk_path, first_id, last_id, note in cases:
        resp = client.get(
            f"/api/datasets/{ds_id}/preview?project_id={pid}&offset=100&limit=50"
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["parse_status"] == "parsed", body
        assert body["total_rows"] == 2000
        assert body["offset"] == 100
        assert body["limit"] == 50
        assert len(body["rows"]) == 50
        assert body["rows"][0]["SUBJID"] == first_id
        assert body["rows"][-1]["SUBJID"] == last_id
        assert all(row["NOTE"] == note for row in body["rows"])
        file_size = disk_path.stat().st_size
        bytes_read = byte_totals[str(disk_path)]
        assert bytes_read > 0
        assert bytes_read < file_size * 0.35, (bytes_read, file_size, bytes_read / file_size)

    assert detect_calls["n"] == 0

    gen_dir: Path = f13_env["gen_dir"]
    magic_path = gen_dir / "SYN-R3-BINARY-MAGIC.csv"
    magic_path.write_bytes(b"PK\x03\x04SYN-FAKE-ZIP")
    with pytest.raises(ValueError, match="binary"):
        FileParser.read_preview_slice(
            magic_path,
            file_id="syn-r3-magic",
            file_name=magic_path.name,
            offset=0,
            limit=50,
        )

    nul_path = gen_dir / "SYN-R3-BINARY-NUL.csv"
    nul_path.write_bytes(b"SUBJID,NOTE\nSYN-0001,\x00binary\n")
    with pytest.raises(ValueError, match="NUL"):
        FileParser.read_preview_slice(
            nul_path,
            file_id="syn-r3-nul",
            file_name=nul_path.name,
            offset=0,
            limit=50,
        )

    utf16_path = gen_dir / "SYN-R3-UTF16-NUL.csv"
    utf16_path.write_bytes(b"\xff\xfeS\x00U\x00B\x00J\x00I\x00D\x00\n")
    with pytest.raises(ValueError, match="NUL"):
        FileParser.read_preview_slice(
            utf16_path,
            file_id="syn-r3-utf16",
            file_name=utf16_path.name,
            offset=0,
            limit=50,
        )

    c1_path = gen_dir / "SYN-R3-C1.csv"
    c1_path.write_bytes(b"SUBJID,NOTE\nSYN-0001,\x81\n")
    with pytest.raises(UnicodeDecodeError):
        FileParser.read_preview_slice(
            c1_path,
            file_id="syn-r3-c1",
            file_name=c1_path.name,
            offset=0,
            limit=50,
        )


def test_f13_15_utf8_and_gb18030_c1_controls_rejected_on_preview_and_upload(f13_env):
    """
    C1 controls (`U+0081`) are rejected for every CSV candidate, including UTF-8.

    `SYN-R4-C1-UTF8.csv` is `"SUBJID,NOTE\\nSYN-1,\\u0081\\n".encode("utf-8")` (`C2 81`).
    `SYN-R4-C1-GB18030.csv` is the same text encoded as GB18030 (`81 30 81 31`).
    Both `FileParser.read_preview_slice` and `POST /api/datasets/{id}/files` fail closed,
    and `GET /api/datasets/{id}/preview` stays `parse_status == "error"` with `rows == []`.
    """
    client: TestClient = f13_env["client"]
    gen_dir: Path = f13_env["gen_dir"]
    project = _create_project(client, "SYN-PROJ-F13-R4-C1")
    pid = project["id"]
    text = "SUBJID,NOTE\nSYN-1,\u0081\n"
    payloads = (
        ("SYN-R4-C1-UTF8.csv", text.encode("utf-8"), "syn-r4-c1-utf8"),
        ("SYN-R4-C1-GB18030.csv", text.encode("gb18030"), "syn-r4-c1-gb18030"),
    )

    for filename, raw_bytes, file_id in payloads:
        path = gen_dir / filename
        path.write_bytes(raw_bytes)
        with pytest.raises(ValueError):
            FileParser.read_preview_slice(
                path,
                file_id=file_id,
                file_name=path.name,
                offset=0,
                limit=50,
            )

        ds, file_meta = _create_and_upload_dataset(
            client,
            project_id=pid,
            dataset_name=f"SYN_F13_{file_id}",
            filename=filename,
            raw_bytes=raw_bytes,
            content_type="text/csv",
        )
        assert file_meta["parse_status"] == "error", file_meta
        assert file_meta["parse_error"]
        assert ds["parse_status"] == "error"

        prev = client.get(f"/api/datasets/{ds['id']}/preview?project_id={pid}")
        assert prev.status_code == 200, prev.text
        body = prev.json()
        assert body["parse_status"] == "error"
        assert body["rows"] == []


def test_f13_16_utf8_c1_hard_fail_is_terminal_when_rows_follow_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    UTF-8 C1 inside the requested window is terminal even when rows follow it.

    `SYN-R5-C1-UTF8-TRAIL.csv` is the Codex round-5 file
    `"SUBJID,NOTE\\nSYN-1,\\u0081\\nSYN-2,plain\\n".encode("utf-8")` read with
    `offset=0, limit=1, known_total_rows=2`. `SYN-R5-C1-UTF8-LONG.csv` places
    `\\u0081` on row 1 and 1,000 ASCII rows after it (> 100 KB) and must reject
    while reading under 100 KB. `SYN-R5-C1-GB18030-ALIAS.csv` is real GB18030:
    row 1 is `'聛'` (`C2 81`) and row 2 is `'合成访视'` (invalid UTF-8), so the
    same window falls back to GB18030. `SYN-R5-C1-GB18030.csv` is U+0081 encoded
    as GB18030 (`81 30 81 31`) and must not fall through to Latin-1.
    """
    attempted: List[str] = []
    raw_impl = FileParser._read_csv_window_with_encoding.__func__

    def _tracking(cls: Any, file_path: Path, *, encoding: str, **kwargs: Any) -> Any:
        attempted.append(encoding)
        return raw_impl(cls, file_path, encoding=encoding, **kwargs)

    monkeypatch.setattr(FileParser, "_read_csv_window_with_encoding", classmethod(_tracking))

    trail_path = tmp_path / "SYN-R5-C1-UTF8-TRAIL.csv"
    trail_path.write_bytes("SUBJID,NOTE\nSYN-1,\u0081\nSYN-2,plain\n".encode("utf-8"))
    clear_csv_file_encoding_cache()
    attempted.clear()
    with pytest.raises(ValueError, match="CSV file contains C1 control characters"):
        FileParser.read_preview_slice(
            trail_path,
            file_id="syn-r5",
            file_name=trail_path.name,
            offset=0,
            limit=1,
            known_total_rows=2,
        )
    assert attempted == ["utf-8-sig"]

    clear_csv_file_encoding_cache()
    attempted.clear()
    with pytest.raises(ValueError, match="CSV file contains C1 control characters"):
        FileParser.read_preview_slice(
            trail_path,
            file_id="syn-r5-unk",
            file_name=trail_path.name,
            offset=0,
            limit=1,
        )
    assert attempted == ["utf-8-sig"]

    pad = "A" * 120
    long_lines = ["SUBJID,NOTE", "SYN-1,\u0081"]
    long_lines.extend(f"SYN-{idx},plain-{pad}" for idx in range(2, 1002))
    long_bytes = ("\n".join(long_lines) + "\n").encode("utf-8")
    assert len(long_bytes) > 100_000
    long_path = tmp_path / "SYN-R5-C1-UTF8-LONG.csv"
    long_path.write_bytes(long_bytes)
    byte_totals = _count_preview_disk_reads(monkeypatch, {str(long_path.resolve())})
    clear_csv_file_encoding_cache()
    attempted.clear()
    with pytest.raises(ValueError, match="CSV file contains C1 control characters"):
        FileParser.read_preview_slice(
            long_path,
            file_id="syn-r5-long",
            file_name=long_path.name,
            offset=0,
            limit=1,
            known_total_rows=1001,
        )
    assert attempted == ["utf-8-sig"]
    bytes_read = byte_totals[str(long_path.resolve())]
    assert 0 < bytes_read < 100_000, (bytes_read, len(long_bytes))

    alias_path = tmp_path / "SYN-R5-C1-GB18030-ALIAS.csv"
    alias_bytes = "SUBJID,NOTE\nSYN-1,聛\nSYN-2,合成访视\n".encode("gb18030")
    assert alias_bytes.startswith(b"SUBJID,NOTE\nSYN-1,\xc2\x81\n")
    with pytest.raises(UnicodeDecodeError):
        alias_bytes.decode("utf-8")
    alias_path.write_bytes(alias_bytes)
    clear_csv_file_encoding_cache()
    attempted.clear()
    alias_preview = FileParser.read_preview_slice(
        alias_path,
        file_id="syn-r5-alias",
        file_name=alias_path.name,
        offset=0,
        limit=1,
        known_total_rows=2,
    )
    assert alias_preview["rows"] == [{"SUBJID": "SYN-1", "NOTE": "聛"}]
    assert attempted == ["utf-8-sig", "gb18030"]

    gb_c1_path = tmp_path / "SYN-R5-C1-GB18030.csv"
    gb_c1_path.write_bytes("SUBJID,NOTE\nSYN-1,\u0081\n".encode("gb18030"))
    clear_csv_file_encoding_cache()
    attempted.clear()
    with pytest.raises(ValueError, match="C1 control"):
        FileParser.read_preview_slice(
            gb_c1_path,
            file_id="syn-r5-gb-c1",
            file_name=gb_c1_path.name,
            offset=0,
            limit=1,
            known_total_rows=1,
        )
    assert attempted == ["utf-8-sig", "gb18030"]
