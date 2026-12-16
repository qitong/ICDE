"""
100% Synthetic (`SYN-*`) positive, negative, isolation, atomic rollback, `RAW 0o444` immutability,
cascade deletion, and Q2 Canary Dual-End `sample_values` Redaction tests for `qitong/ICDE#17` S2.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import re
import stat
from typing import Dict, List, Tuple
import zipfile

from fastapi.testclient import TestClient
import pandas as pd
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.harness.opencode_config import OpenCodeConfigBuilder
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.mcp.tools import ICDEMCPTools
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.chat import MentionRef
from app.services.llm_service import LLMService


def _build_syn_phase1_cohort_csv() -> Tuple[str, List[float]]:
    """
    Build 20-subject synthetic `SYN_PHASE1_COHORT.csv`:
    - `SUBJID`: `SYN-SUBJ-0001` .. `SYN-SUBJ-0020`
    - `SEX`: 11 `M` and 9 `F` (`2/20 = 0.10` -> initially misclassified as `text` by `FileParser`)
    - `CNSR`: 8 `0` and 12 `1` (integer `0/1` -> initially misclassified as `numeric` by `FileParser`)
    - `AGE`: 17 numeric values + 2 empty cells (`""`) + 1 `"UNK"` sentinel
    - `LAB_LDH`: 18 valid numeric values (including `999.5` and `1999`) + 2 numeric sentinel `999` cells
    - `OS_MONTHS`: 20 continuous survival times
    """
    valid_ages: List[float] = [
        42, 45, 48, 50, 51, 53, 55, 57, 58, 60, 62, 64, 66, 68, 70, 72, 75
    ]
    age_cells = [str(a) for a in valid_ages] + ["", "", "UNK"]
    sex_cells = ["M"] * 11 + ["F"] * 9
    cnsr_cells = ["0"] * 8 + ["1"] * 12
    ldh_cells = [
        "180", "195", "210", "225", "240", "255", "270", "285", "300", "315",
        "330", "345", "360", "375", "390", "405", "999.5", "1999", "999", "999",
    ]
    os_cells = [f"{round(4.5 + idx * 1.25, 2)}" for idx in range(20)]

    lines = ["SUBJID,AGE,SEX,CNSR,LAB_LDH,OS_MONTHS"]
    for i in range(20):
        subjid = f"SYN-SUBJ-{i + 1:04d}"
        lines.append(
            f"{subjid},{age_cells[i]},{sex_cells[i]},{cnsr_cells[i]},{ldh_cells[i]},{os_cells[i]}"
        )
    return "\n".join(lines) + "\n", [float(a) for a in valid_ages]


@pytest.fixture
def s2_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated FastAPI TestClient + file-backed SQLite DB + tmp_path uploads (0 workspace residue)."""
    import app.config as app_config
    import app.routers.datasets as datasets_router_mod
    import app.routers.projects as projects_router_mod

    db_path = tmp_path / "syn_s2_codebook.sqlite"
    upload_dir = tmp_path / "syn_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    secret_path = tmp_path / ".syn_secret_key"

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router_mod, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router_mod, "UPLOAD_DIR", upload_dir)

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionTesting = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    app = create_app(static_dir=tmp_path / "nonexistent_static")

    def override_get_db():
        session = SessionTesting()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield {
            "client": client,
            "engine": engine,
            "SessionLocal": SessionTesting,
            "db_path": db_path,
            "upload_dir": upload_dir,
            "secret_path": secret_path,
        }

    # Unlock any remaining 0o444/0o555 RAW test directories in tmp_path for clean teardown
    for child in upload_dir.rglob("*"):
        try:
            if not child.is_symlink():
                os.chmod(child, 0o755 if child.is_dir() else 0o644)
        except OSError:
            pass
    engine.dispose()


def _create_project_and_upload_csv(
    client: TestClient,
    *,
    project_name: str,
    dataset_name: str,
    filename: str,
    csv_content: str,
) -> Tuple[Dict, Dict, Dict]:
    proj_resp = client.post("/api/projects", json={"name": project_name})
    assert proj_resp.status_code == 201, proj_resp.text
    project = proj_resp.json()

    ds_resp = client.post(
        "/api/datasets",
        json={
            "name": dataset_name,
            "description": f"Synthetic cohort {dataset_name}",
            "project_id": project["id"],
            "study_name": "SYN-TRIAL-01",
            "version_name": "v1.0",
        },
    )
    assert ds_resp.status_code == 201, ds_resp.text
    dataset = ds_resp.json()

    up_resp = client.post(
        f"/api/datasets/{dataset['id']}/files?project_id={project['id']}",
        files=[("files", (filename, io.BytesIO(csv_content.encode("utf-8")), "text/csv"))],
    )
    assert up_resp.status_code == 200, up_resp.text
    uploaded_file = up_resp.json()[0]
    return project, dataset, uploaded_file


