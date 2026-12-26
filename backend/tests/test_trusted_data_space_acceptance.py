"""
Automated verification tests for ICDE Trusted Data Space 100% Synthetic (`SYN-*`)
module-level acceptance bundle and 4-step end-to-end suite (`TDS-SYN-01` .. `TDS-SYN-04`),
including Codex R1 hardening regressions:
- P1-1: True zero host `DATABASE_URL` / `ICDE_UPLOAD_DIR` / `LLM_SECRET_KEY_FILE` creation in CLI subprocesses
        and clean global engine/SessionLocal restoration in pre-imported `pytest` processes.
- P1-2: Zero personal paths (macOS/Linux user home directories, Windows drive paths) and zero secrets in CLI
        `stdout`/`stderr` across both normal runs (silencing `file_parser.py` date warnings) and failures.
- P2-1: Explicit recursive `0o444`/`0o555` unlock, non-silent `rmtree(ignore_errors=False)`, and post-delete assertion.
- P2-2: Full `sqlite_master` all-table row/content SHA-256 snapshot and recursive upload file SHA-256 snapshot
        equality across `ICDE_TRIAL_MODE=1` unauthenticated `HTTP 401` write attempts.
- P2-3: Per-table `0o444` file mode & `0o555` directory mode verification across all 3 `SYN-LINEAGE-DEMO` RAW tables.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import warnings
import zipfile

import pytest

import app.config as app_config
import app.database as app_database
import scripts.run_trusted_data_space_acceptance as tds_script
from scripts.run_trusted_data_space_acceptance import (
    DEFAULT_BASELINE_COMMIT,
    EXPECTED_LINEAGE_DEMO_RAW_TABLES,
    SYN_BAD_CODEBOOK_FILENAME,
    SYN_TDS_CSV_FILENAME,
    SYN_VALID_CODEBOOK_FILENAME,
    _suppress_and_sanitize_warnings,
    _unlock_and_remove_temp_tree,
    build_synthetic_bundle,
    main as cli_main,
    run_acceptance_suite,
    sanitize_diagnostic_output,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
SCRIPT_PATH = BACKEND_DIR / "scripts" / "run_trusted_data_space_acceptance.py"
WORKSPACE_UPLOADS_DIR = BACKEND_DIR / "uploads"
SUBJID_RE = re.compile(r"^SYN-SUBJ-\d{4}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MACOS_HOME_MARKER = "/" + "Users" + "/"
LINUX_HOME_MARKER = "/" + "home" + "/"
API_KEY_MARKER = "s" + "k-"


class TestTrustedDataSpaceSyntheticBundle:
    """Verify deterministic `SYN-*` bundle generation, SHA-256 manifest, and zero leaks."""

    def test_deterministic_bundle_manifest_subjects_and_zero_personal_paths(
        self, tmp_path: Path
    ) -> None:
        zip_a = tmp_path / "out_a" / "SYN-ICDE-TDS.zip"
        zip_b = tmp_path / "out_b" / "SYN-ICDE-TDS.zip"

        summary_a = build_synthetic_bundle(zip_a, DEFAULT_BASELINE_COMMIT)
        summary_b = build_synthetic_bundle(zip_b, DEFAULT_BASELINE_COMMIT)

        assert zip_a.is_file() and zip_b.is_file()
        bytes_a = zip_a.read_bytes()
        bytes_b = zip_b.read_bytes()
        assert bytes_a == bytes_b
        assert summary_a["zip_sha256"] == summary_b["zip_sha256"]
        assert summary_a["zip_sha256"] == hashlib.sha256(bytes_a).hexdigest()
        serialized_summary = json.dumps(summary_a, ensure_ascii=False)
        assert MACOS_HOME_MARKER not in serialized_summary
        assert LINUX_HOME_MARKER not in serialized_summary

        with zipfile.ZipFile(zip_a, "r") as zf:
            names = zf.namelist()
            assert set(names) == {
                "README.md",
                SYN_TDS_CSV_FILENAME,
                SYN_VALID_CODEBOOK_FILENAME,
                SYN_BAD_CODEBOOK_FILENAME,
                "manifest.json",
            }

            for member_name in names:
                raw_member = zf.read(member_name).decode("utf-8")
                assert MACOS_HOME_MARKER not in raw_member, (
                    f"Personal path marker leaked in {member_name}"
                )
                assert LINUX_HOME_MARKER not in raw_member, (
                    f"Linux home marker leaked in {member_name}"
                )
                assert API_KEY_MARKER not in raw_member, (
                    f"Secret key prefix leaked in {member_name}"
                )
                assert "Bearer " not in raw_member
                assert "ICDE_AUTH_TOKEN=" not in raw_member

            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            assert manifest["base_commit_sha"] == DEFAULT_BASELINE_COMMIT
            attestation = manifest["synthetic_attestation"]
            assert attestation["is_100_percent_synthetic"] is True
            assert attestation["contains_real_patient_data"] is False
            assert attestation["contains_personal_paths_or_secrets"] is False

            manifest_files = {entry["filename"]: entry for entry in manifest["files"]}
            assert set(manifest_files.keys()) == {
                "README.md",
                SYN_TDS_CSV_FILENAME,
                SYN_VALID_CODEBOOK_FILENAME,
                SYN_BAD_CODEBOOK_FILENAME,
            }

            for fname, entry in manifest_files.items():
                member_bytes = zf.read(fname)
                assert len(member_bytes) == entry["bytes"]
                assert hashlib.sha256(member_bytes).hexdigest() == entry["sha256"]

            csv_text = zf.read(SYN_TDS_CSV_FILENAME).decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(csv_text)))
            assert len(rows) == 20
            assert manifest_files[SYN_TDS_CSV_FILENAME]["rows"] == 20
            assert all(SUBJID_RE.fullmatch(r["SUBJID"]) for r in rows)
            assert sum(1 for r in rows if r["AGE"] == "") == 3
            assert sum(1 for r in rows if r["ECOG"] == "UNK") == 2

            bad_cb = json.loads(zf.read(SYN_BAD_CODEBOOK_FILENAME).decode("utf-8"))
            bad_cols = [v["column_name"] for v in bad_cb["variables"]]
            assert "AGE" in bad_cols
            assert "NON_EXISTENT_BIOMARKER" in bad_cols


class TestTrustedDataSpaceAcceptanceSuite:
    """Verify end-to-end `TDS-SYN-01..04` execution, zero host side-effects, and R1 hardenings."""

    def test_run_acceptance_suite_in_process_restores_globals_and_verifies_r1_assertions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Scope temporary-directory leak detection to this test process. Other
        # worktrees may run the same acceptance suite concurrently on the host.
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        uploads_before = (
            sorted(p.name for p in WORKSPACE_UPLOADS_DIR.iterdir())
            if WORKSPACE_UPLOADS_DIR.exists()
            else []
        )
        sys_tmp = Path(tempfile.gettempdir()).resolve()
        tds_tmp_before = {p.name for p in sys_tmp.glob("icde_tds_syn_*")}

        prev_engine = app_database.engine
        prev_session_local = app_database.SessionLocal
        prev_cfg_upload = app_config.UPLOAD_DIR

        bundle_path = tmp_path / "SYN-ICDE-TDS-test.zip"
        receipt_path = tmp_path / "tds-acceptance-receipt.json"

        exit_code = cli_main(
            [
                "--bundle-out",
                str(bundle_path),
                "--receipt-out",
                str(receipt_path),
                "--base-commit",
                DEFAULT_BASELINE_COMMIT,
            ]
        )
        assert exit_code == 0
        assert bundle_path.is_file()
        assert receipt_path.is_file()

        # Verify in-process globals were restored identically
        assert app_database.engine is prev_engine
        assert app_database.SessionLocal is prev_session_local
        assert app_config.UPLOAD_DIR == prev_cfg_upload

        raw_receipt_text = receipt_path.read_text(encoding="utf-8")
        assert MACOS_HOME_MARKER not in raw_receipt_text
        assert LINUX_HOME_MARKER not in raw_receipt_text
        assert API_KEY_MARKER not in raw_receipt_text
        assert "Bearer " not in raw_receipt_text

        receipt = json.loads(raw_receipt_text)
        assert receipt["overall_status"] == "passed"
        assert receipt["scenario_count"] == 4
        scenarios = {s["scenario_id"]: s for s in receipt["scenarios"]}
        assert list(scenarios.keys()) == [
            "TDS-SYN-01",
            "TDS-SYN-02",
            "TDS-SYN-03",
            "TDS-SYN-04",
        ]
        assert all(s["status"] == "passed" for s in scenarios.values())

        # Verify P2-3: All 3 SYN-LINEAGE-DEMO RAW tables checked at 0o444 / 0o555 with 64-hex SHA-256
        s3_ev = scenarios["TDS-SYN-03"]["http_evidence"]
        assert s3_ev["protected_raw_datasets"] == 3
        raw_locks = s3_ev["raw_tables_lock_verification"]
        assert [item["dataset_name"] for item in raw_locks] == list(
            EXPECTED_LINEAGE_DEMO_RAW_TABLES
        )
        for lock_entry in raw_locks:
            assert lock_entry["file_mode"] == "0o444"
            assert lock_entry["dir_mode"] == "0o555"
            assert lock_entry["rows"] == 60
            assert SHA256_RE.fullmatch(lock_entry["sha256"])

        # Verify P2-2: Full SQLite all-table snapshot & recursive upload tree SHA-256 verified
        s4_ev = scenarios["TDS-SYN-04"]["http_evidence"]
        assert s4_ev["trial_mode_zero_db_or_disk_mutation"] is True
        assert s4_ev["trial_mode_sqlite_tables_verified"] >= 9
        assert SHA256_RE.fullmatch(s4_ev["trial_mode_sqlite_snapshot_sha256"])
        assert s4_ev["trial_mode_upload_files_verified"] >= 10
        assert SHA256_RE.fullmatch(s4_ev["trial_mode_upload_tree_sha256"])

        # Direct Python API invocation must also succeed and leave zero residue
        direct_receipt = run_acceptance_suite(base_commit=DEFAULT_BASELINE_COMMIT)
        assert direct_receipt["overall_status"] == "passed"

        uploads_after = (
            sorted(p.name for p in WORKSPACE_UPLOADS_DIR.iterdir())
            if WORKSPACE_UPLOADS_DIR.exists()
            else []
        )
        assert uploads_after == uploads_before
        assert uploads_after in ([], [".gitkeep"])

        tds_tmp_after = {p.name for p in sys_tmp.glob("icde_tds_syn_*")}
        newly_leaked_tmp = tds_tmp_after - tds_tmp_before
        assert newly_leaked_tmp == set(), (
            f"Leaked temporary directories after run_acceptance_suite: {newly_leaked_tmp}"
        )

    def test_p1_1_and_p1_2_subprocess_cli_creates_zero_host_paths_and_emits_clean_stdio(
        self, tmp_path: Path
    ) -> None:
        """
        Spawn `run_trusted_data_space_acceptance.py` in a fresh subprocess with non-existent
        host `DATABASE_URL`, `ICDE_UPLOAD_DIR`, and `LLM_SECRET_KEY_FILE` paths plus a canary token:
        - Exit code must be `0`;
        - All 3 host paths must remain 100% non-existent (never created on import or lifespan);
        - Both `stdout` and `stderr` must contain zero personal paths (macOS/Linux user home prefixes,
          `file_parser.py`) and zero canary token fragments.
        """
        host_guard_dir = tmp_path / "host_untouched"
        host_guard_dir.mkdir(parents=True, exist_ok=True)
        host_db_must_not_exist = host_guard_dir / "host_must_not_exist.sqlite"
        host_uploads_must_not_exist = host_guard_dir / "host_uploads_must_not_exist"
        host_secret_must_not_exist = host_guard_dir / "host_secret.key"

        out_dir = tmp_path / "cli_artifacts"
        out_dir.mkdir(parents=True, exist_ok=True)
        bundle_out = out_dir / "SYN-ICDE-TDS-subproc.zip"
        receipt_out = out_dir / "receipt-subproc.json"

        canary_token = f"canary_tok_{secrets.token_hex(12)}"
        child_env = os.environ.copy()
        child_env["DATABASE_URL"] = f"sqlite:///{host_db_must_not_exist}"
        child_env["ICDE_UPLOAD_DIR"] = str(host_uploads_must_not_exist)
        child_env["LLM_SECRET_KEY_FILE"] = str(host_secret_must_not_exist)
        child_env["ICDE_TRIAL_MODE"] = "1"
        child_env["ICDE_AUTH_TOKEN"] = canary_token

        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "--bundle-out",
                str(bundle_out),
                "--receipt-out",
                str(receipt_out),
                "--base-commit",
                DEFAULT_BASELINE_COMMIT,
            ],
            cwd=str(REPO_ROOT),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

        assert proc.returncode == 0, (
            f"Subprocess CLI failed (rc={proc.returncode}): stderr={proc.stderr!r}"
        )
        assert not host_db_must_not_exist.exists(), (
            "P1-1 regression: CLI created or initialized host DATABASE_URL SQLite file!"
        )
        assert not host_uploads_must_not_exist.exists(), (
            "P1-1 regression: CLI created host ICDE_UPLOAD_DIR on import!"
        )
        assert not host_secret_must_not_exist.exists(), (
            "P1-1 regression: CLI created host LLM_SECRET_KEY_FILE!"
        )

        # P1-2: Zero personal paths, zero file_parser.py warning leakage, zero token leakage
        assert proc.stderr.strip() == "", (
            f"Expected clean empty stderr on passing CLI run, got: {proc.stderr!r}"
        )
        for stream_name, stream_text in (
            ("stdout", proc.stdout),
            ("stderr", proc.stderr),
            ("receipt", receipt_out.read_text(encoding="utf-8")),
        ):
            assert MACOS_HOME_MARKER not in stream_text, f"macOS path leaked in {stream_name}"
            assert LINUX_HOME_MARKER not in stream_text, f"Linux path leaked in {stream_name}"
            assert "file_parser.py" not in stream_text, (
                f"file_parser.py warning path leaked in {stream_name}"
            )
            assert canary_token not in stream_text, f"Canary token leaked in {stream_name}"

        parsed_stdout = json.loads(proc.stdout)
        assert parsed_stdout["overall_status"] == "passed"
        assert parsed_stdout["scenario_count"] == 4

    def test_p1_2_error_and_warning_sanitization_strips_paths_and_credentials(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_mac_path = MACOS_HOME_MARKER + "alice/icde/backend/app/services/file_parser.py"
        fake_linux_path = LINUX_HOME_MARKER + "bob/deploy/.env.trial"
        fake_win_path = "C:\\" + "Users\\carol\\secrets\\id_rsa"
        fake_api_key = API_KEY_MARKER + "live_AbCdEf1234567890"
        fake_bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"

        raw_msg = (
            f"Failure at {fake_mac_path}:50 and {fake_linux_path} and {fake_win_path} "
            f"with {fake_bearer}, key={fake_api_key}, ICDE_AUTH_TOKEN=topsecret999, "
            f"and https://admin:pw12345@internal.local:8613/api"
        )
        cleaned = sanitize_diagnostic_output(raw_msg)
        assert MACOS_HOME_MARKER not in cleaned
        assert LINUX_HOME_MARKER not in cleaned
        assert "Users\\carol" not in cleaned
        assert fake_api_key not in cleaned
        assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in cleaned
        assert "topsecret999" not in cleaned
        assert "pw12345" not in cleaned

        # Verify custom warning handler inside `_suppress_and_sanitize_warnings` sanitizes unexpected warnings
        warn_buf = io.StringIO()
        with _suppress_and_sanitize_warnings():
            warnings.showwarning(
                f"Unexpected notice with {fake_api_key}",
                RuntimeWarning,
                fake_mac_path,
                50,
                file=warn_buf,
            )
        rendered_warn = warn_buf.getvalue()
        assert MACOS_HOME_MARKER not in rendered_warn
        assert fake_api_key not in rendered_warn
        assert "RuntimeWarning" in rendered_warn

        # Verify `cli_main` failure branch sanitizes exception messages written to stderr
        def _boom(**_kwargs: object) -> dict:
            raise RuntimeError(raw_msg)

        monkeypatch.setattr(tds_script, "run_acceptance_suite", _boom)
        rc = cli_main([])
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        err_payload = json.loads(captured.err)
        assert err_payload["overall_status"] == "failed"
        assert MACOS_HOME_MARKER not in captured.err
        assert LINUX_HOME_MARKER not in captured.err
        assert "Users\\carol" not in captured.err
        assert fake_api_key not in captured.err
        assert "topsecret999" not in captured.err

    def test_p2_1_unlock_and_remove_temp_tree_unlocks_readonly_and_propagates_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        locked_root = tmp_path / "locked_workspace"
        nested_raw_dir = locked_root / "uploads" / "ds_raw_01"
        nested_raw_dir.mkdir(parents=True)
        locked_csv = nested_raw_dir / "SYN_RAW.csv"
        locked_csv.write_text("SUBJID\nSYN-SUBJ-0001\n", encoding="utf-8")

        os.chmod(locked_csv, 0o444)
        os.chmod(nested_raw_dir, 0o555)
        os.chmod(locked_root, 0o555)

        _unlock_and_remove_temp_tree(locked_root)
        assert not locked_root.exists()

        # Verify deletion failures are NEVER silently swallowed
        failing_root = tmp_path / "unremovable_workspace"
        failing_root.mkdir()

        def _failing_rmtree(_path: object, ignore_errors: bool = False) -> None:
            assert ignore_errors is False
            raise PermissionError("simulated permission failure during rmtree")

        monkeypatch.setattr(shutil, "rmtree", _failing_rmtree)
        with pytest.raises(PermissionError, match="simulated permission failure"):
            _unlock_and_remove_temp_tree(failing_root)

    def test_r2_subprocess_cli_help_exits_zero_with_zero_paths_or_traceback(
        self,
    ) -> None:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), "--help"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, (
            f"--help failed (rc={proc.returncode}): stderr={proc.stderr!r}"
        )
        assert "usage: run_trusted_data_space_acceptance.py" in proc.stdout
        assert "--bundle-out" in proc.stdout
        assert "--receipt-out" in proc.stdout
        assert "--base-commit" in proc.stdout
        assert proc.stderr == ""
        for stream_name, stream_text in (
            ("stdout", proc.stdout),
            ("stderr", proc.stderr),
        ):
            assert MACOS_HOME_MARKER not in stream_text, (
                f"macOS path leaked in --help {stream_name}"
            )
            assert LINUX_HOME_MARKER not in stream_text, (
                f"Linux path leaked in --help {stream_name}"
            )
            assert "Traceback" not in stream_text, (
                f"Traceback leaked in --help {stream_name}"
            )

    def test_r2_subprocess_cli_unknown_flag_fails_cleanly_with_zero_paths_or_traceback(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        for bad_args in (
            ["--unknown-flag"],
            [f"--unknown-flag={MACOS_HOME_MARKER}alice/private_workspace"],
        ):
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), *bad_args],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            assert proc.returncode != 0
            assert proc.stdout == ""
            assert (
                "run_trusted_data_space_acceptance.py: error: unrecognized arguments:"
                in proc.stderr
            )
            for stream_name, stream_text in (
                ("stdout", proc.stdout),
                ("stderr", proc.stderr),
            ):
                assert MACOS_HOME_MARKER not in stream_text, (
                    f"macOS path leaked in invalid-arg {stream_name}"
                )
                assert LINUX_HOME_MARKER not in stream_text, (
                    f"Linux path leaked in invalid-arg {stream_name}"
                )
                assert "Traceback" not in stream_text, (
                    f"Traceback leaked in invalid-arg {stream_name}"
                )

        # Also verify parser construction failures inside main() are caught and sanitized
        fake_parser_err = f"Parser init failure at {MACOS_HOME_MARKER}alice/script.py"

        def _broken_parser() -> argparse.ArgumentParser:
            raise ValueError(fake_parser_err)

        monkeypatch.setattr(tds_script, "_build_cli_parser", _broken_parser)
        rc = cli_main(["--help"])
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        err_payload = json.loads(captured.err)
        assert err_payload["overall_status"] == "failed"
        assert MACOS_HOME_MARKER not in captured.err
        assert "Traceback" not in captured.err
