"""
Shared deterministic, idempotent 100% Synthetic (`SYN-*`) Oncology Trial Seeder service.

Used by:
- HTTP endpoint `POST /api/projects/seed-synthetic-demo` (`reset=False` strictly enforced;
  any `reset` query/body input is rejected with HTTP 422 at the router boundary)
- CLI tool `python -m scripts.seed_syn_trial_data` (`--reset` supported for local/dev CLI only)

Security & Reliability Guarantees:
- Database-backed unforgeable marker `Project.synthetic_seed_key == "SYN-ONCO-2026-v1"` (`UNIQUE`):
  never hijacks, relabels, or locks a user-created non-synthetic project that happens to share
  the display name `"SYN-ONCO-2026"` (raises `SyntheticSeedConflictError` -> HTTP 409).
- Complete asset & POSIX `0o444`/`0o555` verification before returning `status="already_seeded"`:
  all 4 expected `RAW` datasets, 1 expected `DERIVED` dataset (`SYN_ADSL_FAS_v2`), and 3 `syn_*`
  scripts must exist in SQLite and on disk. Mid-seed failures atomically clean up partial artifacts
  so subsequent calls self-heal cleanly instead of returning a half-baked `already_seeded`.
- Cross-process (`fcntl.flock` in OS temp dir, never polluting `UPLOAD_DIR`) + in-process
  (`threading.RLock`) serialization plus `IntegrityError` / SQLite busy retry-reread.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time
from typing import Any, Dict, Iterator, List, Optional, Tuple
import uuid

import numpy as np
import pandas as pd
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

import app.config as app_config
from app.database import SessionLocal, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project
from app.models.script import Script
from app.services.file_parser import FileParser
from app.services.script_executor import ScriptExecutor

SYN_STUDY_ID = "SYN-ONCO-2026"
SYN_SEED_KEY = "SYN-ONCO-2026-v1"
SYN_DEMO_BADGE = "[SYNTHETIC DEMO]"
SYN_PROJECT_DESCRIPTION = (
    "[SYNTHETIC DEMO] [100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] "
    "Synthetic NSCLC Cohort Demo (SYN-SUBJ-0001..SYN-SUBJ-0120)"
)
SYN_SEED = 20261204

EXPECTED_RAW_DATASETS: Tuple[str, ...] = (
    "SYN_ADSL_v1",
    "SYN_ADSL_v2",
    "SYN_ADAE_v1",
    "SYN_ADLB_v1",
)
EXPECTED_DERIVED_DATASETS: Tuple[str, ...] = ("SYN_ADSL_FAS_v2",)
EXPECTED_SCRIPTS: Tuple[str, ...] = (
    "syn_fas_population_filter",
    "syn_elderly_arm_summary",
    "syn_grade3_ae_listing",
)

_SEED_LOCK = threading.RLock()


class SyntheticSeedConflictError(RuntimeError):
    """Raised when a non-synthetic user project or user asset collides with synthetic demo identity."""

    code = "SYNTHETIC_PROJECT_NAME_CONFLICT"

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


@contextmanager
def _cross_process_seed_lock(upload_dir: Path, session: Session) -> Iterator[None]:
    """
    Acquire an exclusive cross-process POSIX file lock in the OS temp directory
    (never creating lockfiles inside `UPLOAD_DIR` / `backend/uploads`).
    """
    bind = session.get_bind()
    db_ident = str(getattr(bind, "url", "")) if bind is not None else ""
    digest = hashlib.sha256(
        f"{upload_dir.resolve()}::{db_ident}".encode("utf-8")
    ).hexdigest()[:20]
    lock_path = Path(tempfile.gettempdir()) / f"icde-syn-seed-{digest}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _build_adsl_dataframe(rng: np.random.Generator, n_subjects: int) -> pd.DataFrame:
    """Deterministically generate synthetic NSCLC subject-level dataset (`SYN-SUBJ-0001`..`N`)."""
    subjids = [f"SYN-SUBJ-{i:04d}" for i in range(1, n_subjects + 1)]
    sites = rng.choice(
        ["SYN-SITE-01", "SYN-SITE-02", "SYN-SITE-03", "SYN-SITE-04", "SYN-SITE-05"],
        size=n_subjects,
        p=[0.25, 0.22, 0.20, 0.18, 0.15],
    )
    ages = np.clip(rng.normal(63.0, 9.5, size=n_subjects).round().astype(int), 34, 84)
    sexes = rng.choice(["M", "F"], size=n_subjects, p=[0.56, 0.44])
    ecog = rng.choice([0, 1, 2], size=n_subjects, p=[0.38, 0.52, 0.10])
    stages = rng.choice(
        ["IIIB", "IVA", "IVB"],
        size=n_subjects,
        p=[0.22, 0.43, 0.35],
    )
    arms = rng.choice(
        ["SYN-ARM-EXP", "SYN-ARM-CTRL"],
        size=n_subjects,
        p=[0.50, 0.50],
    )
    randfl = rng.choice(["Y", "N"], size=n_subjects, p=[0.94, 0.06])
    saffl = np.where(randfl == "Y", rng.choice(["Y", "N"], size=n_subjects, p=[0.97, 0.03]), "N")
    ittfl = randfl.copy()
    pprotfl = np.where(randfl == "Y", rng.choice(["N", "Y"], size=n_subjects, p=[0.90, 0.10]), "N")

    heights_cm = np.round(rng.normal(167.5, 8.5, size=n_subjects), 1)
    weights_kg = np.round(np.clip(rng.normal(66.0, 11.5, size=n_subjects), 42.0, 110.0), 1)
    bmis = np.round(weights_kg / ((heights_cm / 100.0) ** 2), 1)

    anchor = date(2026, 1, 15)
    rand_offsets = rng.integers(0, 150, size=n_subjects)
    randdt = [
        (anchor + timedelta(days=int(offset))).isoformat() if r == "Y" else ""
        for offset, r in zip(rand_offsets, randfl)
    ]

    return pd.DataFrame(
        {
            "STUDYID": [SYN_STUDY_ID] * n_subjects,
            "SUBJID": subjids,
            "SITEID": sites,
            "AGE": ages,
            "SEX": sexes,
            "ECOG": ecog,
            "STAGE": stages,
            "ARM": arms,
            "RANDFL": randfl,
            "ITTFL": ittfl,
            "SAFFL": saffl,
            "PPROTFL": pprotfl,
            "RANDDT": randdt,
            "HEIGHTBL": heights_cm,
            "WEIGHTBL": weights_kg,
            "BMIBL": bmis,
        }
    )


def _build_adae_dataframe(rng: np.random.Generator, adsl_v2_df: pd.DataFrame) -> pd.DataFrame:
    """Deterministically generate synthetic adverse event records linked to `SYN-SUBJ-*`."""
    ae_catalog = [
        ("Fatigue", "GENERAL DISORDERS"),
        ("Nausea", "GASTROINTESTINAL DISORDERS"),
        ("Rash maculo-papular", "SKIN AND SUBCUTANEOUS TISSUE DISORDERS"),
        ("Alanine aminotransferase increased", "INVESTIGATIONS"),
        ("Neutropenia", "BLOOD AND LYMPHATIC SYSTEM DISORDERS"),
        ("Diarrhea", "GASTROINTESTINAL DISORDERS"),
        ("Decreased appetite", "METABOLISM AND NUTRITION DISORDERS"),
        ("Pneumonitis", "RESPIRATORY, THORACIC AND MEDIASTINAL DISORDERS"),
    ]
    grade_to_sev = {1: "MILD", 2: "MODERATE", 3: "SEVERE", 4: "LIFE-THREATENING"}
    records: List[Dict[str, Any]] = []

    safety_df = adsl_v2_df[adsl_v2_df["SAFFL"] == "Y"]
    aeseq = 1
    for _, subj in safety_df.iterrows():
        n_events = int(min(rng.poisson(1.8), 4))
        for _ in range(n_events):
            term_idx = int(rng.integers(0, len(ae_catalog)))
            aeterm, aesoc = ae_catalog[term_idx]
            tox_grade = int(rng.choice([1, 2, 3, 4], p=[0.48, 0.32, 0.16, 0.04]))
            aeser = "Y" if tox_grade >= 4 or (tox_grade == 3 and float(rng.random()) < 0.35) else "N"
            aerel = str(rng.choice(["RELATED", "NOT RELATED"], p=[0.62, 0.38]))
            start_day = int(rng.integers(2, 85))
            dur_days = int(rng.integers(3, 28))

            records.append(
                {
                    "STUDYID": SYN_STUDY_ID,
                    "SUBJID": subj["SUBJID"],
                    "AESEQ": aeseq,
                    "ARM": subj["ARM"],
                    "AETERM": aeterm,
                    "AESOC": aesoc,
                    "AETOXGR": tox_grade,
                    "AESEV": grade_to_sev[tox_grade],
                    "AESER": aeser,
                    "AEREL": aerel,
                    "AESTDY": start_day,
                    "AEENDY": start_day + dur_days,
                }
            )
            aeseq += 1

    return pd.DataFrame(records)


def _build_adlb_dataframe(rng: np.random.Generator, adsl_v2_df: pd.DataFrame) -> pd.DataFrame:
    """Deterministically generate synthetic laboratory panel linked to `SYN-SUBJ-*`."""
    visits = [("BASELINE", 1), ("CYCLE 2 DAY 1", 2), ("CYCLE 4 DAY 1", 3)]
    tests = [
        ("ALT", "Alanine Aminotransferase", "U/L", 24.0, 8.0, 7.0, 45.0),
        ("AST", "Aspartate Aminotransferase", "U/L", 22.0, 7.0, 8.0, 40.0),
        ("ANC", "Absolute Neutrophil Count", "10^9/L", 4.1, 1.1, 1.5, 7.5),
        ("CREAT", "Creatinine", "mg/dL", 0.92, 0.18, 0.55, 1.25),
    ]
    records: List[Dict[str, Any]] = []

    for _, subj in adsl_v2_df.iterrows():
        for visit_name, visit_num in visits:
            for testcd, testname, unit, mean, std, low, high in tests:
                raw_val = float(rng.normal(mean, std))
                val = round(max(0.2, raw_val), 2)
                if val < low:
                    nrind = "LOW"
                elif val > high:
                    nrind = "HIGH"
                else:
                    nrind = "NORMAL"

                records.append(
                    {
                        "STUDYID": SYN_STUDY_ID,
                        "SUBJID": subj["SUBJID"],
                        "ARM": subj["ARM"],
                        "VISIT": visit_name,
                        "VISITNUM": visit_num,
                        "LBTESTCD": testcd,
                        "LBTEST": testname,
                        "LBSTRESN": val,
                        "LBSTRESU": unit,
                        "LBSTNRLO": low,
                        "LBSTNRHI": high,
                        "LBNRIND": nrind,
                    }
                )

    return pd.DataFrame(records)


def _cleanup_registered_folders(folders: List[Path], upload_dir: Path) -> None:
    """
    Unlock and deterministically delete every transient folder registered during a failed
    seed/repair attempt, verifying removal instead of swallowing errors silently.
    """
    resolved_upload_root = upload_dir.resolve()
    for folder in reversed(folders):
        resolved_folder = folder.resolve()
        if resolved_folder == resolved_upload_root:
            continue
        WorkspaceGuard.unlock_for_deletion(folder)
        if folder.exists() or folder.is_symlink():
            if folder.is_symlink() or folder.is_file():
                folder.unlink()
            else:
                shutil.rmtree(folder)
        if folder.exists() or folder.is_symlink():
            raise RuntimeError(f"Failed to clean up transient seed directory: {folder}")


def _create_raw_csv_dataset(
    db: Session,
    *,
    upload_dir: Path,
    project_id: str,
    name: str,
    description: str,
    version_name: str,
    df: pd.DataFrame,
    created_folders: List[Path],
    parent_dataset_id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Dataset:
    dataset_id = str(uuid.uuid4())
    folder_path = upload_dir / dataset_id
    # Register BEFORE creating directory on disk so any parse/IO/DB failure cleans up 100%
    created_folders.append(folder_path)
    folder_path.mkdir(parents=True, exist_ok=True)

    csv_filename = f"{name}.csv"
    csv_path = folder_path / csv_filename
    df.to_csv(csv_path, index=False)

    row_count, column_count, _, column_info_json = FileParser.parse_file(csv_path)
    file_size = csv_path.stat().st_size
    ts = created_at or datetime.utcnow()

    dataset = Dataset(
        id=dataset_id,
        name=name,
        description=description,
        type=DatasetType.RAW,
        project_id=project_id,
        study_name=SYN_STUDY_ID,
        version_name=version_name,
        crf_version=version_name,
        parent_dataset_id=parent_dataset_id,
        patient_id_column="SUBJID",
        row_count=row_count,
        column_count=column_count,
        folder_path=str(folder_path),
        file_count=1,
        total_size=file_size,
        created_at=ts,
        updated_at=ts,
    )
    db.add(dataset)

    dataset_file = DatasetFile(
        id=str(uuid.uuid4()),
        dataset_id=dataset_id,
        file_name=csv_filename,
        original_name=csv_filename,
        file_path=str(csv_path),
        file_type="csv",
        file_size=file_size,
        row_count=row_count,
        column_count=column_count,
        column_info=column_info_json,
        parse_status="parsed",
        created_at=ts,
    )
    db.add(dataset_file)

    if parent_dataset_id:
        db.add(
            DatasetLineage(
                id=str(uuid.uuid4()),
                parent_id=parent_dataset_id,
                child_id=dataset_id,
                relationship="VERSION_OF",
            )
        )

    db.flush()
    return dataset


def _get_syn_script_specs() -> List[Dict[str, Any]]:
    return [
        {
            "name": "syn_fas_population_filter",
            "display_name": "Synthetic FAS Population Filter",
            "description": (
                "Derive Full Analysis Set (FAS) from synthetic ADSL by including randomized "
                "subjects (RANDFL == 'Y') without major protocol deviations (PPROTFL != 'Y')."
            ),
            "keywords": ["SYN", "FAS", "population", "ADSL", "RANDFL", "PPROTFL"],
            "input_requirements": "Synthetic ADSL dataset containing SUBJID, RANDFL, and PPROTFL columns.",
            "output_description": "Filtered subject-level FAS DataFrame preserving SYN-SUBJ-* identifiers.",
            "code": '''import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    """Filter synthetic ADSL to Full Analysis Set (RANDFL == 'Y' and PPROTFL != 'Y')."""
    fas = df[(df["RANDFL"] == "Y") & (df["PPROTFL"] != "Y")].copy()
    return fas.reset_index(drop=True)
''',
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "df": {
                        "type": "DataFrame",
                        "description": "Synthetic subject-level ADSL dataset (`SYN_ADSL_v1` or `SYN_ADSL_v2`).",
                    }
                },
                "required": ["df"],
            },
            "returns_schema": {
                "type": "DataFrame",
                "description": "Subset of subjects qualifying for the Full Analysis Set (FAS).",
            },
            "functions": [
                {
                    "name": "transform",
                    "description": "Filter randomized subjects without major protocol deviations.",
                    "is_main": True,
                }
            ],
            "use_cases": [
                "Derive Full Analysis Set (FAS) cohort from SYN_ADSL_v2",
                "Compare FAS subject counts across v1.0 and v2.0 synthetic snapshots",
            ],
            "example_calls": [
                {
                    "input": "transform(syn_adsl_v2_df)",
                    "output": "DataFrame of FAS-eligible SYN-SUBJ-* subjects",
                }
            ],
        },
        {
            "name": "syn_elderly_arm_summary",
            "display_name": "Synthetic Elderly (>=65y) Arm Summary",
            "description": (
                "Summarize elderly cohort (AGE >= 65) counts, proportions, mean age, and mean BMI "
                "by treatment arm on synthetic ADSL."
            ),
            "keywords": ["SYN", "elderly", "age", "subgroup", "ARM", "ADSL"],
            "input_requirements": "Synthetic ADSL dataset with STUDYID, SUBJID, AGE, ARM, and BMIBL columns.",
            "output_description": "Arm-level summary table for elderly (>=65 years) synthetic subjects.",
            "code": '''import numpy as np
import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    """Summarize elderly (AGE >= 65) synthetic cohort metrics by treatment arm."""
    rows = []
    study_id = str(df["STUDYID"].iloc[0]) if "STUDYID" in df.columns and len(df) > 0 else "SYN-ONCO-2026"
    for arm in sorted(df["ARM"].dropna().unique()):
        arm_df = df[df["ARM"] == arm]
        elderly_df = arm_df[arm_df["AGE"] >= 65]
        total_n = int(len(arm_df))
        elderly_n = int(len(elderly_df))
        pct = round((elderly_n / total_n) * 100.0, 1) if total_n > 0 else 0.0
        mean_age = round(float(elderly_df["AGE"].mean()), 1) if elderly_n > 0 else np.nan
        mean_bmi = (
            round(float(elderly_df["BMIBL"].mean()), 1)
            if elderly_n > 0 and "BMIBL" in elderly_df.columns
            else np.nan
        )
        rows.append(
            {
                "STUDYID": study_id,
                "ARM": arm,
                "TOTAL_N": total_n,
                "ELDERLY_65PLUS_N": elderly_n,
                "ELDERLY_PCT": pct,
                "ELDERLY_MEAN_AGE": mean_age,
                "ELDERLY_MEAN_BMIBL": mean_bmi,
            }
        )
    return pd.DataFrame(rows)
''',
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "df": {
                        "type": "DataFrame",
                        "description": "Synthetic subject-level ADSL dataset containing AGE, ARM, and BMIBL.",
                    }
                },
                "required": ["df"],
            },
            "returns_schema": {
                "type": "DataFrame",
                "description": "Treatment-arm summary table of elderly (>=65 years) synthetic subjects.",
            },
            "functions": [
                {
                    "name": "transform",
                    "description": "Aggregate elderly subgroup counts and baseline means per arm.",
                    "is_main": True,
                }
            ],
            "use_cases": [
                "Generate geriatric subgroup baseline summary across SYN-ARM-EXP and SYN-ARM-CTRL",
                "Inspect age >= 65 representation in synthetic NSCLC trial arms",
            ],
            "example_calls": [
                {
                    "input": "transform(syn_adsl_v2_df)",
                    "output": "2-row summary DataFrame by treatment arm",
                }
            ],
        },
        {
            "name": "syn_grade3_ae_listing",
            "display_name": "Synthetic Grade >=3 TEAE Listing",
            "description": (
                "Extract CTCAE Grade >= 3 adverse events from synthetic ADAE (`SYN_ADAE_v1`), "
                "sorted by toxicity grade descending and subject ID."
            ),
            "keywords": ["SYN", "ADAE", "Grade 3", "CTCAE", "safety", "listing"],
            "input_requirements": "Synthetic ADAE dataset containing SUBJID, AETERM, AESOC, AETOXGR, AESER, and ARM.",
            "output_description": "Subject-level listing of Grade >= 3 synthetic adverse events.",
            "code": '''import pandas as pd


def transform(df: pd.DataFrame) -> pd.DataFrame:
    """Filter synthetic ADAE to Grade >= 3 events sorted by severity and SUBJID."""
    high_grade = df[df["AETOXGR"] >= 3].copy()
    sort_cols = [c for c in ["AETOXGR", "SUBJID", "AESEQ"] if c in high_grade.columns]
    if sort_cols:
        ascending = [False if c == "AETOXGR" else True for c in sort_cols]
        high_grade = high_grade.sort_values(by=sort_cols, ascending=ascending)
    return high_grade.reset_index(drop=True)
''',
            "parameters_schema": {
                "type": "object",
                "properties": {
                    "df": {
                        "type": "DataFrame",
                        "description": "Synthetic adverse event dataset (`SYN_ADAE_v1`) with AETOXGR column.",
                    }
                },
                "required": ["df"],
            },
            "returns_schema": {
                "type": "DataFrame",
                "description": "Filtered listing of Grade >= 3 synthetic adverse event records.",
            },
            "functions": [
                {
                    "name": "transform",
                    "description": "Filter Grade >= 3 adverse events for safety review.",
                    "is_main": True,
                }
            ],
            "use_cases": [
                "Generate severe/life-threatening (Grade >= 3) synthetic AE safety listing",
                "Audit serious vs Grade >= 3 events in SYN_ADAE_v1",
            ],
            "example_calls": [
                {
                    "input": "transform(syn_adae_v1_df)",
                    "output": "DataFrame of Grade 3-4 synthetic AE records",
                }
            ],
        },
    ]


def _upsert_syn_scripts(
    db: Session,
    project_id: Optional[str] = None,
    *,
    manifest_script_ids: Optional[Dict[str, str]] = None,
) -> Dict[str, Script]:
    """
    Upsert official `syn_*` scripts.

    When `manifest_script_ids` is provided (always true for project seeding and repair),
    looks up existing scripts strictly by their manifest-bound `Script.id` so user-created
    scripts are never claimed or overwritten by name.
    """
    script_specs = _get_syn_script_specs()
    persisted: Dict[str, Script] = {}
    for spec in script_specs:
        spec_name = spec["name"]
        if manifest_script_ids is not None:
            target_id = manifest_script_ids[spec_name]
            q = db.query(Script).filter(Script.id == target_id)
            if project_id is not None:
                q = q.filter(Script.project_id == project_id)
            else:
                q = q.filter(Script.project_id.is_(None))
            existing = q.first()
        else:
            target_id = str(uuid.uuid4())
            q = db.query(Script).filter(Script.name == spec_name)
            if project_id is not None:
                q = q.filter(Script.project_id == project_id)
            else:
                q = q.filter(Script.project_id.is_(None))
            existing = q.first()

        if existing is not None:
            existing.name = spec_name
            existing.display_name = spec["display_name"]
            existing.description = spec["description"]
            existing.code = spec["code"]
            existing.keywords = json.dumps(spec["keywords"], ensure_ascii=False)
            existing.input_requirements = spec["input_requirements"]
            existing.output_description = spec["output_description"]
            existing.parameters_schema = json.dumps(spec["parameters_schema"], ensure_ascii=False)
            existing.returns_schema = json.dumps(spec["returns_schema"], ensure_ascii=False)
            existing.functions = json.dumps(spec["functions"], ensure_ascii=False)
            existing.use_cases = json.dumps(spec["use_cases"], ensure_ascii=False)
            existing.example_calls = json.dumps(spec["example_calls"], ensure_ascii=False)
            script_obj = existing
        else:
            script_obj = Script(
                id=target_id,
                project_id=project_id,
                name=spec_name,
                display_name=spec["display_name"],
                description=spec["description"],
                language="python",
                code=spec["code"],
                keywords=json.dumps(spec["keywords"], ensure_ascii=False),
                input_requirements=spec["input_requirements"],
                output_description=spec["output_description"],
                parameters_schema=json.dumps(spec["parameters_schema"], ensure_ascii=False),
                returns_schema=json.dumps(spec["returns_schema"], ensure_ascii=False),
                functions=json.dumps(spec["functions"], ensure_ascii=False),
                use_cases=json.dumps(spec["use_cases"], ensure_ascii=False),
                example_calls=json.dumps(spec["example_calls"], ensure_ascii=False),
                created_by="user",
                version=1,
            )
            db.add(script_obj)
        db.flush()
        persisted[spec_name] = script_obj

    return persisted


def _purge_existing_syn_project(db: Session, project: Project, upload_dir: Path) -> None:
    """
    Safely unlock read-only RAW files and purge a seeder-owned (`SYN_SEED_KEY`) project.
    Strictly reserved for explicit CLI `reset=True` — NEVER called during HTTP `reset=False`.
    """
    if project.synthetic_seed_key != SYN_SEED_KEY:
        raise SyntheticSeedConflictError(
            f"{SyntheticSeedConflictError.code}: Refusing to purge non-synthetic project '{project.name}'"
        )

    datasets = db.query(Dataset).filter(Dataset.project_id == project.id).all()
    dataset_ids = [ds.id for ds in datasets]
    folders_to_clean: List[Path] = [
        Path(ds.folder_path) for ds in datasets if ds.folder_path
    ]

    if dataset_ids:
        db.query(DatasetVariable).filter(
            DatasetVariable.dataset_id.in_(dataset_ids)
        ).delete(synchronize_session=False)
        db.query(DatasetLineage).filter(
            or_(
                DatasetLineage.parent_id.in_(dataset_ids),
                DatasetLineage.child_id.in_(dataset_ids),
            )
        ).delete(synchronize_session=False)

    db.delete(project)
    db.commit()
    _cleanup_registered_folders(folders_to_clean, upload_dir)


def _resolve_or_bootstrap_seed_manifest(
    session: Session,
    project: Project,
) -> Dict[str, Any]:
    """
    Parse `project.synthetic_seed_manifest` into canonical ID mappings, or safely bootstrap
    one ONLY for a legacy pre-manifest `SYN_SEED_KEY` project that has zero duplicate or
    non-official rows colliding with reserved official names.

    Raises `SyntheticSeedConflictError(code="SYNTHETIC_ASSET_CONFLICT")` on malformed manifest
    or any unverified collision so user assets are never deleted, overwritten, or locked.
    """
    raw_manifest_str = (project.synthetic_seed_manifest or "").strip()
    if raw_manifest_str:
        try:
            parsed = json.loads(raw_manifest_str)
        except json.JSONDecodeError as exc:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Corrupted synthetic_seed_manifest on project '{project.id}'",
                code="SYNTHETIC_ASSET_CONFLICT",
            ) from exc

        if not isinstance(parsed, dict):
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Invalid synthetic_seed_manifest object on project '{project.id}'",
                code="SYNTHETIC_ASSET_CONFLICT",
            )

        raw_map = parsed.get("raw")
        script_map = parsed.get("scripts")
        derived_map = parsed.get("derived")
        sha_map = parsed.get("sha256") if isinstance(parsed.get("sha256"), dict) else {}

        if (
            not isinstance(raw_map, dict)
            or not isinstance(script_map, dict)
            or not isinstance(derived_map, dict)
        ):
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Incomplete synthetic_seed_manifest sections on project '{project.id}'",
                code="SYNTHETIC_ASSET_CONFLICT",
            )

        clean_raw: Dict[str, str] = {}
        for name in EXPECTED_RAW_DATASETS:
            val = raw_map.get(name)
            if not isinstance(val, str) or not val.strip():
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Missing RAW manifest ID for '{name}'",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            clean_raw[name] = val.strip()

        clean_derived: Dict[str, str] = {}
        for name in EXPECTED_DERIVED_DATASETS:
            val = derived_map.get(name)
            if not isinstance(val, str) or not val.strip():
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Missing DERIVED manifest ID for '{name}'",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            clean_derived[name] = val.strip()

        clean_scripts: Dict[str, str] = {}
        for name in EXPECTED_SCRIPTS:
            val = script_map.get(name)
            if not isinstance(val, str) or not val.strip():
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Missing script manifest ID for '{name}'",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            clean_scripts[name] = val.strip()

        all_ds_ids = list(clean_raw.values()) + list(clean_derived.values())
        if len(set(all_ds_ids)) != len(all_ds_ids) or len(set(clean_scripts.values())) != len(
            clean_scripts
        ):
            raise SyntheticSeedConflictError(
                "SYNTHETIC_ASSET_CONFLICT: Duplicate IDs detected in synthetic_seed_manifest",
                code="SYNTHETIC_ASSET_CONFLICT",
            )

        clean_sha = {
            str(k): str(v)
            for k, v in sha_map.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()
        }
        return {
            "version": 1,
            "raw": clean_raw,
            "scripts": clean_scripts,
            "derived": clean_derived,
            "sha256": clean_sha,
        }

    # Legacy pre-manifest synthetic project: bootstrap ONLY if every matching row satisfies
    # strict official provenance with zero ambiguity; otherwise fail closed with 409.
    project_datasets = (
        session.query(Dataset).filter(Dataset.project_id == project.id).all()
    )
    project_scripts = (
        session.query(Script).filter(Script.project_id == project.id).all()
    )
    spec_map = {s["name"]: s for s in _get_syn_script_specs()}

    boot_raw: Dict[str, str] = {}
    for raw_name in EXPECTED_RAW_DATASETS:
        matches = [d for d in project_datasets if d.name == raw_name]
        if len(matches) > 1:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Multiple datasets named '{raw_name}' exist without manifest",
                code="SYNTHETIC_ASSET_CONFLICT",
            )
        if len(matches) == 1:
            cand = matches[0]
            if (
                cand.type != DatasetType.RAW
                or cand.study_name != SYN_STUDY_ID
                or SYN_DEMO_BADGE not in (cand.description or "")
            ):
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Unverified dataset '{raw_name}' (id={cand.id}) "
                    f"occupies reserved official synthetic dataset name",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            boot_raw[raw_name] = cand.id
        else:
            boot_raw[raw_name] = str(uuid.uuid4())

    boot_derived: Dict[str, str] = {}
    for derived_name in EXPECTED_DERIVED_DATASETS:
        matches = [d for d in project_datasets if d.name == derived_name]
        if len(matches) > 1:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Multiple datasets named '{derived_name}' exist without manifest",
                code="SYNTHETIC_ASSET_CONFLICT",
            )
        if len(matches) == 1:
            cand = matches[0]
            if (
                cand.type != DatasetType.DERIVED
                or cand.study_name != SYN_STUDY_ID
                or "SYN_ADSL_v2" not in (cand.description or "")
            ):
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Unverified dataset '{derived_name}' (id={cand.id}) "
                    f"occupies reserved official derived dataset name",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            boot_derived[derived_name] = cand.id
        else:
            boot_derived[derived_name] = str(uuid.uuid4())

    boot_scripts: Dict[str, str] = {}
    for sc_name in EXPECTED_SCRIPTS:
        matches = [s for s in project_scripts if s.name == sc_name]
        if len(matches) > 1:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: Multiple scripts named '{sc_name}' exist without manifest",
                code="SYNTHETIC_ASSET_CONFLICT",
            )
        if len(matches) == 1:
            cand = matches[0]
            if (
                cand.display_name != spec_map[sc_name]["display_name"]
                or "SYNTHETIC" not in (cand.description or "").upper()
            ):
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_ASSET_CONFLICT: Unverified script '{sc_name}' (id={cand.id}) "
                    f"occupies reserved official script name",
                    code="SYNTHETIC_ASSET_CONFLICT",
                )
            boot_scripts[sc_name] = cand.id
        else:
            boot_scripts[sc_name] = str(uuid.uuid4())

    return {
        "version": 1,
        "raw": boot_raw,
        "scripts": boot_scripts,
        "derived": boot_derived,
        "sha256": {},
    }


def _assert_no_unregistered_official_asset_collisions(
    session: Session,
    project_id: str,
    manifest: Dict[str, Any],
) -> None:
    """
    Fail closed (`SyntheticSeedConflictError`, HTTP 409) if any user-created dataset or script
    (i.e. ID not registered in `manifest`) uses a reserved official `SYN_*` / `syn_*` name.
    """
    manifest_ds_ids = set(manifest["raw"].values()) | set(manifest["derived"].values())
    reserved_ds_names = set(EXPECTED_RAW_DATASETS) | set(EXPECTED_DERIVED_DATASETS)

    for ds in session.query(Dataset).filter(Dataset.project_id == project_id).all():
        if ds.id not in manifest_ds_ids and ds.name in reserved_ds_names:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: User dataset '{ds.name}' (id={ds.id}) occupies a "
                f"reserved official synthetic dataset name in project '{project_id}'. "
                f"Refusing to delete, overwrite, or lock user dataset.",
                code="SYNTHETIC_ASSET_CONFLICT",
            )

    manifest_script_ids = set(manifest["scripts"].values())
    reserved_script_names = set(EXPECTED_SCRIPTS)

    for sc in session.query(Script).filter(Script.project_id == project_id).all():
        if sc.id not in manifest_script_ids and sc.name in reserved_script_names:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_ASSET_CONFLICT: User script '{sc.name}' (id={sc.id}) occupies a "
                f"reserved official synthetic script name in project '{project_id}'. "
                f"Refusing to overwrite user script.",
                code="SYNTHETIC_ASSET_CONFLICT",
            )


def _is_official_dataset_intact(
    ds: Optional[Dataset],
    expected_type: DatasetType,
    *,
    expected_name: Optional[str] = None,
    expected_folder: Optional[Path] = None,
    expected_sha256: Optional[str] = None,
) -> bool:
    """
    Return True iff `ds` exists with expected name/type/folder, has a non-empty non-symlink
    on-disk CSV inside its folder, and matches `expected_sha256` when provided.
    """
    if ds is None or ds.type != expected_type or len(ds.files) != 1 or not ds.folder_path:
        return False
    if expected_name is not None and ds.name != expected_name:
        return False

    folder = Path(ds.folder_path)
    csv_file = Path(ds.files[0].file_path)
    if folder.is_symlink() or csv_file.is_symlink():
        return False
    if not folder.is_dir() or not csv_file.is_file() or csv_file.stat().st_size == 0:
        return False

    try:
        resolved_folder = folder.resolve(strict=True)
        resolved_csv = csv_file.resolve(strict=True)
    except OSError:
        return False

    if expected_folder is not None and resolved_folder != expected_folder.resolve(strict=False):
        return False
    if resolved_csv.parent != resolved_folder:
        return False

    if expected_sha256 is not None:
        try:
            if WorkspaceGuard.compute_sha256(resolved_csv) != expected_sha256:
                return False
        except OSError:
            return False

    return True


def _seed_or_repair_syn_project_atomic(
    session: Session,
    *,
    upload_dir: Path,
    existing_project: Optional[Project] = None,
) -> Dict[str, Any]:
    """
    Stage-first, ID-preserving, single-commit atomic seeding and in-place repair.

    1. Resolves manifest IDs and fails closed (`HTTP 409`) on any unregistered user name collision.
    2. Stages & parses all new/repaired RAW CSVs and executes `SYN_ADSL_FAS_v2` derivation inside
       an isolated OS temp staging directory (`commit=False`), touching zero files in `upload_dir`
       and performing zero intermediate `db.commit()` calls during computation.
    3. Preserves existing official `Dataset.id` and `DatasetFile.id` rows in place so user derived
       datasets' `source_dataset_id` and `DatasetLineage` edges never break.
    4. Atomically swaps staged directories into `upload_dir` (keeping backups until commit),
       executes a single final `session.commit()`, and applies `0o444`/`0o555` locks to the 4
       manifest RAW datasets. Rolls back DB and restores disk backups on any failure.
    """
    if existing_project is not None and existing_project.synthetic_seed_key != SYN_SEED_KEY:
        raise SyntheticSeedConflictError(
            f"{SyntheticSeedConflictError.code}: Refusing to repair non-synthetic project '{existing_project.name}'"
        )

    staging_root = Path(tempfile.mkdtemp(prefix="icde-syn-stage-"))
    swapped_targets: List[Tuple[Path, Optional[Path]]] = []
    pre_existing_intact_raw_ids: List[str] = []

    try:
        if existing_project is None:
            project = Project(
                id=str(uuid.uuid4()),
                name=SYN_STUDY_ID,
                description=SYN_PROJECT_DESCRIPTION,
                synthetic_seed_key=SYN_SEED_KEY,
            )
            session.add(project)
            manifest: Dict[str, Any] = {
                "version": 1,
                "raw": {name: str(uuid.uuid4()) for name in EXPECTED_RAW_DATASETS},
                "scripts": {name: str(uuid.uuid4()) for name in EXPECTED_SCRIPTS},
                "derived": {name: str(uuid.uuid4()) for name in EXPECTED_DERIVED_DATASETS},
                "sha256": {},
            }
        else:
            project = existing_project
            manifest = _resolve_or_bootstrap_seed_manifest(session, project)
            _assert_no_unregistered_official_asset_collisions(session, project.id, manifest)
            if SYN_DEMO_BADGE not in (project.description or ""):
                project.description = SYN_PROJECT_DESCRIPTION

        session.flush()

        rng = np.random.default_rng(SYN_SEED)
        adsl_v2_df = _build_adsl_dataframe(rng, n_subjects=120)
        adsl_v1_df = adsl_v2_df.iloc[:100].copy().reset_index(drop=True)
        adae_v1_df = _build_adae_dataframe(rng, adsl_v2_df)
        adlb_v1_df = _build_adlb_dataframe(rng, adsl_v2_df)

        t_v1 = datetime(2026, 5, 1, 9, 0, 0)
        t_v2 = datetime(2026, 6, 15, 9, 0, 0)

        raw_specs = [
            (
                "SYN_ADSL_v1",
                "[SYNTHETIC DEMO] Subject-Level Analysis Dataset Interim Snapshot v1.0 (N=100)",
                "v1.0",
                adsl_v1_df,
                None,
                t_v1,
            ),
            (
                "SYN_ADSL_v2",
                "[SYNTHETIC DEMO] Subject-Level Analysis Dataset Full Snapshot v2.0 (N=120)",
                "v2.0",
                adsl_v2_df,
                "SYN_ADSL_v1",
                t_v2,
            ),
            (
                "SYN_ADAE_v1",
                "[SYNTHETIC DEMO] Adverse Events Analysis Dataset v1.0 linked to SYN-SUBJ-*",
                "v1.0",
                adae_v1_df,
                None,
                t_v2,
            ),
            (
                "SYN_ADLB_v1",
                "[SYNTHETIC DEMO] Laboratory Analysis Dataset v1.0 linked to SYN-SUBJ-*",
                "v1.0",
                adlb_v1_df,
                None,
                t_v2,
            ),
        ]

        staged_swap_ids: List[str] = []
        official_raw_by_name: Dict[str, Dataset] = {}

        for name, desc, ver, df, parent_name, ts in raw_specs:
            ds_id = manifest["raw"][name]
            parent_id = manifest["raw"][parent_name] if parent_name else None
            target_folder = upload_dir / ds_id
            target_csv = target_folder / f"{name}.csv"

            existing_ds = (
                session.query(Dataset)
                .filter(Dataset.id == ds_id, Dataset.project_id == project.id)
                .first()
                if existing_project is not None
                else None
            )
            recorded_sha = manifest["sha256"].get(name)

            if (
                recorded_sha is not None
                and _is_official_dataset_intact(
                    existing_ds,
                    DatasetType.RAW,
                    expected_name=name,
                    expected_folder=target_folder,
                    expected_sha256=recorded_sha,
                )
            ):
                assert existing_ds is not None
                pre_existing_intact_raw_ids.append(ds_id)
                existing_ds.description = desc
                existing_ds.study_name = SYN_STUDY_ID
                existing_ds.version_name = ver
                existing_ds.crf_version = ver
                existing_ds.parent_dataset_id = parent_id
                existing_ds.patient_id_column = "SUBJID"
                raw_ds_obj = existing_ds
            else:
                if existing_ds is not None and target_folder.exists():
                    pre_existing_intact_raw_ids.append(ds_id)

                staged_dir = staging_root / ds_id
                staged_dir.mkdir(parents=True, exist_ok=True)
                staged_csv = staged_dir / f"{name}.csv"
                df.to_csv(staged_csv, index=False)

                row_count, col_count, _, col_info_json = FileParser.parse_file(staged_csv)
                file_size = staged_csv.stat().st_size
                manifest["sha256"][name] = WorkspaceGuard.compute_sha256(staged_csv)
                staged_swap_ids.append(ds_id)

                if existing_ds is not None:
                    existing_ds.name = name
                    existing_ds.description = desc
                    existing_ds.type = DatasetType.RAW
                    existing_ds.project_id = project.id
                    existing_ds.study_name = SYN_STUDY_ID
                    existing_ds.version_name = ver
                    existing_ds.crf_version = ver
                    existing_ds.parent_dataset_id = parent_id
                    existing_ds.patient_id_column = "SUBJID"
                    existing_ds.row_count = row_count
                    existing_ds.column_count = col_count
                    existing_ds.folder_path = str(target_folder)
                    existing_ds.file_count = 1
                    existing_ds.total_size = file_size
                    existing_ds.updated_at = datetime.utcnow()

                    if existing_ds.files:
                        primary_file = existing_ds.files[0]
                        primary_file.file_name = f"{name}.csv"
                        primary_file.original_name = f"{name}.csv"
                        primary_file.file_path = str(target_csv)
                        primary_file.file_type = "csv"
                        primary_file.file_size = file_size
                        primary_file.row_count = row_count
                        primary_file.column_count = col_count
                        primary_file.column_info = col_info_json
                        primary_file.parse_status = "parsed"
                        for extra_file in list(existing_ds.files[1:]):
                            session.delete(extra_file)
                    else:
                        session.add(
                            DatasetFile(
                                id=str(uuid.uuid4()),
                                dataset_id=ds_id,
                                file_name=f"{name}.csv",
                                original_name=f"{name}.csv",
                                file_path=str(target_csv),
                                file_type="csv",
                                file_size=file_size,
                                row_count=row_count,
                                column_count=col_count,
                                column_info=col_info_json,
                                parse_status="parsed",
                                created_at=ts,
                            )
                        )
                    raw_ds_obj = existing_ds
                else:
                    raw_ds_obj = Dataset(
                        id=ds_id,
                        name=name,
                        description=desc,
                        type=DatasetType.RAW,
                        project_id=project.id,
                        study_name=SYN_STUDY_ID,
                        version_name=ver,
                        crf_version=ver,
                        parent_dataset_id=parent_id,
                        patient_id_column="SUBJID",
                        row_count=row_count,
                        column_count=col_count,
                        folder_path=str(target_folder),
                        file_count=1,
                        total_size=file_size,
                        created_at=ts,
                        updated_at=ts,
                    )
                    session.add(raw_ds_obj)
                    session.add(
                        DatasetFile(
                            id=str(uuid.uuid4()),
                            dataset_id=ds_id,
                            file_name=f"{name}.csv",
                            original_name=f"{name}.csv",
                            file_path=str(target_csv),
                            file_type="csv",
                            file_size=file_size,
                            row_count=row_count,
                            column_count=col_count,
                            column_info=col_info_json,
                            parse_status="parsed",
                            created_at=ts,
                        )
                    )

            if parent_id is not None:
                has_ver_edge = (
                    session.query(DatasetLineage)
                    .filter(
                        DatasetLineage.parent_id == parent_id,
                        DatasetLineage.child_id == ds_id,
                        DatasetLineage.relationship == "VERSION_OF",
                    )
                    .first()
                )
                if has_ver_edge is None:
                    session.add(
                        DatasetLineage(
                            id=str(uuid.uuid4()),
                            parent_id=parent_id,
                            child_id=ds_id,
                            relationship="VERSION_OF",
                        )
                    )

            official_raw_by_name[name] = raw_ds_obj

        session.flush()

        scripts_by_name = _upsert_syn_scripts(
            session,
            project_id=project.id,
            manifest_script_ids=manifest["scripts"],
        )

        adsl_v2_id = manifest["raw"]["SYN_ADSL_v2"]
        adsl_v2_obj = official_raw_by_name["SYN_ADSL_v2"]
        if adsl_v2_id in staged_swap_ids:
            adsl_v2_input_csv = staging_root / adsl_v2_id / "SYN_ADSL_v2.csv"
        else:
            adsl_v2_input_csv = Path(adsl_v2_obj.files[0].file_path)

        fas_id = manifest["derived"]["SYN_ADSL_FAS_v2"]
        fas_target_folder = upload_dir / fas_id
        existing_fas = (
            session.query(Dataset)
            .filter(Dataset.id == fas_id, Dataset.project_id == project.id)
            .first()
            if existing_project is not None
            else None
        )
        recorded_fas_sha = manifest["sha256"].get("SYN_ADSL_FAS_v2")

        needs_fas_rebuild = (
            adsl_v2_id in staged_swap_ids
            or recorded_fas_sha is None
            or not _is_official_dataset_intact(
                existing_fas,
                DatasetType.DERIVED,
                expected_name="SYN_ADSL_FAS_v2",
                expected_folder=fas_target_folder,
                expected_sha256=recorded_fas_sha,
            )
        )

        if needs_fas_rebuild:
            derive_result = ScriptExecutor().execute_and_save(
                script=scripts_by_name["syn_fas_population_filter"],
                source_dataset=adsl_v2_obj,
                output_name="SYN_ADSL_FAS_v2",
                output_dir=staging_root,
                db=session,
                dataset_id=fas_id,
                existing_dataset=existing_fas,
                input_path_override=adsl_v2_input_csv,
                final_output_dir=upload_dir,
                commit=False,
            )
            if not derive_result.success or derive_result.dataset is None:
                phase = "repair" if existing_project is not None else "seeding"
                raise RuntimeError(
                    f"Failed to derive SYN_ADSL_FAS_v2 during {phase}: {derive_result.error}"
                )
            staged_fas_csv = staging_root / fas_id / f"{fas_id}.csv"
            manifest["sha256"]["SYN_ADSL_FAS_v2"] = WorkspaceGuard.compute_sha256(
                staged_fas_csv
            )
            staged_swap_ids.append(fas_id)

        project.synthetic_seed_manifest = json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
        )
        session.flush()

        # All staging, CSV parsing, and script derivation succeeded — atomically swap folders
        backup_root = staging_root / "_backups"
        for ds_id in staged_swap_ids:
            staged_dir = staging_root / ds_id
            target_dir = upload_dir / ds_id
            backup_dir: Optional[Path] = None
            if target_dir.exists() or target_dir.is_symlink():
                WorkspaceGuard.unlock_for_deletion(target_dir)
                backup_root.mkdir(parents=True, exist_ok=True)
                backup_dir = backup_root / ds_id
                shutil.move(str(target_dir), str(backup_dir))
            swapped_targets.append((target_dir, backup_dir))
            shutil.move(str(staged_dir), str(target_dir))

        # Single atomic SQLite commit
        session.commit()

        guard = WorkspaceGuard(session, workspace_root=upload_dir)
        locked_paths: List[Path] = []
        for raw_name in EXPECTED_RAW_DATASETS:
            locked_paths.extend(
                guard.lock_raw_dataset_files(dataset_id=manifest["raw"][raw_name])
            )

        all_datasets = (
            session.query(Dataset)
            .filter(Dataset.project_id == project.id)
            .order_by(Dataset.created_at.asc())
            .all()
        )
        all_scripts = (
            session.query(Script)
            .filter(Script.project_id == project.id)
            .order_by(Script.created_at.asc())
            .all()
        )
        raw_list = [d.name for d in all_datasets if d.type == DatasetType.RAW]
        derived_list = [d.name for d in all_datasets if d.type != DatasetType.RAW]

        return {
            "status": "seeded",
            "synthetic_badge": SYN_DEMO_BADGE,
            "project_id": project.id,
            "project_name": project.name,
            "dataset_count": len(all_datasets),
            "raw_datasets": raw_list,
            "derived_datasets": derived_list,
            "scripts": [s.name for s in all_scripts],
            "locked_paths_count": len(locked_paths),
        }
    except Exception:
        session.rollback()
        for target_dir, backup_dir in reversed(swapped_targets):
            _cleanup_registered_folders([target_dir], upload_dir)
            if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
                shutil.move(str(backup_dir), str(target_dir))
        if existing_project is not None and pre_existing_intact_raw_ids:
            restore_guard = WorkspaceGuard(session, workspace_root=upload_dir)
            for raw_id in pre_existing_intact_raw_ids:
                restore_guard.lock_raw_dataset_files(dataset_id=raw_id)
        raise
    finally:
        if staging_root.exists():
            WorkspaceGuard.unlock_for_deletion(staging_root)
            shutil.rmtree(staging_root, ignore_errors=True)


def _verify_and_lock_complete_seed(
    session: Session,
    project: Project,
    upload_dir: Path,
) -> Optional[Dict[str, Any]]:
    """
    Verify that `project` carries `synthetic_seed_key == SYN_SEED_KEY` and that 100% of
    manifest-bound official RAW datasets, DERIVED dataset (`SYN_ADSL_FAS_v2`), scripts, and
    on-disk CSVs are intact (failing closed with HTTP 409 if any non-manifest user asset
    collides with a reserved official name).

    When complete, re-asserts `0o444`/`0o555` RAW locks strictly on the 4 manifest RAW IDs
    and returns the `already_seeded` summary; returns `None` if any official asset needs repair.
    """
    if project.synthetic_seed_key != SYN_SEED_KEY:
        return None

    manifest = _resolve_or_bootstrap_seed_manifest(session, project)
    _assert_no_unregistered_official_asset_collisions(session, project.id, manifest)

    spec_map = {s["name"]: s for s in _get_syn_script_specs()}
    official_raw_rows: Dict[str, Dataset] = {}
    computed_shas: Dict[str, str] = {}

    for raw_name in EXPECTED_RAW_DATASETS:
        raw_id = manifest["raw"][raw_name]
        ds = (
            session.query(Dataset)
            .filter(Dataset.id == raw_id, Dataset.project_id == project.id)
            .first()
        )
        expected_sha = manifest["sha256"].get(raw_name)
        if not _is_official_dataset_intact(
            ds,
            DatasetType.RAW,
            expected_name=raw_name,
            expected_folder=upload_dir / raw_id,
            expected_sha256=expected_sha,
        ):
            return None
        assert ds is not None
        official_raw_rows[raw_name] = ds
        computed_shas[raw_name] = WorkspaceGuard.compute_sha256(Path(ds.files[0].file_path))

    for derived_name in EXPECTED_DERIVED_DATASETS:
        derived_id = manifest["derived"][derived_name]
        ds = (
            session.query(Dataset)
            .filter(Dataset.id == derived_id, Dataset.project_id == project.id)
            .first()
        )
        expected_sha = manifest["sha256"].get(derived_name)
        if not _is_official_dataset_intact(
            ds,
            DatasetType.DERIVED,
            expected_name=derived_name,
            expected_folder=upload_dir / derived_id,
            expected_sha256=expected_sha,
        ):
            return None
        assert ds is not None
        computed_shas[derived_name] = WorkspaceGuard.compute_sha256(
            Path(ds.files[0].file_path)
        )

    for sc_name in EXPECTED_SCRIPTS:
        sc_id = manifest["scripts"][sc_name]
        sc = (
            session.query(Script)
            .filter(Script.id == sc_id, Script.project_id == project.id)
            .first()
        )
        if sc is None or sc.name != sc_name or sc.code != spec_map[sc_name]["code"]:
            return None

    needs_project_update = False
    if SYN_DEMO_BADGE not in (project.description or ""):
        project.description = SYN_PROJECT_DESCRIPTION
        needs_project_update = True
    if not (project.synthetic_seed_manifest or "").strip() or manifest["sha256"] != computed_shas:
        manifest["sha256"] = computed_shas
        project.synthetic_seed_manifest = json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
        )
        needs_project_update = True
    if needs_project_update:
        session.commit()
        session.refresh(project)

    guard = WorkspaceGuard(session, workspace_root=upload_dir)
    locked_paths: List[Path] = []
    for raw_name in EXPECTED_RAW_DATASETS:
        raw_ds = official_raw_rows[raw_name]
        locked_paths.extend(guard.lock_raw_dataset_files(dataset_id=raw_ds.id))
        csv_file = Path(raw_ds.files[0].file_path)
        folder = Path(raw_ds.folder_path)
        if stat.S_IMODE(csv_file.stat().st_mode) != 0o444:
            return None
        if stat.S_IMODE(folder.stat().st_mode) != 0o555:
            return None

    datasets = (
        session.query(Dataset)
        .filter(Dataset.project_id == project.id)
        .order_by(Dataset.created_at.asc())
        .all()
    )
    scripts = (
        session.query(Script)
        .filter(Script.project_id == project.id)
        .order_by(Script.created_at.asc())
        .all()
    )
    script_names = {sc.name for sc in scripts}
    raw_list = [d.name for d in datasets if d.type == DatasetType.RAW]
    derived_list = [d.name for d in datasets if d.type != DatasetType.RAW]
    ordered_scripts = [name for name in EXPECTED_SCRIPTS if name in script_names] + [
        sc.name for sc in scripts if sc.name not in EXPECTED_SCRIPTS
    ]

    return {
        "status": "already_seeded",
        "synthetic_badge": SYN_DEMO_BADGE,
        "project_id": project.id,
        "project_name": project.name,
        "dataset_count": len(datasets),
        "raw_datasets": raw_list,
        "derived_datasets": derived_list,
        "scripts": ordered_scripts,
        "locked_paths_count": len(locked_paths),
    }


def _assert_no_non_synthetic_name_conflict(session: Session) -> None:
    """
    Fail closed (`SyntheticSeedConflictError`) if any existing project uses the display name
    `SYN-ONCO-2026` without carrying the authentic `SYN_SEED_KEY`.
    Never modifies or locks the conflicting user project.
    """
    conflict = (
        session.query(Project)
        .filter(
            Project.name == SYN_STUDY_ID,
            or_(
                Project.synthetic_seed_key.is_(None),
                Project.synthetic_seed_key != SYN_SEED_KEY,
            ),
        )
        .first()
    )
    if conflict is not None:
        raise SyntheticSeedConflictError(
            f"{SyntheticSeedConflictError.code}: An existing non-synthetic project named "
            f"'{SYN_STUDY_ID}' (id={conflict.id}) already exists. Refusing to overwrite, "
            f"relabel, or lock user project assets."
        )


def _execute_seed_locked(
    session: Session,
    effective_upload_dir: Path,
    reset: bool,
) -> Dict[str, Any]:
    """Run inside `_SEED_LOCK` + `_cross_process_seed_lock` with retry-on-contention."""
    last_db_err: Optional[Exception] = None

    for attempt in range(4):
        try:
            session.expire_all()
            _assert_no_non_synthetic_name_conflict(session)

            seeded_project = (
                session.query(Project)
                .filter(Project.synthetic_seed_key == SYN_SEED_KEY)
                .first()
            )

            if seeded_project is not None and not reset:
                verified = _verify_and_lock_complete_seed(
                    session, seeded_project, effective_upload_dir
                )
                if verified is not None:
                    return verified
                # Stage-first, ID-preserving, single-commit atomic repair
                return _seed_or_repair_syn_project_atomic(
                    session,
                    upload_dir=effective_upload_dir,
                    existing_project=seeded_project,
                )

            if seeded_project is not None and reset:
                _purge_existing_syn_project(session, seeded_project, effective_upload_dir)
                seeded_project = None

            return _seed_or_repair_syn_project_atomic(
                session,
                upload_dir=effective_upload_dir,
                existing_project=None,
            )

        except (IntegrityError, OperationalError) as db_exc:
            last_db_err = db_exc
            session.rollback()
            time.sleep(0.05 * (attempt + 1))
            session.expire_all()
            winner = (
                session.query(Project)
                .filter(Project.synthetic_seed_key == SYN_SEED_KEY)
                .first()
            )
            if winner is not None and not reset:
                verified = _verify_and_lock_complete_seed(
                    session, winner, effective_upload_dir
                )
                if verified is not None:
                    return verified

    if last_db_err is not None:
        raise last_db_err
    raise RuntimeError("Failed to seed synthetic demo project after retries")


def seed_synthetic_trial_data(
    *,
    db: Optional[Session] = None,
    upload_dir: Optional[Path] = None,
    reset: bool = False,
) -> Dict[str, Any]:
    """
    Idempotently seed the `SYN-ONCO-2026` synthetic trial dataset suite.

    Returns a structured summary dictionary describing the seeded or verified state.
    """
    with _SEED_LOCK:
        owns_session = db is None
        if owns_session:
            init_db()
            session = SessionLocal()
        else:
            session = db

        effective_upload_dir = Path(
            upload_dir if upload_dir is not None else app_config.UPLOAD_DIR
        )
        effective_upload_dir.mkdir(parents=True, exist_ok=True)

        try:
            with _cross_process_seed_lock(effective_upload_dir, session):
                return _execute_seed_locked(session, effective_upload_dir, reset)
        finally:
            if owns_session:
                session.close()
