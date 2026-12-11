"""
Deterministic 100% Synthetic Multi-Hop Lineage Demo Seeder (`qitong/ICDE#22` 2026-12-11 sub-scope).

Orthogonal isolation guarantees (zero conflict with `seed_syn_trial_data.py` or PR #26 `#20`):
- Project name: `SYN-LINEAGE-DEMO` (description includes `[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]`)
- Fixed RNG seed: `SYN_LINEAGE_SEED = 20261211`, pure `numpy`/`pandas` deterministic table generation
  (zero real patient data, 100% `^SYN-SUBJ-\\d{4}$` subjects, zero user-sandbox script execution).
- Seeds 6 synthetic datasets + 3 transformation scripts + 5 hop-by-hop lineage edges:
  1. `SYN_DM_RAW_V1` (`RAW`, N=60, `0o444`/`0o555` locked)
  2. `SYN_DM_RAW_V2` (`RAW`, N=60, `VERSION_OF` `SYN_DM_RAW_V1`, `0o444`/`0o555` locked)
  3. `SYN_LAB_RAW_V1` (`RAW`, N=60, `0o444`/`0o555` locked)
  4. `SYN_FAS_DERIVED` (`DERIVED`, `DERIVED_FROM` `SYN_DM_RAW_V2` via `syn_build_fas`)
  5. `SYN_SAFETY_DERIVED` (`DERIVED`, dual-parent `DERIVED_FROM` `SYN_DM_RAW_V2` + `SYN_LAB_RAW_V1` via `syn_build_safety`)
  6. `SYN_SUBGRP_DERIVED` (`DERIVED`, 2nd-hop `DERIVED_FROM` `SYN_FAS_DERIVED` via `syn_build_subgrp`)
- Cryptographic manifest binding & fail-closed collision protection:
  - Persists `.lineage_demo_manifest.json` inside confined `DERIVED` dataset directories (zero `Project`
    schema migration, zero residue when deleted via `DeletionCoordinator.delete_project`).
  - Fails closed (`HTTP 409 LINEAGE_DEMO_NAME_CONFLICT`) if a non-manifest project named
    `SYN-LINEAGE-DEMO` already exists — never heuristically takes over or overwrites user data.
  - Fails closed (`HTTP 409 LINEAGE_DEMO_INTEGRITY_ERROR`) if an official project's datasets,
    scripts, lineage rows, canonical 64-hex CSV/script SHA-256 checksums, or `0o444`/`0o555` RAW
    locks were tampered with (even if CSV and disk manifests were synchronously rewritten) — never
    falsely reports `already_seeded`.
  - Locks `RAW` files/directories BEFORE `session.commit()`, cleans up staged directories on any
    pre-commit error, and never rolls back disk files once `committed=True`.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import functools
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple
import uuid

from fastapi.responses import JSONResponse
import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

import app.config as app_config
from app.database import SessionLocal, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.project import Project
from app.models.script import Script
from app.services.file_parser import FileParser
from app.services.lineage_graph_service import _collect_scoped_project_assets

SYN_LINEAGE_DEMO_PROJECT_NAME = "SYN-LINEAGE-DEMO"
SYN_LINEAGE_DEMO_STUDY_ID = "SYN-LINEAGE-2026"
SYN_LINEAGE_DEMO_MARKER = "[SYNTHETIC DEMO — ZERO REAL PATIENT DATA]"
SYN_LINEAGE_DEMO_DESCRIPTION = (
    f"{SYN_LINEAGE_DEMO_MARKER} Multi-Hop Clinical Dataset & Derivation Lineage Demo (SYN-*)"
)
SYN_LINEAGE_SEED = 20261211
SYN_LINEAGE_SUBJECT_COUNT = 60

LINEAGE_DEMO_MANIFEST_FILENAME = ".lineage_demo_manifest.json"
LINEAGE_DEMO_MANIFEST_SCHEMA_VERSION = 1

EXPECTED_DATASET_ORDER: Tuple[str, ...] = (
    "SYN_DM_RAW_V1",
    "SYN_DM_RAW_V2",
    "SYN_LAB_RAW_V1",
    "SYN_FAS_DERIVED",
    "SYN_SAFETY_DERIVED",
    "SYN_SUBGRP_DERIVED",
)
EXPECTED_RAW_DATASETS = frozenset({"SYN_DM_RAW_V1", "SYN_DM_RAW_V2", "SYN_LAB_RAW_V1"})
EXPECTED_DERIVED_DATASETS: Tuple[str, ...] = (
    "SYN_FAS_DERIVED",
    "SYN_SAFETY_DERIVED",
    "SYN_SUBGRP_DERIVED",
)
EXPECTED_SCRIPT_ORDER: Tuple[str, ...] = (
    "syn_build_fas",
    "syn_build_safety",
    "syn_build_subgrp",
)
EXPECTED_EDGES_BY_NAME: Tuple[Tuple[str, str, str, Optional[str]], ...] = (
    ("SYN_DM_RAW_V1", "SYN_DM_RAW_V2", "VERSION_OF", None),
    ("SYN_DM_RAW_V2", "SYN_FAS_DERIVED", "DERIVED_FROM", "syn_build_fas"),
    ("SYN_DM_RAW_V2", "SYN_SAFETY_DERIVED", "DERIVED_FROM", "syn_build_safety"),
    ("SYN_LAB_RAW_V1", "SYN_SAFETY_DERIVED", "DERIVED_FROM", "syn_build_safety"),
    ("SYN_FAS_DERIVED", "SYN_SUBGRP_DERIVED", "DERIVED_FROM", "syn_build_subgrp"),
)
EXPECTED_DATASET_LINKS_BY_NAME: Dict[str, Tuple[Optional[str], Optional[str], Optional[str]]] = {
    "SYN_DM_RAW_V1": (None, None, None),
    "SYN_DM_RAW_V2": ("SYN_DM_RAW_V1", None, None),
    "SYN_LAB_RAW_V1": (None, None, None),
    "SYN_FAS_DERIVED": (None, "SYN_DM_RAW_V2", "syn_build_fas"),
    "SYN_SAFETY_DERIVED": (None, "SYN_DM_RAW_V2", "syn_build_safety"),
    "SYN_SUBGRP_DERIVED": (None, "SYN_FAS_DERIVED", "syn_build_subgrp"),
}
FOCUS_DATASET_NAME = "SYN_SUBGRP_DERIVED"

_SEED_THREAD_LOCK = threading.Lock()


def _resolve_seed_lock_file(upload_real: Path) -> Path:
    """
    Return a deterministic cross-process flock path keyed by canonical `UPLOAD_DIR` (`upload_real`),
    placed in the OS temp directory so `UPLOAD_DIR` itself remains 100% free of lockfile residue.
    """
    digest = hashlib.sha256(str(upload_real).encode("utf-8")).hexdigest()[:24]
    return Path(tempfile.gettempdir()) / f"icde_syn_lineage_demo_{digest}.lock"


@contextmanager
def _seed_exclusive_lock(upload_real: Path) -> Iterator[None]:
    """
    Serialize concurrent `seed_synthetic_lineage_demo` requests across both in-process threads
    (`threading.Lock`) and multi-worker processes (`fcntl.flock` keyed by canonical `UPLOAD_DIR`).
    """
    with _SEED_THREAD_LOCK:
        lock_path = _resolve_seed_lock_file(upload_real)
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SUBJID_RE = re.compile(r"^SYN-SUBJ-\d{4}$")

RAW_FILE_MODE = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
RAW_DIR_MODE = (
    stat.S_IRUSR
    | stat.S_IXUSR
    | stat.S_IRGRP
    | stat.S_IXGRP
    | stat.S_IROTH
    | stat.S_IXOTH
)  # 0o555


class LineageDemoConflictError(Exception):
    """Structured HTTP 409 fail-closed error for name collisions or manifest integrity mismatches."""

    def __init__(self, *, code: str, detail: str, status_code: int = 409) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code

    def to_payload(self) -> Dict[str, Any]:
        prefixed = (
            self.detail
            if self.detail.startswith(f"{self.code}:")
            else f"{self.code}: {self.detail}"
        )
        return {
            "detail": prefixed,
            "code": self.code,
        }

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.to_payload())


def _build_canonical_synthetic_tables(seed: int = SYN_LINEAGE_SEED) -> Dict[str, pd.DataFrame]:
    """
    Deterministically construct all 6 synthetic tables (`N=60`, `SYN-SUBJ-0001`..`SYN-SUBJ-0060`)
    purely via `numpy` and `pandas` with zero real patient data.
    """
    rng = np.random.default_rng(seed)
    n = SYN_LINEAGE_SUBJECT_COUNT
    subjids = [f"SYN-SUBJ-{i:04d}" for i in range(1, n + 1)]

    sites = rng.choice(
        ["SYN-SITE-01", "SYN-SITE-02", "SYN-SITE-03", "SYN-SITE-04"],
        size=n,
        p=[0.30, 0.28, 0.22, 0.20],
    )
    ages = np.clip(rng.normal(62.0, 9.0, size=n).round().astype(int), 36, 82)
    sexes = rng.choice(["M", "F"], size=n, p=[0.55, 0.45])
    ecog = rng.choice([0, 1, 2], size=n, p=[0.42, 0.46, 0.12])
    arms = np.array(["SYN-ARM-EXP" if i % 2 == 0 else "SYN-ARM-CTRL" for i in range(n)])

    # Deterministic flags ensuring ~54 FAS subjects and ~57 Safety subjects
    randfl = np.array(["Y"] * n)
    randfl[[9, 29, 49]] = "N"  # 57 randomized

    saffl = randfl.copy()
    saffl[19] = "N"  # 56 treated in safety population

    pprotfl_v1 = np.array(["N"] * n)
    pprotfl_v1[[4, 14, 24, 34, 44]] = "Y"  # V1 interim deviation flags

    bmis_v1 = np.round(np.clip(rng.normal(23.8, 3.1, size=n), 17.5, 33.5), 1)
    anchor = date(2026, 2, 1)
    visit_offsets = rng.integers(0, 90, size=n)
    visit_dates = [(anchor + timedelta(days=int(d))).isoformat() for d in visit_offsets]

    dm_v1_df = pd.DataFrame(
        {
            "STUDYID": [SYN_LINEAGE_DEMO_STUDY_ID] * n,
            "SUBJID": subjids,
            "SITEID": sites,
            "AGE": ages,
            "SEX": sexes,
            "ECOG": ecog,
            "ARM": arms,
            "RANDFL": randfl,
            "SAFFL": saffl,
            "PPROTFL": pprotfl_v1,
            "BMIBL": bmis_v1,
            "VISITDT": visit_dates,
        }
    )

    # V2 locked revision: resolves 2 interim query discrepancies (subjects 35 & 45 cleared PPROTFL -> 54 FAS)
    dm_v2_df = dm_v1_df.copy()
    dm_v2_df.loc[34, "PPROTFL"] = "N"
    dm_v2_df.loc[44, "PPROTFL"] = "N"
    dm_v2_df.loc[5, "BMIBL"] = round(float(dm_v2_df.loc[5, "BMIBL"]) + 0.4, 1)

    # Raw laboratory baseline & cycle-2 peak panel (N=60, 1 row per subject)
    alt_ul = np.round(np.clip(rng.normal(28.0, 11.5, size=n), 9.0, 96.0), 1)
    ast_ul = np.round(np.clip(rng.normal(25.5, 9.5, size=n), 10.0, 88.0), 1)
    anc_val = np.round(np.clip(rng.normal(4.2, 1.2, size=n), 0.9, 8.2), 2)
    creat_mgdl = np.round(np.clip(rng.normal(0.91, 0.19, size=n), 0.52, 1.65), 2)
    grade3_lab_fl = np.where((alt_ul > 65.0) | (anc_val < 1.5), "Y", "N")

    lab_v1_df = pd.DataFrame(
        {
            "STUDYID": [SYN_LINEAGE_DEMO_STUDY_ID] * n,
            "SUBJID": subjids,
            "LBVISIT": ["CYCLE_2_PEAK"] * n,
            "ALT_UL": alt_ul,
            "AST_UL": ast_ul,
            "ANC_10E9L": anc_val,
            "CREAT_MGDL": creat_mgdl,
            "GRADE3_LAB_FL": grade3_lab_fl,
        }
    )

    # Derived 1: Full Analysis Set (RANDFL == 'Y' & PPROTFL != 'Y') from SYN_DM_RAW_V2 -> N=54
    fas_df = (
        dm_v2_df[(dm_v2_df["RANDFL"] == "Y") & (dm_v2_df["PPROTFL"] != "Y")]
        .copy()
        .reset_index(drop=True)
    )
    fas_df["FASFL"] = "Y"

    # Derived 2: Dual-parent Safety Analysis Set merging SYN_DM_RAW_V2 (SAFFL=='Y') + SYN_LAB_RAW_V1 -> N=56
    safety_dm = dm_v2_df[dm_v2_df["SAFFL"] == "Y"][
        ["STUDYID", "SUBJID", "SITEID", "AGE", "SEX", "ARM", "SAFFL"]
    ].copy()
    safety_lab = lab_v1_df[
        ["SUBJID", "LBVISIT", "ALT_UL", "AST_UL", "ANC_10E9L", "CREAT_MGDL", "GRADE3_LAB_FL"]
    ].copy()
    safety_df = safety_dm.merge(safety_lab, on="SUBJID", how="inner").reset_index(drop=True)

    # Derived 3 (2nd-hop): Target Efficacy Subgroup (ECOG <= 1) derived from SYN_FAS_DERIVED
    subgrp_df = fas_df[fas_df["ECOG"] <= 1].copy().reset_index(drop=True)
    subgrp_df["AGE_STRATUM"] = np.where(subgrp_df["AGE"] >= 65, "AGE_65_PLUS", "AGE_UNDER_65")

    tables = {
        "SYN_DM_RAW_V1": dm_v1_df,
        "SYN_DM_RAW_V2": dm_v2_df,
        "SYN_LAB_RAW_V1": lab_v1_df,
        "SYN_FAS_DERIVED": fas_df,
        "SYN_SAFETY_DERIVED": safety_df,
        "SYN_SUBGRP_DERIVED": subgrp_df,
    }

    for table_name, df in tables.items():
        if df.empty or "SUBJID" not in df.columns:
            raise RuntimeError(f"Synthetic table '{table_name}' failed SUBJID invariant")
        if not all(_SUBJID_RE.fullmatch(str(val)) for val in df["SUBJID"].tolist()):
            raise RuntimeError(f"Non-SYN subject ID detected in '{table_name}'")

    return tables


def _build_synthetic_tables(seed: int = SYN_LINEAGE_SEED) -> Dict[str, pd.DataFrame]:
    """Build deterministic synthetic tables for seeding (delegates to canonical table builder)."""
    return _build_canonical_synthetic_tables(seed)


def _serialize_canonical_csv_bytes(df: pd.DataFrame) -> bytes:
    """Deterministically serialize a synthetic DataFrame to canonical UTF-8 LF CSV bytes."""
    buffer = io.BytesIO()
    df.to_csv(buffer, index=False, encoding="utf-8", lineterminator="\n")
    return buffer.getvalue()


@functools.lru_cache(maxsize=1)
def _compute_canonical_table_specs() -> Dict[str, Dict[str, Any]]:
    """
    Compute and cache authoritative in-code canonical metadata and SHA-256 digests for all 6
    official `SYN-LINEAGE-DEMO` CSV tables. Disk files and manifests must both match these digests.
    """
    canonical_tables = _build_canonical_synthetic_tables(SYN_LINEAGE_SEED)
    specs: Dict[str, Dict[str, Any]] = {}
    for table_name in EXPECTED_DATASET_ORDER:
        df = canonical_tables[table_name]
        csv_bytes = _serialize_canonical_csv_bytes(df)
        specs[table_name] = {
            "csv_filename": f"{table_name}.csv",
            "sha256": hashlib.sha256(csv_bytes).hexdigest(),
            "row_count": int(len(df)),
            "column_count": int(len(df.columns)),
            "file_size": len(csv_bytes),
        }
    return specs


@functools.lru_cache(maxsize=1)
def _compute_canonical_table_sha256_map() -> Dict[str, str]:
    """Return authoritative `{table_name: canonical_64_hex_sha256}` map for all 6 official CSVs."""
    return {
        table_name: str(spec["sha256"])
        for table_name, spec in _compute_canonical_table_specs().items()
    }


@functools.lru_cache(maxsize=1)
def _compute_canonical_script_sha256_map() -> Dict[str, str]:
    """Return authoritative `{script_name: canonical_64_hex_sha256}` map for all 3 official scripts."""
    return {
        str(spec["name"]): hashlib.sha256(str(spec["code"]).encode("utf-8")).hexdigest()
        for spec in _build_script_specs()
    }


def _build_script_specs() -> List[Dict[str, Any]]:
    return [
        {
            "name": "syn_build_fas",
            "display_name": "Build Synthetic FAS Cohort (syn_build_fas.py)",
            "description": (
                "[SYNTHETIC DEMO] Filter cleaned baseline demographics SYN_DM_RAW_V2 to Full "
                "Analysis Set (RANDFL == 'Y' and PPROTFL != 'Y')."
            ),
            "keywords": ["SYN", "FAS", "lineage", "SYN_DM_RAW_V2", "SYN_FAS_DERIVED"],
            "input_requirements": "SYN_DM_RAW_V2 containing SUBJID, RANDFL, and PPROTFL.",
            "output_description": "SYN_FAS_DERIVED subject-level table with FASFL='Y'.",
            "code": '''import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    """Derive SYN_FAS_DERIVED from SYN_DM_RAW_V2."""
    fas = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y")].copy().reset_index(drop=True)
    fas["FASFL"] = "Y"
    return fas
''',
        },
        {
            "name": "syn_build_safety",
            "display_name": "Build Dual-Parent Synthetic Safety Set (syn_build_safety.py)",
            "description": (
                "[SYNTHETIC DEMO] Merge safety-evaluable subjects from SYN_DM_RAW_V2 (SAFFL == 'Y') "
                "with laboratory toxicity panel SYN_LAB_RAW_V1 on SUBJID."
            ),
            "keywords": ["SYN", "Safety", "LAB", "merge", "SYN_SAFETY_DERIVED"],
            "input_requirements": "SYN_DM_RAW_V2 and SYN_LAB_RAW_V1 keyed by SUBJID.",
            "output_description": "SYN_SAFETY_DERIVED merged safety & lab toxicity table.",
            "code": '''import pandas as pd


def transform(dm_df: pd.DataFrame, lab_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """Derive SYN_SAFETY_DERIVED from SYN_DM_RAW_V2 (and SYN_LAB_RAW_V1 when provided)."""
    safety_dm = dm_df[dm_df["SAFFL"] == "Y"].copy()
    if lab_df is None:
        return safety_dm.reset_index(drop=True)
    return safety_dm.merge(lab_df.drop(columns=["STUDYID"], errors="ignore"), on="SUBJID", how="inner")
''',
        },
        {
            "name": "syn_build_subgrp",
            "display_name": "Build Multi-Hop Target Subgroup Set (syn_build_subgrp.py)",
            "description": (
                "[SYNTHETIC DEMO] Second-hop derivation filtering SYN_FAS_DERIVED to ECOG <= 1 "
                "subjects and annotating AGE_STRATUM (AGE_65_PLUS vs AGE_UNDER_65)."
            ),
            "keywords": ["SYN", "Subgroup", "ECOG", "AGE_STRATUM", "SYN_SUBGRP_DERIVED"],
            "input_requirements": "SYN_FAS_DERIVED containing SUBJID, ECOG, and AGE.",
            "output_description": "SYN_SUBGRP_DERIVED multi-hop subgroup analysis dataset.",
            "code": '''import numpy as np
import pandas as pd


def transform(fas_df: pd.DataFrame) -> pd.DataFrame:
    """Derive SYN_SUBGRP_DERIVED from SYN_FAS_DERIVED."""
    sub = fas_df[fas_df["ECOG"] <= 1].copy().reset_index(drop=True)
    sub["AGE_STRATUM"] = np.where(sub["AGE"] >= 65, "AGE_65_PLUS", "AGE_UNDER_65")
    return sub
''',
        },
    ]


def _resolve_confined_dir(raw_folder_str: str, upload_real: Path) -> Optional[Path]:
    """
    Return resolved `Path` strictly inside `upload_real` if `raw_folder_str` exists as a
    non-symlink directory with zero symlink components below `upload_real`; otherwise `None`.
    """
    stripped = (raw_folder_str or "").strip()
    if not stripped:
        return None
    expanded = os.path.expanduser(stripped)
    if not os.path.isabs(expanded) or ".." in Path(expanded).parts:
        return None

    candidate_real = Path(os.path.realpath(expanded))
    if candidate_real == upload_real or not candidate_real.is_relative_to(upload_real):
        return None

    rel_parts = candidate_real.relative_to(upload_real).parts
    if not rel_parts or rel_parts[0] == ".deleting":
        return None

    probe = upload_real
    for part in rel_parts:
        probe = probe / part
        try:
            st = os.lstat(str(probe))
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return None

    return probe


def _write_manifest_atomic(target_dir: Path, manifest_payload: Dict[str, Any]) -> Path:
    manifest_path = target_dir / LINEAGE_DEMO_MANIFEST_FILENAME
    tmp_path = target_dir / f"{LINEAGE_DEMO_MANIFEST_FILENAME}.tmp.{uuid.uuid4().hex}"
    encoded = json.dumps(manifest_payload, indent=2, ensure_ascii=False).encode("utf-8")
    with open(tmp_path, "wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(str(tmp_path), str(manifest_path))
    return manifest_path


def _summarize_datasets(datasets_by_name: Dict[str, Dataset]) -> List[Dict[str, Any]]:
    summaries: List[Dict[str, Any]] = []
    for name in EXPECTED_DATASET_ORDER:
        ds = datasets_by_name[name]
        summaries.append(
            {
                "id": ds.id,
                "name": ds.name,
                "type": ds.type.value if ds.type else "RAW",
                "version": ds.version_name,
                "row_count": ds.row_count,
                "column_count": ds.column_count,
            }
        )
    return summaries


def _verify_existing_official_demo_or_raise(
    session: Session,
    project: Project,
    upload_real: Path,
) -> Dict[str, Any]:
    """
    Strictly validate an existing `SYN-LINEAGE-DEMO` project against deterministic canonical
    in-code CSV/script SHA-256 digests, its disk manifest replicas, SQLite records, exact inventory
    & edge sets, and `0o444`/`0o555` RAW POSIX permissions.

    - Raises `LineageDemoConflictError(code="LINEAGE_DEMO_NAME_CONFLICT")` when no manifest bound to
      `project.id` exists (e.g. a user-created project with the same name).
    - Raises `LineageDemoConflictError(code="LINEAGE_DEMO_INTEGRITY_ERROR")` when a bound manifest
      or official demo marker exists but any dataset, script, lineage edge, canonical SHA-256
      checksum (on disk OR in manifest), or RAW permission is missing or tampered with.
    """
    if project.name != SYN_LINEAGE_DEMO_PROJECT_NAME:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=f"Project name '{project.name}' does not match '{SYN_LINEAGE_DEMO_PROJECT_NAME}'.",
        )

    project_datasets = (
        session.query(Dataset)
        .filter(Dataset.project_id == project.id)
        .all()
    )

    # Scan confined dataset folders for `.lineage_demo_manifest.json`
    discovered_manifests: List[Tuple[str, Dict[str, Any]]] = []
    corrupt_manifest_errors: List[str] = []

    for ds in project_datasets:
        confined_dir = _resolve_confined_dir(ds.folder_path, upload_real)
        if confined_dir is None:
            continue
        manifest_file = confined_dir / LINEAGE_DEMO_MANIFEST_FILENAME
        try:
            st = os.lstat(str(manifest_file))
        except FileNotFoundError:
            continue
        except OSError as exc:
            corrupt_manifest_errors.append(f"Cannot stat manifest in '{ds.name}': {exc}")
            continue

        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            corrupt_manifest_errors.append(f"Manifest in '{ds.name}' is not a regular file")
            continue

        try:
            raw_obj = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception as exc:
            corrupt_manifest_errors.append(f"Malformed JSON manifest in '{ds.name}': {exc}")
            continue

        if not isinstance(raw_obj, dict):
            corrupt_manifest_errors.append(f"Manifest in '{ds.name}' is not a JSON object")
            continue

        discovered_manifests.append((ds.name, raw_obj))

    if corrupt_manifest_errors:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"Official manifest for project '{SYN_LINEAGE_DEMO_PROJECT_NAME}' ({project.id}) "
                f"is corrupted: {'; '.join(corrupt_manifest_errors)}"
            ),
        )

    bound_manifests = [
        (ds_name, m)
        for ds_name, m in discovered_manifests
        if m.get("project_id") == project.id
    ]

    if not bound_manifests:
        # Distinguish unrelated user-created same-name project from an official project whose
        # derived manifest-bearing folders were manually deleted while RAW tables remain.
        has_official_marker = SYN_LINEAGE_DEMO_MARKER in (project.description or "")
        has_official_dataset_names = any(
            ds.name in EXPECTED_RAW_DATASETS for ds in project_datasets
        )
        if discovered_manifests:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=(
                    f"Manifest project_id mismatch for '{SYN_LINEAGE_DEMO_PROJECT_NAME}' "
                    f"(expected '{project.id}'). Refusing heuristic takeover."
                ),
            )
        if has_official_marker and has_official_dataset_names:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=(
                    f"Project '{SYN_LINEAGE_DEMO_PROJECT_NAME}' ({project.id}) is missing its "
                    f"bound '{LINEAGE_DEMO_MANIFEST_FILENAME}' manifest files. Delete the damaged "
                    f"demo project before re-seeding."
                ),
            )
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_NAME_CONFLICT",
            detail=(
                f"A non-demo project named '{SYN_LINEAGE_DEMO_PROJECT_NAME}' ({project.id}) "
                f"already exists without a bound official lineage demo manifest. "
                f"Refusing to overwrite user project."
            ),
        )

    # All bound manifest copies must agree and match schema v1
    canonical_manifest = bound_manifests[0][1]
    if canonical_manifest.get("schema_version") != LINEAGE_DEMO_MANIFEST_SCHEMA_VERSION:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Unsupported lineage demo manifest schema_version.",
        )
    if canonical_manifest.get("project_name") != SYN_LINEAGE_DEMO_PROJECT_NAME:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest project_name does not match SYN-LINEAGE-DEMO.",
        )
    if canonical_manifest.get("seed") != SYN_LINEAGE_SEED:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest seed does not match canonical SYN_LINEAGE_SEED.",
        )
    for _, other_manifest in bound_manifests[1:]:
        if other_manifest != canonical_manifest:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail="Inconsistent lineage demo manifest copies across derived datasets.",
            )
    if (
        len(bound_manifests) != len(EXPECTED_DERIVED_DATASETS)
        or len(discovered_manifests) != len(EXPECTED_DERIVED_DATASETS)
        or {ds_name for ds_name, _ in bound_manifests} != set(EXPECTED_DERIVED_DATASETS)
    ):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"Expected exact {len(EXPECTED_DERIVED_DATASETS)} manifest replicas across derived "
                f"datasets, found {len(bound_manifests)} (discovered={len(discovered_manifests)})."
            ),
        )

    if (project.description or "") != SYN_LINEAGE_DEMO_DESCRIPTION:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Project description does not match canonical synthetic demo description.",
        )

    if len(project_datasets) != len(EXPECTED_DATASET_ORDER):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"Expected exactly {len(EXPECTED_DATASET_ORDER)} datasets in "
                f"'{SYN_LINEAGE_DEMO_PROJECT_NAME}', found {len(project_datasets)}."
            ),
        )

    datasets_by_name: Dict[str, Dataset] = {}
    for ds in project_datasets:
        if ds.name in datasets_by_name or ds.name not in EXPECTED_DATASET_ORDER:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Unexpected or duplicate dataset '{ds.name}' in SYN-LINEAGE-DEMO.",
            )
        datasets_by_name[ds.name] = ds

    if set(datasets_by_name.keys()) != set(EXPECTED_DATASET_ORDER):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Project dataset name set does not match official SYN-LINEAGE-DEMO inventory.",
        )

    manifest_datasets = canonical_manifest.get("datasets")
    if not isinstance(manifest_datasets, dict) or set(manifest_datasets.keys()) != set(
        EXPECTED_DATASET_ORDER
    ):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest 'datasets' inventory does not match official SYN-LINEAGE-DEMO set.",
        )

    # Validate scripts (exact set & count equality + content integrity)
    project_scripts = (
        session.query(Script)
        .filter(Script.project_id == project.id)
        .all()
    )
    if len(project_scripts) != len(EXPECTED_SCRIPT_ORDER):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"Expected exactly {len(EXPECTED_SCRIPT_ORDER)} scripts in "
                f"'{SYN_LINEAGE_DEMO_PROJECT_NAME}', found {len(project_scripts)}."
            ),
        )

    scripts_by_name: Dict[str, Script] = {}
    for sc in project_scripts:
        if sc.name in scripts_by_name or sc.name not in EXPECTED_SCRIPT_ORDER:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Unexpected or duplicate script '{sc.name}' in SYN-LINEAGE-DEMO.",
            )
        scripts_by_name[sc.name] = sc

    manifest_scripts = canonical_manifest.get("scripts")
    if not isinstance(manifest_scripts, dict) or set(manifest_scripts.keys()) != set(
        EXPECTED_SCRIPT_ORDER
    ):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest 'scripts' inventory does not match official SYN-LINEAGE-DEMO set.",
        )

    expected_script_specs = {spec["name"]: spec for spec in _build_script_specs()}
    canonical_script_shas = _compute_canonical_script_sha256_map()
    for script_name in EXPECTED_SCRIPT_ORDER:
        sc = scripts_by_name.get(script_name)
        m_sc = manifest_scripts.get(script_name)
        spec = expected_script_specs[script_name]
        canonical_sc_sha = canonical_script_shas[script_name]
        actual_sc_sha = (
            hashlib.sha256((sc.code or "").encode("utf-8")).hexdigest()
            if sc is not None
            else ""
        )
        manifest_sc_sha = m_sc.get("code_sha256") if isinstance(m_sc, dict) else None
        if (
            sc is None
            or not isinstance(m_sc, dict)
            or sc.id != m_sc.get("id")
            or m_sc.get("name") != script_name
            or sc.display_name != m_sc.get("display_name")
            or sc.display_name != spec["display_name"]
            or sc.description != spec["description"]
            or (sc.language or "").strip().lower() != "python"
            or sc.code != spec["code"]
            or actual_sc_sha != canonical_sc_sha
            or manifest_sc_sha != canonical_sc_sha
        ):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Official script '{script_name}' is missing or tampered with.",
            )

    # Validate each dataset's DB fields, topological links, disk CSV file, canonical SHA-256, and RAW locks
    canonical_table_shas = _compute_canonical_table_sha256_map()
    canonical_table_specs = _compute_canonical_table_specs()

    for ds_name in EXPECTED_DATASET_ORDER:
        ds = datasets_by_name.get(ds_name)
        m_ds = manifest_datasets.get(ds_name)
        if ds is None or not isinstance(m_ds, dict):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Official dataset '{ds_name}' is missing from DB or manifest.",
            )

        canonical_sha = canonical_table_shas[ds_name]
        canonical_spec = canonical_table_specs[ds_name]

        manifest_sha = str(m_ds.get("sha256") or "")
        if not _SHA256_HEX_RE.fullmatch(manifest_sha):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Invalid 64-hex SHA-256 in manifest for dataset '{ds_name}'.",
            )
        if manifest_sha != canonical_sha:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=(
                    f"Manifest SHA-256 for '{ds_name}' does not match canonical specification "
                    f"(expected {canonical_sha[:12]}..., manifest has {manifest_sha[:12]}...)."
                ),
            )

        exp_parent_name, exp_source_name, exp_script_name = EXPECTED_DATASET_LINKS_BY_NAME[ds_name]
        expected_parent_id = (
            datasets_by_name[exp_parent_name].id if exp_parent_name else None
        )
        expected_source_id = (
            datasets_by_name[exp_source_name].id if exp_source_name else None
        )
        expected_script_id = (
            scripts_by_name[exp_script_name].id if exp_script_name else None
        )

        expected_type = "RAW" if ds_name in EXPECTED_RAW_DATASETS else "DERIVED"
        actual_type = ds.type.value if ds.type else "RAW"
        if (
            ds.id != m_ds.get("id")
            or m_ds.get("name") != ds_name
            or actual_type != expected_type
            or m_ds.get("type") != expected_type
            or m_ds.get("csv_filename") != canonical_spec["csv_filename"]
            or ds.row_count != canonical_spec["row_count"]
            or m_ds.get("row_count") != canonical_spec["row_count"]
            or ds.column_count != canonical_spec["column_count"]
            or m_ds.get("column_count") != canonical_spec["column_count"]
            or ds.file_count != 1
            or ds.total_size != canonical_spec["file_size"]
            or ds.patient_id_column != "SUBJID"
            or ds.study_name != SYN_LINEAGE_DEMO_STUDY_ID
            or ds.parent_dataset_id != expected_parent_id
            or m_ds.get("parent_dataset_id") != expected_parent_id
            or ds.source_dataset_id != expected_source_id
            or m_ds.get("source_dataset_id") != expected_source_id
            or ds.script_id != expected_script_id
            or m_ds.get("script_id") != expected_script_id
        ):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Database or manifest metadata mismatch on official dataset '{ds_name}'.",
            )

        confined_dir = _resolve_confined_dir(ds.folder_path, upload_real)
        if confined_dir is None:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Dataset directory missing or unconfined for '{ds_name}'.",
            )

        ds_files = (
            session.query(DatasetFile)
            .filter(DatasetFile.dataset_id == ds.id)
            .all()
        )
        if (
            len(ds_files) != 1
            or ds_files[0].parse_status != "parsed"
            or ds_files[0].file_name != canonical_spec["csv_filename"]
            or ds_files[0].row_count != canonical_spec["row_count"]
            or ds_files[0].column_count != canonical_spec["column_count"]
            or ds_files[0].file_size != canonical_spec["file_size"]
        ):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"DatasetFile record missing, unparsed, or drifted for '{ds_name}'.",
            )

        csv_path = Path(ds_files[0].file_path)
        if csv_path.parent != confined_dir or csv_path.name != canonical_spec["csv_filename"]:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"CSV file path mismatch for '{ds_name}'.",
            )

        expected_dir_entries = (
            {canonical_spec["csv_filename"]}
            if ds_name in EXPECTED_RAW_DATASETS
            else {canonical_spec["csv_filename"], LINEAGE_DEMO_MANIFEST_FILENAME}
        )
        try:
            actual_dir_entries = {entry.name for entry in os.scandir(str(confined_dir))}
        except OSError as exc:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Cannot scan dataset directory for '{ds_name}': {exc}",
            ) from exc
        if actual_dir_entries != expected_dir_entries:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"Unexpected or missing files inside dataset directory for '{ds_name}'.",
            )

        try:
            file_st = os.lstat(str(csv_path))
            dir_st = os.lstat(str(confined_dir))
        except OSError as exc:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"CSV file missing on disk for '{ds_name}': {exc}",
            ) from exc

        if stat.S_ISLNK(file_st.st_mode) or not stat.S_ISREG(file_st.st_mode):
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=f"CSV file for '{ds_name}' is not a regular file.",
            )

        actual_sha = WorkspaceGuard.compute_sha256(csv_path)
        if actual_sha != canonical_sha:
            raise LineageDemoConflictError(
                code="LINEAGE_DEMO_INTEGRITY_ERROR",
                detail=(
                    f"CSV SHA-256 mismatch against canonical specification on '{ds_name}' "
                    f"(expected {canonical_sha[:12]}..., got {actual_sha[:12]}...)."
                ),
            )

        if ds_name in EXPECTED_RAW_DATASETS:
            actual_file_mode = stat.S_IMODE(file_st.st_mode)
            actual_dir_mode = stat.S_IMODE(dir_st.st_mode)
            if actual_file_mode != RAW_FILE_MODE or actual_dir_mode != RAW_DIR_MODE:
                raise LineageDemoConflictError(
                    code="LINEAGE_DEMO_INTEGRITY_ERROR",
                    detail=(
                        f"RAW immutability lock tampered on '{ds_name}' "
                        f"(file_mode={oct(actual_file_mode)}, dir_mode={oct(actual_dir_mode)})."
                    ),
                )

    # Verify exact set equality across DatasetLineage rows, full project lineage graph edges, and manifest
    dataset_ids = [ds.id for ds in project_datasets]
    lineage_rows = (
        session.query(DatasetLineage)
        .filter(
            DatasetLineage.parent_id.in_(dataset_ids),
            DatasetLineage.child_id.in_(dataset_ids),
        )
        .all()
    )
    expected_lineage_tuples = {
        (
            datasets_by_name[src_name].id,
            datasets_by_name[dst_name].id,
            rel_type,
            scripts_by_name[sc_name].id if sc_name else None,
        )
        for src_name, dst_name, rel_type, sc_name in EXPECTED_EDGES_BY_NAME
    }
    actual_edge_tuples = {
        (
            lin.parent_id,
            lin.child_id,
            (lin.relationship or "").strip().upper(),
            lin.script_id,
        )
        for lin in lineage_rows
    }
    if (
        len(lineage_rows) != len(expected_lineage_tuples)
        or actual_edge_tuples != expected_lineage_tuples
    ):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"DatasetLineage edge set mismatch in '{SYN_LINEAGE_DEMO_PROJECT_NAME}' "
                f"(expected {len(expected_lineage_tuples)} exact official edges, "
                f"found {len(lineage_rows)} rows / {len(actual_edge_tuples)} distinct)."
            ),
        )

    expected_graph_edges = {
        (
            datasets_by_name[src_name].id,
            datasets_by_name[dst_name].id,
            rel_type.lower(),
            scripts_by_name[sc_name].id if sc_name else None,
        )
        for src_name, dst_name, rel_type, sc_name in EXPECTED_EDGES_BY_NAME
    }
    _, _, full_graph_edges = _collect_scoped_project_assets(session, project.id)
    actual_graph_edges = {
        (
            edge["source_id"],
            edge["target_id"],
            edge["relationship"],
            edge["script_id"],
        )
        for edge in full_graph_edges
    }
    if (
        len(full_graph_edges) != len(expected_graph_edges)
        or actual_graph_edges != expected_graph_edges
    ):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail=(
                f"Full project lineage graph edge mismatch in '{SYN_LINEAGE_DEMO_PROJECT_NAME}' "
                f"(expected {len(expected_graph_edges)} exact directed edges, "
                f"found {len(full_graph_edges)})."
            ),
        )

    manifest_edges = canonical_manifest.get("edges")
    if not isinstance(manifest_edges, list) or len(manifest_edges) != len(expected_graph_edges):
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest 'edges' inventory is missing or has drifted count.",
        )
    manifest_edge_tuples = {
        (
            e.get("source_id"),
            e.get("target_id"),
            e.get("relationship"),
            e.get("script_id"),
        )
        for e in manifest_edges
        if isinstance(e, dict)
    }
    if manifest_edge_tuples != expected_graph_edges:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest 'edges' inventory does not match official directed edge set.",
        )

    focus_ds = datasets_by_name[FOCUS_DATASET_NAME]
    if canonical_manifest.get("focus_dataset_id") != focus_ds.id:
        raise LineageDemoConflictError(
            code="LINEAGE_DEMO_INTEGRITY_ERROR",
            detail="Manifest 'focus_dataset_id' does not match official focus dataset.",
        )
    return {
        "status": "already_seeded",
        "project_id": project.id,
        "project_name": project.name,
        "description": project.description,
        "dataset_count": len(EXPECTED_DATASET_ORDER),
        "script_count": len(EXPECTED_SCRIPT_ORDER),
        "edge_count": len(EXPECTED_EDGES_BY_NAME),
        "focus_dataset_id": focus_ds.id,
        "focus_dataset_name": focus_ds.name,
        "datasets": _summarize_datasets(datasets_by_name),
    }


def is_verified_official_synthetic_lineage_demo_project(
    session: Session,
    project: Project,
    *,
    upload_dir: Optional[Path] = None,
) -> bool:
    """
    Authoritative read-only check determining whether `project` is the intact, server-verified
    `SYN-LINEAGE-DEMO` workspace.

    - Fast-path `O(1)` return `False` for all projects whose `name != SYN_LINEAGE_DEMO_PROJECT_NAME`
      (zero extra DB queries or disk I/O for ordinary user projects).
    - Purely read-only: never creates directories or mutates database/filesystem state.
    - Returns `True` iff `_verify_existing_official_demo_or_raise` passes completely
      (bound manifests + canonical CSV/script SHA-256s + exact dataset/script/edge sets + RAW locks).
    """
    if project.name != SYN_LINEAGE_DEMO_PROJECT_NAME:
        return False
    if (project.description or "") != SYN_LINEAGE_DEMO_DESCRIPTION:
        return False

    effective_upload_dir = Path(
        upload_dir if upload_dir is not None else app_config.UPLOAD_DIR
    )
    raw_upload_abs = os.path.abspath(
        os.path.expanduser(os.fspath(effective_upload_dir))
    )
    try:
        upload_st = os.lstat(raw_upload_abs)
    except OSError:
        return False
    if stat.S_ISLNK(upload_st.st_mode) or not stat.S_ISDIR(upload_st.st_mode):
        return False

    upload_real = Path(os.path.realpath(raw_upload_abs))
    try:
        _verify_existing_official_demo_or_raise(session, project, upload_real)
    except (LineageDemoConflictError, OSError):
        return False
    return True


def seed_synthetic_lineage_demo(
    *,
    db: Optional[Session] = None,
    upload_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Idempotently seed or verify the `SYN-LINEAGE-DEMO` project and its 6 synthetic datasets,
    3 scripts, and 5 hop-by-hop lineage edges.

    Never exposes destructive reset parameters; raises `LineageDemoConflictError` (`HTTP 409`)
    on name collisions or tampered manifests.
    """
    owns_session = db is None
    if owns_session:
        init_db()
        session = SessionLocal()
    else:
        session = db

    effective_upload_dir = Path(upload_dir if upload_dir is not None else app_config.UPLOAD_DIR)
    effective_upload_dir.mkdir(parents=True, exist_ok=True)
    raw_upload_abs = os.path.abspath(os.path.expanduser(os.fspath(effective_upload_dir)))
    if os.path.islink(raw_upload_abs):
        raise LineageDemoConflictError(
            code="SYMLINK_UPLOAD_DIR_FORBIDDEN",
            detail=f"UPLOAD_DIR '{raw_upload_abs}' must not be a symlink.",
        )
    upload_real = Path(os.path.realpath(raw_upload_abs))

    created_dirs: List[Path] = []
    committed = False

    try:
        with _seed_exclusive_lock(upload_real):
            # Drop any stale read snapshot / ORM identity cache acquired before entering the mutex
            if (
                session.in_transaction()
                and not session.new
                and not session.dirty
                and not session.deleted
            ):
                session.rollback()
            session.expire_all()

            existing_projects = (
                session.query(Project)
                .filter(Project.name == SYN_LINEAGE_DEMO_PROJECT_NAME)
                .all()
            )
            if len(existing_projects) > 1:
                raise LineageDemoConflictError(
                    code="LINEAGE_DEMO_NAME_CONFLICT",
                    detail=(
                        f"Multiple projects named '{SYN_LINEAGE_DEMO_PROJECT_NAME}' exist; "
                        f"refusing ambiguous takeover."
                    ),
                )
            if len(existing_projects) == 1:
                return _verify_existing_official_demo_or_raise(
                    session, existing_projects[0], upload_real
                )

            tables = _build_synthetic_tables(SYN_LINEAGE_SEED)

            t0 = datetime(2026, 6, 1, 9, 0, 0)
            project = Project(
                id=str(uuid.uuid4()),
                name=SYN_LINEAGE_DEMO_PROJECT_NAME,
                description=SYN_LINEAGE_DEMO_DESCRIPTION,
                created_at=t0,
                updated_at=t0,
            )
            session.add(project)
            session.flush()

            scripts_by_name: Dict[str, Script] = {}
            for idx, spec in enumerate(_build_script_specs()):
                sc_ts = t0 + timedelta(minutes=idx + 1)
                script_obj = Script(
                    id=str(uuid.uuid4()),
                    project_id=project.id,
                    name=spec["name"],
                    display_name=spec["display_name"],
                    description=spec["description"],
                    language="python",
                    code=spec["code"],
                    keywords=json.dumps(spec["keywords"], ensure_ascii=False),
                    input_requirements=spec["input_requirements"],
                    output_description=spec["output_description"],
                    created_by="user",
                    version=1,
                    created_at=sc_ts,
                    updated_at=sc_ts,
                )
                session.add(script_obj)
                scripts_by_name[spec["name"]] = script_obj
            session.flush()

            dataset_meta_specs: List[Dict[str, Any]] = [
                {
                    "name": "SYN_DM_RAW_V1",
                    "type": DatasetType.RAW,
                    "version_name": "v1.0",
                    "description": (
                        "[SYNTHETIC DEMO] Raw Baseline Demographics Interim Lock v1.0 "
                        "(N=60, SYN-SUBJ-0001..0060)"
                    ),
                    "parent_name": None,
                    "source_name": None,
                    "script_name": None,
                    "offset_minutes": 10,
                },
                {
                    "name": "SYN_DM_RAW_V2",
                    "type": DatasetType.RAW,
                    "version_name": "v2.0",
                    "description": (
                        "[SYNTHETIC DEMO] Raw Baseline Demographics Cleaned Revision v2.0 "
                        "(N=60, VERSION_OF SYN_DM_RAW_V1)"
                    ),
                    "parent_name": "SYN_DM_RAW_V1",
                    "source_name": None,
                    "script_name": None,
                    "offset_minutes": 20,
                },
                {
                    "name": "SYN_LAB_RAW_V1",
                    "type": DatasetType.RAW,
                    "version_name": "v1.0",
                    "description": (
                        "[SYNTHETIC DEMO] Raw Cycle-2 Peak Laboratory Panel v1.0 "
                        "(N=60, SYN-SUBJ-0001..0060)"
                    ),
                    "parent_name": None,
                    "source_name": None,
                    "script_name": None,
                    "offset_minutes": 25,
                },
                {
                    "name": "SYN_FAS_DERIVED",
                    "type": DatasetType.DERIVED,
                    "version_name": "v2.0-fas",
                    "description": (
                        "[SYNTHETIC DEMO] Full Analysis Set Derived Cohort "
                        "(RANDFL=='Y' & PPROTFL!='Y' from SYN_DM_RAW_V2 via syn_build_fas.py)"
                    ),
                    "parent_name": None,
                    "source_name": "SYN_DM_RAW_V2",
                    "script_name": "syn_build_fas",
                    "offset_minutes": 35,
                },
                {
                    "name": "SYN_SAFETY_DERIVED",
                    "type": DatasetType.DERIVED,
                    "version_name": "v2.0-saf",
                    "description": (
                        "[SYNTHETIC DEMO] Dual-Parent Safety & Lab Toxicity Set "
                        "(merged from SYN_DM_RAW_V2 + SYN_LAB_RAW_V1 via syn_build_safety.py)"
                    ),
                    "parent_name": None,
                    "source_name": "SYN_DM_RAW_V2",
                    "script_name": "syn_build_safety",
                    "offset_minutes": 45,
                },
                {
                    "name": "SYN_SUBGRP_DERIVED",
                    "type": DatasetType.DERIVED,
                    "version_name": "v2.0-subgrp",
                    "description": (
                        "[SYNTHETIC DEMO] Multi-Hop Target Subgroup Analysis Set "
                        "(ECOG<=1 stratified from SYN_FAS_DERIVED via syn_build_subgrp.py)"
                    ),
                    "parent_name": None,
                    "source_name": "SYN_FAS_DERIVED",
                    "script_name": "syn_build_subgrp",
                    "offset_minutes": 55,
                },
            ]

            datasets_by_name: Dict[str, Dataset] = {}
            manifest_datasets: Dict[str, Dict[str, Any]] = {}
            derived_dirs: List[Path] = []
            canonical_table_shas = _compute_canonical_table_sha256_map()
            canonical_script_shas = _compute_canonical_script_sha256_map()

            for spec in dataset_meta_specs:
                ds_name = spec["name"]
                ds_id = str(uuid.uuid4())
                folder_path = upload_real / ds_id
                folder_path.mkdir(parents=True, exist_ok=False)
                created_dirs.append(folder_path)
                if spec["type"] == DatasetType.DERIVED:
                    derived_dirs.append(folder_path)

                csv_filename = f"{ds_name}.csv"
                csv_path = folder_path / csv_filename
                df = tables[ds_name]
                csv_path.write_bytes(_serialize_canonical_csv_bytes(df))

                row_count, column_count, _, column_info_json = FileParser.parse_file(csv_path)
                file_size = csv_path.stat().st_size
                csv_sha256 = WorkspaceGuard.compute_sha256(csv_path)
                if csv_sha256 != canonical_table_shas[ds_name]:
                    raise RuntimeError(
                        f"Canonical SHA-256 invariant failed while seeding '{ds_name}'"
                    )

                parent_id = (
                    datasets_by_name[spec["parent_name"]].id
                    if spec["parent_name"]
                    else None
                )
                source_id = (
                    datasets_by_name[spec["source_name"]].id
                    if spec["source_name"]
                    else None
                )
                script_id = (
                    scripts_by_name[spec["script_name"]].id
                    if spec["script_name"]
                    else None
                )
                ds_ts = t0 + timedelta(minutes=int(spec["offset_minutes"]))

                dataset_obj = Dataset(
                    id=ds_id,
                    name=ds_name,
                    description=spec["description"],
                    type=spec["type"],
                    project_id=project.id,
                    study_name=SYN_LINEAGE_DEMO_STUDY_ID,
                    version_name=spec["version_name"],
                    crf_version=spec["version_name"] if spec["type"] == DatasetType.RAW else None,
                    parent_dataset_id=parent_id,
                    source_dataset_id=source_id,
                    script_id=script_id,
                    patient_id_column="SUBJID",
                    row_count=row_count,
                    column_count=column_count,
                    folder_path=str(folder_path),
                    file_count=1,
                    total_size=file_size,
                    is_manual=False,
                    is_stale=False,
                    created_at=ds_ts,
                    updated_at=ds_ts,
                )
                session.add(dataset_obj)

                dataset_file = DatasetFile(
                    id=str(uuid.uuid4()),
                    dataset_id=ds_id,
                    file_name=csv_filename,
                    original_name=csv_filename,
                    file_path=str(csv_path),
                    file_type="csv",
                    file_size=file_size,
                    row_count=row_count,
                    column_count=column_count,
                    column_info=column_info_json,
                    parse_status="parsed",
                    created_at=ds_ts,
                )
                session.add(dataset_file)
                session.flush()

                datasets_by_name[ds_name] = dataset_obj
                manifest_datasets[ds_name] = {
                    "id": ds_id,
                    "name": ds_name,
                    "type": spec["type"].value,
                    "csv_filename": csv_filename,
                    "sha256": csv_sha256,
                    "row_count": row_count,
                    "column_count": column_count,
                    "parent_dataset_id": parent_id,
                    "source_dataset_id": source_id,
                    "script_id": script_id,
                }

            for edge_idx, (src_name, dst_name, rel_type, sc_name) in enumerate(EXPECTED_EDGES_BY_NAME):
                session.add(
                    DatasetLineage(
                        id=str(uuid.uuid4()),
                        parent_id=datasets_by_name[src_name].id,
                        child_id=datasets_by_name[dst_name].id,
                        relationship=rel_type,
                        script_id=scripts_by_name[sc_name].id if sc_name else None,
                        created_at=t0 + timedelta(minutes=60 + edge_idx),
                    )
                )
            session.flush()

            focus_ds = datasets_by_name[FOCUS_DATASET_NAME]
            manifest_payload: Dict[str, Any] = {
                "schema_version": LINEAGE_DEMO_MANIFEST_SCHEMA_VERSION,
                "project_id": project.id,
                "project_name": project.name,
                "seed": SYN_LINEAGE_SEED,
                "seeded_at": datetime.now(timezone.utc).isoformat(),
                "focus_dataset_id": focus_ds.id,
                "datasets": manifest_datasets,
                "scripts": {
                    sc_name: {
                        "id": sc.id,
                        "name": sc.name,
                        "display_name": sc.display_name,
                        "code_sha256": canonical_script_shas[sc_name],
                    }
                    for sc_name, sc in scripts_by_name.items()
                },
                "edges": [
                    {
                        "source_name": src_name,
                        "target_name": dst_name,
                        "source_id": datasets_by_name[src_name].id,
                        "target_id": datasets_by_name[dst_name].id,
                        "relationship": rel_type.lower(),
                        "script_id": scripts_by_name[sc_name].id if sc_name else None,
                    }
                    for src_name, dst_name, rel_type, sc_name in EXPECTED_EDGES_BY_NAME
                ],
            }

            for derived_dir in derived_dirs:
                _write_manifest_atomic(derived_dir, manifest_payload)

            # Lock RAW datasets (`0o444` files / `0o555` folders) strictly BEFORE final commit
            guard = WorkspaceGuard(session, workspace_root=upload_real)
            for raw_name in EXPECTED_RAW_DATASETS:
                guard.lock_raw_dataset_files(datasets_by_name[raw_name].id)

            session.commit()
            committed = True

            return {
                "status": "seeded",
                "project_id": project.id,
                "project_name": project.name,
                "description": project.description,
                "dataset_count": len(EXPECTED_DATASET_ORDER),
                "script_count": len(EXPECTED_SCRIPT_ORDER),
                "edge_count": len(EXPECTED_EDGES_BY_NAME),
                "focus_dataset_id": focus_ds.id,
                "focus_dataset_name": focus_ds.name,
                "datasets": _summarize_datasets(datasets_by_name),
            }
    except Exception:
        if not committed:
            session.rollback()
            for dpath in reversed(created_dirs):
                try:
                    WorkspaceGuard.unlock_for_deletion(dpath)
                except OSError:
                    pass
                shutil.rmtree(dpath, ignore_errors=True)
        raise
    finally:
        if owns_session:
            session.close()