class TestS2PositiveCodebookFlow:
    """S2-POS-1 & S2-POS-2 positive synthetic clinical codebook verification."""

    def test_s2_pos_1_small_sample_override_profiles_sentinels_reset_and_context_sync(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]
        csv_text, valid_ages = _build_syn_phase1_cohort_csv()

        project, dataset, uploaded_file = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-NSCLC",
            dataset_name="SYN_PHASE1_COHORT",
            filename="SYN_PHASE1_COHORT.csv",
            csv_content=csv_text,
        )
        pid = project["id"]
        ds_id = dataset["id"]

        # Capture initial RAW file permissions (0o444) and SHA-256
        with s2_app_env["SessionLocal"]() as db:
            db_file = db.query(DatasetFile).filter(DatasetFile.id == uploaded_file["id"]).first()
            assert db_file is not None
            raw_path = Path(db_file.file_path)
            sha_before = WorkspaceGuard.compute_sha256(raw_path)
            assert stat.S_IMODE(os.stat(raw_path).st_mode) == 0o444

        # 1. Initial GET: verify FileParser small-sample misclassifications & Q1 zero auto-guessing
        init_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
        assert init_resp.status_code == 200, init_resp.text
        init_body = init_resp.json()
        assert init_body["row_count"] == 20
        assert init_body["column_count"] == 6
        vars_by_name = {v["column_name"]: v for v in init_body["variables"]}

        # SEX (2/20 = 0.10) initially misclassified as `text`; CNSR (0/1) initially `numeric`
        assert vars_by_name["SEX"]["inferred_data_type"] == "text"
        assert vars_by_name["SEX"]["effective_data_type"] == "text"
        assert vars_by_name["SEX"]["is_type_overridden"] is False

        assert vars_by_name["CNSR"]["inferred_data_type"] == "numeric"
        assert vars_by_name["CNSR"]["effective_data_type"] == "numeric"
        assert vars_by_name["CNSR"]["is_type_overridden"] is False

        # Q1: Before declaring missing_codes, "UNK" and 999 are NEVER heuristically guessed as missing!
        assert vars_by_name["AGE"]["null_missing_count"] == 2
        assert vars_by_name["AGE"]["sentinel_missing_count"] == 0
        assert vars_by_name["AGE"]["missing_count"] == 2
        assert vars_by_name["LAB_LDH"]["null_missing_count"] == 0
        assert vars_by_name["LAB_LDH"]["sentinel_missing_count"] == 0
        assert vars_by_name["LAB_LDH"]["missing_count"] == 0

        # 2. PATCH clinical codebook: override types, set labels/units/roles/value_labels/missing_codes
        patch_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}",
            json={
                "variables": [
                    {
                        "column_name": "SUBJID",
                        "effective_data_type": "identifier",
                        "clinical_role": "primary_key",
                        "label": "受试者唯一编码",
                    },
                    {
                        "column_name": "SEX",
                        "effective_data_type": "categorical",
                        "clinical_role": "baseline_covariate",
                        "label": "性别",
                        "value_labels": {"M": "男", "F": "女"},
                    },
                    {
                        "column_name": "CNSR",
                        "effective_data_type": "categorical",
                        "clinical_role": "censoring",
                        "label": "总生存删失标志",
                        "value_labels": {"0": "死亡事件", "1": "删失"},
                        "description": "CDISC ADTTE 删失方向: 0=事件, 1=删失",
                    },
                    {
                        "column_name": "AGE",
                        "effective_data_type": "numeric",
                        "clinical_role": "baseline_covariate",
                        "label": "入组年龄",
                        "unit": "岁",
                        "missing_codes": ["UNK"],
                    },
                    {
                        "column_name": "LAB_LDH",
                        "effective_data_type": "numeric",
                        "clinical_role": "baseline_covariate",
                        "label": "基线乳酸脱氢酶",
                        "unit": "U/L",
                        "missing_codes": ["999"],
                    },
                    {
                        "column_name": "OS_MONTHS",
                        "effective_data_type": "numeric",
                        "clinical_role": "endpoint",
                        "label": "总生存期",
                        "unit": "月",
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        patched = patch_resp.json()
        assert patched["patient_id_column"] == "SUBJID"
        pvars = {v["column_name"]: v for v in patched["variables"]}

        # Verify Dataset.patient_id_column synced in SQLite
        ds_detail = client.get(f"/api/datasets/{ds_id}?project_id={pid}").json()
        assert ds_detail["patient_id_column"] == "SUBJID"

        # Verify AGE completeness (2 null + 1 "UNK" = 3 / 20 = 15.0%) & exact 5-number quantiles on 17 ages
        age_prof = pvars["AGE"]
        assert age_prof["null_missing_count"] == 2
        assert age_prof["sentinel_missing_count"] == 1
        assert age_prof["missing_count"] == 3
        assert age_prof["non_null_count"] == 17
        assert age_prof["missing_rate"] == pytest.approx(0.15)
        assert age_prof["unparseable_count"] == 0
        expected_q = pd.Series(valid_ages, dtype="float64").quantile([0.0, 0.25, 0.5, 0.75, 1.0])
        assert age_prof["quantiles"] == {
            "min": round(float(expected_q.loc[0.0]), 6),
            "p25": round(float(expected_q.loc[0.25]), 6),
            "median": round(float(expected_q.loc[0.5]), 6),
            "p75": round(float(expected_q.loc[0.75]), 6),
            "max": round(float(expected_q.loc[1.0]), 6),
        }

        # Verify numeric sentinel "999" matches exact 999/999.0 WITHOUT matching 999.5 or 1999!
        ldh_prof = pvars["LAB_LDH"]
        assert ldh_prof["null_missing_count"] == 0
        assert ldh_prof["sentinel_missing_count"] == 2
        assert ldh_prof["missing_count"] == 2
        assert ldh_prof["non_null_count"] == 18
        assert ldh_prof["unparseable_count"] == 0
        assert ldh_prof["quantiles"]["max"] == 1999.0

        # Verify CNSR & SEX overridden categorical frequency bars
        cnsr_prof = pvars["CNSR"]
        assert cnsr_prof["is_type_overridden"] is True
        assert cnsr_prof["label"] == "总生存删失标志"
        assert cnsr_prof["clinical_role"] == "censoring"
        assert cnsr_prof["frequencies"] == [
            {
                "value": "0",
                "label": "死亡事件",
                "count": 8,
                "rate": 0.4,
                "total_rate": 0.4,
            },
            {
                "value": "1",
                "label": "删失",
                "count": 12,
                "rate": 0.6,
                "total_rate": 0.6,
            },
        ]

        sex_prof = pvars["SEX"]
        assert sex_prof["is_type_overridden"] is True
        assert sex_prof["frequencies"] == [
            {"value": "M", "label": "男", "count": 11, "rate": 0.55, "total_rate": 0.55},
            {"value": "F", "label": "女", "count": 9, "rate": 0.45, "total_rate": 0.45},
        ]

        # 3. Verify `icde_inspect_dataset` AND `@` mention context immediately reflect codebook overlay
        with s2_app_env["SessionLocal"]() as db:
            mcp_tools = ICDEMCPTools(db, upload_dir=s2_app_env["upload_dir"], project_id=pid)
            inspected = mcp_tools.icde_inspect_dataset(ds_id)
            insp_cols = {c["name"]: c for c in inspected["columns"]}

            assert insp_cols["CNSR"]["label"] == "总生存删失标志"
            assert insp_cols["CNSR"]["effective_data_type"] == "categorical"
            assert insp_cols["CNSR"]["is_type_overridden"] is True
            assert insp_cols["CNSR"]["clinical_role"] == "censoring"
            assert insp_cols["CNSR"]["value_labels"] == {"0": "死亡事件", "1": "删失"}
            assert insp_cols["CNSR"]["sample_values"] == ["0", "1"]
            assert insp_cols["CNSR"]["sample_values_redacted"] is False

            assert insp_cols["AGE"]["unit"] == "岁"
            assert insp_cols["AGE"]["missing_codes"] == ["UNK"]
            assert insp_cols["AGE"]["missing_count"] == 3
            assert insp_cols["AGE"]["missing_rate"] == pytest.approx(0.15)
            assert insp_cols["AGE"]["sample_values"] == []
            assert insp_cols["AGE"]["sample_values_redacted"] is True

            assert insp_cols["SUBJID"]["sample_values"] == []
            assert insp_cols["SUBJID"]["sample_values_redacted"] is True

            llm_svc = LLMService(db, secret_key_file=s2_app_env["secret_path"])
            mentions = [
                MentionRef(type="dataset", id=ds_id, path="@SYN-TRIAL-01/SYN_PHASE1_COHORT")
            ]
            chat_ctx = llm_svc.build_context(project_id=pid, mentions=mentions)
            assert len(chat_ctx.mentioned_files) == 1
            ctx_cols = {c["name"]: c for c in (chat_ctx.mentioned_files[0].columns or [])}
            assert ctx_cols["CNSR"]["label"] == "总生存删失标志"
            assert ctx_cols["CNSR"]["value_labels"] == {"0": "死亡事件", "1": "删失"}
            sys_prompt = llm_svc._build_system_prompt(chat_ctx)
            assert "总生存删失标志" in sys_prompt
            assert "死亡事件" in sys_prompt
            assert "unit=岁" in sys_prompt

        # 4. Verify one-click reset (`reset_type_only=True` keeps label, `reset_type_only=False` full reset)
        reset_type_resp = client.post(
            f"/api/datasets/{ds_id}/variables/reset?project_id={pid}",
            json={"column_names": ["SEX"], "reset_type_only": True},
        )
        assert reset_type_resp.status_code == 200, reset_type_resp.text
        sex_after_type_reset = {
            v["column_name"]: v for v in reset_type_resp.json()["variables"]
        }["SEX"]
        assert sex_after_type_reset["effective_data_type"] == "text"
        assert sex_after_type_reset["is_type_overridden"] is False
        assert sex_after_type_reset["label"] == "性别"

        full_reset_resp = client.post(
            f"/api/datasets/{ds_id}/variables/reset?project_id={pid}",
            json={"column_names": ["SEX"], "reset_type_only": False},
        )
        assert full_reset_resp.status_code == 200
        sex_after_full_reset = {
            v["column_name"]: v for v in full_reset_resp.json()["variables"]
        }["SEX"]
        assert sex_after_full_reset["label"] is None
        assert sex_after_full_reset["value_labels"] is None
        assert sex_after_full_reset["clinical_role"] == "general"

        # 5. RAW file permission and SHA-256 remained 100% untouched
        assert stat.S_IMODE(os.stat(raw_path).st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(raw_path) == sha_before

    def test_s2_pos_2_json_and_csv_export_import_lossless_round_trip(self, s2_app_env):
        client: TestClient = s2_app_env["client"]
        csv_text, _ = _build_syn_phase1_cohort_csv()

        project, ds_v1, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-ROUNDTRIP",
            dataset_name="SYN_PHASE1_COHORT",
            filename="SYN_PHASE1_COHORT.csv",
            csv_content=csv_text,
        )
        pid = project["id"]

        # Configure all 6 columns on V1
        expected_config = [
            {
                "column_name": "SUBJID",
                "effective_data_type": "identifier",
                "clinical_role": "primary_key",
                "label": "受试者主键",
                "unit": None,
                "value_labels": None,
                "missing_codes": [],
                "description": "唯一合成受试者编码",
            },
            {
                "column_name": "AGE",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "年龄",
                "unit": "岁",
                "value_labels": None,
                "missing_codes": ["UNK", "NA"],
                "description": "筛选期年龄",
            },
            {
                "column_name": "SEX",
                "effective_data_type": "categorical",
                "clinical_role": "baseline_covariate",
                "label": "生理性别",
                "unit": None,
                "value_labels": {"M": "男性", "F": "女性"},
                "missing_codes": [],
                "description": None,
            },
            {
                "column_name": "CNSR",
                "effective_data_type": "ordinal",
                "clinical_role": "censoring",
                "label": "总生存删失标志",
                "unit": None,
                "value_labels": {"0": "死亡事件", "1": "右删失"},
                "missing_codes": ["-99"],
                "description": "0=event, 1=censored",
            },
            {
                "column_name": "LAB_LDH",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "基线LDH",
                "unit": "U/L",
                "value_labels": None,
                "missing_codes": ["999"],
                "description": "中心实验室测定",
            },
            {
                "column_name": "OS_MONTHS",
                "effective_data_type": "numeric",
                "clinical_role": "endpoint",
                "label": "总生存时间",
                "unit": "月",
                "value_labels": None,
                "missing_codes": [],
                "description": "从首次给药至死亡或末次随访",
            },
        ]
        r_patch = client.patch(
            f"/api/datasets/{ds_v1['id']}/variables?project_id={pid}",
            json={"variables": expected_config},
        )
        assert r_patch.status_code == 200, r_patch.text

        # Export JSON and CSV from V1
        exp_json_resp = client.get(
            f"/api/datasets/{ds_v1['id']}/variables/export?project_id={pid}&format=json"
        )
        assert exp_json_resp.status_code == 200
        exported_json_text = exp_json_resp.text

        exp_csv_resp = client.get(
            f"/api/datasets/{ds_v1['id']}/variables/export?project_id={pid}&format=csv"
        )
        assert exp_csv_resp.status_code == 200
        exported_csv_text = exp_csv_resp.text

        # Create two V2 lock datasets in the same project
        for suffix, fmt, payload_bytes, media_type in [
            ("JSON", "json", exported_json_text.encode("utf-8"), "application/json"),
            ("CSV", "csv", exported_csv_text.encode("utf-8"), "text/csv"),
        ]:
            ds_v2_resp = client.post(
                "/api/datasets",
                json={
                    "name": f"SYN_PHASE1_COHORT_V2_{suffix}",
                    "project_id": pid,
                },
            )
            assert ds_v2_resp.status_code == 201
            ds_v2 = ds_v2_resp.json()
            up_v2 = client.post(
                f"/api/datasets/{ds_v2['id']}/files?project_id={pid}",
                files=[
                    (
                        "files",
                        (
                            f"SYN_PHASE1_COHORT_V2_{suffix}.csv",
                            io.BytesIO(csv_text.encode("utf-8")),
                            "text/csv",
                        ),
                    )
                ],
            )
            assert up_v2.status_code == 200

            imp_resp = client.post(
                f"/api/datasets/{ds_v2['id']}/variables/import?project_id={pid}",
                files=[("file", (f"codebook.{fmt}", io.BytesIO(payload_bytes), media_type))],
            )
            assert imp_resp.status_code == 200, imp_resp.text
            imported_body = imp_resp.json()
            assert imported_body["patient_id_column"] == "SUBJID"

            # Re-fetch via GET to verify SQLite persistence
            persisted = client.get(
                f"/api/datasets/{ds_v2['id']}/variables?project_id={pid}"
            ).json()
            got_by_col = {v["column_name"]: v for v in persisted["variables"]}

            for exp in expected_config:
                got = got_by_col[exp["column_name"]]
                assert got["effective_data_type"] == exp["effective_data_type"]
                assert got["clinical_role"] == exp["clinical_role"]
                assert got["label"] == exp["label"]
                assert got["unit"] == exp["unit"]
                assert got["value_labels"] == exp["value_labels"]
                assert got["missing_codes"] == exp["missing_codes"]
                assert got["description"] == exp["description"]


class TestS2NegativeValidationIsolationAndImmutability:
    """S2-NEG-1 atomic rollback, `project_id` isolation, dirty-numeric degradation & cascade cleanup."""

    def test_s2_neg_1_atomic_rollback_scope_isolation_dirty_numeric_raw_hash_and_cascade_delete(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]

        csv_nsclc = (
            "SUBJID,AGE,SEX,LAB_TEXT\n"
            "SYN-SUBJ-01,55,M,12.5\n"
            "SYN-SUBJ-02,61,F,PENDING\n"
            "SYN-SUBJ-03,49,M,18.0\n"
            "SYN-SUBJ-04,67,F,22.5\n"
        )
        proj_nsclc, ds_nsclc, file_nsclc = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-NSCLC",
            dataset_name="SYN_NSCLC_COHORT",
            filename="SYN_NSCLC_COHORT.csv",
            csv_content=csv_nsclc,
        )
        pid_nsclc = proj_nsclc["id"]
        ds_id = ds_nsclc["id"]

        proj_htn = client.post("/api/projects", json={"name": "SYN-PROJ-HTN"}).json()
        pid_htn = proj_htn["id"]

        with s2_app_env["SessionLocal"]() as db:
            db_file = db.query(DatasetFile).filter(DatasetFile.id == file_nsclc["id"]).first()
            assert db_file is not None
            raw_path = Path(db_file.file_path)
            sha_initial = WorkspaceGuard.compute_sha256(raw_path)
            assert stat.S_IMODE(os.stat(raw_path).st_mode) == 0o444

        # 1. Import with 2 valid columns (`AGE`, `SEX`) + 1 `NON_EXISTENT_BIOMARKER`
        #    -> HTTP 422 listing `unknown_columns: ["NON_EXISTENT_BIOMARKER"]` AND 0 partial writes!
        bad_import_resp = client.post(
            f"/api/datasets/{ds_id}/variables/import?project_id={pid_nsclc}",
            json={
                "variables": [
                    {
                        "column_name": "AGE",
                        "label": "不应被半截写入的年龄标签",
                        "unit": "岁",
                    },
                    {
                        "column_name": "SEX",
                        "effective_data_type": "categorical",
                        "label": "不应被半截写入的性别标签",
                    },
                    {
                        "column_name": "NON_EXISTENT_BIOMARKER",
                        "effective_data_type": "numeric",
                        "label": "不存在的标志物",
                    },
                ]
            },
        )
        assert bad_import_resp.status_code == 422
        err_json = bad_import_resp.json()
        assert err_json["unknown_columns"] == ["NON_EXISTENT_BIOMARKER"]
        assert err_json["detail"]["unknown_columns"] == ["NON_EXISTENT_BIOMARKER"]

        # Verify ZERO partial writes in SQLite and GET response
        after_bad_import = client.get(
            f"/api/datasets/{ds_id}/variables?project_id={pid_nsclc}"
        ).json()
        cols_after = {v["column_name"]: v for v in after_bad_import["variables"]}
        assert cols_after["AGE"]["label"] is None
        assert cols_after["SEX"]["label"] is None
        with s2_app_env["SessionLocal"]() as db:
            assert (
                db.query(DatasetVariable).filter(DatasetVariable.dataset_id == ds_id).count()
                == 0
            )

        # 2. Multiple columns set to `clinical_role="primary_key"` -> HTTP 422 + atomic rollback!
        multi_pk_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid_nsclc}",
            json={
                "variables": [
                    {
                        "column_name": "SUBJID",
                        "clinical_role": "primary_key",
                        "label": "主键1",
                    },
                    {
                        "column_name": "AGE",
                        "clinical_role": "primary_key",
                        "label": "主键2",
                    },
                ]
            },
        )
        assert multi_pk_resp.status_code == 422
        assert multi_pk_resp.json()["code"] == "MULTIPLE_PRIMARY_KEYS_NOT_SUPPORTED"
        with s2_app_env["SessionLocal"]() as db:
            assert (
                db.query(DatasetVariable).filter(DatasetVariable.dataset_id == ds_id).count()
                == 0
            )

        # Also reject empty missing sentinel strings or non-string missing_codes with HTTP 422
        bad_sentinel_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid_nsclc}",
            json={"variables": [{"column_name": "AGE", "missing_codes": ["   "]}]},
        )
        assert bad_sentinel_resp.status_code == 422
        assert bad_sentinel_resp.json()["code"] == "INVALID_MISSING_CODES"

        non_str_sentinel_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid_nsclc}",
            json={"variables": [{"column_name": "AGE", "missing_codes": [999]}]},
        )
        assert non_str_sentinel_resp.status_code == 422
        assert non_str_sentinel_resp.json()["code"] == "INVALID_MISSING_CODES"

        # 3. Missing `project_id` -> HTTP 422 (`PROJECT_SCOPE_REQUIRED`) across all endpoints
        for method, path, kwargs in [
            ("GET", f"/api/datasets/{ds_id}/variables", {}),
            (
                "PATCH",
                f"/api/datasets/{ds_id}/variables",
                {"json": {"variables": [{"column_name": "AGE", "label": "年龄"}]}},
            ),
            ("POST", f"/api/datasets/{ds_id}/variables/reset", {"json": {}}),
            (
                "POST",
                f"/api/datasets/{ds_id}/variables/import",
                {"json": {"variables": [{"column_name": "AGE", "label": "年龄"}]}},
            ),
            ("GET", f"/api/datasets/{ds_id}/variables/export?format=json", {}),
        ]:
            no_pid_resp = client.request(method, path, **kwargs)
            assert no_pid_resp.status_code == 422, f"{method} {path}: {no_pid_resp.text}"
            assert "PROJECT_SCOPE_REQUIRED" in no_pid_resp.text

        # 4. Wrong project `SYN-PROJ-HTN` -> HTTP 404 across GET / PATCH / reset / import / export
        for method, path, kwargs in [
            ("GET", f"/api/datasets/{ds_id}/variables?project_id={pid_htn}", {}),
            (
                "PATCH",
                f"/api/datasets/{ds_id}/variables?project_id={pid_htn}",
                {"json": {"variables": [{"column_name": "AGE", "label": "越界修改"}]}},
            ),
            (
                "POST",
                f"/api/datasets/{ds_id}/variables/reset?project_id={pid_htn}",
                {"json": {}},
            ),
            (
                "POST",
                f"/api/datasets/{ds_id}/variables/import?project_id={pid_htn}",
                {"json": {"variables": [{"column_name": "AGE", "label": "越界导入"}]}},
            ),
            (
                "GET",
                f"/api/datasets/{ds_id}/variables/export?project_id={pid_htn}&format=csv",
                {},
            ),
        ]:
            cross_resp = client.request(method, path, **kwargs)
            assert cross_resp.status_code == 404, f"{method} {path}: {cross_resp.text}"

        # 5. Unassigned legacy dataset (`project_id IS NULL`) -> HTTP 404 when queried under a project scope
        with s2_app_env["SessionLocal"]() as db:
            legacy_ds = Dataset(
                name="SYN_LEGACY_UNASSIGNED",
                type=DatasetType.RAW,
                project_id=None,
                folder_path=str(s2_app_env["upload_dir"] / "legacy_unassigned"),
            )
            db.add(legacy_ds)
            db.commit()
            legacy_id = legacy_ds.id

        unassigned_resp = client.get(
            f"/api/datasets/{legacy_id}/variables?project_id={pid_nsclc}"
        )
        assert unassigned_resp.status_code == 404

        # 6. Dirty numeric degradation: forcing `LAB_TEXT` (containing `"PENDING"`) to `numeric`
        #    -> HTTP 200 with `unparseable_count=1`, valid finite quantiles on [12.5, 18.0, 22.5], 0 crash!
        dirty_num_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid_nsclc}",
            json={
                "variables": [
                    {
                        "column_name": "LAB_TEXT",
                        "effective_data_type": "numeric",
                        "label": "实验室数值列",
                    }
                ]
            },
        )
        assert dirty_num_resp.status_code == 200, dirty_num_resp.text
        lab_prof = {
            v["column_name"]: v for v in dirty_num_resp.json()["variables"]
        }["LAB_TEXT"]
        assert lab_prof["unparseable_count"] == 1
        assert lab_prof["non_null_count"] == 4
        assert lab_prof["quantiles"] == {
            "min": 12.5,
            "p25": 15.25,
            "median": 18.0,
            "p75": 20.25,
            "max": 22.5,
        }

        # 7. Verify RAW CSV file mode remains `0o444` and SHA-256 hash is 100% identical
        assert stat.S_IMODE(os.stat(raw_path).st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(raw_path) == sha_initial

        # 8. Verify DeletionCoordinator cleanly cascades DatasetVariable rows on BOTH single-dataset
        #    delete AND full-project delete with HTTP 204 and zero residue!
        _, ds_second, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-DELETE-CHECK",
            dataset_name="SYN_TO_DELETE_WITH_PROJ",
            filename="SYN_TO_DELETE.csv",
            csv_content=csv_nsclc,
        )
        pid_del_proj = ds_second["project_id"]
        assert (
            client.patch(
                f"/api/datasets/{ds_second['id']}/variables?project_id={pid_del_proj}",
                json={"variables": [{"column_name": "AGE", "label": "随项目级联删除"}]},
            ).status_code
            == 200
        )

        # Single dataset delete -> HTTP 204, 0 DatasetVariable rows for ds_id
        del_ds_resp = client.delete(f"/api/datasets/{ds_id}?project_id={pid_nsclc}")
        assert del_ds_resp.status_code == 204
        with s2_app_env["SessionLocal"]() as db:
            assert (
                db.query(DatasetVariable).filter(DatasetVariable.dataset_id == ds_id).count()
                == 0
            )

        # Project delete -> HTTP 204, 0 DatasetVariable rows for ds_second
        del_proj_resp = client.delete(f"/api/projects/{pid_del_proj}")
        assert del_proj_resp.status_code == 204
        with s2_app_env["SessionLocal"]() as db:
            assert (
                db.query(DatasetVariable)
                .filter(DatasetVariable.dataset_id == ds_second["id"])
                .count()
                == 0
            )

    def test_legacy_pre_s2_sqlite_schema_upgrades_idempotently(self, tmp_path: Path):
        """Verify `init_db` upgrades a SQLite DB containing legacy `schema.sql` `dataset_variables` draft."""
        legacy_db_file = tmp_path / "legacy_pre_s2.sqlite"
        legacy_engine = create_engine(f"sqlite:///{legacy_db_file}")
        with legacy_engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE dataset_variables ("
                    "id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL, name TEXT NOT NULL, data_type TEXT NOT NULL"
                    ")"
                )
            )
        init_db(legacy_engine)
        with legacy_engine.connect() as conn:
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('dataset_variables')")).fetchall()
            }
        assert {
            "id",
            "dataset_id",
            "file_id",
            "column_name",
            "inferred_data_type",
            "effective_data_type",
            "value_labels",
            "missing_codes",
        }.issubset(cols)
        legacy_engine.dispose()


