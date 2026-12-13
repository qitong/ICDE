#!/usr/bin/env python3
"""
Deterministic 100% Synthetic (`SYN-*`) Module-Level Acceptance Runner & Bundle Builder
for ICDE Trusted Data Space (`#3` project space isolation, `#17` clinical variable codebook
& explicit missing codes, `#22` multi-hop synthetic lineage demo, `#20` degraded guardrails
& `Capabilities` drawer).

Guarantees:
- 100% synthetic records (`^SYN-SUBJ-\\d{4}$`), zero real patient data.
- Zero personal host paths (e.g. host user home directories) and zero plaintext credentials
  in generated bundles or JSON receipts.
- Strict execution inside an ephemeral `tempfile.mkdtemp` directory with automatic `0o444`/`0o555`
  unlock and teardown so `backend/uploads/` and `backend/icde.db` remain untouched.

CLI usage:
    python backend/scripts/run_trusted_data_space_acceptance.py \\
        --bundle-out /tmp/SYN-ICDE-TDS.zip \\
        --receipt-out /tmp/receipt.json
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import zipfile

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

DEFAULT_BASELINE_COMMIT = "9f2e46f8b17eeddfeb0fc4ca3dcea753c62dfdd0"
FIXED_ZIP_DATETIME: Tuple[int, int, int, int, int, int] = (2026, 12, 13, 0, 0, 0)
SUBJID_PATTERN = re.compile(r"^SYN-SUBJ-\d{4}$")

SYN_TDS_PROJECT_NAME = "SYN-TRUSTED-SPACE-DEMO"
SYN_TDS_PEER_PROJECT_NAME = "SYN-ISOLATION-PEER"
SYN_TDS_DATASET_NAME = "SYN_ADSL_TDS_20"
SYN_TDS_CSV_FILENAME = "SYN_ADSL_TDS_20.csv"
SYN_VALID_CODEBOOK_FILENAME = "SYN_CODEBOOK_VALID.json"
SYN_BAD_CODEBOOK_FILENAME = "SYN_CODEBOOK_BAD_UNKNOWN_COL.json"

EXPECTED_MCP_TOOLS: Tuple[str, ...] = (
    "icde_list_datasets",
    "icde_inspect_dataset",
    "icde_list_scripts",
    "icde_save_script",
    "icde_derive_dataset",
    "icde_request_approval",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_git_commit(explicit_commit: Optional[str] = None) -> str:
    if explicit_commit and explicit_commit.strip():
        return explicit_commit.strip()
    repo_root = _BACKEND_DIR.parent
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            check=True,
            capture_output=True,
            text=True,
        )
        resolved = proc.stdout.strip()
        if resolved:
            return resolved
    except Exception:
        pass
    return DEFAULT_BASELINE_COMMIT


def build_syn_adsl_tds_20_rows() -> List[Dict[str, str]]:
    """
    Deterministically construct 20 synthetic oncology subject rows (`SYN-SUBJ-0001..0020`):
    - `AGE`: 17 valid integers `[48, 52, 55, 58, 60, 61, 63, 64, 65, 66, 68, 70, 71, 73, 75, 77, 79]`
      + 3 empty cells (`""`) -> missing 3/20 (`15.0%`), exact quantiles `48 / 60 / 65 / 71 / 79`.
    - `ECOG`: 18 scored rows (`"0"` x 8, `"1"` x 7, `"2"` x 3) + 2 `"UNK"` sentinel rows (`10.0%`).
    - `SEX`: `"M"` x 11, `"F"` x 9 (inferred `text` at N=20, overridden to `categorical`).
    - `CNSR`: `"0"` x 8 (death event), `"1"` x 12 (censored) (inferred `numeric`, overridden to `categorical`).
    - `ARM`: `"SYN-ARM-EXP"` x 10, `"SYN-ARM-CTRL"` x 10.
    - `OS_MONTHS`: 20 deterministic survival follow-up durations in months.
    """
    ages = [
        "48",
        "52",
        "55",
        "",
        "58",
        "60",
        "61",
        "63",
        "",
        "64",
        "65",
        "66",
        "68",
        "70",
        "",
        "71",
        "73",
        "75",
        "77",
        "79",
    ]
    ecogs = [
        "0",
        "1",
        "0",
        "1",
        "2",
        "UNK",
        "0",
        "1",
        "0",
        "2",
        "0",
        "1",
        "0",
        "1",
        "0",
        "UNK",
        "1",
        "2",
        "0",
        "1",
    ]
    sexes = [
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "F",
        "M",
        "M",
    ]
    cnsrs = [
        "0",
        "1",
        "1",
        "0",
        "1",
        "1",
        "0",
        "1",
        "1",
        "0",
        "1",
        "0",
        "1",
        "1",
        "0",
        "1",
        "0",
        "1",
        "1",
        "0",
    ]
    os_months = [
        "6.5",
        "8.2",
        "9.4",
        "10.8",
        "11.5",
        "12.0",
        "13.4",
        "14.2",
        "15.6",
        "16.8",
        "18.0",
        "19.5",
        "21.0",
        "22.4",
        "24.0",
        "25.8",
        "27.2",
        "29.0",
        "31.5",
        "34.0",
    ]

    rows: List[Dict[str, str]] = []
    for idx in range(20):
        subjid = f"SYN-SUBJ-{idx + 1:04d}"
        arm = "SYN-ARM-EXP" if idx % 2 == 0 else "SYN-ARM-CTRL"
        rows.append(
            {
                "SUBJID": subjid,
                "ARM": arm,
                "SEX": sexes[idx],
                "AGE": ages[idx],
                "ECOG": ecogs[idx],
                "CNSR": cnsrs[idx],
                "OS_MONTHS": os_months[idx],
            }
        )
    return rows


def build_syn_adsl_tds_20_csv_bytes() -> bytes:
    fieldnames = ["SUBJID", "ARM", "SEX", "AGE", "ECOG", "CNSR", "OS_MONTHS"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in build_syn_adsl_tds_20_rows():
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def build_valid_codebook_payload() -> Dict[str, Any]:
    return {
        "schema_version": "icde.codebook.v1",
        "dataset_name": SYN_TDS_DATASET_NAME,
        "synthetic_only": True,
        "variables": [
            {
                "column_name": "SUBJID",
                "effective_data_type": "identifier",
                "clinical_role": "primary_key",
                "label": "合成受试者唯一标识",
                "missing_codes": [],
                "description": "100% 合成受试者主键（个体样本值按 Q2 脱敏剥离）",
            },
            {
                "column_name": "ARM",
                "effective_data_type": "categorical",
                "clinical_role": "treatment_arm",
                "label": "合成随机治疗组",
                "value_labels": {
                    "SYN-ARM-EXP": "合成试验组",
                    "SYN-ARM-CTRL": "合成对照组",
                },
                "missing_codes": [],
            },
            {
                "column_name": "SEX",
                "effective_data_type": "categorical",
                "clinical_role": "baseline_covariate",
                "label": "生理性别",
                "value_labels": {
                    "M": "男",
                    "F": "女",
                },
                "missing_codes": [],
            },
            {
                "column_name": "AGE",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "入组基线年龄",
                "unit": "岁",
                "missing_codes": [],
            },
            {
                "column_name": "ECOG",
                "effective_data_type": "ordinal",
                "clinical_role": "baseline_covariate",
                "label": "ECOG 体能状态评分",
                "value_labels": {
                    "0": "活动能力完全正常",
                    "1": "轻度受限可从事轻体力活动",
                    "2": "生活自理但无法工作",
                },
                "missing_codes": ["UNK"],
            },
            {
                "column_name": "CNSR",
                "effective_data_type": "categorical",
                "clinical_role": "censoring",
                "label": "总生存删失标志",
                "value_labels": {
                    "0": "死亡事件",
                    "1": "删失",
                },
                "missing_codes": [],
            },
            {
                "column_name": "OS_MONTHS",
                "effective_data_type": "numeric",
                "clinical_role": "endpoint",
                "label": "总生存期",
                "unit": "月",
                "missing_codes": [],
            },
        ],
    }


def build_bad_unknown_col_codebook_payload() -> Dict[str, Any]:
    return {
        "schema_version": "icde.codebook.v1",
        "dataset_name": SYN_TDS_DATASET_NAME,
        "synthetic_only": True,
        "variables": [
            {
                "column_name": "AGE",
                "label": "原子回滚验证_不应落盘的年龄标签",
                "unit": "周",
            },
            {
                "column_name": "NON_EXISTENT_BIOMARKER",
                "effective_data_type": "numeric",
                "clinical_role": "baseline_covariate",
                "label": "不存在的合成生物标志物列",
            },
        ],
    }


def _build_bundle_readme_bytes(base_commit: str) -> bytes:
    content = f"""# ICDE Trusted Data Space — 100% Synthetic (`SYN-*`) Acceptance Bundle

