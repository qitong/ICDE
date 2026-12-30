"""
Deterministic, idempotent 100% Synthetic (`SYN-*`) Extended Demo Suite v2 (`SYN-ONCO-2026-V2`).

Purpose (`T142-GAP-03` / `qitong/ICDE#54`):
- Preserves existing `SYN-ONCO-2026-v1` (`SYN-ONCO-2026`) file bytes, SHA-256 digests, and
  dataset/script counts 100% unchanged (isolated via unique `synthetic_seed_key="SYN-ONCO-2026-v2"`).
- Reuses canonical `SYN_ADSL_v2` (byte-for-byte identical SHA-256 to `SYN-ONCO-2026-v1`'s
  `SYN_ADSL_v2`) alongside two versioned synthetic extended tables:
  1. `SYN_EVENTS_V2` (`RAW`, `0o444`/`0o555` locked): longitudinal structured events with ISO
     `YYYY-MM-DD` and partial `YYYY-MM` dates for `F07-R1` structured timeline previews.
  2. `SYN_NOTES_V2` (`RAW`, `0o444`/`0o555` locked): synthetic clinical progress notes with ISO
     `YYYY-MM-DD` + partial `YYYY-MM` dates and an explicit free-text column (`CLINICAL_NOTE`,
     marked `effective_data_type="text"` in the `#17` codebook) covering positive post-baseline
     hits, negation-blocked rows, partial-date manual-review rows, and pre-baseline misses for
     out-of-the-box `F07-R2` local SYN text recall demonstrations.
- Materializes `SYN_ADSL_V2_FAS_CONFIRMED` (`DERIVED`) and a `confirmed` `CohortDraft`
  (`SYN-V2 FAS Confirmed Cohort`) strictly through the legal `F06` cohort compilation, CONSORT
  conservation check, deterministic Python script generation, isolated subprocess execution, and
  lineage binding flow, with complete `#17` codebooks so `F08` Table 1 and `F10-R1a` report
  verification & DOCX/PDF export work out of the box.
- Atomic, ID-preserving, non-destructive in-place repair (`reset=False`):
  - NEVER purges or commits deletion of an existing `SYN-ONCO-2026-V2` project during normal
    re-seeding or self-healing repair; preserves `project_id` and all user-added scripts,
    datasets, cohorts, reports, and conversations.
  - Fails closed (`HTTP 409`) without mutating user data if `synthetic_seed_manifest` is missing
    or malformed (`SYNTHETIC_V2_MANIFEST_INVALID`), or if any unregistered non-manifest asset
    occupies a reserved official v2 dataset/script/cohort name (`SYNTHETIC_V2_ASSET_CONFLICT`).
  - Only explicit CLI `reset=True` purges and recreates the v2 demo project.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import fcntl
import functools
import hashlib
import inspect
import io
import json
import logging
import os
from pathlib import Path
import re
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
from app.models.cohort import CohortDateAdjudication, CohortDraft
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project
from app.models.report import Report
from app.models.script import Script, ScriptRevision, compute_code_sha256
from app.services.cohort_compiler import CohortCompiler
from app.services.cohort_engine import CohortEngine
from app.services.file_parser import FileParser
from app.services.script_executor import ScriptExecutor
from app.services.script_revision_service import ScriptRevisionService
from app.services.synthetic_demo_seeder import (
    SYN_DEMO_BADGE,
    SYN_SEED,
    SyntheticSeedConflictError,
    _build_adsl_dataframe,
    _canonical_raw_sha256_by_name,
    _cleanup_registered_folders,
    _is_official_dataset_intact,
    _is_valid_sha256_hex,
)

SYN_V2_STUDY_ID = "SYN-ONCO-2026-V2"
SYN_V2_SEED_KEY = "SYN-ONCO-2026-v2"
SYN_V2_SEED = 20261226
SYN_V2_PROJECT_DESCRIPTION = (
    "[SYNTHETIC DEMO] [100% SYNTHETIC TRIAL DATA — ZERO REAL PATIENT DATA] "
    "Synthetic NSCLC Extended Suite v2 (SYN_ADSL_v2 + SYN_EVENTS_V2 + SYN_NOTES_V2 + "
    "Legal F06 Confirmed Cohort for F07-R2 / F08 / F10-R1a)"
)

EXPECTED_V2_RAW_DATASETS: Tuple[str, ...] = (
    "SYN_ADSL_v2",
    "SYN_EVENTS_V2",
    "SYN_NOTES_V2",
)
EXPECTED_V2_DERIVED_DATASETS: Tuple[str, ...] = ("SYN_ADSL_V2_FAS_CONFIRMED",)
SYN_V2_COHORT_DRAFT_NAME = "SYN-V2 FAS Confirmed Cohort"
SYN_V2_COHORT_SCRIPT_NAME = "syn_v2_fas_confirmed_cohort"

SYN_V2_COHORT_RAW_CRITERIA: List[Dict[str, Any]] = [
    {
        "step_id": "inc_randfl_y",
        "criterion_type": "inclusion",
        "column_name": "RANDFL",
        "operator": "eq",
        "value": "Y",
        "label": "纳入：已随机受试者 (RANDFL = Y)",
    },
    {
        "step_id": "exc_pprotfl_y",
        "criterion_type": "exclusion",
        "column_name": "PPROTFL",
        "operator": "eq",
        "value": "Y",
        "label": "排除：存在重大方案偏离 (PPROTFL = Y)",
    },
]

_SEED_V2_LOCK = threading.RLock()
_SUBJID_RE = re.compile(r"^SYN-SUBJ-\d{4}$")
logger = logging.getLogger(__name__)


@contextmanager
def _cross_process_v2_seed_lock(upload_dir: Path, session: Session) -> Iterator[None]:
    """Acquire an exclusive cross-process POSIX file lock in OS temp dir for v2 seeding."""
    bind = session.get_bind()
    db_ident = str(getattr(bind, "url", "")) if bind is not None else ""
    digest = hashlib.sha256(
        f"v2::{upload_dir.resolve()}::{db_ident}".encode("utf-8")
    ).hexdigest()[:20]
    lock_path = Path(tempfile.gettempdir()) / f"icde-syn-v2-seed-{digest}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _build_v2_adsl_dataframe() -> pd.DataFrame:
    """Build `SYN_ADSL_v2` using the exact v1 RNG & parameters so bytes & SHA-256 match v1 100%."""
    rng_v1 = np.random.default_rng(SYN_SEED)
    return _build_adsl_dataframe(rng_v1, n_subjects=120)


def _build_syn_events_v2_dataframe(adsl_v2_df: pd.DataFrame) -> pd.DataFrame:
    """
    Deterministically build `SYN_EVENTS_V2` with explicit `YYYY-MM-DD` and partial `YYYY-MM`
    clinical event dates linked to `SYN-SUBJ-*` randomized subjects for F07-R1 timeline preview.
    """
    rng = np.random.default_rng(SYN_V2_SEED)
    event_catalog = [
        ("Pyrexia", "FEVER_EVENT", 2),
        ("Rash maculo-papular", "DERM_EVENT", 2),
        ("Pneumonitis", "RESP_EVENT", 3),
        ("Neutropenia", "HEMA_EVENT", 3),
        ("ALT increased", "HEPA_EVENT", 2),
    ]
    randomized = adsl_v2_df[adsl_v2_df["RANDFL"] == "Y"].reset_index(drop=True)
    records: List[Dict[str, Any]] = []
    seq = 1

    for idx, subj in randomized.iloc[:36].iterrows():
        rand_dt = date.fromisoformat(str(subj["RANDDT"]))
        term, cat, default_grade = event_catalog[idx % len(event_catalog)]
        grade = int(rng.choice([1, 2, 3], p=[0.35, 0.45, 0.20])) if idx >= 6 else default_grade

        hit_dt = (rand_dt + timedelta(days=int(10 + (idx % 25)))).isoformat()
        records.append(
            {
                "STUDYID": SYN_V2_STUDY_ID,
                "SUBJID": str(subj["SUBJID"]),
                "EVENTSEQ": seq,
                "ARM": str(subj["ARM"]),
                "EVENT_DT": hit_dt,
                "EVENT_TERM": term,
                "EVENT_CAT": cat,
                "EVENT_GRADE": grade,
                "EVENT_SERIOUS": "Y" if grade >= 3 else "N",
            }
        )
        seq += 1

        if idx < 8:
            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": str(subj["SUBJID"]),
                    "EVENTSEQ": seq,
                    "ARM": str(subj["ARM"]),
                    "EVENT_DT": f"{rand_dt.year:04d}-{rand_dt.month:02d}",
                    "EVENT_TERM": "Pyrexia",
                    "EVENT_CAT": "FEVER_EVENT",
                    "EVENT_GRADE": 1,
                    "EVENT_SERIOUS": "N",
                }
            )
            seq += 1

        if idx < 8:
            miss_dt = (rand_dt - timedelta(days=12)).isoformat()
            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": str(subj["SUBJID"]),
                    "EVENTSEQ": seq,
                    "ARM": str(subj["ARM"]),
                    "EVENT_DT": miss_dt,
                    "EVENT_TERM": "Rash maculo-papular",
                    "EVENT_CAT": "DERM_EVENT",
                    "EVENT_GRADE": 1,
                    "EVENT_SERIOUS": "N",
                }
            )
            seq += 1

    return pd.DataFrame(records)


def _build_syn_notes_v2_dataframe(adsl_v2_df: pd.DataFrame) -> pd.DataFrame:
    """
    Deterministically build `SYN_NOTES_V2` with `YYYY-MM-DD` / partial `YYYY-MM` dates and
    explicit synthetic free-text progress notes (`CLINICAL_NOTE`) covering every F07-R2 branch:
    - post-baseline positive hit (`blocked_reason=None`, `date_disposition="hit"`)
    - negation-blocked notes (`blocked_reason="negation"`) in both Chinese and English
    - partial-date manual-review notes (`date_disposition="manual"`)
    - pre-baseline miss notes (`date_disposition="miss"`)
    100% synthetic `SYN-SUBJ-*` subjects, zero real patient data.
    """
    randomized = adsl_v2_df[adsl_v2_df["RANDFL"] == "Y"].reset_index(drop=True)
    records: List[Dict[str, Any]] = []
    seq = 1

    for idx, subj in randomized.iloc[:24].iterrows():
        subjid = str(subj["SUBJID"])
        arm = str(subj["ARM"])
        rand_dt = date.fromisoformat(str(subj["RANDDT"]))

        if idx < 8:
            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": (rand_dt + timedelta(days=14 + idx)).isoformat(),
                    "NOTE_CATEGORY": "FOLLOW_UP",
                    "CLINICAL_NOTE": (
                        f"SYN模拟随访记录：第{(idx % 3) + 1}周期后出现发热38.4℃，"
                        "伴轻度乏力；synthetic note: recurrent fever observed post-baseline."
                    ),
                }
            )
            seq += 1

            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": (rand_dt + timedelta(days=21 + idx)).isoformat(),
                    "NOTE_CATEGORY": "AE_ASSESSMENT",
                    "CLINICAL_NOTE": (
                        "SYN模拟随访记录：患者否认发热及寒战，生命体征平稳。"
                        "Synthetic note: denies fever and chills."
                    ),
                }
            )
            seq += 1

            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": f"{rand_dt.year:04d}-{rand_dt.month:02d}",
                    "NOTE_CATEGORY": "FOLLOW_UP",
                    "CLINICAL_NOTE": (
                        "SYN模拟随访记录：当月曾诉发热待进一步人工核验日期；"
                        "synthetic note: fever reported with month-only date."
                    ),
                }
            )
            seq += 1

            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": (rand_dt - timedelta(days=10)).isoformat(),
                    "NOTE_CATEGORY": "SCREENING",
                    "CLINICAL_NOTE": (
                        "SYN模拟筛选前记录：既往发热史，随机前已完全缓解。"
                        "Synthetic note: prior fever resolved before baseline."
                    ),
                }
            )
            seq += 1
        elif idx < 16:
            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": (rand_dt + timedelta(days=18)).isoformat(),
                    "NOTE_CATEGORY": "AE_ASSESSMENT",
                    "CLINICAL_NOTE": (
                        "SYN模拟随访记录：躯干见轻度皮疹，未见发热及呼吸困难。"
                        "Synthetic note: mild rash noted; no fever reported."
                    ),
                }
            )
            seq += 1
        else:
            records.append(
                {
                    "STUDYID": SYN_V2_STUDY_ID,
                    "SUBJID": subjid,
                    "NOTESEQ": seq,
                    "ARM": arm,
                    "NOTE_DT": (rand_dt + timedelta(days=28)).isoformat(),
                    "NOTE_CATEGORY": "FOLLOW_UP",
                    "CLINICAL_NOTE": (
                        "SYN模拟常规随访：耐受良好，实验室指标稳定，继续原方案随访。"
                    ),
                }
            )
            seq += 1

    return pd.DataFrame(records)


def _adsl_codebook_specs() -> List[Dict[str, Any]]:
    """Canonical `#17` codebook definitions for `SYN_ADSL_v2` and `SYN_ADSL_V2_FAS_CONFIRMED`."""
    return [
        {
            "column_name": "STUDYID",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "研究编号",
        },
        {
            "column_name": "SUBJID",
            "effective_data_type": "identifier",
            "clinical_role": "primary_key",
            "label": "受试者编号",
        },
        {
            "column_name": "SITEID",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "研究中心",
        },
        {
            "column_name": "AGE",
            "effective_data_type": "numeric",
            "clinical_role": "baseline",
            "label": "年龄",
            "unit": "years",
        },
        {
            "column_name": "SEX",
            "effective_data_type": "categorical",
            "clinical_role": "baseline",
            "label": "性别",
            "value_labels": {"M": "男", "F": "女"},
        },
        {
            "column_name": "ECOG",
            "effective_data_type": "categorical",
            "clinical_role": "baseline",
            "label": "ECOG 体力评分",
            "value_labels": {"0": "ECOG 0", "1": "ECOG 1", "2": "ECOG 2"},
        },
        {
            "column_name": "STAGE",
            "effective_data_type": "categorical",
            "clinical_role": "baseline",
            "label": "临床分期",
        },
        {
            "column_name": "ARM",
            "effective_data_type": "categorical",
            "clinical_role": "exposure",
            "label": "治疗分组",
            "value_labels": {
                "SYN-ARM-EXP": "试验组 (SYN-ARM-EXP)",
                "SYN-ARM-CTRL": "对照组 (SYN-ARM-CTRL)",
            },
        },
        {
            "column_name": "RANDFL",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "随机化标志",
            "value_labels": {"Y": "是", "N": "否"},
        },
        {
            "column_name": "ITTFL",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "ITT 人群标志",
            "value_labels": {"Y": "是", "N": "否"},
        },
        {
            "column_name": "SAFFL",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "安全性人群标志",
            "value_labels": {"Y": "是", "N": "否"},
        },
        {
            "column_name": "PPROTFL",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "重大方案偏离标志",
            "value_labels": {"Y": "是", "N": "否"},
        },
        {
            "column_name": "RANDDT",
            "effective_data_type": "date",
            "clinical_role": "time_anchor",
            "label": "随机日期",
        },
        {
            "column_name": "HEIGHTBL",
            "effective_data_type": "numeric",
            "clinical_role": "baseline",
            "label": "基线身高",
            "unit": "cm",
        },
        {
            "column_name": "WEIGHTBL",
            "effective_data_type": "numeric",
            "clinical_role": "baseline",
            "label": "基线体重",
            "unit": "kg",
        },
        {
            "column_name": "BMIBL",
            "effective_data_type": "numeric",
            "clinical_role": "baseline",
            "label": "基线 BMI",
            "unit": "kg/m2",
        },
    ]


def _events_v2_codebook_specs() -> List[Dict[str, Any]]:
    return [
        {
            "column_name": "STUDYID",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "研究编号",
        },
        {
            "column_name": "SUBJID",
            "effective_data_type": "identifier",
            "clinical_role": "primary_key",
            "label": "受试者编号",
        },
        {
            "column_name": "EVENTSEQ",
            "effective_data_type": "numeric",
            "clinical_role": "general",
            "label": "事件序号",
        },
        {
            "column_name": "ARM",
            "effective_data_type": "categorical",
            "clinical_role": "exposure",
            "label": "治疗分组",
        },
        {
            "column_name": "EVENT_DT",
            "effective_data_type": "date",
            "clinical_role": "time_anchor",
            "label": "事件发生日期",
        },
        {
            "column_name": "EVENT_TERM",
            "effective_data_type": "categorical",
            "clinical_role": "outcome",
            "label": "结构化事件名称",
        },
        {
            "column_name": "EVENT_CAT",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "事件分类",
        },
        {
            "column_name": "EVENT_GRADE",
            "effective_data_type": "numeric",
            "clinical_role": "general",
            "label": "事件分级",
        },
        {
            "column_name": "EVENT_SERIOUS",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "严重事件标志",
        },
    ]


def _notes_v2_codebook_specs() -> List[Dict[str, Any]]:
    return [
        {
            "column_name": "STUDYID",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "研究编号",
        },
        {
            "column_name": "SUBJID",
            "effective_data_type": "identifier",
            "clinical_role": "primary_key",
            "label": "受试者编号",
        },
        {
            "column_name": "NOTESEQ",
            "effective_data_type": "numeric",
            "clinical_role": "general",
            "label": "记录序号",
        },
        {
            "column_name": "ARM",
            "effective_data_type": "categorical",
            "clinical_role": "exposure",
            "label": "治疗分组",
        },
        {
            "column_name": "NOTE_DT",
            "effective_data_type": "date",
            "clinical_role": "time_anchor",
            "label": "病程记录日期",
        },
        {
            "column_name": "NOTE_CATEGORY",
            "effective_data_type": "categorical",
            "clinical_role": "general",
            "label": "记录类别",
        },
        {
            "column_name": "CLINICAL_NOTE",
            "effective_data_type": "text",
            "clinical_role": "general",
            "label": "合成病程自由文本",
            "description": "100% synthetic clinical note text for F07-R2 local candidate recall demo.",
        },
    ]


def _codebook_matches_specs(
    session: Session,
    *,
    dataset_id: str,
    file_id: str,
    specs: List[Dict[str, Any]],
) -> bool:
    """Return True iff every required column in `specs` exists with matching effective_data_type."""
    rows = (
        session.query(DatasetVariable)
        .filter(
            DatasetVariable.dataset_id == dataset_id,
            DatasetVariable.file_id == file_id,
        )
        .all()
    )
    by_name = {row.column_name: row for row in rows}
    for spec in specs:
        row = by_name.get(spec["column_name"])
        if row is None or row.effective_data_type != spec["effective_data_type"]:
            return False
    return True


def _upsert_codebook_variables_no_commit(
    session: Session,
    *,
    dataset_id: str,
    file_id: str,
    column_info_json: str,
    specs: List[Dict[str, Any]],
) -> None:
    """
    Atomically write `#17` `DatasetVariable` overlays inside the caller's transaction
    (zero premature commits).
    """
    inferred_by_col: Dict[str, str] = {}
    try:
        parsed_cols = json.loads(column_info_json or "[]")
        if isinstance(parsed_cols, list):
            for entry in parsed_cols:
                if isinstance(entry, dict) and entry.get("name"):
                    raw_t = str(entry.get("type") or "text").strip().lower()
                    inferred_by_col[str(entry["name"])] = (
                        raw_t
                        if raw_t in {"numeric", "categorical", "date", "ordinal", "identifier", "text"}
                        else "text"
                    )
    except json.JSONDecodeError:
        pass

    session.query(DatasetVariable).filter(
        DatasetVariable.dataset_id == dataset_id,
        DatasetVariable.file_id == file_id,
    ).delete(synchronize_session=False)

    now = datetime.utcnow()
    for order_idx, spec in enumerate(specs):
        col_name = spec["column_name"]
        eff_type = spec["effective_data_type"]
        inferred_type = inferred_by_col.get(col_name, eff_type)
        session.add(
            DatasetVariable(
                id=str(uuid.uuid4()),
                dataset_id=dataset_id,
                file_id=file_id,
                column_name=col_name,
                column_order=order_idx,
                inferred_data_type=inferred_type,
                effective_data_type=eff_type,
                is_type_overridden=(eff_type != inferred_type) or (eff_type == "text"),
                label=spec.get("label"),
                unit=spec.get("unit"),
                clinical_role=spec.get("clinical_role", "general"),
                value_labels=spec.get("value_labels"),
                missing_codes=list(spec.get("missing_codes", [])),
                description=spec.get("description"),
                created_at=now,
                updated_at=now,
            )
        )
    session.flush()


@functools.lru_cache(maxsize=1)
def canonical_v2_raw_sha256_by_name() -> Dict[str, str]:
    """
    Compute canonical deterministic SHA-256 digests for all 3 `SYN-ONCO-2026-V2` RAW CSVs.
    Also asserts that `SYN_ADSL_v2` matches `SYN-ONCO-2026-v1`'s `SYN_ADSL_v2` digest exactly.
    """
    adsl_v2_df = _build_v2_adsl_dataframe()
    events_v2_df = _build_syn_events_v2_dataframe(adsl_v2_df)
    notes_v2_df = _build_syn_notes_v2_dataframe(adsl_v2_df)

    shas: Dict[str, str] = {}
    for name, df in (
        ("SYN_ADSL_v2", adsl_v2_df),
        ("SYN_EVENTS_V2", events_v2_df),
        ("SYN_NOTES_V2", notes_v2_df),
    ):
        for sid in df["SUBJID"].astype(str):
            if not _SUBJID_RE.fullmatch(sid):
                raise RuntimeError(f"Non-SYN SUBJID detected in {name}: {sid}")
        buf = io.BytesIO()
        df.to_csv(buf, index=False)
        shas[name] = hashlib.sha256(buf.getvalue()).hexdigest()

    v1_shas = _canonical_raw_sha256_by_name()
    if shas["SYN_ADSL_v2"] != v1_shas["SYN_ADSL_v2"]:
        raise RuntimeError("SYN_ADSL_v2 SHA-256 diverged from SYN-ONCO-2026-v1 anchor!")
    return shas


def _parse_v2_manifest_strict(project: Project) -> Optional[Dict[str, Any]]:
    """
    Parse `project.synthetic_seed_manifest` into validated official v2 ID mappings and SHA-256 map.

    Returns `None` when the manifest is missing, malformed, has wrong version, has missing/extra/
    duplicate ID mappings, or has any missing/invalid/non-canonical `sha256` entry so callers fail
    closed (`HTTP 409 SYNTHETIC_V2_MANIFEST_INVALID`) instead of heuristically claiming or mutating
    user data.
    """
    raw_str = (project.synthetic_seed_manifest or "").strip()
    if not raw_str:
        return None
    try:
        parsed = json.loads(raw_str)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or type(parsed.get("version")) is not int or parsed.get("version") != 2:
        return None

    raw_map = parsed.get("raw")
    derived_map = parsed.get("derived")
    sha_map = parsed.get("sha256")
    cohort_draft_id = parsed.get("cohort_draft_id")
    cohort_script_id = parsed.get("cohort_script_id")
    if (
        not isinstance(raw_map, dict)
        or not isinstance(derived_map, dict)
        or not isinstance(sha_map, dict)
        or not isinstance(cohort_draft_id, str)
        or not cohort_draft_id.strip()
        or not isinstance(cohort_script_id, str)
        or not cohort_script_id.strip()
    ):
        return None

    expected_raw_keys = set(EXPECTED_V2_RAW_DATASETS)
    expected_derived_keys = set(EXPECTED_V2_DERIVED_DATASETS)
    expected_sha_keys = expected_raw_keys | expected_derived_keys
    if (
        set(raw_map.keys()) != expected_raw_keys
        or set(derived_map.keys()) != expected_derived_keys
        or set(sha_map.keys()) != expected_sha_keys
    ):
        return None

    clean_raw: Dict[str, str] = {}
    for name in EXPECTED_V2_RAW_DATASETS:
        val = raw_map.get(name)
        if not isinstance(val, str) or not val.strip():
            return None
        clean_raw[name] = val.strip()

    clean_derived: Dict[str, str] = {}
    for name in EXPECTED_V2_DERIVED_DATASETS:
        val = derived_map.get(name)
        if not isinstance(val, str) or not val.strip():
            return None
        clean_derived[name] = val.strip()

    all_ds_ids = list(clean_raw.values()) + list(clean_derived.values())
    if len(set(all_ds_ids)) != len(all_ds_ids):
        return None

    canonical_raw_shas = canonical_v2_raw_sha256_by_name()
    clean_shas: Dict[str, str] = {}
    for name in (*EXPECTED_V2_RAW_DATASETS, *EXPECTED_V2_DERIVED_DATASETS):
        val = sha_map.get(name)
        if not _is_valid_sha256_hex(val):
            return None
        if name in canonical_raw_shas and val != canonical_raw_shas[name]:
            return None
        clean_shas[name] = val

    return {
        "version": 2,
        "raw": clean_raw,
        "derived": clean_derived,
        "cohort_draft_id": cohort_draft_id.strip(),
        "cohort_script_id": cohort_script_id.strip(),
        "sha256": clean_shas,
    }


def _assert_manifest_asset_ownership_intact(
    session: Session,
    project_id: str,
    manifest: Dict[str, Any],
    upload_dir: Path,
) -> None:
    """
    Fail closed (`HTTP 409 SYNTHETIC_V2_ASSET_CONFLICT`) if ANY ID referenced in `manifest`
    resolves to an existing DB object (same-project or cross-project) whose project ownership,
    official reserved name, dataset type, study metadata, lineage, or canonical path does not
    strictly match the official v2 asset contract. Prevents a tampered/corrupted manifest from
    claiming, renaming, overwriting, or deleting a user asset.
    """
    resolved_upload_dir = upload_dir.resolve(strict=False)

    for raw_name, ds_id in manifest["raw"].items():
        ds = session.query(Dataset).filter(Dataset.id == ds_id).first()
        if ds is None:
            continue
        expected_folder = (resolved_upload_dir / ds_id).resolve(strict=False)
        expected_csv = (expected_folder / f"{raw_name}.csv").resolve(strict=False)
        folder_ok = bool(ds.folder_path) and Path(ds.folder_path).resolve(strict=False) == expected_folder
        files_ok = (
            len(ds.files) == 0
            or (
                len(ds.files) == 1
                and ds.files[0].file_name == f"{raw_name}.csv"
                and ds.files[0].original_name == f"{raw_name}.csv"
                and Path(ds.files[0].file_path).resolve(strict=False) == expected_csv
            )
        )
        if (
            ds.project_id != project_id
            or ds.name != raw_name
            or ds.type != DatasetType.RAW
            or ds.study_name != SYN_V2_STUDY_ID
            or not folder_ok
            or not files_ok
        ):
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_V2_ASSET_CONFLICT: Manifest RAW slot '{raw_name}' references existing "
                f"dataset id={ds_id} (name='{ds.name}', project_id='{ds.project_id}') that does "
                f"not match official v2 asset ownership. Refusing to claim or mutate user data.",
                code="SYNTHETIC_V2_ASSET_CONFLICT",
            )

    expected_adsl_id = manifest["raw"]["SYN_ADSL_v2"]
    expected_script_id = manifest["cohort_script_id"]
    for derived_name, ds_id in manifest["derived"].items():
        ds = session.query(Dataset).filter(Dataset.id == ds_id).first()
        if ds is None:
            continue
        expected_folder = (resolved_upload_dir / ds_id).resolve(strict=False)
        expected_csv = (expected_folder / f"{ds_id}.csv").resolve(strict=False)
        folder_ok = bool(ds.folder_path) and Path(ds.folder_path).resolve(strict=False) == expected_folder
        files_ok = (
            len(ds.files) == 0
            or (
                len(ds.files) == 1
                and ds.files[0].file_name == f"{ds_id}.csv"
                and Path(ds.files[0].file_path).resolve(strict=False) == expected_csv
            )
        )
        if (
            ds.project_id != project_id
            or ds.name != derived_name
            or ds.type != DatasetType.DERIVED
            or ds.study_name != SYN_V2_STUDY_ID
            or ds.source_dataset_id != expected_adsl_id
            or ds.script_id != expected_script_id
            or not folder_ok
            or not files_ok
        ):
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_V2_ASSET_CONFLICT: Manifest DERIVED slot '{derived_name}' references "
                f"existing dataset id={ds_id} (name='{ds.name}', project_id='{ds.project_id}') "
                f"that does not match official v2 asset ownership. Refusing to claim or mutate user data.",
                code="SYNTHETIC_V2_ASSET_CONFLICT",
            )

    sc = session.query(Script).filter(Script.id == expected_script_id).first()
    if sc is not None and (
        sc.project_id != project_id
        or sc.name != SYN_V2_COHORT_SCRIPT_NAME
        or (sc.language or "").strip().lower() != "python"
    ):
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_ASSET_CONFLICT: Manifest cohort_script_id={expected_script_id} "
            f"references existing script (name='{sc.name}', project_id='{sc.project_id}') "
            f"that does not match official v2 script ownership.",
            code="SYNTHETIC_V2_ASSET_CONFLICT",
        )

    expected_draft_id = manifest["cohort_draft_id"]
    draft = session.query(CohortDraft).filter(CohortDraft.id == expected_draft_id).first()
    if draft is not None and (
        draft.project_id != project_id
        or draft.name != SYN_V2_COHORT_DRAFT_NAME
        or draft.dataset_id != expected_adsl_id
        or draft.subject_key != "SUBJID"
    ):
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_ASSET_CONFLICT: Manifest cohort_draft_id={expected_draft_id} "
            f"references existing cohort draft (name='{draft.name}', project_id='{draft.project_id}') "
            f"that does not match official v2 cohort ownership.",
            code="SYNTHETIC_V2_ASSET_CONFLICT",
        )


def _assert_no_unregistered_v2_asset_collisions(
    session: Session,
    project_id: str,
    manifest: Optional[Dict[str, Any]],
) -> None:
    """
    Fail closed (`HTTP 409 SYNTHETIC_V2_ASSET_CONFLICT`) if any unregistered dataset, script,
    or cohort draft occupies a reserved official v2 name in `project_id`.
    """
    manifest_ds_ids = (
        set(manifest["raw"].values()) | set(manifest["derived"].values())
        if manifest is not None
        else set()
    )
    reserved_ds_names = set(EXPECTED_V2_RAW_DATASETS) | set(EXPECTED_V2_DERIVED_DATASETS)
    for ds in session.query(Dataset).filter(Dataset.project_id == project_id).all():
        if ds.id not in manifest_ds_ids and ds.name in reserved_ds_names:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_V2_ASSET_CONFLICT: Dataset '{ds.name}' (id={ds.id}) occupies a "
                f"reserved official v2 dataset name without manifest registration. "
                f"Refusing to delete, overwrite, or lock user dataset.",
                code="SYNTHETIC_V2_ASSET_CONFLICT",
            )

    manifest_script_id = manifest["cohort_script_id"] if manifest is not None else None
    for sc in session.query(Script).filter(Script.project_id == project_id).all():
        if sc.id != manifest_script_id and sc.name == SYN_V2_COHORT_SCRIPT_NAME:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_V2_ASSET_CONFLICT: Script '{sc.name}' (id={sc.id}) occupies the "
                f"reserved official v2 cohort script name without manifest registration. "
                f"Refusing to overwrite user script.",
                code="SYNTHETIC_V2_ASSET_CONFLICT",
            )

    manifest_draft_id = manifest["cohort_draft_id"] if manifest is not None else None
    for draft in session.query(CohortDraft).filter(CohortDraft.project_id == project_id).all():
        if draft.id != manifest_draft_id and draft.name == SYN_V2_COHORT_DRAFT_NAME:
            raise SyntheticSeedConflictError(
                f"SYNTHETIC_V2_ASSET_CONFLICT: CohortDraft '{draft.name}' (id={draft.id}) occupies "
                f"the reserved official v2 cohort draft name without manifest registration. "
                f"Refusing to overwrite user cohort draft.",
                code="SYNTHETIC_V2_ASSET_CONFLICT",
            )


def _assert_no_v2_name_conflict(session: Session) -> None:
    conflict = (
        session.query(Project)
        .filter(
            Project.name == SYN_V2_STUDY_ID,
            or_(
                Project.synthetic_seed_key.is_(None),
                Project.synthetic_seed_key != SYN_V2_SEED_KEY,
            ),
        )
        .first()
    )
    if conflict is not None:
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_PROJECT_NAME_CONFLICT: An existing non-synthetic project named "
            f"'{SYN_V2_STUDY_ID}' (id={conflict.id}) already exists. Refusing to overwrite or lock.",
            code="SYNTHETIC_V2_PROJECT_NAME_CONFLICT",
        )


def _purge_existing_v2_project(db: Session, project: Project, upload_dir: Path) -> None:
    """
    Strictly reserved for explicit CLI `reset=True` — NEVER called during HTTP or `reset=False` repair.
    """
    if project.synthetic_seed_key != SYN_V2_SEED_KEY:
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_PROJECT_NAME_CONFLICT: Refusing to purge non-v2 project '{project.name}'",
            code="SYNTHETIC_V2_PROJECT_NAME_CONFLICT",
        )
    datasets = db.query(Dataset).filter(Dataset.project_id == project.id).all()
    dataset_ids = [ds.id for ds in datasets]
    folders_to_clean = [Path(ds.folder_path) for ds in datasets if ds.folder_path]

    db.query(Report).filter(Report.project_id == project.id).delete(synchronize_session=False)
    db.query(CohortDateAdjudication).filter(
        CohortDateAdjudication.project_id == project.id
    ).delete(synchronize_session=False)
    db.query(CohortDraft).filter(CohortDraft.project_id == project.id).delete(
        synchronize_session=False
    )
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
    db.query(ScriptRevision).filter(ScriptRevision.project_id == project.id).delete(
        synchronize_session=False
    )
    db.delete(project)
    db.commit()
    _cleanup_registered_folders(folders_to_clean, upload_dir)


def _build_v2_summary_payload(
    *,
    session: Session,
    status: str,
    project: Project,
    raw_by_name: Dict[str, Dataset],
    derived_ds: Dataset,
    cohort_draft: CohortDraft,
    cohort_script: Script,
    locked_paths_count: int,
) -> Dict[str, Any]:
    adsl_ds = raw_by_name["SYN_ADSL_v2"]
    events_ds = raw_by_name["SYN_EVENTS_V2"]
    notes_ds = raw_by_name["SYN_NOTES_V2"]
    v1_adsl_v2_sha = _canonical_raw_sha256_by_name()["SYN_ADSL_v2"]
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
    return {
        "status": status,
        "synthetic_badge": SYN_DEMO_BADGE,
        "seed_key": SYN_V2_SEED_KEY,
        "project_id": project.id,
        "project_name": project.name,
        "dataset_count": len(all_datasets),
        "raw_datasets": [d.name for d in all_datasets if d.type == DatasetType.RAW],
        "derived_datasets": [d.name for d in all_datasets if d.type != DatasetType.RAW],
        "scripts": [s.name for s in all_scripts],
        "baseline_dataset_id": adsl_ds.id,
        "baseline_file_id": adsl_ds.files[0].id,
        "events_dataset_id": events_ds.id,
        "events_file_id": events_ds.files[0].id,
        "notes_dataset_id": notes_ds.id,
        "notes_file_id": notes_ds.files[0].id,
        "confirmed_cohort_draft_id": cohort_draft.id,
        "confirmed_cohort_script_id": cohort_script.id,
        "confirmed_dataset_id": derived_ds.id,
        "confirmed_file_id": derived_ds.files[0].id,
        "locked_paths_count": locked_paths_count,
        "v1_adsl_v2_sha256": v1_adsl_v2_sha,
    }


def _verify_complete_v2_seed(
    session: Session,
    project: Project,
    upload_dir: Path,
) -> Optional[Dict[str, Any]]:
    """
    Verify all official v2 manifest-registered assets, canonical SHA-256 digests, `#17` codebooks,
    legal F06 confirmation link, and `0o444`/`0o555` RAW locks.

    Raises `SyntheticSeedConflictError` (`HTTP 409`) immediately when `synthetic_seed_manifest`
    is invalid/corrupted or when any unregistered user asset collides with a reserved v2 name.
    Returns `None` only when the manifest is valid and an official manifest-bound asset needs
    in-place atomic repair.
    """
    if project.synthetic_seed_key != SYN_V2_SEED_KEY:
        return None

    manifest = _parse_v2_manifest_strict(project)
    if manifest is None:
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_MANIFEST_INVALID: Existing '{SYN_V2_STUDY_ID}' project ({project.id}) "
            f"has a missing or invalid v2 manifest. Refusing destructive rebuild to protect workspace data.",
            code="SYNTHETIC_V2_MANIFEST_INVALID",
        )
    _assert_no_unregistered_v2_asset_collisions(session, project.id, manifest)
    _assert_manifest_asset_ownership_intact(session, project.id, manifest, upload_dir)

    canonical_shas = canonical_v2_raw_sha256_by_name()
    codebook_by_raw = {
        "SYN_ADSL_v2": _adsl_codebook_specs(),
        "SYN_EVENTS_V2": _events_v2_codebook_specs(),
        "SYN_NOTES_V2": _notes_v2_codebook_specs(),
    }
    raw_by_name: Dict[str, Dataset] = {}
    for raw_name in EXPECTED_V2_RAW_DATASETS:
        raw_id = manifest["raw"][raw_name]
        expected_sha = manifest["sha256"].get(raw_name)
        if expected_sha != canonical_shas[raw_name]:
            return None
        ds = (
            session.query(Dataset)
            .filter(Dataset.id == raw_id, Dataset.project_id == project.id)
            .first()
        )
        if not _is_official_dataset_intact(
            ds,
            DatasetType.RAW,
            expected_name=raw_name,
            expected_folder=upload_dir / raw_id,
            expected_sha256=expected_sha,
        ):
            return None
        assert ds is not None
        if not _codebook_matches_specs(
            session,
            dataset_id=ds.id,
            file_id=ds.files[0].id,
            specs=codebook_by_raw[raw_name],
        ):
            return None
        raw_by_name[raw_name] = ds

    derived_name = EXPECTED_V2_DERIVED_DATASETS[0]
    derived_id = manifest["derived"][derived_name]
    derived_sha = manifest["sha256"].get(derived_name)
    derived_ds = (
        session.query(Dataset)
        .filter(Dataset.id == derived_id, Dataset.project_id == project.id)
        .first()
    )
    if not _is_official_dataset_intact(
        derived_ds,
        DatasetType.DERIVED,
        expected_name=derived_name,
        expected_folder=upload_dir / derived_id,
        expected_sha256=derived_sha,
    ):
        return None
    assert derived_ds is not None
    if derived_ds.is_stale or derived_ds.source_dataset_id != raw_by_name["SYN_ADSL_v2"].id:
        return None
    if not _codebook_matches_specs(
        session,
        dataset_id=derived_ds.id,
        file_id=derived_ds.files[0].id,
        specs=_adsl_codebook_specs(),
    ):
        return None

    cohort_draft = (
        session.query(CohortDraft)
        .filter(
            CohortDraft.id == manifest["cohort_draft_id"],
            CohortDraft.project_id == project.id,
        )
        .first()
    )
    cohort_script = (
        session.query(Script)
        .filter(
            Script.id == manifest["cohort_script_id"],
            Script.project_id == project.id,
        )
        .first()
    )
    if (
        cohort_draft is None
        or cohort_script is None
        or cohort_draft.status != "confirmed"
        or cohort_draft.confirmed_at is None
        or cohort_draft.confirmed_dataset_id != derived_ds.id
        or cohort_draft.confirmed_script_id != cohort_script.id
        or derived_ds.script_id != cohort_script.id
    ):
        return None

    guard = WorkspaceGuard(session, workspace_root=upload_dir)
    locked_paths: List[Path] = []
    for raw_name in EXPECTED_V2_RAW_DATASETS:
        raw_ds = raw_by_name[raw_name]
        locked_paths.extend(guard.lock_raw_dataset_files(dataset_id=raw_ds.id))
        csv_file = Path(raw_ds.files[0].file_path)
        folder = Path(raw_ds.folder_path)
        if stat.S_IMODE(csv_file.stat().st_mode) != 0o444:
            return None
        if stat.S_IMODE(folder.stat().st_mode) != 0o555:
            return None

    return _build_v2_summary_payload(
        session=session,
        status="already_seeded",
        project=project,
        raw_by_name=raw_by_name,
        derived_ds=derived_ds,
        cohort_draft=cohort_draft,
        cohort_script=cohort_script,
        locked_paths_count=len(locked_paths),
    )


def _load_cohort_context_with_upload_dir(
    db: Session,
    dataset: Dataset,
    *,
    file_id: Optional[str] = None,
    explicit_subject_key: Optional[str] = None,
    effective_upload_dir: Path,
) -> Any:
    """
    Invoke `CohortEngine.load_context(...)` while forwarding `upload_dir=effective_upload_dir.resolve()`
    whenever the active `CohortEngine.load_context` accepts `upload_dir` (e.g. integrated with `#64`
    `storage_guard` upload-root confinement), while staying 100% backward-compatible on `main@d4d38458`.
    """
    load_kwargs: Dict[str, Any] = {
        "file_id": file_id,
        "explicit_subject_key": explicit_subject_key,
    }
    params = inspect.signature(CohortEngine.load_context).parameters
    if "upload_dir" in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
    ):
        load_kwargs["upload_dir"] = effective_upload_dir.resolve()
    return CohortEngine.load_context(db, dataset, **load_kwargs)


def _seed_or_repair_v2_project_atomic(
    session: Session,
    *,
    upload_dir: Path,
    existing_project: Optional[Project] = None,
) -> Dict[str, Any]:
    """
    Stage-first, ID-preserving, single-transaction atomic seeding and in-place repair for
    `SYN-ONCO-2026-V2`.

    - Never deletes or recreates `existing_project`, and never touches user-added scripts,
      datasets, cohort drafts, reports, or conversations.
    - Fails closed (`HTTP 409`) if `existing_project` has an invalid manifest or unregistered
      asset name collision.
    - Executes a single final `session.commit()` after swapping staged folders and enforcing
      `0o444`/`0o555` RAW locks; any pre-commit failure rolls back DB and restores disk backups.
    """
    if existing_project is not None and existing_project.synthetic_seed_key != SYN_V2_SEED_KEY:
        raise SyntheticSeedConflictError(
            f"SYNTHETIC_V2_PROJECT_NAME_CONFLICT: Refusing to repair non-v2 project '{existing_project.name}'",
            code="SYNTHETIC_V2_PROJECT_NAME_CONFLICT",
        )

    staging_root = Path(tempfile.mkdtemp(prefix="icde-syn-v2-stage-"))
    swapped_targets: List[Tuple[Path, Optional[Path]]] = []
    pre_existing_intact_raw_ids: List[str] = []
    committed = False

    try:
        if existing_project is None:
            project = Project(
                id=str(uuid.uuid4()),
                name=SYN_V2_STUDY_ID,
                description=SYN_V2_PROJECT_DESCRIPTION,
                synthetic_seed_key=SYN_V2_SEED_KEY,
            )
            session.add(project)
            manifest: Dict[str, Any] = {
                "version": 2,
                "raw": {name: str(uuid.uuid4()) for name in EXPECTED_V2_RAW_DATASETS},
                "derived": {name: str(uuid.uuid4()) for name in EXPECTED_V2_DERIVED_DATASETS},
                "cohort_draft_id": str(uuid.uuid4()),
                "cohort_script_id": str(uuid.uuid4()),
                "sha256": {},
            }
        else:
            project = existing_project
            parsed_manifest = _parse_v2_manifest_strict(project)
            if parsed_manifest is None:
                raise SyntheticSeedConflictError(
                    f"SYNTHETIC_V2_MANIFEST_INVALID: Existing '{SYN_V2_STUDY_ID}' project ({project.id}) "
                    f"has a missing or invalid v2 manifest. Refusing destructive rebuild.",
                    code="SYNTHETIC_V2_MANIFEST_INVALID",
                )
            _assert_no_unregistered_v2_asset_collisions(session, project.id, parsed_manifest)
            _assert_manifest_asset_ownership_intact(session, project.id, parsed_manifest, upload_dir)
            manifest = parsed_manifest
            if SYN_DEMO_BADGE not in (project.description or ""):
                project.description = SYN_V2_PROJECT_DESCRIPTION

        session.flush()

        canonical_raw_shas = canonical_v2_raw_sha256_by_name()
        adsl_v2_df = _build_v2_adsl_dataframe()
        events_v2_df = _build_syn_events_v2_dataframe(adsl_v2_df)
        notes_v2_df = _build_syn_notes_v2_dataframe(adsl_v2_df)

        t_v2 = datetime(2026, 6, 15, 9, 0, 0)
        raw_defs = [
            (
                "SYN_ADSL_v2",
                "[SYNTHETIC DEMO] Subject-Level Analysis Dataset Full Snapshot v2.0 (N=120, identical SHA-256 to v1)",
                "v2.0",
                adsl_v2_df,
                _adsl_codebook_specs(),
            ),
            (
                "SYN_EVENTS_V2",
                "[SYNTHETIC DEMO] Longitudinal Structured Clinical Events v2 (YYYY-MM-DD & partial YYYY-MM)",
                "v2.0",
                events_v2_df,
                _events_v2_codebook_specs(),
            ),
            (
                "SYN_NOTES_V2",
                "[SYNTHETIC DEMO] Synthetic Clinical Progress Notes v2 with explicit free-text CLINICAL_NOTE for F07-R2",
                "v2.0",
                notes_v2_df,
                _notes_v2_codebook_specs(),
            ),
        ]

        raw_by_name: Dict[str, Dataset] = {}
        new_sha_map: Dict[str, str] = {}
        staged_raw_ids: List[str] = []

        for name, desc, ver, df, cb_specs in raw_defs:
            ds_id = manifest["raw"][name]
            target_folder = upload_dir / ds_id
            csv_filename = f"{name}.csv"
            target_csv = target_folder / csv_filename

            existing_ds = (
                session.query(Dataset)
                .filter(Dataset.id == ds_id, Dataset.project_id == project.id)
                .first()
                if existing_project is not None
                else None
            )
            recorded_sha = manifest["sha256"].get(name)
            canonical_sha = canonical_raw_shas[name]

            if (
                _is_valid_sha256_hex(recorded_sha)
                and recorded_sha == canonical_sha
                and _is_official_dataset_intact(
                    existing_ds,
                    DatasetType.RAW,
                    expected_name=name,
                    expected_folder=target_folder,
                    expected_sha256=canonical_sha,
                )
            ):
                assert existing_ds is not None
                pre_existing_intact_raw_ids.append(ds_id)
                existing_ds.description = desc
                existing_ds.study_name = SYN_V2_STUDY_ID
                existing_ds.version_name = ver
                existing_ds.crf_version = ver
                existing_ds.patient_id_column = "SUBJID"
                new_sha_map[name] = canonical_sha
                raw_ds_obj = existing_ds
                primary_file = existing_ds.files[0]
                if not _codebook_matches_specs(
                    session,
                    dataset_id=existing_ds.id,
                    file_id=primary_file.id,
                    specs=cb_specs,
                ):
                    _upsert_codebook_variables_no_commit(
                        session,
                        dataset_id=existing_ds.id,
                        file_id=primary_file.id,
                        column_info_json=primary_file.column_info or "[]",
                        specs=cb_specs,
                    )
            else:
                if existing_ds is not None and target_folder.exists():
                    pre_existing_intact_raw_ids.append(ds_id)

                staged_dir = staging_root / ds_id
                staged_dir.mkdir(parents=True, exist_ok=True)
                staged_csv = staged_dir / csv_filename
                df.to_csv(staged_csv, index=False)

                row_count, col_count, _, col_info_json = FileParser.parse_file(staged_csv)
                file_size = staged_csv.stat().st_size
                new_sha_map[name] = WorkspaceGuard.compute_sha256(staged_csv)
                staged_raw_ids.append(ds_id)

                if existing_ds is not None:
                    existing_ds.name = name
                    existing_ds.description = desc
                    existing_ds.type = DatasetType.RAW
                    existing_ds.project_id = project.id
                    existing_ds.study_name = SYN_V2_STUDY_ID
                    existing_ds.version_name = ver
                    existing_ds.crf_version = ver
                    existing_ds.patient_id_column = "SUBJID"
                    existing_ds.row_count = row_count
                    existing_ds.column_count = col_count
                    existing_ds.folder_path = str(target_folder)
                    existing_ds.file_count = 1
                    existing_ds.total_size = file_size
                    existing_ds.updated_at = datetime.utcnow()

                    if existing_ds.files:
                        primary_file = existing_ds.files[0]
                        primary_file.file_name = csv_filename
                        primary_file.original_name = csv_filename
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
                        primary_file = DatasetFile(
                            id=str(uuid.uuid4()),
                            dataset_id=ds_id,
                            file_name=csv_filename,
                            original_name=csv_filename,
                            file_path=str(target_csv),
                            file_type="csv",
                            file_size=file_size,
                            row_count=row_count,
                            column_count=col_count,
                            column_info=col_info_json,
                            parse_status="parsed",
                            created_at=t_v2,
                        )
                        session.add(primary_file)
                    raw_ds_obj = existing_ds
                else:
                    file_id = str(uuid.uuid4())
                    raw_ds_obj = Dataset(
                        id=ds_id,
                        name=name,
                        description=desc,
                        type=DatasetType.RAW,
                        project_id=project.id,
                        study_name=SYN_V2_STUDY_ID,
                        version_name=ver,
                        crf_version=ver,
                        patient_id_column="SUBJID",
                        row_count=row_count,
                        column_count=col_count,
                        folder_path=str(target_folder),
                        file_count=1,
                        total_size=file_size,
                        created_at=t_v2,
                        updated_at=t_v2,
                    )
                    session.add(raw_ds_obj)
                    primary_file = DatasetFile(
                        id=file_id,
                        dataset_id=ds_id,
                        file_name=csv_filename,
                        original_name=csv_filename,
                        file_path=str(target_csv),
                        file_type="csv",
                        file_size=file_size,
                        row_count=row_count,
                        column_count=col_count,
                        column_info=col_info_json,
                        parse_status="parsed",
                        created_at=t_v2,
                    )
                    session.add(primary_file)

                session.flush()
                _upsert_codebook_variables_no_commit(
                    session,
                    dataset_id=ds_id,
                    file_id=primary_file.id,
                    column_info_json=col_info_json,
                    specs=cb_specs,
                )

            raw_by_name[name] = raw_ds_obj

        session.flush()

        # Swap newly staged RAW directories into upload_dir & enforce 0o444/0o555 BEFORE F06 evaluation
        backup_root = staging_root / "_backups"
        for ds_id in staged_raw_ids:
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

        guard = WorkspaceGuard(session, workspace_root=upload_dir)
        locked_paths: List[Path] = []
        for raw_name in EXPECTED_V2_RAW_DATASETS:
            raw_id = manifest["raw"][raw_name]
            locked_paths.extend(guard.lock_raw_dataset_files(dataset_id=raw_id))
            raw_folder = upload_dir / raw_id
            raw_csv = raw_folder / f"{raw_name}.csv"
            if stat.S_IMODE(raw_csv.stat().st_mode) != 0o444:
                raise OSError(f"Failed to enforce 0o444 on {raw_csv}")
            if stat.S_IMODE(raw_folder.stat().st_mode) != 0o555:
                raise OSError(f"Failed to enforce 0o555 on {raw_folder}")

        adsl_v2_ds = raw_by_name["SYN_ADSL_v2"]
        adsl_v2_file = adsl_v2_ds.files[0]

        derived_name = EXPECTED_V2_DERIVED_DATASETS[0]
        derived_ds_id = manifest["derived"][derived_name]
        cohort_draft_id = manifest["cohort_draft_id"]
        cohort_script_id = manifest["cohort_script_id"]

        existing_derived = (
            session.query(Dataset)
            .filter(Dataset.id == derived_ds_id, Dataset.project_id == project.id)
            .first()
            if existing_project is not None
            else None
        )
        existing_draft = (
            session.query(CohortDraft)
            .filter(CohortDraft.id == cohort_draft_id, CohortDraft.project_id == project.id)
            .first()
            if existing_project is not None
            else None
        )
        existing_script = (
            session.query(Script)
            .filter(Script.id == cohort_script_id, Script.project_id == project.id)
            .first()
            if existing_project is not None
            else None
        )
        recorded_derived_sha = manifest["sha256"].get(derived_name)

        derived_intact = (
            adsl_v2_ds.id not in staged_raw_ids
            and _is_valid_sha256_hex(recorded_derived_sha)
            and _is_official_dataset_intact(
                existing_derived,
                DatasetType.DERIVED,
                expected_name=derived_name,
                expected_folder=upload_dir / derived_ds_id,
                expected_sha256=recorded_derived_sha,
            )
            and existing_derived is not None
            and not existing_derived.is_stale
            and existing_derived.source_dataset_id == adsl_v2_ds.id
            and existing_script is not None
            and existing_derived.script_id == existing_script.id
            and existing_draft is not None
            and existing_draft.status == "confirmed"
            and existing_draft.confirmed_at is not None
            and existing_draft.confirmed_dataset_id == existing_derived.id
            and existing_draft.confirmed_script_id == existing_script.id
        )

        if derived_intact:
            assert existing_derived is not None
            assert existing_draft is not None
            assert existing_script is not None
            assert recorded_derived_sha is not None
            derived_ds = existing_derived
            cohort_draft = existing_draft
            cohort_script = existing_script
            new_sha_map[derived_name] = recorded_derived_sha
            derived_file = derived_ds.files[0]
            if not _codebook_matches_specs(
                session,
                dataset_id=derived_ds.id,
                file_id=derived_file.id,
                specs=_adsl_codebook_specs(),
            ):
                _upsert_codebook_variables_no_commit(
                    session,
                    dataset_id=derived_ds.id,
                    file_id=derived_file.id,
                    column_info_json=derived_file.column_info or "[]",
                    specs=_adsl_codebook_specs(),
                )
        else:
            raw_snapshot = guard.snapshot_raw_files([adsl_v2_ds.id])
            ctx = _load_cohort_context_with_upload_dir(
                session,
                adsl_v2_ds,
                file_id=adsl_v2_file.id,
                explicit_subject_key="SUBJID",
                effective_upload_dir=upload_dir,
            )
            compiled_steps = CohortCompiler.compile_criteria(
                SYN_V2_COHORT_RAW_CRITERIA,
                ctx.column_specs,
                require_non_empty=True,
            )
            consort, _ = CohortEngine.evaluate_consort(ctx, compiled_steps, adjudications=[])
            if (
                not consort.conservation_holds
                or consort.total_pending_adjudication_count != 0
                or consort.n_final <= 0
            ):
                raise RuntimeError(
                    "Legal F06 cohort preflight failed on SYN_ADSL_v2 "
                    f"(conservation={consort.conservation_holds}, pending={consort.total_pending_adjudication_count}, "
                    f"n_final={consort.n_final})"
                )

            if existing_draft is not None:
                cohort_draft = existing_draft
                cohort_draft.dataset_id = adsl_v2_ds.id
                cohort_draft.file_id = adsl_v2_file.id
                cohort_draft.name = SYN_V2_COHORT_DRAFT_NAME
                cohort_draft.description = (
                    "[SYNTHETIC DEMO] Legal F06 confirmed Full Analysis Set from SYN_ADSL_v2 "
                    "(RANDFL == 'Y', excluding PPROTFL == 'Y')"
                )
                cohort_draft.subject_key = "SUBJID"
                cohort_draft.criteria_json = [step.model_dump() for step in consort.normalized_criteria]
                cohort_draft.nl_prompt = "纳入已随机受试者(RANDFL=Y)，排除重大方案偏离(PPROTFL=Y)"
                cohort_draft.status = "draft"
            else:
                cohort_draft = CohortDraft(
                    id=cohort_draft_id,
                    project_id=project.id,
                    dataset_id=adsl_v2_ds.id,
                    file_id=adsl_v2_file.id,
                    name=SYN_V2_COHORT_DRAFT_NAME,
                    description=(
                        "[SYNTHETIC DEMO] Legal F06 confirmed Full Analysis Set from SYN_ADSL_v2 "
                        "(RANDFL == 'Y', excluding PPROTFL == 'Y')"
                    ),
                    subject_key="SUBJID",
                    criteria_json=[step.model_dump() for step in consort.normalized_criteria],
                    nl_prompt="纳入已随机受试者(RANDFL=Y)，排除重大方案偏离(PPROTFL=Y)",
                    status="draft",
                )
                session.add(cohort_draft)
            session.flush()

            python_code = CohortEngine.generate_cohort_python_script(
                ctx=ctx,
                compiled_steps=compiled_steps,
                active_adjudications={},
                draft_name=cohort_draft.name,
            )
            if existing_script is not None:
                cohort_script = existing_script
                cohort_script.name = SYN_V2_COHORT_SCRIPT_NAME
                cohort_script.display_name = "Cohort: SYN-V2 FAS Confirmed Cohort"
                cohort_script.description = (
                    f"CONSORT cohort derivation from 'SYN_ADSL_v2' "
                    f"(N0={consort.n0} -> N_final={consort.n_final})"
                )
                cohort_script.input_requirements = "Source dataset 'SYN_ADSL_v2' with primary key 'SUBJID'"
                cohort_script.output_description = (
                    f"Derived confirmed cohort 'SYN_ADSL_V2_FAS_CONFIRMED' ({consort.n_final}/{consort.n0} subjects)"
                )
                ScriptRevisionService.record_edit_if_changed(session, cohort_script, python_code)
            else:
                cohort_script = Script(
                    id=cohort_script_id,
                    project_id=project.id,
                    name=SYN_V2_COHORT_SCRIPT_NAME,
                    display_name="Cohort: SYN-V2 FAS Confirmed Cohort",
                    description=(
                        f"CONSORT cohort derivation from 'SYN_ADSL_v2' "
                        f"(N0={consort.n0} -> N_final={consort.n_final})"
                    ),
                    language="python",
                    code=python_code,
                    current_revision_number=1,
                    code_sha256=compute_code_sha256(python_code),
                    input_requirements="Source dataset 'SYN_ADSL_v2' with primary key 'SUBJID'",
                    output_description=(
                        f"Derived confirmed cohort 'SYN_ADSL_V2_FAS_CONFIRMED' ({consort.n_final}/{consort.n0} subjects)"
                    ),
                    created_by="user",
                    created_from_prompt=cohort_draft.nl_prompt,
                    version=1,
                )
                session.add(cohort_script)
                ScriptRevisionService.ensure_initial_revision(session, cohort_script)
            session.flush()

            exec_res = ScriptExecutor().execute_and_save(
                script=cohort_script,
                source_dataset=adsl_v2_ds,
                output_name=derived_name,
                output_dir=staging_root,
                db=session,
                dataset_id=derived_ds_id,
                existing_dataset=existing_derived,
                input_path_override=Path(adsl_v2_file.file_path),
                final_output_dir=upload_dir,
                commit=False,
            )
            if not exec_res.success or exec_res.dataset is None or exec_res.output_df is None:
                raise RuntimeError(
                    f"Failed legal F06 subprocess execution for {derived_name}: {exec_res.error}"
                )

            actual_subjids = [str(x).strip() for x in exec_res.output_df["SUBJID"].tolist()]
            if actual_subjids != consort.final_subject_ids:
                raise RuntimeError(
                    "Legal F06 cohort reproducibility mismatch between CONSORT preview and subprocess output"
                )

            ScriptRevisionService.lock_dataset_lineage_to_script(
                session,
                child_dataset_id=derived_ds_id,
                script=cohort_script,
                commit=False,
            )

            staged_derived_dir = staging_root / derived_ds_id
            staged_derived_csv = staged_derived_dir / f"{derived_ds_id}.csv"
            new_sha_map[derived_name] = WorkspaceGuard.compute_sha256(staged_derived_csv)

            derived_target_dir = upload_dir / derived_ds_id
            derived_backup_dir: Optional[Path] = None
            if derived_target_dir.exists() or derived_target_dir.is_symlink():
                WorkspaceGuard.unlock_for_deletion(derived_target_dir)
                backup_root.mkdir(parents=True, exist_ok=True)
                derived_backup_dir = backup_root / derived_ds_id
                shutil.move(str(derived_target_dir), str(derived_backup_dir))
            swapped_targets.append((derived_target_dir, derived_backup_dir))
            shutil.move(str(staged_derived_dir), str(derived_target_dir))

            derived_ds = exec_res.dataset
            derived_ds.patient_id_column = "SUBJID"
            derived_ds.study_name = SYN_V2_STUDY_ID
            derived_ds.version_name = "v2.0"
            derived_ds.is_stale = False
            derived_ds.stale_reason = None
            derived_file = derived_ds.files[0]
            _upsert_codebook_variables_no_commit(
                session,
                dataset_id=derived_ds.id,
                file_id=derived_file.id,
                column_info_json=derived_file.column_info or "[]",
                specs=_adsl_codebook_specs(),
            )

            now_utc = datetime.utcnow()
            cohort_draft.status = "confirmed"
            cohort_draft.confirmed_dataset_id = derived_ds.id
            cohort_draft.confirmed_script_id = cohort_script.id
            cohort_draft.confirmed_at = now_utc
            cohort_draft.updated_at = now_utc

            guard.verify_raw_files_unchanged(raw_snapshot)

        persisted_manifest = {
            "version": 2,
            "raw": manifest["raw"],
            "derived": manifest["derived"],
            "cohort_draft_id": cohort_draft.id,
            "cohort_script_id": cohort_script.id,
            "sha256": new_sha_map,
        }
        project.synthetic_seed_manifest = json.dumps(
            persisted_manifest,
            ensure_ascii=False,
            sort_keys=True,
        )
        session.flush()

        summary_payload = _build_v2_summary_payload(
            session=session,
            status="seeded",
            project=project,
            raw_by_name=raw_by_name,
            derived_ds=derived_ds,
            cohort_draft=cohort_draft,
            cohort_script=cohort_script,
            locked_paths_count=len(locked_paths),
        )

        session.commit()
        committed = True

        if backup_root.exists():
            try:
                WorkspaceGuard.unlock_for_deletion(backup_root)
                shutil.rmtree(backup_root)
            except OSError as cleanup_exc:
                logger.warning("Post-commit v2 backup cleanup warning: %s", cleanup_exc)

        return summary_payload
    except Exception:
        if not committed:
            session.rollback()
            for target_dir, backup_dir in reversed(swapped_targets):
                _cleanup_registered_folders([target_dir], upload_dir)
                if backup_dir is not None and (backup_dir.exists() or backup_dir.is_symlink()):
                    shutil.move(str(backup_dir), str(target_dir))
            if existing_project is not None and pre_existing_intact_raw_ids:
                restore_guard = WorkspaceGuard(session, workspace_root=upload_dir)
                for raw_id in pre_existing_intact_raw_ids:
                    try:
                        restore_guard.lock_raw_dataset_files(dataset_id=raw_id)
                    except OSError as relock_exc:
                        logger.warning("Pre-commit rollback v2 re-lock warning for %s: %s", raw_id, relock_exc)
        raise
    finally:
        if staging_root.exists():
            try:
                WorkspaceGuard.unlock_for_deletion(staging_root)
                shutil.rmtree(staging_root)
            except OSError as exc:
                logger.warning("Staging v2 cleanup warning: %s", exc)


def _execute_v2_seed_locked(
    session: Session,
    effective_upload_dir: Path,
    reset: bool,
) -> Dict[str, Any]:
    last_db_err: Optional[Exception] = None
    for attempt in range(4):
        try:
            session.expire_all()
            _assert_no_v2_name_conflict(session)

            existing = (
                session.query(Project)
                .filter(Project.synthetic_seed_key == SYN_V2_SEED_KEY)
                .first()
            )
            if existing is not None and not reset:
                verified = _verify_complete_v2_seed(session, existing, effective_upload_dir)
                if verified is not None:
                    return verified
                # In-place, ID-preserving, single-commit atomic repair (zero user asset deletion)
                return _seed_or_repair_v2_project_atomic(
                    session,
                    upload_dir=effective_upload_dir,
                    existing_project=existing,
                )

            if existing is not None and reset:
                _purge_existing_v2_project(session, existing, effective_upload_dir)
                existing = None

            return _seed_or_repair_v2_project_atomic(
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
                .filter(Project.synthetic_seed_key == SYN_V2_SEED_KEY)
                .first()
            )
            if winner is not None and not reset:
                verified = _verify_complete_v2_seed(session, winner, effective_upload_dir)
                if verified is not None:
                    return verified

    if last_db_err is not None:
        raise last_db_err
    raise RuntimeError("Failed to seed synthetic demo v2 project after retries")


def seed_synthetic_trial_v2_data(
    *,
    db: Optional[Session] = None,
    upload_dir: Optional[Path] = None,
    reset: bool = False,
) -> Dict[str, Any]:
    """
    Idempotently seed or atomically repair the `SYN-ONCO-2026-V2` extended synthetic demo project:
    - `SYN_ADSL_v2` (identical SHA-256 to `SYN-ONCO-2026-v1`),
    - `SYN_EVENTS_V2` (`YYYY-MM-DD` & partial `YYYY-MM`),
    - `SYN_NOTES_V2` (`YYYY-MM-DD`, partial `YYYY-MM`, explicit free-text `CLINICAL_NOTE`),
    - Legal F06 confirmed demo cohort (`SYN_ADSL_V2_FAS_CONFIRMED`) ready for F08 & F10-R1a.
    """
    with _SEED_V2_LOCK:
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
        effective_upload_dir = effective_upload_dir.resolve()

        try:
            with _cross_process_v2_seed_lock(effective_upload_dir, session):
                return _execute_v2_seed_locked(session, effective_upload_dir, reset)
        finally:
            if owns_session:
                session.close()