class TestS2CanaryDualEndRedaction:
    """S2-NEG-2 Locked Q2 Canary Dual-End `sample_values` Stripping Assertion."""

    def test_s2_neg_2_zero_canary_leakage_across_json_csv_exports_mcp_inspect_and_chat_mentions(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]

        canary_id = "SYN-CANARY-ID-9999"
        canary_note = "SYN_CANARY_NOTE_TEXT"
        canary_date = "2026-11-19"
        canary_number = "739182.45"
        canary_unlabelled_cat = "SYN_CANARY_UNLABELLED_CAT"

        canary_csv = (
            "SUBJID,CLINICAL_NOTE,VISIT_DATE,RAW_BIOMARKER,UNLABELLED_ARM,CNSR\n"
            f"{canary_id},{canary_note},{canary_date},{canary_number},{canary_unlabelled_cat},0\n"
            "SYN-SUBJ-0002,SYN_ROUTINE_NOTE_2,2026-10-01,12.10,SYN_OTHER_ARM,1\n"
            "SYN-SUBJ-0003,SYN_ROUTINE_NOTE_3,2026-10-02,15.40,SYN_OTHER_ARM,1\n"
        )

        project, dataset, uploaded_file = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-CANARY",
            dataset_name="SYN_CANARY_COHORT",
            filename="SYN_CANARY_COHORT.csv",
            csv_content=canary_csv,
        )
        pid = project["id"]
        ds_id = dataset["id"]
        file_id = uploaded_file["id"]

        # Configure roles/types: UNLABELLED_ARM is categorical WITHOUT value_labels;
        # CNSR is categorical WITH explicit bounded value_labels.
        patch_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}",
            json={
                "variables": [
                    {
                        "column_name": "SUBJID",
                        "effective_data_type": "identifier",
                        "clinical_role": "primary_key",
                        "label": "受试者编码",
                    },
                    {
                        "column_name": "CLINICAL_NOTE",
                        "effective_data_type": "text",
                        "label": "自由文本访视备注",
                    },
                    {
                        "column_name": "VISIT_DATE",
                        "effective_data_type": "date",
                        "clinical_role": "visit_time",
                        "label": "访视日期",
                    },
                    {
                        "column_name": "RAW_BIOMARKER",
                        "effective_data_type": "numeric",
                        "clinical_role": "baseline_covariate",
                        "label": "未脱敏连续标志物",
                        "unit": "ng/mL",
                    },
                    {
                        "column_name": "UNLABELLED_ARM",
                        "effective_data_type": "categorical",
                        "clinical_role": "treatment_arm",
                        "label": "未声明码表分组列",
                    },
                    {
                        "column_name": "CNSR",
                        "effective_data_type": "categorical",
                        "clinical_role": "censoring",
                        "label": "删失标志",
                        "value_labels": {"0": "事件", "1": "删失"},
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text

        # (a) Exported `codebook.json`
        export_json_text = client.get(
            f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=json"
        ).text

        # (b) Exported `codebook.csv`
        export_csv_text = client.get(
            f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv"
        ).text

        with s2_app_env["SessionLocal"]() as db:
            # (c) `icde_inspect_dataset` MCP tool output
            mcp_tools = ICDEMCPTools(db, upload_dir=s2_app_env["upload_dir"], project_id=pid)
            mcp_payload_text = json.dumps(
                mcp_tools.icde_inspect_dataset(ds_id),
                ensure_ascii=False,
            )

            # (d) Chat `@` dataset & `@` file mention context + system prompt + OpenCode AGENTS.md
            llm_svc = LLMService(db, secret_key_file=s2_app_env["secret_path"])
            mentions = [
                MentionRef(type="dataset", id=ds_id, path="@SYN_CANARY_COHORT"),
                MentionRef(
                    type="file",
                    id=f"{ds_id}:{file_id}",
                    path="@SYN_CANARY_COHORT/SYN_CANARY_COHORT.csv",
                ),
            ]
            chat_ctx = llm_svc.build_context(project_id=pid, mentions=mentions)
            chat_ctx_json = json.dumps(chat_ctx.model_dump(), ensure_ascii=False)
            chat_system_prompt = llm_svc._build_system_prompt(chat_ctx)

            cfg_builder = OpenCodeConfigBuilder(
                db,
                database_url=f"sqlite:///{s2_app_env['db_path']}",
                upload_dir=s2_app_env["upload_dir"],
            )
            bundle = cfg_builder.build(
                project_id=pid,
                mentions=mentions,
                require_api_key=False,
            )
            try:
                agents_md_text = bundle.agents_md_path.read_text(encoding="utf-8")
            finally:
                bundle.cleanup()

        all_four_surfaces = {
            "codebook.json": export_json_text,
            "codebook.csv": export_csv_text,
            "icde_inspect_dataset": mcp_payload_text,
            "chat_mention_context": "\n".join(
                [chat_ctx_json, chat_system_prompt, agents_md_text]
            ),
        }

        canaries = [
            canary_id,
            canary_note,
            canary_date,
            canary_number,
            canary_unlabelled_cat,
        ]
        for surface_name, full_text in all_four_surfaces.items():
            for canary in canaries:
                assert canary not in full_text, (
                    f"Q2 Redaction Violation: Canary '{canary}' leaked into '{surface_name}'!"
                )


class TestS2CodexRound1FixesAndEdgeCases:
    """Regression suite for Codex Round 1 P1 blockers (P1-2, P1-3) and P2 edge-case hardening."""

    def test_p1_2_csv_formula_injection_neutralization_and_bijective_lossless_round_trip(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]

        # Dataset includes hazardous column names `-delta_score` and `=raw_col`
        hazard_csv = (
            "SUBJID,-delta_score,=raw_col,ARM_CODE,LAB_VAL,CLIN_NOTE\n"
            "SYN-SUBJ-01,-1.5,10,0,4.2,SYN_NOTE_A\n"
            "SYN-SUBJ-02,0.5,20,1,5.8,SYN_NOTE_B\n"
        )
        project, ds_src, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-CSV-CODEC",
            dataset_name="SYN_CSV_HAZARD_SRC",
            filename="SYN_CSV_HAZARD_SRC.csv",
            csv_content=hazard_csv,
        )
        pid = project["id"]

        hazardous_specs = [
            {
                "column_name": "SUBJID",
                "effective_data_type": "identifier",
                "clinical_role": "primary_key",
                "label": "=1+1",
                "unit": "+10",
                "value_labels": None,
                "missing_codes": [],
                "description": "  =cmd(\"SYN\")",
            },
            {
                "column_name": "-delta_score",
                "effective_data_type": "numeric",
                "clinical_role": "endpoint",
                "label": "-0.5 SD, \"quoted\" threshold",
                "unit": "-SD",
                "value_labels": None,
                "missing_codes": ["-99", "=NA"],
                "description": "@ cohort delta,\n=second_line_formula",
            },
            {
                "column_name": "=raw_col",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "'quoted'",
                "unit": "\t=tab_unit",
                "value_labels": None,
                "missing_codes": [],
                "description": "\n+newline_leading_plus, \"with, comma\"",
            },
            {
                "column_name": "ARM_CODE",
                "effective_data_type": "categorical",
                "clinical_role": "treatment_arm",
                "label": "@ treatment_arm",
                "unit": None,
                "value_labels": {"0": "=Arm0, \"control\"", "1": "+Arm1\nactive"},
                "missing_codes": [],
                "description": "Standard multi-line,\n\"quoted\" description",
            },
            {
                "column_name": "LAB_VAL",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "+SUM(A1:A2)",
                "unit": "'mg/dL'",
                "value_labels": None,
                "missing_codes": ["UNK"],
                "description": "'-leading_apostrophe_and_minus",
            },
            {
                "column_name": "CLIN_NOTE",
                "effective_data_type": "text",
                "clinical_role": "general",
                "label": "  @leading_spaces_at",
                "unit": None,
                "value_labels": None,
                "missing_codes": [],
                "description": "'\tleading_apostrophe_tab",
            },
        ]

        patch_resp = client.patch(
            f"/api/datasets/{ds_src['id']}/variables?project_id={pid}",
            json={"variables": hazardous_specs},
        )
        assert patch_resp.status_code == 200, patch_resp.text

        export_resp = client.get(
            f"/api/datasets/{ds_src['id']}/variables/export?project_id={pid}&format=csv"
        )
        assert export_resp.status_code == 200
        exported_csv = export_resp.text

        # 1. Inspect every raw cell in exported CSV: ZERO cell may begin with unescaped
        #    `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, or leading-whitespace `=,+,-,@`!
        parsed_rows = list(csv.reader(io.StringIO(exported_csv)))
        assert len(parsed_rows) == 1 + len(hazardous_specs)
        for row_idx, row_cells in enumerate(parsed_rows[1:], start=2):
            for col_idx, cell in enumerate(row_cells):
                if not cell:
                    continue
                assert cell[0] not in ("=", "+", "-", "@", "\t", "\r", "\n"), (
                    f"Formula hazard at CSV row {row_idx}, col {col_idx}: {cell!r}"
                )
                lstripped = cell.lstrip(" \t\r\n")
                assert not lstripped.startswith(("=", "+", "-", "@")), (
                    f"Whitespace-prefixed formula hazard at CSV row {row_idx}, col {col_idx}: {cell!r}"
                )

        # 2. Import exact exported CSV into a clean reset dataset -> 100% byte-for-byte lossless round-trip!
        reset_resp = client.post(
            f"/api/datasets/{ds_src['id']}/variables/reset?project_id={pid}",
            json={},
        )
        assert reset_resp.status_code == 200

        imp_resp = client.post(
            f"/api/datasets/{ds_src['id']}/variables/import?project_id={pid}",
            files=[("file", ("hazard_codebook.csv", io.BytesIO(exported_csv.encode("utf-8")), "text/csv"))],
        )
        assert imp_resp.status_code == 200, imp_resp.text
        restored = {v["column_name"]: v for v in imp_resp.json()["variables"]}

        for spec in hazardous_specs:
            got = restored[spec["column_name"]]
            assert got["effective_data_type"] == spec["effective_data_type"]
            assert got["clinical_role"] == spec["clinical_role"]
            assert got["label"] == spec["label"]
            assert got["unit"] == spec["unit"]
            assert got["value_labels"] == spec["value_labels"]
            assert got["missing_codes"] == spec["missing_codes"]
            assert got["description"] == spec["description"]

        # 3. Verify hand-authored CSV with unescaped `'Footnote` and `=1+1` imports cleanly
        hand_csv = (
            "column_name,label,description\n"
            "SUBJID,'Footnote text,=1+1\n"
        )
        hand_imp = client.post(
            f"/api/datasets/{ds_src['id']}/variables/import?project_id={pid}&format=csv",
            content=hand_csv.encode("utf-8"),
            headers={"Content-Type": "text/csv; charset=utf-8"},
        )
        assert hand_imp.status_code == 200, hand_imp.text
        subjid_hand = {v["column_name"]: v for v in hand_imp.json()["variables"]}["SUBJID"]
        assert subjid_hand["label"] == "'Footnote text"
        assert subjid_hand["description"] == "=1+1"

    def test_p1_3_multi_file_patient_id_column_deterministic_reconciliation(self, s2_app_env):
        client: TestClient = s2_app_env["client"]

        csv_a = "syn_pat_a,age\nSYN-A-01,52\nSYN-A-02,60\n"
        csv_b = "syn_pat_b,visit_code\nSYN-B-01,V1\nSYN-B-02,V2\n"

        project, dataset, file_a = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-MULTIFILE-PK",
            dataset_name="SYN_MULTIFILE_DATASET",
            filename="SYN_FILE_A.csv",
            csv_content=csv_a,
        )
        pid = project["id"]
        ds_id = dataset["id"]
        file_a_id = file_a["id"]

        up_b = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[("files", ("SYN_FILE_B.csv", io.BytesIO(csv_b.encode("utf-8")), "text/csv"))],
        )
        assert up_b.status_code == 200, up_b.text
        file_b_id = up_b.json()[0]["id"]

        def get_dataset_pk() -> str | None:
            return client.get(f"/api/datasets/{ds_id}?project_id={pid}").json()["patient_id_column"]

        # 1. PATCH PK `syn_pat_a` on File A -> `patient_id_column == "syn_pat_a"`
        r1 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_a_id}",
            json={"variables": [{"column_name": "syn_pat_a", "clinical_role": "primary_key"}]},
        )
        assert r1.status_code == 200
        assert get_dataset_pk() == "syn_pat_a"

        # 2. PATCH PK `syn_pat_b` on File B -> canonical primary File A still holds priority
        r2 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "syn_pat_b", "clinical_role": "primary_key"}]},
        )
        assert r2.status_code == 200
        assert get_dataset_pk() == "syn_pat_a"

        # 3. Reset File A -> File B still has PK `syn_pat_b`, so `patient_id_column` MUST reconcile to `"syn_pat_b"` (NOT None!)
        r3 = client.post(
            f"/api/datasets/{ds_id}/variables/reset?project_id={pid}&file_id={file_a_id}",
            json={},
        )
        assert r3.status_code == 200
        assert r3.json()["patient_id_column"] == "syn_pat_b"
        assert get_dataset_pk() == "syn_pat_b"

        # 4. Import on File B switching PK from `syn_pat_b` -> `visit_code`
        r4 = client.post(
            f"/api/datasets/{ds_id}/variables/import?project_id={pid}&file_id={file_b_id}",
            json={
                "variables": [
                    {"column_name": "syn_pat_b", "clinical_role": "general"},
                    {"column_name": "visit_code", "clinical_role": "primary_key"},
                ]
            },
        )
        assert r4.status_code == 200
        assert get_dataset_pk() == "visit_code"

        # 5. Import on File B clearing PK -> zero files have PK -> `patient_id_column is None`
        r5 = client.post(
            f"/api/datasets/{ds_id}/variables/import?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "visit_code", "clinical_role": "general"}]},
        )
        assert r5.status_code == 200
        assert get_dataset_pk() is None

        # 6. PATCH on File B setting PK `syn_pat_b`, then reset File B -> `None`
        r6 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "syn_pat_b", "clinical_role": "primary_key"}]},
        )
        assert r6.status_code == 200
        assert get_dataset_pk() == "syn_pat_b"

        r7 = client.post(
            f"/api/datasets/{ds_id}/variables/reset?project_id={pid}&file_id={file_b_id}",
            json={},
        )
        assert r7.status_code == 200
        assert r7.json()["patient_id_column"] is None
        assert get_dataset_pk() is None

    def test_p2_1_header_only_zero_row_table_lifecycle(self, s2_app_env):
        client: TestClient = s2_app_env["client"]
        zero_row_csv = "SUBJID,AGE,SEX,CNSR\n"

        project, dataset, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-ZERO-ROW",
            dataset_name="SYN_ZERO_ROW_COHORT",
            filename="SYN_ZERO_ROW.csv",
            csv_content=zero_row_csv,
        )
        pid = project["id"]
        ds_id = dataset["id"]

        get_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
        assert get_resp.status_code == 200, get_resp.text
        body = get_resp.json()
        assert body["row_count"] == 0
        assert body["column_count"] == 4
        for var in body["variables"]:
            assert var["total_count"] == 0
            assert var["non_null_count"] == 0
            assert var["missing_count"] == 0
            assert var["missing_rate"] == 0.0
            assert var["quantiles"] is None

        patch_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}",
            json={
                "variables": [
                    {
                        "column_name": "SUBJID",
                        "effective_data_type": "identifier",
                        "clinical_role": "primary_key",
                        "label": "空表主键",
                    },
                    {
                        "column_name": "AGE",
                        "effective_data_type": "numeric",
                        "unit": "岁",
                        "missing_codes": ["UNK"],
                    },
                    {
                        "column_name": "CNSR",
                        "effective_data_type": "categorical",
                        "value_labels": {"0": "事件", "1": "删失"},
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        pvars = {v["column_name"]: v for v in patch_resp.json()["variables"]}
        assert pvars["AGE"]["quantiles"] is None
        assert pvars["AGE"]["missing_rate"] == 0.0
        assert pvars["CNSR"]["frequencies"] == []

        exp_json = client.get(
            f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=json"
        )
        assert exp_json.status_code == 200
        exp_csv = client.get(
            f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv"
        )
        assert exp_csv.status_code == 200

        assert (
            client.post(
                f"/api/datasets/{ds_id}/variables/reset?project_id={pid}", json={}
            ).status_code
            == 200
        )
        imp_csv = client.post(
            f"/api/datasets/{ds_id}/variables/import?project_id={pid}&format=csv",
            content=exp_csv.text.encode("utf-8"),
            headers={"Content-Type": "text/csv; charset=utf-8"},
        )
        assert imp_csv.status_code == 200
        assert {v["column_name"]: v for v in imp_csv.json()["variables"]}["SUBJID"]["label"] == "空表主键"

    def test_p2_2_multi_sheet_excel_xlsx_deterministic_first_sheet_lifecycle(self, s2_app_env):
        client: TestClient = s2_app_env["client"]

        proj = client.post("/api/projects", json={"name": "SYN-PROJ-XLSX"}).json()
        pid = proj["id"]
        ds = client.post(
            "/api/datasets",
            json={"name": "SYN_MULTISHEET_XLSX", "project_id": pid},
        ).json()
        ds_id = ds["id"]

        xlsx_buf = io.BytesIO()
        df_sheet1 = pd.DataFrame(
            {
                "SUBJID": ["SYN-X-01", "SYN-X-02", "SYN-X-03", "SYN-X-04"],
                "AGE": ["50", "60", "UNK", "70"],
                "CNSR": [0, 1, 1, 0],
            }
        )
        df_sheet2 = pd.DataFrame(
            {
                "SECONDARY_ONLY_COL": ["IGNORE_1", "IGNORE_2"],
            }
        )
        with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
            df_sheet1.to_excel(writer, sheet_name="PrimaryCohort", index=False)
            df_sheet2.to_excel(writer, sheet_name="SecondaryNotes", index=False)
        xlsx_bytes = xlsx_buf.getvalue()

        up_resp = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[
                (
                    "files",
                    (
                        "SYN_MULTISHEET.xlsx",
                        io.BytesIO(xlsx_bytes),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                )
            ],
        )
        assert up_resp.status_code == 200, up_resp.text
        uploaded_xlsx = up_resp.json()[0]

        with s2_app_env["SessionLocal"]() as db:
            db_file = db.query(DatasetFile).filter(DatasetFile.id == uploaded_xlsx["id"]).first()
            assert db_file is not None
            xlsx_path = Path(db_file.file_path)
            sha_before = WorkspaceGuard.compute_sha256(xlsx_path)

        get_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid}")
        assert get_resp.status_code == 200, get_resp.text
        col_names = [v["column_name"] for v in get_resp.json()["variables"]]
        assert col_names == ["SUBJID", "AGE", "CNSR"]

        patch_resp = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "clinical_role": "primary_key"},
                    {
                        "column_name": "AGE",
                        "effective_data_type": "numeric",
                        "missing_codes": ["UNK"],
                        "unit": "岁",
                    },
                    {
                        "column_name": "CNSR",
                        "effective_data_type": "categorical",
                        "value_labels": {"0": "事件", "1": "删失"},
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        pvars = {v["column_name"]: v for v in patch_resp.json()["variables"]}
        assert pvars["AGE"]["missing_count"] == 1
        assert pvars["AGE"]["quantiles"]["median"] == 60.0

        exp_csv = client.get(
            f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv"
        )
        assert exp_csv.status_code == 200
        imp_csv = client.post(
            f"/api/datasets/{ds_id}/variables/import?project_id={pid}&format=csv",
            content=exp_csv.text.encode("utf-8"),
            headers={"Content-Type": "text/csv; charset=utf-8"},
        )
        assert imp_csv.status_code == 200
        assert WorkspaceGuard.compute_sha256(xlsx_path) == sha_before

    def test_p2_3_non_utf8_and_malformed_csv_fail_closed_without_500(self, s2_app_env):
        client: TestClient = s2_app_env["client"]

        proj = client.post("/api/projects", json={"name": "SYN-PROJ-ENCODING"}).json()
        pid = proj["id"]
        ds = client.post(
            "/api/datasets",
            json={"name": "SYN_NON_UTF8_DATASET", "project_id": pid},
        ).json()
        ds_id = ds["id"]

        # Upload non-UTF8 bytes (Latin-1 / GBK / invalid UTF-8 continuation bytes)
        non_utf8_bytes = b"SUBJID,NOTE\nSYN-01,\xff\xfe\xfd\xb0\xa1\xe9\n"
        up_resp = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[("files", ("SYN_BAD_ENCODING.csv", io.BytesIO(non_utf8_bytes), "text/csv"))],
        )
        assert up_resp.status_code == 200, up_resp.text

        # All codebook endpoints fail closed with structured HTTP 422 (INVALID_CSV_ENCODING) — NEVER 500!
        for method, path, kwargs in [
            ("GET", f"/api/datasets/{ds_id}/variables?project_id={pid}", {}),
            (
                "PATCH",
                f"/api/datasets/{ds_id}/variables?project_id={pid}",
                {"json": {"variables": [{"column_name": "SUBJID", "label": "主键"}]}},
            ),
            ("POST", f"/api/datasets/{ds_id}/variables/reset?project_id={pid}", {"json": {}}),
            ("GET", f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv", {}),
        ]:
            resp = client.request(method, path, **kwargs)
            assert resp.status_code == 422, f"{method} {path} returned {resp.status_code}: {resp.text}"
            assert resp.json()["code"] == "INVALID_CSV_ENCODING"

        # MCP `icde_inspect_dataset` and `LLMService.build_context` degrade gracefully without 500
        with s2_app_env["SessionLocal"]() as db:
            mcp_tools = ICDEMCPTools(db, upload_dir=s2_app_env["upload_dir"], project_id=pid)
            inspected = mcp_tools.icde_inspect_dataset(ds_id)
            assert inspected["columns"] == []

            llm_svc = LLMService(db, secret_key_file=s2_app_env["secret_path"])
            ctx = llm_svc.build_context(
                project_id=pid,
                mentions=[MentionRef(type="dataset", id=ds_id, path="@SYN_NON_UTF8_DATASET")],
            )
            assert ctx.mentioned_files[0].columns == []

        # Importing non-UTF8 codebook bytes into a valid UTF-8 dataset ALSO fails closed with HTTP 422
        _, valid_ds, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-VALID-TARGET",
            dataset_name="SYN_VALID_TARGET",
            filename="SYN_VALID.csv",
            csv_content="SUBJID,AGE\nSYN-01,55\n",
        )
        valid_pid = valid_ds["project_id"]
        bad_import_multipart = client.post(
            f"/api/datasets/{valid_ds['id']}/variables/import?project_id={valid_pid}",
            files=[("file", ("bad_codebook.csv", io.BytesIO(non_utf8_bytes), "text/csv"))],
        )
        assert bad_import_multipart.status_code == 422
        assert bad_import_multipart.json()["code"] == "INVALID_CSV_ENCODING"

        bad_import_raw = client.post(
            f"/api/datasets/{valid_ds['id']}/variables/import?project_id={valid_pid}&format=csv",
            content=non_utf8_bytes,
            headers={"Content-Type": "text/csv"},
        )
        assert bad_import_raw.status_code == 422
        assert bad_import_raw.json()["code"] == "INVALID_CSV_ENCODING"


class TestS2CodexRound2Fixes:
    """Regression suite for Codex Round 2 P1 blockers (P1-B, P1-C) and P2 non-disclosure hardening."""

    def test_p1_c_malformed_xlsx_numeric_cell_error_never_discloses_raw_cell_canary(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]
        canary = "SYN-XLSX-CANARY-9999"

        # 1. Build a valid .xlsx workbook first, then rewrite cell B2 in sheet1.xml so
        #    `<c r="B2" t="n"><v>SYN-XLSX-CANARY-9999</v></c>` triggers openpyxl ValueError containing the canary.
        valid_buf = io.BytesIO()
        with pd.ExcelWriter(valid_buf, engine="openpyxl") as writer:
            pd.DataFrame({"SUBJID": ["SYN-SUBJ-01"], "LAB_VAL": [42.5]}).to_excel(
                writer, sheet_name="Cohort", index=False
            )

        mutated_buf = io.BytesIO()
        replaced_xml = False
        with zipfile.ZipFile(io.BytesIO(valid_buf.getvalue()), "r") as zin:
            with zipfile.ZipFile(mutated_buf, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "xl/worksheets/sheet1.xml":
                        xml_text = data.decode("utf-8")
                        xml_mutated, count = re.subn(
                            r'<c r="B2"[^>]*>.*?</c>',
                            f'<c r="B2" t="n"><v>{canary}</v></c>',
                            xml_text,
                            count=1,
                            flags=re.DOTALL,
                        )
                        assert count == 1, f"Expected B2 cell in sheet1.xml, got: {xml_text}"
                        data = xml_mutated.encode("utf-8")
                        replaced_xml = True
                    zout.writestr(item, data)
        assert replaced_xml is True
        malformed_xlsx_bytes = mutated_buf.getvalue()

        # Verify openpyxl genuinely raises an exception whose str(exc) embeds the raw canary!
        with pytest.raises(Exception) as raw_exc_info:
            pd.read_excel(io.BytesIO(malformed_xlsx_bytes), sheet_name=0, engine="openpyxl")
        assert canary in str(raw_exc_info.value)

        # 2. Upload the malformed .xlsx into an isolated synthetic project/dataset
        proj = client.post("/api/projects", json={"name": "SYN-PROJ-XLSX-CANARY"}).json()
        pid = proj["id"]
        ds = client.post(
            "/api/datasets",
            json={"name": "SYN_MALFORMED_XLSX_DS", "project_id": pid},
        ).json()
        ds_id = ds["id"]

        up_resp = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[
                (
                    "files",
                    (
                        "SYN_CORRUPT_CELL.xlsx",
                        io.BytesIO(malformed_xlsx_bytes),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    ),
                )
            ],
        )
        assert up_resp.status_code == 200, up_resp.text

        # 3. Call GET, PATCH, POST /reset, and GET /export -> ALL return 422 MALFORMED_TABULAR_FILE
        #    and ZERO responses disclose `SYN-XLSX-CANARY-9999`!
        for method, path, kwargs in [
            ("GET", f"/api/datasets/{ds_id}/variables?project_id={pid}", {}),
            (
                "PATCH",
                f"/api/datasets/{ds_id}/variables?project_id={pid}",
                {"json": {"variables": [{"column_name": "SUBJID", "label": "受试者"}]}},
            ),
            ("POST", f"/api/datasets/{ds_id}/variables/reset?project_id={pid}", {"json": {}}),
            ("GET", f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=json", {}),
            ("GET", f"/api/datasets/{ds_id}/variables/export?project_id={pid}&format=csv", {}),
        ]:
            resp = client.request(method, path, **kwargs)
            assert resp.status_code == 422, f"{method} {path} -> {resp.status_code}: {resp.text}"
            assert resp.json()["code"] == "MALFORMED_TABULAR_FILE"
            assert canary not in resp.text, (
                f"P1-C Leak: Raw cell canary '{canary}' leaked in {method} {path}: {resp.text}"
            )

    def test_p1_c_and_p2_malformed_csv_non_utf8_csv_and_import_errors_never_disclose_canaries(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]
        csv_malformed_canary = "SYN-CSV-MALFORMED-7777"
        csv_latin1_canary = "SYN-CSV-LATIN1-8888"
        import_canary = "SYN-IMPORT-CANARY-6666"

        proj = client.post("/api/projects", json={"name": "SYN-PROJ-CSV-NONDISCLOSURE"}).json()
        pid = proj["id"]

        # Case 1A: Genuinely malformed CSV triggering pandas ParserError (unclosed quote + extra fields)
        ds_parser_err = client.post(
            "/api/datasets",
            json={"name": "SYN_CSV_PARSER_ERR_DS", "project_id": pid},
        ).json()
        malformed_quote_bytes = (
            f'SUBJID,NOTE\nSYN-01,ok\n{csv_malformed_canary},"unclosed_quote_field,extra1,extra2\n'
        ).encode("utf-8")
        up1 = client.post(
            f"/api/datasets/{ds_parser_err['id']}/files?project_id={pid}",
            files=[("files", ("SYN_BROKEN_QUOTE.csv", io.BytesIO(malformed_quote_bytes), "text/csv"))],
        )
        assert up1.status_code == 200, up1.text

        # Case 1B: Malformed CSV containing binary NUL byte + canary
        ds_nul_err = client.post(
            "/api/datasets",
            json={"name": "SYN_CSV_NUL_ERR_DS", "project_id": pid},
        ).json()
        nul_csv_bytes = f"SUBJID,NOTE\n{csv_malformed_canary},\x00corrupt\n".encode("utf-8")
        up2 = client.post(
            f"/api/datasets/{ds_nul_err['id']}/files?project_id={pid}",
            files=[("files", ("SYN_NUL.csv", io.BytesIO(nul_csv_bytes), "text/csv"))],
        )
        assert up2.status_code == 200, up2.text

        for bad_ds_id in (ds_parser_err["id"], ds_nul_err["id"]):
            for method, path, kwargs in [
                ("GET", f"/api/datasets/{bad_ds_id}/variables?project_id={pid}", {}),
                (
                    "PATCH",
                    f"/api/datasets/{bad_ds_id}/variables?project_id={pid}",
                    {"json": {"variables": [{"column_name": "SUBJID", "label": "主键"}]}},
                ),
                ("GET", f"/api/datasets/{bad_ds_id}/variables/export?project_id={pid}&format=csv", {}),
            ]:
                resp = client.request(method, path, **kwargs)
                assert resp.status_code == 422, resp.text
                assert resp.json()["code"] == "MALFORMED_TABULAR_FILE"
                assert csv_malformed_canary not in resp.text

        # Case 2: Invalid encoding CSV (invalid UTF-8, invalid GB18030, and C1 control 0x8d invalid in ISO-8859-1 text)
        ds_latin1 = client.post(
            "/api/datasets",
            json={"name": "SYN_CSV_LATIN1_DS", "project_id": pid},
        ).json()
        latin1_bytes = f"SUBJID,NOTE\n{csv_latin1_canary},caf".encode("utf-8") + b"\xe9 \x8d\n"
        up3 = client.post(
            f"/api/datasets/{ds_latin1['id']}/files?project_id={pid}",
            files=[("files", ("SYN_LATIN1.csv", io.BytesIO(latin1_bytes), "text/csv"))],
        )
        assert up3.status_code == 200, up3.text

        for method, path, kwargs in [
            ("GET", f"/api/datasets/{ds_latin1['id']}/variables?project_id={pid}", {}),
            (
                "PATCH",
                f"/api/datasets/{ds_latin1['id']}/variables?project_id={pid}",
                {"json": {"variables": [{"column_name": "SUBJID", "label": "主键"}]}},
            ),
            ("GET", f"/api/datasets/{ds_latin1['id']}/variables/export?project_id={pid}&format=json", {}),
        ]:
            resp = client.request(method, path, **kwargs)
            assert resp.status_code == 422, resp.text
            assert resp.json()["code"] == "INVALID_CSV_ENCODING"
            assert csv_latin1_canary not in resp.text

        # Case 3: Malformed import payloads (broken JSON & malformed CSV value_labels) never echo raw payload values
        _, clean_ds, _ = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-IMPORT-SANITIZE",
            dataset_name="SYN_CLEAN_TARGET",
            filename="SYN_CLEAN_TARGET.csv",
            csv_content="SUBJID,CNSR\nSYN-01,0\n",
        )
        clean_pid = clean_ds["project_id"]

        bad_json_imp = client.post(
            f"/api/datasets/{clean_ds['id']}/variables/import?project_id={clean_pid}&format=json",
            content=f'{{"variables": ["{import_canary}"'.encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert bad_json_imp.status_code == 422
        assert bad_json_imp.json()["code"] == "INVALID_IMPORT_FORMAT"
        assert import_canary not in bad_json_imp.text

        bad_vl_csv_imp = client.post(
            f"/api/datasets/{clean_ds['id']}/variables/import?project_id={clean_pid}&format=csv",
            content=f"column_name,value_labels\nCNSR,{import_canary}\n".encode("utf-8"),
            headers={"Content-Type": "text/csv"},
        )
        assert bad_vl_csv_imp.status_code == 422
        assert bad_vl_csv_imp.json()["code"] == "INVALID_VALUE_LABELS"
        assert import_canary not in bad_vl_csv_imp.text

    def test_p1_b_reconcile_patient_id_column_skips_missing_or_corrupt_sibling_file(
        self, s2_app_env
    ):
        client: TestClient = s2_app_env["client"]

        # 1. Create a 2-file SYN-* dataset (File A + File B)
        project, dataset, file_a = _create_project_and_upload_csv(
            client,
            project_name="SYN-PROJ-STALE-SIBLING",
            dataset_name="SYN_TWO_FILE_STALE_COHORT",
            filename="SYN_FILE_A.csv",
            csv_content="syn_pat_a,AGE\nSYN-01,58\nSYN-02,63\n",
        )
        pid = project["id"]
        ds_id = dataset["id"]
        file_a_id = file_a["id"]

        up_b = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[
                (
                    "files",
                    (
                        "SYN_FILE_B.csv",
                        io.BytesIO(b"syn_pat_b,LAB_VAL\nSYN-01,12.4\nSYN-02,15.8\n"),
                        "text/csv",
                    ),
                )
            ],
        )
        assert up_b.status_code == 200, up_b.text
        file_b_id = up_b.json()[0]["id"]

        # 2. Set PK `syn_pat_a` on File A and PK `syn_pat_b` on File B
        r1 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_a_id}",
            json={"variables": [{"column_name": "syn_pat_a", "clinical_role": "primary_key"}]},
        )
        assert r1.status_code == 200, r1.text

        r2 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "syn_pat_b", "clinical_role": "primary_key"}]},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["patient_id_column"] == "syn_pat_a"

        # Locate File A's physical path on disk while verifying its DB row still caches `column_info`
        with s2_app_env["SessionLocal"]() as db:
            db_file_a = db.query(DatasetFile).filter(DatasetFile.id == file_a_id).one()
            file_a_path = Path(db_file_a.file_path)
            assert db_file_a.column_info and "syn_pat_a" in db_file_a.column_info
            pk_var_a = (
                db.query(DatasetVariable)
                .filter(
                    DatasetVariable.file_id == file_a_id,
                    DatasetVariable.clinical_role == "primary_key",
                )
                .one()
            )
            assert pk_var_a.column_name == "syn_pat_a"

        # 3A. Delete File A's physical file on disk while keeping File A's DatasetFile DB row
        #     (with cached `column_info`) and DatasetVariable(clinical_role="primary_key") intact!
        os.chmod(file_a_path.parent, stat.S_IRWXU)
        os.chmod(file_a_path, stat.S_IRUSR | stat.S_IWUSR)
        file_a_path.unlink()
        os.chmod(
            file_a_path.parent,
            stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH,
        )
        assert not file_a_path.exists()

        # Run PATCH on File B -> reconciliation MUST skip missing File A and resolve `"syn_pat_b"`!
        r3 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "LAB_VAL", "label": "合成检验值"}]},
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["patient_id_column"] == "syn_pat_b"

        # 3B. Also test an unreadable / corrupted File A on disk (exists on disk, cached `column_info`
        #     still lists `syn_pat_a`, but file bytes are invalid UTF-8) -> still resolves `"syn_pat_b"`!
        os.chmod(file_a_path.parent, stat.S_IRWXU)
        file_a_path.write_bytes(b"syn_pat_a,AGE\n\xff\xfe\xfd\n")
        os.chmod(file_a_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        os.chmod(
            file_a_path.parent,
            stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH,
        )

        r4 = client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={file_b_id}",
            json={"variables": [{"column_name": "LAB_VAL", "unit": "mg/L"}]},
        )
        assert r4.status_code == 200, r4.text
        assert r4.json()["patient_id_column"] == "syn_pat_b"

        # 4. Reset File B (clearing File B's PK while File A remains unreadable/stale) ->
        #    reconciliation MUST set `dataset.patient_id_column = None`!
        r5 = client.post(
            f"/api/datasets/{ds_id}/variables/reset?project_id={pid}&file_id={file_b_id}",
            json={},
        )
        assert r5.status_code == 200, r5.text
        assert r5.json()["patient_id_column"] is None

        with s2_app_env["SessionLocal"]() as db:
            ds_row = db.query(Dataset).filter(Dataset.id == ds_id).one()
            assert ds_row.patient_id_column is None