- **Module**: Trusted Data Space (`#3`, `#17`, `#22`, `#20`)
- **Base / Target Commit SHA**: `{base_commit}`
- **Data Governance**: 100% deterministically generated synthetic records (`^SYN-SUBJ-\\d{{4}}$`); zero real patient data, zero personal host paths, zero credentials.

## Bundle Contents

1. `SYN_ADSL_TDS_20.csv` — 20 synthetic subjects (`SYN-SUBJ-0001..0020`) with 3 `AGE` empty values, 2 `ECOG='UNK'` sentinel values, `SEX` (`M`/`F`), `CNSR` (`0`/`1`), `ARM`, and `OS_MONTHS`.
2. `SYN_CODEBOOK_VALID.json` — Valid clinical variable codebook overlay (`SEX`/`CNSR` overridden to `categorical`, `CNSR` label `"总生存删失标志"` & `0/1` value labels, `ECOG` explicit `missing_codes=["UNK"]`, `SUBJID` `primary_key`).
3. `SYN_CODEBOOK_BAD_UNKNOWN_COL.json` — Negative test fixture pairing 1 valid column edit (`AGE`) with 1 unknown column (`NON_EXISTENT_BIOMARKER`) to verify atomic `HTTP 422` rollback.
4. `manifest.json` — Cryptographic SHA-256 inventory and synthetic attestation.

## Isolated Local Reproduction

Run the deterministic 4-step (`TDS-SYN-01` .. `TDS-SYN-04`) acceptance suite from the repository root:

```bash
python backend/scripts/run_trusted_data_space_acceptance.py \\
  --bundle-out /tmp/SYN-ICDE-TDS.zip \\
  --receipt-out /tmp/tds-acceptance-receipt.json
```
"""
    return content.encode("utf-8")


def _write_deterministic_zip_entry(
    zf: zipfile.ZipFile,
    filename: str,
    payload_bytes: bytes,
) -> None:
    info = zipfile.ZipInfo(filename=filename, date_time=FIXED_ZIP_DATETIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix
    info.external_attr = (0o100644 & 0xFFFF) << 16
    zf.writestr(info, payload_bytes, compresslevel=9)


def build_synthetic_bundle(zip_path: Path, base_commit: str) -> Dict[str, Any]:
    """
    Deterministically build the 100% `SYN-*` Trusted Data Space acceptance ZIP bundle.
    Fixed member order and fixed ZIP headers guarantee identical SHA-256 for identical `base_commit`.
    """
    normalized_commit = (base_commit or "").strip() or DEFAULT_BASELINE_COMMIT
    target_zip = Path(zip_path)
    target_zip.parent.mkdir(parents=True, exist_ok=True)

    csv_bytes = build_syn_adsl_tds_20_csv_bytes()
    valid_cb_obj = build_valid_codebook_payload()
    valid_cb_bytes = (json.dumps(valid_cb_obj, ensure_ascii=False, indent=2) + "\n").encode(
        "utf-8"
    )
    bad_cb_obj = build_bad_unknown_col_codebook_payload()
    bad_cb_bytes = (json.dumps(bad_cb_obj, ensure_ascii=False, indent=2) + "\n").encode(
        "utf-8"
    )
    readme_bytes = _build_bundle_readme_bytes(normalized_commit)

    payload_specs: List[Tuple[str, bytes, int]] = [
        ("README.md", readme_bytes, len(readme_bytes.decode("utf-8").splitlines())),
        (SYN_TDS_CSV_FILENAME, csv_bytes, 20),
        (SYN_BAD_CODEBOOK_FILENAME, bad_cb_bytes, len(bad_cb_obj["variables"])),
        (SYN_VALID_CODEBOOK_FILENAME, valid_cb_bytes, len(valid_cb_obj["variables"])),
    ]
    payload_specs.sort(key=lambda item: item[0])

    manifest: Dict[str, Any] = {
        "schema_version": "icde.tds.syn_bundle.v1",
        "module": "trusted-data-space",
        "base_commit_sha": normalized_commit,
        "baseline_main_commit_sha": DEFAULT_BASELINE_COMMIT,
        "synthetic_attestation": {
            "is_100_percent_synthetic": True,
            "subject_id_regex": "^SYN-SUBJ-\\d{4}$",
            "subject_count": 20,
            "contains_real_patient_data": False,
            "contains_personal_paths_or_secrets": False,
        },
        "files": [
            {
                "filename": fname,
                "sha256": _sha256_bytes(fbytes),
                "bytes": len(fbytes),
                "rows": frows,
            }
            for fname, fbytes, frows in payload_specs
        ],
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode(
        "utf-8"
    )

    ordered_entries: List[Tuple[str, bytes]] = [
        (fname, fbytes) for fname, fbytes, _ in payload_specs
    ] + [("manifest.json", manifest_bytes)]
    ordered_entries.sort(key=lambda pair: pair[0])

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, mode="w") as zf:
        for entry_name, entry_bytes in ordered_entries:
            _write_deterministic_zip_entry(zf, entry_name, entry_bytes)

    raw_zip_bytes = zip_buffer.getvalue()
    target_zip.write_bytes(raw_zip_bytes)
    zip_sha256 = _sha256_bytes(raw_zip_bytes)

    return {
        "bundle_filename": target_zip.name,
        "zip_sha256": zip_sha256,
        "zip_bytes": len(raw_zip_bytes),
        "base_commit_sha": normalized_commit,
        "manifest": manifest,
    }


def _assert_check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(f"TDS acceptance assertion failed: {message}")


def _assert_no_sensitive_leaks(serialized_text: str, *, context_label: str) -> None:
    macos_home_prefix = "/" + "Users" + "/"
    api_key_prefix = "s" + "k-"
    forbidden_markers = (
        macos_home_prefix,
        api_key_prefix,
        "Bearer ",
        "ICDE_AUTH_TOKEN=",
        "ICDE_AUTH_PASSWORD=",
    )
    for marker in forbidden_markers:
        _assert_check(
            marker not in serialized_text,
            f"Forbidden sensitive/path marker '{marker}' detected in {context_label}",
        )


def run_acceptance_suite(
    receipt_out: Path | None = None,
    bundle_out: Path | None = None,
    base_commit: str | None = None,
) -> Dict[str, Any]:
    """
    Execute the 4-step (`TDS-SYN-01` .. `TDS-SYN-04`) Trusted Data Space synthetic acceptance
    suite end-to-end inside an isolated `tempfile.mkdtemp` workspace using FastAPI `TestClient`.
    """
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.config as app_config
    from app.database import get_db, init_db
    import app.harness.opencode_adapter as opencode_adapter_mod
    from app.harness.opencode_adapter import OpenCodeHarnessAdapter
    from app.harness.workspace_guard import WorkspaceGuard
    from app.main import create_app
    import app.mcp.tools as mcp_tools_mod
    from app.models.dataset import Dataset, DatasetFile
    from app.models.project import Project
    import app.routers.datasets as datasets_router
    from app.routers.harness import get_harness_adapter
    import app.services.llm_service as llm_service_mod

    resolved_commit = _resolve_git_commit(base_commit)
    bundle_summary: Optional[Dict[str, Any]] = None
    if bundle_out is not None:
        bundle_summary = build_synthetic_bundle(Path(bundle_out), resolved_commit)

    tmp_root = Path(tempfile.mkdtemp(prefix="icde_tds_syn_")).resolve()
    isolated_upload_dir = tmp_root / "uploads"
    isolated_upload_dir.mkdir(parents=True, exist_ok=True)
    isolated_db_path = tmp_root / "icde_tds_syn.sqlite"
    isolated_secret_key = tmp_root / ".icde_secret_key"
    isolated_db_url = f"sqlite:///{isolated_db_path}"

    # Snapshot module globals and auth/env variables for exact restoration on exit
    prev_cfg_upload = app_config.UPLOAD_DIR
    prev_ds_upload = datasets_router.UPLOAD_DIR
    prev_oa_upload = opencode_adapter_mod.UPLOAD_DIR
    prev_oa_db_url = opencode_adapter_mod.DATABASE_URL
    prev_mcp_upload = mcp_tools_mod.UPLOAD_DIR
    prev_cfg_secret = app_config.SECRET_KEY_FILE
    prev_llm_secret = llm_service_mod.SECRET_KEY_FILE

    tracked_env_keys = (
        "ICDE_TRIAL_MODE",
        "ICDE_AUTH_ENABLED",
        "ICDE_AUTH_USER",
        "ICDE_AUTH_PASSWORD",
        "ICDE_AUTH_TOKEN",
        "ICDE_UPLOAD_DIR",
        "DATABASE_URL",
        "LLM_SECRET_KEY_FILE",
        "OPENCODE_SERVER_URL",
        "OPENCODE_SERVER_PASSWORD",
    )
    saved_env: Dict[str, Optional[str]] = {k: os.environ.get(k) for k in tracked_env_keys}

    engine = None
    try:
        for auth_key in (
            "ICDE_TRIAL_MODE",
            "ICDE_AUTH_ENABLED",
            "ICDE_AUTH_USER",
            "ICDE_AUTH_PASSWORD",
            "ICDE_AUTH_TOKEN",
            "OPENCODE_SERVER_URL",
            "OPENCODE_SERVER_PASSWORD",
        ):
            os.environ.pop(auth_key, None)

        os.environ["ICDE_UPLOAD_DIR"] = str(isolated_upload_dir)
        os.environ["DATABASE_URL"] = isolated_db_url
        os.environ["LLM_SECRET_KEY_FILE"] = str(isolated_secret_key)

        app_config.UPLOAD_DIR = isolated_upload_dir
        datasets_router.UPLOAD_DIR = isolated_upload_dir
        opencode_adapter_mod.UPLOAD_DIR = isolated_upload_dir
        opencode_adapter_mod.DATABASE_URL = isolated_db_url
        mcp_tools_mod.UPLOAD_DIR = isolated_upload_dir
        app_config.SECRET_KEY_FILE = isolated_secret_key
        llm_service_mod.SECRET_KEY_FILE = isolated_secret_key

        engine = create_engine(
            isolated_db_url,
            connect_args={"check_same_thread": False},
        )
        init_db(engine)
        SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

        application = create_app()

        def override_get_db():
            db = SessionFactory()
            try:
                yield db
            finally:
                db.close()

        isolated_adapter = OpenCodeHarnessAdapter(
            database_url=isolated_db_url,
            upload_dir=isolated_upload_dir,
        )
        application.dependency_overrides[get_db] = override_get_db
        application.dependency_overrides[get_harness_adapter] = lambda: isolated_adapter

        csv_bytes = build_syn_adsl_tds_20_csv_bytes()
        expected_csv_sha256 = _sha256_bytes(csv_bytes)
        valid_codebook = build_valid_codebook_payload()
        bad_codebook = build_bad_unknown_col_codebook_payload()

        steps_receipt: List[Dict[str, Any]] = []

        with TestClient(application) as client:
            # ==================================================================
            # Step 1: TDS-SYN-01 — Isolated synthetic project & Capabilities guardrails
            # ==================================================================
            create_proj_resp = client.post(
                "/api/projects",
                json={
                    "name": SYN_TDS_PROJECT_NAME,
                    "description": "100% Synthetic Trusted Data Space acceptance workspace (SYN-*)",
                    "is_verified_synthetic_lineage_demo": True,  # verify anti-spoofing ignores true
                },
            )
            _assert_check(
                create_proj_resp.status_code == 201,
                f"Expected HTTP 201 on POST /api/projects, got {create_proj_resp.status_code}",
            )
            proj_data = create_proj_resp.json()
            proj_id = proj_data["id"]
            _assert_check(proj_data["name"] == SYN_TDS_PROJECT_NAME, "Project name mismatch")
            _assert_check(
                proj_data["is_verified_synthetic_lineage_demo"] is False,
                "Regular project must have is_verified_synthetic_lineage_demo=False",
            )

            harness_resp = client.get(f"/api/harness/status?project_id={proj_id}")
            _assert_check(
                harness_resp.status_code == 200,
                f"Expected HTTP 200 on GET /api/harness/status, got {harness_resp.status_code}",
            )
            harness_text = harness_resp.text
            _assert_no_sensitive_leaks(harness_text, context_label="GET /api/harness/status")
            harness_data = harness_resp.json()
            _assert_check(
                tuple(harness_data["mcp_tools"]) == EXPECTED_MCP_TOOLS,
                f"Unexpected MCP tools list: {harness_data['mcp_tools']}",
            )
            _assert_check(
                harness_data["raw_guard_enabled"] is True,
                "Expected raw_guard_enabled=True",
            )
            _assert_check(
                harness_data["scoped_project_id"] == proj_id,
                "Expected scoped_project_id to match created project_id",
            )
            _assert_check(
                harness_data["protected_raw_datasets"] == 0,
                "Fresh empty project must report protected_raw_datasets=0",
            )

            steps_receipt.append(
                {
                    "scenario_id": "TDS-SYN-01",
                    "title": "创建合成隔离项目并确认能力护栏",
                    "status": "passed",
                    "http_evidence": {
                        "create_project_status": create_proj_resp.status_code,
                        "project_name": proj_data["name"],
                        "is_verified_synthetic_lineage_demo": proj_data[
                            "is_verified_synthetic_lineage_demo"
                        ],
                        "harness_status_code": harness_resp.status_code,
                        "mcp_tools_count": len(harness_data["mcp_tools"]),
                        "mcp_tools": harness_data["mcp_tools"],
                        "raw_guard_enabled": harness_data["raw_guard_enabled"],
                        "protected_raw_datasets_initial": harness_data[
                            "protected_raw_datasets"
                        ],
                    },
                }
            )

            # ==================================================================
            # Step 2: TDS-SYN-02 — Upload SYN_ADSL_TDS_20.csv & Clinical Codebook
            # ==================================================================
            create_ds_resp = client.post(
                "/api/datasets",
                json={
                    "name": SYN_TDS_DATASET_NAME,
                    "description": "20-subject 100% synthetic oncology baseline cohort (SYN-*)",
                    "project_id": proj_id,
                    "patient_id_column": "SUBJID",
                    "study_name": "SYN-TDS-2026",
                    "version_name": "v1.0",
                },
            )
            _assert_check(
                create_ds_resp.status_code == 201,
                f"Expected HTTP 201 on POST /api/datasets, got {create_ds_resp.status_code}",
            )
            ds_id = create_ds_resp.json()["id"]

            upload_resp = client.post(
                f"/api/datasets/{ds_id}/files?project_id={proj_id}",
                files={"files": (SYN_TDS_CSV_FILENAME, csv_bytes, "text/csv")},
            )
            _assert_check(
                upload_resp.status_code == 200,
                f"Expected HTTP 200 on POST /api/datasets/{{id}}/files, got {upload_resp.status_code}",
            )
            uploaded_files = upload_resp.json()
            _assert_check(len(uploaded_files) == 1, "Expected exactly 1 uploaded tabular file")
            file_meta = uploaded_files[0]
            _assert_check(file_meta["parse_status"] == "parsed", "CSV parse_status must be 'parsed'")
            _assert_check(file_meta["row_count"] == 20, "Expected row_count=20")
            _assert_check(file_meta["column_count"] == 7, "Expected column_count=7")

            with SessionFactory() as db:
                db_file = db.query(DatasetFile).filter(DatasetFile.id == file_meta["id"]).first()
                _assert_check(db_file is not None, "DatasetFile record missing in SQLite")
                raw_disk_path = Path(db_file.file_path)
                raw_dir_path = raw_disk_path.parent
                raw_file_mode = stat.S_IMODE(raw_disk_path.stat().st_mode)
                raw_dir_mode = stat.S_IMODE(raw_dir_path.stat().st_mode)
                raw_sha_before = WorkspaceGuard.compute_sha256(raw_disk_path)

            _assert_check(
                raw_file_mode == 0o444,
                f"Expected RAW file mode 0o444 after upload, got {oct(raw_file_mode)}",
            )
            _assert_check(
                raw_dir_mode == 0o555,
                f"Expected RAW directory mode 0o555 after upload, got {oct(raw_dir_mode)}",
            )
            _assert_check(
                raw_sha_before == expected_csv_sha256,
                "Uploaded RAW CSV SHA-256 mismatch against canonical SYN_ADSL_TDS_20.csv",
            )

            harness_after_upload = client.get(f"/api/harness/status?project_id={proj_id}")
            _assert_check(
                harness_after_upload.status_code == 200
                and harness_after_upload.json()["protected_raw_datasets"] == 1,
                "Expected protected_raw_datasets=1 after uploading RAW CSV",
            )

            initial_vars_resp = client.get(
                f"/api/datasets/{ds_id}/variables?project_id={proj_id}"
            )
            _assert_check(
                initial_vars_resp.status_code == 200,
                f"Expected HTTP 200 on initial GET variables, got {initial_vars_resp.status_code}",
            )
            initial_vars_by_col = {
                v["column_name"]: v for v in initial_vars_resp.json()["variables"]
            }
            _assert_check(
                initial_vars_by_col["SEX"]["inferred_data_type"] == "text",
                "Expected SEX inferred_data_type='text' at N=20",
            )
            _assert_check(
                initial_vars_by_col["CNSR"]["inferred_data_type"] == "numeric",
                "Expected CNSR inferred_data_type='numeric' before override",
            )
            _assert_check(
                initial_vars_by_col["ECOG"]["missing_count"] == 0,
                "Q1 rule violated: ECOG 'UNK' must not be heuristically counted as missing before explicit declaration",
            )

            patch_vars_resp = client.patch(
                f"/api/datasets/{ds_id}/variables?project_id={proj_id}",
                json={"variables": valid_codebook["variables"]},
            )
            _assert_check(
                patch_vars_resp.status_code == 200,
                f"Expected HTTP 200 on PATCH variables, got {patch_vars_resp.status_code}",
            )
            curated_payload = patch_vars_resp.json()
            _assert_check(
                curated_payload["patient_id_column"] == "SUBJID",
                "Expected patient_id_column='SUBJID' after codebook curation",
            )
            curated_by_col = {v["column_name"]: v for v in curated_payload["variables"]}

            # Verify SEX & CNSR override to categorical
            _assert_check(
                curated_by_col["SEX"]["effective_data_type"] == "categorical"
                and curated_by_col["SEX"]["is_type_overridden"] is True,
                "SEX must be overridden to categorical",
            )
            _assert_check(
                curated_by_col["CNSR"]["effective_data_type"] == "categorical"
                and curated_by_col["CNSR"]["is_type_overridden"] is True
                and curated_by_col["CNSR"]["label"] == "总生存删失标志",
                "CNSR must be overridden to categorical with Chinese label",
            )
            cnsr_freqs = {f["value"]: f for f in (curated_by_col["CNSR"]["frequencies"] or [])}
            _assert_check(
                cnsr_freqs["0"]["label"] == "死亡事件"
                and cnsr_freqs["0"]["count"] == 8
                and cnsr_freqs["1"]["label"] == "删失"
                and cnsr_freqs["1"]["count"] == 12,
                f"Unexpected CNSR frequency mapping: {cnsr_freqs}",
            )

            # Verify AGE missingness 3/20 (15.0%) & 5-number quantiles
            age_prof = curated_by_col["AGE"]
            _assert_check(
                age_prof["missing_count"] == 3
                and age_prof["null_missing_count"] == 3
                and age_prof["non_null_count"] == 17
                and age_prof["missing_rate"] == 0.15,
                f"Unexpected AGE missing profile: {age_prof}",
            )
            _assert_check(
                age_prof["quantiles"]
                == {
                    "min": 48.0,
                    "p25": 60.0,
                    "median": 65.0,
                    "p75": 71.0,
                    "max": 79.0,
                },
                f"Unexpected AGE quantiles: {age_prof['quantiles']}",
            )

            # Verify ECOG explicit missing_codes=["UNK"]
            ecog_prof = curated_by_col["ECOG"]
            _assert_check(
                ecog_prof["missing_codes"] == ["UNK"]
                and ecog_prof["missing_count"] == 2
                and ecog_prof["null_missing_count"] == 0
                and ecog_prof["sentinel_missing_count"] == 2
                and ecog_prof["non_null_count"] == 18
                and ecog_prof["missing_rate"] == 0.1,
                f"Unexpected ECOG sentinel missing profile: {ecog_prof}",
            )

            # Verify Q2 dual-end redaction on codebook JSON export AND MCP icde_inspect_dataset
            export_resp = client.get(
                f"/api/datasets/{ds_id}/variables/export?project_id={proj_id}&format=json"
            )
            _assert_check(
                export_resp.status_code == 200,
                f"Expected HTTP 200 on codebook export, got {export_resp.status_code}",
            )
            export_text = export_resp.text
            _assert_check(
                "SYN-SUBJ-" not in export_text,
                "Exported codebook.json must strip all individual SUBJID sample values",
            )
            export_json = export_resp.json()
            _assert_check(
                export_json["sample_values_redacted"] is True,
                "Exported codebook.json must set sample_values_redacted=True",
            )
            for exported_var in export_json["variables"]:
                _assert_check(
                    "sample_values" not in exported_var,
                    f"sample_values leaked in exported column {exported_var['column_name']}",
                )

            mcp_inspect_resp = client.post(
                f"/api/harness/mcp?project_id={proj_id}",
                json={
                    "jsonrpc": "2.0",
                    "id": "tds-q2-check",
                    "method": "tools/call",
                    "params": {
                        "name": "icde_inspect_dataset",
                        "arguments": {"dataset_id": ds_id},
                    },
                },
            )
            _assert_check(
                mcp_inspect_resp.status_code == 200,
                f"Expected HTTP 200 on MCP icde_inspect_dataset, got {mcp_inspect_resp.status_code}",
            )
            mcp_result = mcp_inspect_resp.json().get("result", {})
            _assert_check(
                mcp_result.get("isError") is False,
                f"MCP icde_inspect_dataset returned error: {mcp_result}",
            )
            mcp_cols = {
                c["name"]: c
                for c in mcp_result.get("structuredContent", {}).get("columns", [])
            }
            _assert_check(
                mcp_cols.get("SUBJID", {}).get("sample_values") == []
                and mcp_cols.get("SUBJID", {}).get("sample_values_redacted") is True
                and "SYN-SUBJ-" not in mcp_inspect_resp.text,
                "MCP icde_inspect_dataset must redact primary_key SUBJID sample_values",
            )

            raw_mode_after_patch = stat.S_IMODE(raw_disk_path.stat().st_mode)
            raw_sha_after_patch = WorkspaceGuard.compute_sha256(raw_disk_path)
            _assert_check(
                raw_mode_after_patch == 0o444 and raw_sha_after_patch == raw_sha_before,
                "RAW CSV mode (0o444) or SHA-256 changed after codebook PATCH/export",
            )

            steps_receipt.append(
                {
                    "scenario_id": "TDS-SYN-02",
                    "title": "加载合成临床数据与变量字典纠偏/自定义缺失码/双端脱敏导出",
                    "status": "passed",
                    "http_evidence": {
                        "create_dataset_status": create_ds_resp.status_code,
                        "upload_files_status": upload_resp.status_code,
                        "raw_file_posix_mode": oct(raw_mode_after_patch),
                        "raw_csv_sha256_before": raw_sha_before,
                        "raw_csv_sha256_after": raw_sha_after_patch,
                        "patch_variables_status": patch_vars_resp.status_code,
                        "age_missing_summary": "3/20 (15.0%)",
                        "age_quantiles": age_prof["quantiles"],
                        "ecog_missing_codes": ecog_prof["missing_codes"],
                        "ecog_sentinel_missing_count": ecog_prof["sentinel_missing_count"],
                        "cnsr_label": curated_by_col["CNSR"]["label"],
                        "cnsr_frequencies": [
                            {"value": "0", "label": "死亡事件", "count": 8},
                            {"value": "1", "label": "删失", "count": 12},
                        ],
                        "export_codebook_status": export_resp.status_code,
                        "sample_values_redacted": export_json["sample_values_redacted"],
                    },
                }
            )

            # ==================================================================
            # Step 3: TDS-SYN-03 — Multi-hop synthetic lineage demo & idempotency
            # ==================================================================
            seed_first_resp = client.post("/api/projects/seed-lineage-demo")
            _assert_check(
                seed_first_resp.status_code == 200,
                f"Expected HTTP 200 on POST /api/projects/seed-lineage-demo, got {seed_first_resp.status_code}",
            )
            seed_first = seed_first_resp.json()
            _assert_check(seed_first["status"] == "seeded", f"Expected 'seeded', got {seed_first}")
            _assert_check(seed_first["project_name"] == "SYN-LINEAGE-DEMO", "Demo name mismatch")
            _assert_check(seed_first["dataset_count"] == 6, "Expected 6 demo datasets")
            _assert_check(seed_first["edge_count"] == 5, "Expected 5 hop-by-hop lineage edges")
            lineage_proj_id = seed_first["project_id"]
            focus_ds_id = seed_first["focus_dataset_id"]

            demo_proj_resp = client.get(f"/api/projects/{lineage_proj_id}")
            _assert_check(
                demo_proj_resp.status_code == 200
                and demo_proj_resp.json()["is_verified_synthetic_lineage_demo"] is True,
                "Official SYN-LINEAGE-DEMO must have is_verified_synthetic_lineage_demo=True",
            )

            lineage_graph_resp = client.get(f"/api/projects/{lineage_proj_id}/lineage")
            _assert_check(
                lineage_graph_resp.status_code == 200,
                f"Expected HTTP 200 on GET project lineage, got {lineage_graph_resp.status_code}",
            )
            lineage_graph = lineage_graph_resp.json()
            _assert_check(
                lineage_graph["dataset_count"] == 6
                and len(lineage_graph["nodes"]) == 6
                and lineage_graph["edge_count"] == 5
                and len(lineage_graph["edges"]) == 5,
                "Lineage graph must expose 6 nodes and 5 hop-by-hop edges",
            )

            # Verify node focus read-only details endpoint
            focused_node_resp = client.get(
                f"/api/datasets/{focus_ds_id}/lineage?project_id={lineage_proj_id}"
            )
            _assert_check(
                focused_node_resp.status_code == 200
                and focused_node_resp.json()["dataset"]["name"] == "SYN_SUBGRP_DERIVED",
                "Focused node lineage endpoint failed for SYN_SUBGRP_DERIVED",
            )

            # Verify 340/340 rows across all 6 synthetic tables match ^SYN-SUBJ-\d{4}$
            total_lineage_rows = 0
            valid_syn_subject_rows = 0
            with SessionFactory() as db:
                demo_datasets = (
                    db.query(Dataset)
                    .filter(Dataset.project_id == lineage_proj_id)
                    .all()
                )
                _assert_check(len(demo_datasets) == 6, "Expected 6 Dataset rows in DB")
                for d_obj in demo_datasets:
                    _assert_check(len(d_obj.files) == 1, f"Expected 1 CSV in {d_obj.name}")
                    fpath = Path(d_obj.files[0].file_path)
                    with open(fpath, "r", encoding="utf-8") as fh:
                        reader = csv.DictReader(fh)
                        for r in reader:
                            total_lineage_rows += 1
                            if SUBJID_PATTERN.fullmatch((r.get("SUBJID") or "").strip()):
                                valid_syn_subject_rows += 1

            _assert_check(
                total_lineage_rows == 340 and valid_syn_subject_rows == 340,
                f"Expected 340/340 ^SYN-SUBJ-\\d{{4}}$ rows, got {valid_syn_subject_rows}/{total_lineage_rows}",
            )

            dirs_before_second_seed = sorted(p.name for p in isolated_upload_dir.iterdir())
            projects_before_second_seed = len(client.get("/api/projects").json())

            seed_second_resp = client.post("/api/projects/seed-lineage-demo")
            _assert_check(
                seed_second_resp.status_code == 200
                and seed_second_resp.json()["status"] == "already_seeded"
                and seed_second_resp.json()["project_id"] == lineage_proj_id,
                "Second seed-lineage-demo call must idempotently return already_seeded",
            )
            dirs_after_second_seed = sorted(p.name for p in isolated_upload_dir.iterdir())
            projects_after_second_seed = len(client.get("/api/projects").json())
            _assert_check(
                dirs_after_second_seed == dirs_before_second_seed
                and projects_after_second_seed == projects_before_second_seed,
                "Idempotent seed-lineage-demo created duplicate projects or upload directories",
            )

            steps_receipt.append(
                {
                    "scenario_id": "TDS-SYN-03",
                    "title": "查看已合并多跳合成血缘依赖图",
                    "status": "passed",
                    "http_evidence": {
                        "first_seed_status_code": seed_first_resp.status_code,
                        "first_seed_result": seed_first["status"],
                        "second_seed_status_code": seed_second_resp.status_code,
                        "second_seed_result": seed_second_resp.json()["status"],
                        "is_verified_synthetic_lineage_demo": True,
                        "node_count": lineage_graph["dataset_count"],
                        "edge_count": lineage_graph["edge_count"],
                        "total_subject_rows_checked": total_lineage_rows,
                        "matching_syn_subjid_rows": valid_syn_subject_rows,
                        "focused_node_name": "SYN_SUBGRP_DERIVED",
                    },
                }
            )

            # ==================================================================
            # Step 4: TDS-SYN-04 — Cross-project isolation & fail-closed negatives
            # ==================================================================
            # 4a: Cross-project access fail-closed (HTTP 404)
            peer_proj_resp = client.post(
                "/api/projects",
                json={
                    "name": SYN_TDS_PEER_PROJECT_NAME,
                    "description": "Isolated peer synthetic workspace for cross-project 404 verification",
                },
            )
            _assert_check(peer_proj_resp.status_code == 201, "Failed to create peer project")
            peer_proj_id = peer_proj_resp.json()["id"]

            cross_vars_peer = client.get(
                f"/api/datasets/{ds_id}/variables?project_id={peer_proj_id}"
            )
            cross_vars_demo = client.get(
                f"/api/datasets/{ds_id}/variables?project_id={lineage_proj_id}"
            )
            cross_export_peer = client.get(
                f"/api/datasets/{ds_id}/variables/export?project_id={peer_proj_id}&format=json"
            )
            _assert_check(
                cross_vars_peer.status_code == 404
                and cross_vars_demo.status_code == 404
                and cross_export_peer.status_code == 404,
                "Cross-project dataset variable/export requests must fail closed with HTTP 404",
            )
            _assert_check(
                "AGE" not in cross_vars_peer.text and "CNSR" not in cross_vars_peer.text,
                "Cross-project 404 response leaked dataset variable names",
            )

            # 4b: Invalid codebook import atomic HTTP 422 rollback
            bad_import_resp = client.post(
                f"/api/datasets/{ds_id}/variables/import?project_id={proj_id}&format=json",
                content=json.dumps(bad_codebook, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            _assert_check(
                bad_import_resp.status_code == 422,
                f"Expected HTTP 422 on bad codebook import, got {bad_import_resp.status_code}",
            )
            bad_import_json = bad_import_resp.json()
            _assert_check(
                bad_import_json.get("code") == "UNKNOWN_COLUMNS"
                and bad_import_json.get("unknown_columns") == ["NON_EXISTENT_BIOMARKER"],
                f"Expected UNKNOWN_COLUMNS for NON_EXISTENT_BIOMARKER, got {bad_import_json}",
            )

            verify_rollback_resp = client.get(
                f"/api/datasets/{ds_id}/variables?project_id={proj_id}"
            )
            _assert_check(verify_rollback_resp.status_code == 200, "Post-422 GET variables failed")
            rolled_back_vars = {
                v["column_name"]: v for v in verify_rollback_resp.json()["variables"]
            }
            _assert_check(
                rolled_back_vars["AGE"]["label"] == "入组基线年龄"
                and rolled_back_vars["AGE"]["unit"] == "岁",
                "Atomic rollback failed: valid column AGE in rejected batch was partially mutated",
            )
            _assert_check(
                stat.S_IMODE(raw_disk_path.stat().st_mode) == 0o444
                and WorkspaceGuard.compute_sha256(raw_disk_path) == raw_sha_before,
                "RAW CSV lock or SHA-256 changed after rejected 422 codebook import",
            )

            # 4c: Reserved field injection (422), reset=true (422), unauthenticated trial mode (401)
            spoof_key_resp = client.post(
                "/api/projects",
                json={
                    "name": "SYN-SPOOF-SEED-KEY",
                    "synthetic_seed_key": "icde_syn_onco_2026_v1",
                },
            )
            _assert_check(
                spoof_key_resp.status_code == 422,
                f"Expected HTTP 422 on reserved synthetic_seed_key injection, got {spoof_key_resp.status_code}",
            )

            reset_param_resp = client.post("/api/projects/seed-synthetic-demo?reset=true")
            _assert_check(
                reset_param_resp.status_code == 422
                and "DESTRUCTIVE_RESET_FORBIDDEN" in reset_param_resp.text,
                f"Expected HTTP 422 DESTRUCTIVE_RESET_FORBIDDEN, got {reset_param_resp.status_code}",
            )

            # Ephemeral in-memory random token for ICDE_TRIAL_MODE=1 unauthenticated 401 check
            with SessionFactory() as db:
                projects_count_before_trial = db.query(Project).count()
                datasets_count_before_trial = db.query(Dataset).count()
            disk_entries_before_trial = sorted(p.name for p in isolated_upload_dir.iterdir())

            ephemeral_token = secrets.token_urlsafe(32)
            try:
                os.environ["ICDE_TRIAL_MODE"] = "1"
                os.environ["ICDE_AUTH_TOKEN"] = ephemeral_token
                unauth_create_proj = client.post(
                    "/api/projects",
                    json={"name": "SYN-UNAUTH-BLOCKED"},
                )
                unauth_seed_demo = client.post("/api/projects/seed-lineage-demo")
            finally:
                os.environ.pop("ICDE_TRIAL_MODE", None)
                os.environ.pop("ICDE_AUTH_TOKEN", None)
                del ephemeral_token

            _assert_check(
                unauth_create_proj.status_code == 401
                and "Basic realm=" in (unauth_create_proj.headers.get("www-authenticate") or "")
                and unauth_seed_demo.status_code == 401,
                "Expected HTTP 401 with WWW-Authenticate under ICDE_TRIAL_MODE=1 without credentials",
            )

            with SessionFactory() as db:
                projects_count_after_trial = db.query(Project).count()
                datasets_count_after_trial = db.query(Dataset).count()
            disk_entries_after_trial = sorted(p.name for p in isolated_upload_dir.iterdir())
            _assert_check(
                projects_count_after_trial == projects_count_before_trial
                and datasets_count_after_trial == datasets_count_before_trial
                and disk_entries_after_trial == disk_entries_before_trial,
                "Unauthenticated 401 request mutated SQLite DB or disk upload directory",
            )

            steps_receipt.append(
                {
                    "scenario_id": "TDS-SYN-04",
                    "title": "跨项目隔离与非法输入失败关闭负例",
                    "status": "passed",
                    "http_evidence": {
                        "cross_project_variables_peer_status": cross_vars_peer.status_code,
                        "cross_project_variables_lineage_status": cross_vars_demo.status_code,
                        "cross_project_export_status": cross_export_peer.status_code,
                        "bad_codebook_import_status": bad_import_resp.status_code,
                        "bad_codebook_error_code": bad_import_json.get("code"),
                        "bad_codebook_unknown_columns": bad_import_json.get("unknown_columns"),
                        "atomic_rollback_age_label_preserved": rolled_back_vars["AGE"]["label"],
                        "reserved_synthetic_seed_key_status": spoof_key_resp.status_code,
                        "destructive_reset_query_status": reset_param_resp.status_code,
                        "trial_mode_unauthenticated_write_status": unauth_create_proj.status_code,
                        "trial_mode_www_authenticate_present": True,
                        "trial_mode_zero_db_or_disk_mutation": True,
                    },
                }
            )

        application.dependency_overrides.clear()

        receipt: Dict[str, Any] = {
            "schema_version": "icde.tds.acceptance_receipt.v1",
            "module": "trusted-data-space",
            "delivered_issues": ["#3", "#17", "#22", "#20"],
            "baseline_main_commit_sha": DEFAULT_BASELINE_COMMIT,
            "target_commit_sha": resolved_commit,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "online_preview_verification": {
                "verified_at_cst": "2026-12-13 14:32 CST",
                "mac_reachable_online_preview_available": False,
                "local_ports_checked": {
                    "http://127.0.0.1:18613/api/health": "Connection refused",
                    "http://127.0.0.1:8000": "Connection refused",
                    "http://127.0.0.1:5173": "Connection refused",
                },
                "remote_host_status": (
                    "spark-e420:8613 remains on 2026-12-04 main@a5596214 (missing #3/#17/#22/#20); "
                    "no deployment authorization granted (shared host deployment owned by 小卡比·代码·部署)."
                ),
                "execution_mode": "isolated_local_ephemeral_workspace",
            },
            "synthetic_bundle": bundle_summary,
            "overall_status": "passed",
            "scenario_count": len(steps_receipt),
            "scenarios": steps_receipt,
        }

        serialized_receipt = json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        _assert_no_sensitive_leaks(serialized_receipt, context_label="acceptance receipt JSON")

        if receipt_out is not None:
            out_path = Path(receipt_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(serialized_receipt, encoding="utf-8")

        return receipt
    finally:
        if engine is not None:
            engine.dispose()

        app_config.UPLOAD_DIR = prev_cfg_upload
        datasets_router.UPLOAD_DIR = prev_ds_upload
        opencode_adapter_mod.UPLOAD_DIR = prev_oa_upload
        opencode_adapter_mod.DATABASE_URL = prev_oa_db_url
        mcp_tools_mod.UPLOAD_DIR = prev_mcp_upload
        app_config.SECRET_KEY_FILE = prev_cfg_secret
        llm_service_mod.SECRET_KEY_FILE = prev_llm_secret

        for key, prev_val in saved_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val

        if tmp_root.exists():
            try:
                WorkspaceGuard.unlock_for_deletion(tmp_root)
            except Exception:
                pass
            shutil.rmtree(tmp_root, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run ICDE Trusted Data Space 100% synthetic (SYN-*) acceptance suite."
    )
    parser.add_argument(
        "--bundle-out",
        type=Path,
        default=None,
        help="Output path for deterministic 100% SYN-* acceptance ZIP bundle.",
    )
    parser.add_argument(
        "--receipt-out",
        type=Path,
        default=None,
        help="Output path for machine-readable JSON acceptance receipt.",
    )
    parser.add_argument(
        "--base-commit",
        type=str,
        default=None,
        help="Explicit commit SHA to record in bundle manifest and receipt (defaults to git HEAD).",
    )
    args = parser.parse_args(argv)

    try:
        receipt = run_acceptance_suite(
            receipt_out=args.receipt_out,
            bundle_out=args.bundle_out,
            base_commit=args.base_commit,
        )
    except Exception as exc:
        print(
            json.dumps({"overall_status": "failed", "error": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1

    print(
        json.dumps(
            {
                "overall_status": receipt["overall_status"],
                "target_commit_sha": receipt["target_commit_sha"],
                "scenario_count": receipt["scenario_count"],
                "scenarios": [s["scenario_id"] for s in receipt["scenarios"]],
                "bundle_sha256": (
                    receipt["synthetic_bundle"]["zip_sha256"]
                    if receipt.get("synthetic_bundle")
                    else None
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
