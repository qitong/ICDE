#!/usr/bin/env python3
"""
CLI wrapper around `app.services.synthetic_demo_seeder` for seeding the
idempotent 100% Synthetic (`SYN-*`) Oncology Trial suite (`SYN-ONCO-2026`).

Usage (from `backend/`):
    python -m scripts.seed_syn_trial_data
    python -m scripts.seed_syn_trial_data --reset
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

# Ensure `backend/` is importable when invoked directly
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.synthetic_demo_seeder import (  # noqa: E402
    SYN_DEMO_BADGE,
    SYN_PROJECT_DESCRIPTION,
    SYN_SEED,
    SYN_SEED_KEY,
    SYN_STUDY_ID,
    SyntheticSeedConflictError,
    _build_adae_dataframe,
    _build_adlb_dataframe,
    _build_adsl_dataframe,
    _create_raw_csv_dataset,
    _purge_existing_syn_project,
    _upsert_syn_scripts,
    seed_synthetic_trial_data,
)
from app.services.synthetic_demo_v2_seeder import (  # noqa: E402
    SYN_V2_SEED_KEY,
    SYN_V2_STUDY_ID,
    seed_synthetic_trial_v2_data,
)

__all__ = [
    "SYN_DEMO_BADGE",
    "SYN_PROJECT_DESCRIPTION",
    "SYN_SEED",
    "SYN_SEED_KEY",
    "SYN_STUDY_ID",
    "SYN_V2_SEED_KEY",
    "SYN_V2_STUDY_ID",
    "SyntheticSeedConflictError",
    "_build_adae_dataframe",
    "_build_adlb_dataframe",
    "_build_adsl_dataframe",
    "_create_raw_csv_dataset",
    "_purge_existing_syn_project",
    "_upsert_syn_scripts",
    "seed_synthetic_trial_data",
    "seed_synthetic_trial_v2_data",
    "main",
]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Seed deterministic 100% synthetic SYN-ONCO-2026 (v1) and optional v2 extended trial data."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Unlock and recreate selected synthetic demo datasets if already present.",
    )
    parser.add_argument(
        "--include-v2",
        action="store_true",
        help="Also seed SYN-ONCO-2026-V2 extended fixtures (SYN_EVENTS_V2, SYN_NOTES_V2, legal F06 cohort).",
    )
    parser.add_argument(
        "--v2-only",
        action="store_true",
        help="Seed only SYN-ONCO-2026-V2 extended fixtures without modifying SYN-ONCO-2026 (v1).",
    )
    args = parser.parse_args(argv)

    if args.v2_only:
        summary = seed_synthetic_trial_v2_data(reset=args.reset)
        print(json.dumps(summary, indent=2))
        return 0

    v1_summary = seed_synthetic_trial_data(reset=args.reset)
    if args.include_v2:
        v2_summary = seed_synthetic_trial_v2_data(reset=args.reset)
        print(json.dumps({"v1": v1_summary, "v2": v2_summary}, indent=2))
    else:
        print(json.dumps(v1_summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
