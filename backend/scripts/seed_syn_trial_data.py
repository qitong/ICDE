#!/usr/bin/env python3
"""
Idempotent 100% Synthetic (`SYN-*`) Oncology Trial Seeder for ICDE remote trials.

Usage (from `backend/`):
    python -m scripts.seed_syn_trial_data
    python -m scripts.seed_syn_trial_data --reset

Guarantees:
- Deterministic `np.random.default_rng(20261204)` generation (zero real patient data).
- Every subject identifier across every dataset matches `SYN-SUBJ-0001` .. `SYN-SUBJ-0120`.
- Idempotent on repeated runs unless `--reset` is explicitly passed.
- Applies `WorkspaceGuard` OS-level read-only permissions (`0o444` files / `0o555` dirs) on RAW datasets.
- Pre-executes `syn_fas_population_filter` via `ScriptExecutor().execute_and_save(...)` to populate
  `SYN_ADSL_FAS_v2` with parsed `DatasetFile` metadata and lineage ready out of the box.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from sqlalchemy import or_
from sqlalchemy.orm import Session

# Ensure `backend/` is importable when invoked directly
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import app.config as app_config  # noqa: E402
from app.database import SessionLocal, init_db  # noqa: E402
from app.harness.workspace_guard import WorkspaceGuard  # noqa: E402
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType  # noqa: E402
from app.models.project import Project  # noqa: E402
from app.models.script import Script  # noqa: E402
from app.services.file_parser import FileParser  # noqa: E402
from app.services.script_executor import ScriptExecutor  # noqa: E402

SYN_STUDY_ID = "SYN-ONCO-2026"
SYN_PROJECT_DESCRIPTION = (
    "[100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] Synthetic NSCLC Cohort Demo"
)
SYN_SEED = 20261204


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


def _create_raw_csv_dataset(
    db: Session,
    *,
    upload_dir: Path,
    project_id: str,
    name: str,
    description: str,
    version_name: str,
    df: pd.DataFrame,
    parent_dataset_id: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> Dataset:
    dataset_id = str(uuid.uuid4())
    folder_path = upload_dir / dataset_id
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


def _upsert_syn_scripts(db: Session, project_id: Optional[str] = None) -> Dict[str, Script]:
    script_specs = [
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

    persisted: Dict[str, Script] = {}
    for spec in script_specs:
        q = db.query(Script).filter(Script.name == spec["name"])
        if project_id is not None:
            q = q.filter(Script.project_id == project_id)
        else:
            q = q.filter(Script.project_id.is_(None))
        existing = q.first()
        if existing:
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
                id=str(uuid.uuid4()),
                project_id=project_id,
                name=spec["name"],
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
        persisted[spec["name"]] = script_obj

    return persisted


def _purge_existing_syn_project(db: Session, project: Project, upload_dir: Path) -> None:
    """Safely unlock read-only RAW files and purge existing `SYN-ONCO-2026` datasets on `--reset`."""
    dataset_ids = [ds.id for ds in project.datasets]
    for ds in list(project.datasets):
        WorkspaceGuard.unlock_for_deletion(ds)
        if ds.folder_path:
            folder = Path(ds.folder_path)
            if folder.exists() and folder.resolve() != upload_dir.resolve():
                shutil.rmtree(folder, ignore_errors=True)

    if dataset_ids:
        db.query(DatasetLineage).filter(
            or_(
                DatasetLineage.parent_id.in_(dataset_ids),
                DatasetLineage.child_id.in_(dataset_ids),
            )
        ).delete(synchronize_session=False)

    db.delete(project)
    db.commit()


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
    owns_session = db is None
    if owns_session:
        init_db()
        session = SessionLocal()
    else:
        session = db

    effective_upload_dir = Path(upload_dir if upload_dir is not None else app_config.UPLOAD_DIR)
    effective_upload_dir.mkdir(parents=True, exist_ok=True)

    try:
        existing_project = (
            session.query(Project).filter(Project.name == SYN_STUDY_ID).first()
        )
        if existing_project and not reset:
            locked_paths = WorkspaceGuard(
                session, workspace_root=effective_upload_dir
            ).lock_raw_dataset_files()
            return {
                "status": "already_seeded",
                "project_id": existing_project.id,
                "project_name": existing_project.name,
                "dataset_count": len(existing_project.datasets),
                "locked_paths_count": len(locked_paths),
            }

        if existing_project and reset:
            _purge_existing_syn_project(session, existing_project, effective_upload_dir)

        rng = np.random.default_rng(SYN_SEED)

        project = Project(
            id=str(uuid.uuid4()),
            name=SYN_STUDY_ID,
            description=SYN_PROJECT_DESCRIPTION,
        )
        session.add(project)
        session.flush()

        # Generate deterministic v2 (N=120) and v1 (first N=100 snapshot)
        adsl_v2_df = _build_adsl_dataframe(rng, n_subjects=120)
        adsl_v1_df = adsl_v2_df.iloc[:100].copy().reset_index(drop=True)
        adae_v1_df = _build_adae_dataframe(rng, adsl_v2_df)
        adlb_v1_df = _build_adlb_dataframe(rng, adsl_v2_df)

        t_v1 = datetime(2026, 5, 1, 9, 0, 0)
        t_v2 = datetime(2026, 6, 15, 9, 0, 0)

        syn_adsl_v1 = _create_raw_csv_dataset(
            session,
            upload_dir=effective_upload_dir,
            project_id=project.id,
            name="SYN_ADSL_v1",
            description="[SYNTHETIC] Subject-Level Analysis Dataset Interim Snapshot v1.0 (N=100)",
            version_name="v1.0",
            df=adsl_v1_df,
            created_at=t_v1,
        )
        syn_adsl_v2 = _create_raw_csv_dataset(
            session,
            upload_dir=effective_upload_dir,
            project_id=project.id,
            name="SYN_ADSL_v2",
            description="[SYNTHETIC] Subject-Level Analysis Dataset Full Snapshot v2.0 (N=120)",
            version_name="v2.0",
            df=adsl_v2_df,
            parent_dataset_id=syn_adsl_v1.id,
            created_at=t_v2,
        )
        syn_adae_v1 = _create_raw_csv_dataset(
            session,
            upload_dir=effective_upload_dir,
            project_id=project.id,
            name="SYN_ADAE_v1",
            description="[SYNTHETIC] Adverse Events Analysis Dataset v1.0 linked to SYN-SUBJ-*",
            version_name="v1.0",
            df=adae_v1_df,
            created_at=t_v2,
        )
        syn_adlb_v1 = _create_raw_csv_dataset(
            session,
            upload_dir=effective_upload_dir,
            project_id=project.id,
            name="SYN_ADLB_v1",
            description="[SYNTHETIC] Laboratory Analysis Dataset v1.0 linked to SYN-SUBJ-*",
            version_name="v1.0",
            df=adlb_v1_df,
            created_at=t_v2,
        )

        scripts_by_name = _upsert_syn_scripts(session, project_id=project.id)
        session.commit()
        session.refresh(syn_adsl_v2)

        # Lock RAW dataset files & directories before executing derived script
        guard = WorkspaceGuard(session, workspace_root=effective_upload_dir)
        locked_paths = guard.lock_raw_dataset_files()

        # Pre-derive SYN_ADSL_FAS_v2 via isolated ScriptExecutor subprocess
        fas_script = scripts_by_name["syn_fas_population_filter"]
        derive_result = ScriptExecutor().execute_and_save(
            script=fas_script,
            source_dataset=syn_adsl_v2,
            output_name="SYN_ADSL_FAS_v2",
            output_dir=effective_upload_dir,
            db=session,
        )
        if not derive_result.success or derive_result.dataset is None:
            raise RuntimeError(
                f"Failed to derive SYN_ADSL_FAS_v2 during seeding: {derive_result.error}"
            )

        return {
            "status": "seeded",
            "project_id": project.id,
            "project_name": project.name,
            "raw_datasets": [
                syn_adsl_v1.name,
                syn_adsl_v2.name,
                syn_adae_v1.name,
                syn_adlb_v1.name,
            ],
            "derived_datasets": [derive_result.dataset.name],
            "scripts": list(scripts_by_name.keys()),
            "locked_paths_count": len(locked_paths),
        }
    finally:
        if owns_session:
            session.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Seed deterministic 100% synthetic SYN-ONCO-2026 trial data."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Unlock and recreate SYN-ONCO-2026 datasets if already present.",
    )
    args = parser.parse_args(argv)

    summary = seed_synthetic_trial_data(reset=args.reset)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
