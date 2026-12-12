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

__all__ = [
    "SYN_DEMO_BADGE",
    "SYN_PROJECT_DESCRIPTION",
    "SYN_SEED",
    "SYN_SEED_KEY",
    "SYN_STUDY_ID",
    "SyntheticSeedConflictError",
    "_build_adae_dataframe",
    "_build_adlb_dataframe",
    "_build_adsl_dataframe",
    "_create_raw_csv_dataset",
    "_purge_existing_syn_project",
    "_upsert_syn_scripts",
    "seed_synthetic_trial_data",
    "main",
]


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
