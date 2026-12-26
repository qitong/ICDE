"""Run: python3 -m backend.app.experimental.vibe_lit_ipd demo --output /tmp/t147-demo."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import DISCLAIMER
from .backcalc import verify_csv
from .common import GateError, output_envelope
from .pipeline import FIXTURE_PATH, VERIFIED_METRIC, generate, load_fixture, replay


class DiagnosticParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.arguments", "valid subcommand and arguments", message, "Review --help and supply a signed synthetic fixture and new output path.")


def main(argv: list[str] | None = None) -> int:
    parser = DiagnosticParser(description="T147 synthetic-only, offline literature pseudo-IPD Slice 1. SYNTHETIC_FIXTURE=true; watermarks=[SYNTHETIC_ONLY, NOT_FOR_CLINICAL_DECISION].", epilog=DISCLAIMER)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("generate", "demo"):
        command = sub.add_parser(name)
        command.add_argument("--output", type=Path, required=True, help="New Replay Bundle directory")
        command.add_argument("--fixture", type=Path, default=FIXTURE_PATH)
        command.add_argument("--metric-id", default=VERIFIED_METRIC)
        command.add_argument("--seed", type=int, default=2026122691)
    replay_command = sub.add_parser("replay")
    replay_command.add_argument("--bundle", type=Path, required=True)
    backcalc_command = sub.add_parser("backcalc")
    backcalc_command.add_argument("--csv", type=Path, required=True)
    backcalc_command.add_argument("--fixture", type=Path, default=FIXTURE_PATH)
    try:
        args = parser.parse_args(argv)
        if args.command in ("generate", "demo"):
            generated = generate(args.output, args.fixture, args.metric_id, args.seed)
            result = {"status": "PASS", "command": args.command, **generated}
            if args.command == "demo":
                result["replay"] = replay(args.output)["verdict"]
        elif args.command == "replay":
            result = {"status": "PASS", "command": "replay", **replay(args.bundle)}
        else:
            fixture = load_fixture(args.fixture)
            receipt = verify_csv(args.csv.read_bytes(), fixture)
            result = {"status": "PASS", "command": "backcalc", "receipt": receipt}
        print(json.dumps(output_envelope(disclaimer=DISCLAIMER, **result), ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    except GateError as exc:
        payload = output_envelope(status="HALT", passed=False, disclaimer=DISCLAIMER, diagnostic=exc.diagnostic)
        rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        print(rendered, file=sys.stderr)
        print(rendered)
        return 2
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
        diagnostic = GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.input", "valid signed fixture, CSV, and arguments", str(exc), "Inspect the supplied synthetic input shape and rerun with a fresh bundle path.").diagnostic
        payload = output_envelope(status="HALT", passed=False, disclaimer=DISCLAIMER, diagnostic=diagnostic)
        rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        print(rendered, file=sys.stderr)
        print(rendered)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
