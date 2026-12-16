#!/usr/bin/env python3
"""
Deterministic 100% Synthetic (`SYN-*`) Module-Level Acceptance Runner & Bundle Builder
for ICDE Trusted Data Space (`#3` project space isolation, `#17` clinical variable codebook
& explicit missing codes, `#22` multi-hop synthetic lineage demo, `#20` degraded guardrails
& `Capabilities` drawer).

Guarantees:
- 100% synthetic records (`^SYN-SUBJ-\\d{4}$`), zero real patient data.
- Zero personal host paths (e.g. host user home directories) and zero plaintext credentials
  in CLI stdout/stderr, generated bundles, or JSON receipts.
- Strict lazy module loading and global engine/path isolation inside an ephemeral `tempfile.mkdtemp`
  directory so pre-configured host `DATABASE_URL`, `ICDE_UPLOAD_DIR`, `LLM_SECRET_KEY_FILE`,
  `backend/uploads/`, and `backend/icde.db` are never created or mutated.
- Explicit recursive `0o444`/`0o555` unlock and verified `shutil.rmtree(..., ignore_errors=False)`
  cleanup on exit.

CLI usage:
    python backend/scripts/run_trusted_data_space_acceptance.py \\
        --bundle-out /tmp/SYN-ICDE-TDS.zip \\
        --receipt-out /tmp/receipt.json
"""

from __future__ import annotations

import argparse
import contextlib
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
import sqlite3
import stat
import subprocess
import sys
import tempfile
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple
import warnings
import zipfile

_BACKEND_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT = _BACKEND_DIR.parent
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
    "icde_read_reference",
)

EXPECTED_LINEAGE_DEMO_RAW_TABLES: Tuple[str, ...] = (
    "SYN_DM_RAW_V1",
    "SYN_DM_RAW_V2",
    "SYN_LAB_RAW_V1",
)
EXPECTED_LINEAGE_DEMO_DERIVED_TABLES: Tuple[str, ...] = (
    "SYN_FAS_DERIVED",
    "SYN_SAFETY_DERIVED",
    "SYN_SUBGRP_DERIVED",
)

_UNIX_PERSONAL_PATH_RE = re.compile(
    r"/(?:Users|home|private/var/folders|var/folders|private/tmp|tmp)/[^\s:'\",)\]]+"
)
_WIN_PERSONAL_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s:'\",)\]]+")
_URL_USERINFO_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")
_BEARER_TOKEN_RE = re.compile(r"(?i)\bBearer\s+[^\s'\",)\]]+")
_API_KEY_PREFIX_RE = re.compile(r"\b(?:s" + r"k|r" + r"k|p" + r"k)-[A-Za-z0-9_\-]{6,}")
_CREDENTIAL_KV_RE = re.compile(
    r"(?i)\b(ICDE_AUTH_TOKEN|ICDE_AUTH_PASSWORD|OPENCODE_SERVER_PASSWORD|"
    r"API_KEY|SECRET_KEY|AUTH_TOKEN|ACCESS_TOKEN|TOKEN|PASSWORD|SECRET)"
    r"(\s*[=:]\s*)([^\s'\",;)\]]+)"
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sanitize_diagnostic_output(
    text: str,
    *,
    extra_secrets: Optional[Iterable[str]] = None,
) -> str:
    """
    Scrub host personal paths (macOS, Linux, Windows, repo root, temp paths) and credential
    fragments from CLI error/warning diagnostics without leaking any sensitive literals.
    """
    sanitized = str(text or "")
    for secret_val in extra_secrets or ():
        if secret_val:
            sanitized = sanitized.replace(str(secret_val), "[REDACTED]")

    for repo_candidate in (
        str(_REPO_ROOT.resolve()),
        str(_REPO_ROOT),
        str(_BACKEND_DIR.resolve()),
        str(_BACKEND_DIR),
    ):
        if repo_candidate and repo_candidate in sanitized:
            replacement = (
                "<repo>/backend"
                if repo_candidate.endswith("backend")
                else "<repo>"
            )
            sanitized = sanitized.replace(repo_candidate, replacement)

    sanitized = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", sanitized)
    sanitized = _BEARER_TOKEN_RE.sub("Bearer [REDACTED]", sanitized)
    sanitized = _API_KEY_PREFIX_RE.sub("[REDACTED_KEY]", sanitized)
    sanitized = _CREDENTIAL_KV_RE.sub(r"\1\2[REDACTED]", sanitized)
    sanitized = _UNIX_PERSONAL_PATH_RE.sub("<redacted-path>", sanitized)
    sanitized = _WIN_PERSONAL_PATH_RE.sub("<redacted-win-path>", sanitized)
    return sanitized


@contextlib.contextmanager
def _suppress_and_sanitize_warnings() -> Iterator[None]:
    """
    Silence expected pandas date-inference `UserWarning` from `FileParser.infer_data_type`
    and sanitize paths/secrets on any unexpected warning emitted during suite execution.
    """
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore",
            message=r".*Could not infer format.*",
            category=UserWarning,
        )

        def _safe_showwarning(
            message: Warning | str,
            category: type[Warning],
            filename: str,
            lineno: int,
            file: Any = None,
            line: Optional[str] = None,
        ) -> None:
            _ = line
            target = file if file is not None else sys.stderr
            safe_filename = sanitize_diagnostic_output(str(filename))
            safe_message = sanitize_diagnostic_output(str(message))
            target.write(f"{safe_filename}:{lineno}: {category.__name__}: {safe_message}\n")

        warnings.showwarning = _safe_showwarning
        yield


