#!/usr/bin/env python3
"""
Thin CLI wrapper around `seed_synthetic_lineage_demo` (`qitong/ICDE#22` minimal sub-scope).

Usage (from `backend/`):
    python -m scripts.seed_syn_lineage_demo
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import List, Optional

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.services.synthetic_lineage_demo_seeder import (  # noqa: E402
    LineageDemoConflictError,
    seed_synthetic_lineage_demo,
)


def main(argv: Optional[List[str]] = None) -> int:
    _ = argv
    try:
        summary = seed_synthetic_lineage_demo()
    except LineageDemoConflictError as exc:
        print(json.dumps(exc.to_payload(), indent=2), file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
