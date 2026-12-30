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
from . import redteam as slice2_redteam
from . import slice2


class DiagnosticParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.arguments", "valid subcommand and arguments", message, "Review --help and supply a signed synthetic fixture and new output path.")


def main(argv: list[str] | None = None) -> int:
    parser = DiagnosticParser(description="T147 synthetic-only, offline literature pseudo-IPD Slice 1. SYNTHETIC_FIXTURE=true; watermarks=[SYNTHETIC_ONLY, NOT_FOR_CLINICAL_DECISION].", epilog=DISCLAIMER)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("generate", "demo"):
        command = sub.add_parser(name)
        command.add_argument("--output", type=Path, required=True, help="New Replay Bundle directory")
        command.add_argument("--fixture", type=Path)
        command.add_argument("--metric-id")
        command.add_argument("--seed", type=int)
        command.add_argument("--literature-id", choices=sorted(slice2.FIXTURES))
    replay_command = sub.add_parser("replay")
    replay_command.add_argument("--bundle", type=Path, required=True)
    backcalc_command = sub.add_parser("backcalc")
    backcalc_command.add_argument("--csv", type=Path)
    backcalc_command.add_argument("--bundle", type=Path)
    backcalc_command.add_argument("--fixture", type=Path)
    redteam_command = sub.add_parser("redteam")
    redteam_command.add_argument("--output", type=Path, required=True)
    try:
        args = parser.parse_args(argv)
        def fixture_id(path: Path) -> str | None:
            raw = slice2.read_input_bytes(path)
            try:
                probe = json.loads(raw)
            except ValueError:
                # Preserve the existing Slice 1 malformed-fixture diagnostic.
                return None
            return probe.get("literature_id") if isinstance(probe, dict) else None

        if args.command in ("generate", "demo"):
            if args.literature_id and args.fixture is not None:
                raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.fixture", "one of --literature-id or --fixture", "both supplied", "Select exactly one signed synthetic fixture.")
            fixture_path = slice2.FIXTURES[args.literature_id] if args.literature_id else args.fixture or FIXTURE_PATH
            selected_id = args.literature_id or fixture_id(fixture_path)
            if selected_id in slice2.FIXTURES:
                generated = slice2.generate(args.output, fixture_path, args.metric_id or VERIFIED_METRIC, args.seed)
            else:
                generated = generate(args.output, fixture_path, args.metric_id or VERIFIED_METRIC, args.seed if args.seed is not None else 2026122691)
            result = {"status": "PASS", "command": args.command, **generated}
            if args.command == "demo":
                result["replay"] = (slice2.replay(args.output) if slice2.is_slice2_bundle(args.output) else replay(args.output))["verdict"]
        elif args.command == "replay":
            result = {"status": "PASS", "command": "replay", **(slice2.replay(args.bundle) if slice2.is_slice2_bundle(args.bundle) else replay(args.bundle))}
        elif args.command == "backcalc":
            if args.bundle:
                receipt = slice2.backcalc_bundle(args.bundle)
            elif args.csv:
                csv_data = slice2.read_input_bytes(args.csv)
                fixture_path = args.fixture or FIXTURE_PATH
                selected_id = fixture_id(fixture_path)
                if selected_id == "SYN-PSEUDO-LIT-002":
                    receipt = slice2.backcalc_002(csv_data, slice2.load_fixture(fixture_path))
                elif selected_id == "SYN-PSEUDO-LIT-003":
                    raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.backcalc", "--bundle for three-table fixture", "--csv", "Provide the complete signed 003 bundle.")
                else:
                    fixture = load_fixture(fixture_path)
                    receipt = verify_csv(csv_data, fixture)
            else:
                raise GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.backcalc", "--csv or --bundle", "neither supplied", "Supply a synthetic CSV or Slice 2 Replay Bundle.")
            result = {"status": "PASS", "command": "backcalc", "receipt": receipt}
        else:
            result = {"status": "PASS", "command": "redteam", **slice2_redteam.run(args.output)}
        print(json.dumps(output_envelope(disclaimer=DISCLAIMER, **result), ensure_ascii=False, sort_keys=True, allow_nan=False))
        return 0
    except GateError as exc:
        payload = output_envelope(status="HALT", passed=False, disclaimer=DISCLAIMER, diagnostic=exc.diagnostic)
        rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        print(rendered, file=sys.stderr)
        print(rendered)
        return 2
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, AttributeError, IndexError) as exc:
        diagnostic = GateError("CTR_SCHEMA_INVALID", "VD-MVP-02", "CTR-R01", "cli.input", "valid signed fixture, CSV, and arguments", str(exc), "Inspect the supplied synthetic input shape and rerun with a fresh bundle path.").diagnostic
        payload = output_envelope(status="HALT", passed=False, disclaimer=DISCLAIMER, diagnostic=diagnostic)
        rendered = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        print(rendered, file=sys.stderr)
        print(rendered)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