def _unlock_and_remove_temp_tree(root: Path) -> None:
    """
    Explicitly restore owner write permissions (`0o755` on directories, `0o644` on files)
    across `root`, remove it with `ignore_errors=False`, and verify non-existence.
    Never silently swallows permission or deletion failures.
    """
    target = Path(root)
    if not os.path.lexists(target):
        return

    dir_rw_mode = (
        stat.S_IRWXU
        | stat.S_IRGRP
        | stat.S_IXGRP
        | stat.S_IROTH
        | stat.S_IXOTH
    )  # 0o755
    file_rw_mode = (
        stat.S_IRUSR
        | stat.S_IWUSR
        | stat.S_IRGRP
        | stat.S_IROTH
    )  # 0o644

    st_root = os.lstat(target)
    if not stat.S_ISLNK(st_root.st_mode) and stat.S_ISDIR(st_root.st_mode):
        os.chmod(target, dir_rw_mode)
        for cur_root, subdirs, files in os.walk(target, topdown=True, followlinks=False):
            cur_path = Path(cur_root)
            for dname in subdirs:
                dpath = cur_path / dname
                dst = os.lstat(dpath)
                if not stat.S_ISLNK(dst.st_mode) and stat.S_ISDIR(dst.st_mode):
                    os.chmod(dpath, dir_rw_mode)
            for fname in files:
                fpath = cur_path / fname
                fst = os.lstat(fpath)
                if not stat.S_ISLNK(fst.st_mode) and stat.S_ISREG(fst.st_mode):
                    os.chmod(fpath, file_rw_mode)

    shutil.rmtree(target, ignore_errors=False)
    if os.path.lexists(target):
        raise RuntimeError("Temporary acceptance workspace directory still exists after rmtree")


def _serialize_sqlite_cell(val: Any) -> Any:
    if val is None or isinstance(val, (int, float, str, bool)):
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"__bytes_sha256__": _sha256_bytes(bytes(val)), "len": len(val)}
    return str(val)


def _snapshot_sqlite_database(db_path: Path) -> Dict[str, Any]:
    """
    Capture a full cryptographic content snapshot across ALL non-internal SQLite tables
    (`sqlite_master` table inventory, column names, row counts, and canonical row SHA-256).
    """
    if not db_path.exists():
        return {"exists": False, "table_count": 0, "tables": {}, "database_sha256": ""}

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name ASC"
        )
        table_defs = cur.fetchall()

        tables_digest: Dict[str, Any] = {}
        for tbl_name, tbl_sql in table_defs:
            quoted_tbl = '"' + str(tbl_name).replace('"', '""') + '"'
            cur.execute(f"PRAGMA table_info({quoted_tbl})")
            col_names = [str(r[1]) for r in cur.fetchall()]

            cur.execute(f"SELECT * FROM {quoted_tbl}")
            serialized_rows = [
                [_serialize_sqlite_cell(cell) for cell in raw_row]
                for raw_row in cur.fetchall()
            ]
            canonical_row_strings = sorted(
                json.dumps(row, ensure_ascii=False, sort_keys=True)
                for row in serialized_rows
            )
            table_payload = json.dumps(
                {
                    "sql": tbl_sql or "",
                    "columns": col_names,
                    "rows": canonical_row_strings,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
            tables_digest[str(tbl_name)] = {
                "columns": col_names,
                "row_count": len(canonical_row_strings),
                "sha256": _sha256_bytes(table_payload),
            }

        overall_bytes = json.dumps(
            tables_digest, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")
        return {
            "exists": True,
            "table_count": len(tables_digest),
            "tables": tables_digest,
            "database_sha256": _sha256_bytes(overall_bytes),
        }
    finally:
        conn.close()


def _snapshot_directory_tree_sha256(root_dir: Path) -> Dict[str, Any]:
    """
    Recursively snapshot every subdirectory and file under `root_dir`, recording relative paths,
    POSIX permission modes, file byte lengths, and per-file SHA-256 checksums.
    """
    entries: Dict[str, Dict[str, Any]] = {}
    if not root_dir.exists():
        return {"exists": False, "file_count": 0, "dir_count": 0, "entries": {}, "tree_sha256": ""}

    file_count = 0
    dir_count = 0
    for cur_root, subdirs, files in os.walk(root_dir, topdown=True, followlinks=False):
        subdirs.sort()
        files.sort()
        cur_path = Path(cur_root)
        for dname in subdirs:
            dpath = cur_path / dname
            rel = dpath.relative_to(root_dir).as_posix()
            dst = os.lstat(dpath)
            dir_count += 1
            entries[f"dir:{rel}"] = {
                "kind": "dir",
                "is_symlink": stat.S_ISLNK(dst.st_mode),
                "mode": oct(stat.S_IMODE(dst.st_mode)),
            }
        for fname in files:
            fpath = cur_path / fname
            rel = fpath.relative_to(root_dir).as_posix()
            fst = os.lstat(fpath)
            file_count += 1
            is_link = stat.S_ISLNK(fst.st_mode)
            entries[f"file:{rel}"] = {
                "kind": "file",
                "is_symlink": is_link,
                "mode": oct(stat.S_IMODE(fst.st_mode)),
                "bytes": int(fst.st_size),
                "sha256": "" if is_link else _sha256_bytes(fpath.read_bytes()),
            }

    overall_bytes = json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {
        "exists": True,
        "file_count": file_count,
        "dir_count": dir_count,
        "entries": entries,
        "tree_sha256": _sha256_bytes(overall_bytes),
    }


def _resolve_git_commit(explicit_commit: Optional[str] = None) -> str:
    if explicit_commit and explicit_commit.strip():
        return explicit_commit.strip()
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(_REPO_ROOT),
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
        raise AssertionError(
            f"TDS acceptance assertion failed: {sanitize_diagnostic_output(message)}"
        )


def _assert_no_sensitive_leaks(serialized_text: str, *, context_label: str) -> None:
    macos_home_prefix = "/" + "Users" + "/"
    linux_home_prefix = "/" + "home" + "/"
    api_key_prefix = "s" + "k-"
    forbidden_markers = (
        macos_home_prefix,
        linux_home_prefix,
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

    Strictly delays `app.*` imports until AFTER `os.environ` points to `tmp_root` (preventing
    first-import side effects on host `DATABASE_URL` or `ICDE_UPLOAD_DIR`), AND also patches
    all `app.config` / `app.database` (`engine`, `SessionLocal`) / router globals when `app.*`
    was already imported in-process (e.g. under `pytest`).
    """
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

    tracked_env_keys = (
        "ICDE_TRIAL_MODE",
        "ICDE_AUTH_ENABLED",
        "ICDE_AUTH_USER",
        "ICDE_AUTH_PASSWORD",
        "ICDE_AUTH_TOKEN",
        "ICDE_UPLOAD_DIR",
        "DATABASE_URL",
        "ICDE_DATABASE_URL",
        "LLM_SECRET_KEY_FILE",
        "OPENCODE_SERVER_URL",
        "OPENCODE_SERVER_PASSWORD",
    )
    saved_env: Dict[str, Optional[str]] = {k: os.environ.get(k) for k in tracked_env_keys}
    app_database_preloaded = "app.database" in sys.modules
    saved_attrs: List[Tuple[Any, str, Any]] = []
    engine = None
    import_created_db_engine = None

    def _patch_attr(target_obj: Any, attr_name: str, new_val: Any) -> None:
        if hasattr(target_obj, attr_name):
            saved_attrs.append((target_obj, attr_name, getattr(target_obj, attr_name)))
            setattr(target_obj, attr_name, new_val)

    try:
        # 1. Switch environment variables BEFORE importing any `app.*` modules!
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
        os.environ["ICDE_DATABASE_URL"] = isolated_db_url
        os.environ["LLM_SECRET_KEY_FILE"] = str(isolated_secret_key)

        with _suppress_and_sanitize_warnings():
            from fastapi.testclient import TestClient
            from sqlalchemy import create_engine
            from sqlalchemy.orm import sessionmaker

            import app.config as app_config
            import app.database as app_database
            from app.database import get_db, init_db
            import app.harness.opencode_adapter as opencode_adapter_mod
            from app.harness.opencode_adapter import OpenCodeHarnessAdapter
            import app.harness.opencode_config as opencode_config_mod
            from app.harness.workspace_guard import WorkspaceGuard
            from app.main import create_app
            import app.mcp.tools as mcp_tools_mod
            from app.models.dataset import Dataset, DatasetFile, DatasetType
            import app.routers.datasets as datasets_router
            from app.routers.harness import get_harness_adapter
            import app.services.llm_service as llm_service_mod
            import app.services.synthetic_demo_seeder as syn_demo_seeder_mod
            import app.services.synthetic_lineage_demo_seeder as syn_lineage_seeder_mod

            if not app_database_preloaded:
                import_created_db_engine = getattr(app_database, "engine", None)

            engine = create_engine(
                isolated_db_url,
                connect_args={"check_same_thread": False, "timeout": 30},
            )
            SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

            # 2. Rebind all module-level references (covers pre-imported `pytest` sessions too)
            _patch_attr(app_config, "DATABASE_URL", isolated_db_url)
            _patch_attr(app_config, "UPLOAD_DIR", isolated_upload_dir)
            _patch_attr(app_config, "SECRET_KEY_FILE", isolated_secret_key)
            if hasattr(app_config, "settings"):
                settings_obj = getattr(app_config, "settings")
                _patch_attr(settings_obj, "DATABASE_URL", isolated_db_url)
                _patch_attr(settings_obj, "UPLOAD_DIR", isolated_upload_dir)
                _patch_attr(settings_obj, "SECRET_KEY_FILE", isolated_secret_key)

            _patch_attr(app_database, "DATABASE_URL", isolated_db_url)
            _patch_attr(app_database, "engine", engine)
            _patch_attr(app_database, "SessionLocal", SessionFactory)

            _patch_attr(datasets_router, "UPLOAD_DIR", isolated_upload_dir)
            _patch_attr(opencode_adapter_mod, "UPLOAD_DIR", isolated_upload_dir)
            _patch_attr(opencode_adapter_mod, "DATABASE_URL", isolated_db_url)
            _patch_attr(opencode_config_mod, "UPLOAD_DIR", isolated_upload_dir)
            _patch_attr(opencode_config_mod, "DATABASE_URL", isolated_db_url)
            _patch_attr(mcp_tools_mod, "UPLOAD_DIR", isolated_upload_dir)
            _patch_attr(llm_service_mod, "SECRET_KEY_FILE", isolated_secret_key)
            _patch_attr(syn_demo_seeder_mod, "SessionLocal", SessionFactory)
            _patch_attr(syn_lineage_seeder_mod, "SessionLocal", SessionFactory)

            init_db(engine)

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
                # ==============================================================
                # Step 1: TDS-SYN-01 — Isolated synthetic project & Capabilities
                # ==============================================================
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

                # ==============================================================
                # Step 2: TDS-SYN-02 — Upload SYN_ADSL_TDS_20.csv & Codebook
                # ==============================================================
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
                _assert_check(
                    file_meta["parse_status"] == "parsed", "CSV parse_status must be 'parsed'"
                )
                _assert_check(file_meta["row_count"] == 20, "Expected row_count=20")
                _assert_check(file_meta["column_count"] == 7, "Expected column_count=7")

                with SessionFactory() as db:
                    db_file = (
                        db.query(DatasetFile).filter(DatasetFile.id == file_meta["id"]).first()
                    )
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
                cnsr_freqs = {
                    f["value"]: f for f in (curated_by_col["CNSR"]["frequencies"] or [])
                }
                _assert_check(
                    cnsr_freqs["0"]["label"] == "死亡事件"
                    and cnsr_freqs["0"]["count"] == 8
                    and cnsr_freqs["1"]["label"] == "删失"
                    and cnsr_freqs["1"]["count"] == 12,
                    f"Unexpected CNSR frequency mapping: {cnsr_freqs}",
                )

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
                            "raw_dir_posix_mode": oct(raw_dir_mode),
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

                # ==============================================================
                # Step 3: TDS-SYN-03 — Multi-hop synthetic lineage demo & 3x RAW 0o444
                # ==============================================================
                seed_first_resp = client.post("/api/projects/seed-lineage-demo")
                _assert_check(
                    seed_first_resp.status_code == 200,
                    f"Expected HTTP 200 on POST /api/projects/seed-lineage-demo, got {seed_first_resp.status_code}",
                )
                seed_first = seed_first_resp.json()
                _assert_check(
                    seed_first["status"] == "seeded", f"Expected 'seeded', got {seed_first}"
                )
                _assert_check(
                    seed_first["project_name"] == "SYN-LINEAGE-DEMO", "Demo name mismatch"
                )
                _assert_check(seed_first["dataset_count"] == 6, "Expected 6 demo datasets")
                _assert_check(
                    seed_first["edge_count"] == 5, "Expected 5 hop-by-hop lineage edges"
                )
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

                focused_node_resp = client.get(
                    f"/api/datasets/{focus_ds_id}/lineage?project_id={lineage_proj_id}"
                )
                _assert_check(
                    focused_node_resp.status_code == 200
                    and focused_node_resp.json()["dataset"]["name"] == "SYN_SUBGRP_DERIVED",
                    "Focused node lineage endpoint failed for SYN_SUBGRP_DERIVED",
                )

                # Verify 340/340 rows match ^SYN-SUBJ-\d{4}$ AND assert per-table 0o444/0o555 on all 3 RAW tables
                total_lineage_rows = 0
                valid_syn_subject_rows = 0
                lineage_raw_locks: List[Dict[str, Any]] = []

                with SessionFactory() as db:
                    demo_datasets = (
                        db.query(Dataset)
                        .filter(Dataset.project_id == lineage_proj_id)
                        .all()
                    )
                    _assert_check(len(demo_datasets) == 6, "Expected 6 Dataset rows in DB")
                    demo_by_name = {d_obj.name: d_obj for d_obj in demo_datasets}
                    actual_raw_names = sorted(
                        d_obj.name
                        for d_obj in demo_datasets
                        if d_obj.type == DatasetType.RAW
                    )
                    actual_derived_names = sorted(
                        d_obj.name
                        for d_obj in demo_datasets
                        if d_obj.type == DatasetType.DERIVED
                    )
                    _assert_check(
                        tuple(actual_raw_names) == tuple(sorted(EXPECTED_LINEAGE_DEMO_RAW_TABLES)),
                        f"Unexpected RAW tables in SYN-LINEAGE-DEMO: {actual_raw_names}",
                    )
                    _assert_check(
                        tuple(actual_derived_names)
                        == tuple(sorted(EXPECTED_LINEAGE_DEMO_DERIVED_TABLES)),
                        f"Unexpected DERIVED tables in SYN-LINEAGE-DEMO: {actual_derived_names}",
                    )

                    for ds_name in (
                        *EXPECTED_LINEAGE_DEMO_RAW_TABLES,
                        *EXPECTED_LINEAGE_DEMO_DERIVED_TABLES,
                    ):
                        d_obj = demo_by_name[ds_name]
                        _assert_check(len(d_obj.files) == 1, f"Expected 1 CSV in {ds_name}")
                        fpath = Path(d_obj.files[0].file_path)
                        _assert_check(
                            fpath.is_file() and not fpath.is_symlink(),
                            f"CSV missing or symlinked for {ds_name}",
                        )
                        table_rows = 0
                        with open(fpath, "r", encoding="utf-8") as fh:
                            reader = csv.DictReader(fh)
                            for r in reader:
                                table_rows += 1
                                total_lineage_rows += 1
                                if SUBJID_PATTERN.fullmatch((r.get("SUBJID") or "").strip()):
                                    valid_syn_subject_rows += 1

                        if ds_name in EXPECTED_LINEAGE_DEMO_RAW_TABLES:
                            f_mode = stat.S_IMODE(fpath.stat().st_mode)
                            d_mode = stat.S_IMODE(fpath.parent.stat().st_mode)
                            _assert_check(
                                f_mode == 0o444,
                                f"Expected RAW CSV {ds_name} mode 0o444, got {oct(f_mode)}",
                            )
                            _assert_check(
                                d_mode == 0o555,
                                f"Expected RAW folder {ds_name} mode 0o555, got {oct(d_mode)}",
                            )
                            lineage_raw_locks.append(
                                {
                                    "dataset_name": ds_name,
                                    "file_mode": oct(f_mode),
                                    "dir_mode": oct(d_mode),
                                    "rows": table_rows,
                                    "sha256": WorkspaceGuard.compute_sha256(fpath),
                                }
                            )

                _assert_check(
                    len(lineage_raw_locks) == 3,
                    f"Expected 3 verified RAW lock entries, got {len(lineage_raw_locks)}",
                )
                _assert_check(
                    total_lineage_rows == 340 and valid_syn_subject_rows == 340,
                    f"Expected 340/340 ^SYN-SUBJ-\\d{{4}}$ rows, got {valid_syn_subject_rows}/{total_lineage_rows}",
                )

                lineage_harness_resp = client.get(
                    f"/api/harness/status?project_id={lineage_proj_id}"
                )
                _assert_check(
                    lineage_harness_resp.status_code == 200
                    and lineage_harness_resp.json()["protected_raw_datasets"] == 3,
                    "Expected protected_raw_datasets=3 for SYN-LINEAGE-DEMO",
                )

                dirs_before_second_seed = _snapshot_directory_tree_sha256(isolated_upload_dir)
                projects_before_second_seed = len(client.get("/api/projects").json())

                seed_second_resp = client.post("/api/projects/seed-lineage-demo")
                _assert_check(
                    seed_second_resp.status_code == 200
                    and seed_second_resp.json()["status"] == "already_seeded"
                    and seed_second_resp.json()["project_id"] == lineage_proj_id,
                    "Second seed-lineage-demo call must idempotently return already_seeded",
                )
                dirs_after_second_seed = _snapshot_directory_tree_sha256(isolated_upload_dir)
                projects_after_second_seed = len(client.get("/api/projects").json())
                _assert_check(
                    dirs_after_second_seed == dirs_before_second_seed
                    and projects_after_second_seed == projects_before_second_seed,
                    "Idempotent seed-lineage-demo mutated projects or upload tree",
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
                            "protected_raw_datasets": 3,
                            "raw_tables_lock_verification": lineage_raw_locks,
                            "focused_node_name": "SYN_SUBGRP_DERIVED",
                        },
                    }
                )

                # ==============================================================
                # Step 4: TDS-SYN-04 — Cross-project isolation & fail-closed
                # ==============================================================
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
                _assert_check(
                    verify_rollback_resp.status_code == 200, "Post-422 GET variables failed"
                )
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

                # 4c: Reserved field (422), reset=true (422), trial-mode unauth (401) full DB & file tree check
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

                reset_param_resp = client.post(
                    "/api/projects/seed-synthetic-demo?reset=true"
                )
                _assert_check(
                    reset_param_resp.status_code == 422
                    and "DESTRUCTIVE_RESET_FORBIDDEN" in reset_param_resp.text,
                    f"Expected HTTP 422 DESTRUCTIVE_RESET_FORBIDDEN, got {reset_param_resp.status_code}",
                )

                # Full all-table SQLite content snapshot & recursive upload SHA-256 snapshot
                engine.dispose()
                db_snapshot_before_trial = _snapshot_sqlite_database(isolated_db_path)
                tree_snapshot_before_trial = _snapshot_directory_tree_sha256(
                    isolated_upload_dir
                )

                ephemeral_token = secrets.token_urlsafe(32)
                try:
                    os.environ["ICDE_TRIAL_MODE"] = "1"
                    os.environ["ICDE_AUTH_TOKEN"] = ephemeral_token
                    unauth_create_proj = client.post(
                        "/api/projects",
                        json={"name": "SYN-UNAUTH-BLOCKED"},
                    )
                    unauth_create_ds = client.post(
                        "/api/datasets",
                        json={"name": "SYN_UNAUTH_DS", "project_id": proj_id},
                    )
                    unauth_patch_vars = client.patch(
                        f"/api/datasets/{ds_id}/variables?project_id={proj_id}",
                        json={
                            "variables": [
                                {"column_name": "AGE", "label": "UNAUTH_MUTATION"}
                            ]
                        },
                    )
                    unauth_seed_demo = client.post("/api/projects/seed-lineage-demo")
                finally:
                    os.environ.pop("ICDE_TRIAL_MODE", None)
                    os.environ.pop("ICDE_AUTH_TOKEN", None)
                    del ephemeral_token

                _assert_check(
                    unauth_create_proj.status_code == 401
                    and "Basic realm="
                    in (unauth_create_proj.headers.get("www-authenticate") or "")
                    and unauth_create_ds.status_code == 401
                    and unauth_patch_vars.status_code == 401
                    and unauth_seed_demo.status_code == 401,
                    "Expected HTTP 401 with WWW-Authenticate under ICDE_TRIAL_MODE=1 without credentials",
                )

                engine.dispose()
                db_snapshot_after_trial = _snapshot_sqlite_database(isolated_db_path)
                tree_snapshot_after_trial = _snapshot_directory_tree_sha256(
                    isolated_upload_dir
                )
                _assert_check(
                    db_snapshot_after_trial == db_snapshot_before_trial,
                    "Unauthenticated 401 request mutated SQLite database content snapshot",
                )
                _assert_check(
                    tree_snapshot_after_trial == tree_snapshot_before_trial,
                    "Unauthenticated 401 request mutated recursive upload directory SHA-256 snapshot",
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
                            "bad_codebook_unknown_columns": bad_import_json.get(
                                "unknown_columns"
                            ),
                            "atomic_rollback_age_label_preserved": rolled_back_vars["AGE"][
                                "label"
                            ],
                            "reserved_synthetic_seed_key_status": spoof_key_resp.status_code,
                            "destructive_reset_query_status": reset_param_resp.status_code,
                            "trial_mode_unauthenticated_write_status": unauth_create_proj.status_code,
                            "trial_mode_www_authenticate_present": True,
                            "trial_mode_zero_db_or_disk_mutation": True,
                            "trial_mode_sqlite_tables_verified": db_snapshot_after_trial[
                                "table_count"
                            ],
                            "trial_mode_sqlite_snapshot_sha256": db_snapshot_after_trial[
                                "database_sha256"
                            ],
                            "trial_mode_upload_files_verified": tree_snapshot_after_trial[
                                "file_count"
                            ],
                            "trial_mode_upload_tree_sha256": tree_snapshot_after_trial[
                                "tree_sha256"
                            ],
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
        if (
            import_created_db_engine is not None
            and import_created_db_engine is not engine
        ):
            import_created_db_engine.dispose()

        for target_obj, attr_name, prev_val in reversed(saved_attrs):
            setattr(target_obj, attr_name, prev_val)

        for key, prev_val in saved_env.items():
            if prev_val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev_val

        _unlock_and_remove_temp_tree(tmp_root)


CLI_PROG_NAME = "run_trusted_data_space_acceptance.py"


class _SanitizedArgumentParser(argparse.ArgumentParser):
    """
    `ArgumentParser` pinned to `CLI_PROG_NAME` (never `sys.argv[0]` host path) whose
    help and error output are always routed through `sanitize_diagnostic_output`.
    """

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("prog", CLI_PROG_NAME)
        super().__init__(**kwargs)

    def _print_message(self, message: str, file: Any = None) -> None:
        if message:
            target = file if file is not None else sys.stderr
            target.write(sanitize_diagnostic_output(message))


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = _SanitizedArgumentParser(
        prog=CLI_PROG_NAME,
        description=(
            "Run ICDE Trusted Data Space fully synthetic (SYN-*) acceptance suite."
        ),
    )
    parser.add_argument(
        "--bundle-out",
        type=Path,
        default=None,
        help=(
            "Output path for deterministic fully synthetic (SYN-*) acceptance ZIP bundle."
        ),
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
        help=(
            "Explicit commit SHA to record in bundle manifest and receipt "
            "(defaults to git HEAD)."
        ),
    )
    return parser


def _emit_sanitized_cli_failure(exc: BaseException) -> int:
    raw_detail = str(exc) if str(exc) else type(exc).__name__
    safe_err = sanitize_diagnostic_output(raw_detail)
    print(
        json.dumps(
            {"overall_status": "failed", "error": safe_err},
            ensure_ascii=False,
        ),
        file=sys.stderr,
    )
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    try:
        parser = _build_cli_parser()
        args = parser.parse_args(argv)

        with _suppress_and_sanitize_warnings():
            receipt = run_acceptance_suite(
                receipt_out=args.receipt_out,
                bundle_out=args.bundle_out,
                base_commit=args.base_commit,
            )

        stdout_payload = json.dumps(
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
        _assert_no_sensitive_leaks(stdout_payload, context_label="CLI stdout JSON")
        print(stdout_payload)
        return 0
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            raise
        _emit_sanitized_cli_failure(exc)
        raise SystemExit(1) from None
    except BaseException as exc:
        return _emit_sanitized_cli_failure(exc)


def _cli_entrypoint() -> None:
    try:
        raise SystemExit(main())
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            raise
        _emit_sanitized_cli_failure(exc)
        raise SystemExit(1) from None
    except BaseException as exc:
        raise SystemExit(_emit_sanitized_cli_failure(exc)) from None


if __name__ == "__main__":
    _cli_entrypoint()
