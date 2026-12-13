"""
Automated verification tests for ICDE Trusted Data Space 100% Synthetic (`SYN-*`)
module-level acceptance bundle and 4-step end-to-end suite (`TDS-SYN-01` .. `TDS-SYN-04`).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import re
import tempfile
import zipfile

from scripts.run_trusted_data_space_acceptance import (
    DEFAULT_BASELINE_COMMIT,
    SYN_BAD_CODEBOOK_FILENAME,
    SYN_TDS_CSV_FILENAME,
    SYN_VALID_CODEBOOK_FILENAME,
    build_synthetic_bundle,
    main as cli_main,
    run_acceptance_suite,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_UPLOADS_DIR = BACKEND_DIR / "uploads"
SUBJID_RE = re.compile(r"^SYN-SUBJ-\d{4}$")
MACOS_HOME_MARKER = "/" + "Users" + "/"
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
        assert MACOS_HOME_MARKER not in json.dumps(summary_a, ensure_ascii=False)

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

            # Inspect 20-subject synthetic CSV invariants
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
    """Verify end-to-end `TDS-SYN-01..04` execution, zero workspace residue, and temp cleanup."""

    def test_run_acceptance_suite_end_to_end_and_clean_teardown(
        self, tmp_path: Path
    ) -> None:
        uploads_before = (
            sorted(p.name for p in WORKSPACE_UPLOADS_DIR.iterdir())
            if WORKSPACE_UPLOADS_DIR.exists()
            else []
        )
        sys_tmp = Path(tempfile.gettempdir()).resolve()
        tds_tmp_before = {p.name for p in sys_tmp.glob("icde_tds_syn_*")}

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

        raw_receipt_text = receipt_path.read_text(encoding="utf-8")
        assert MACOS_HOME_MARKER not in raw_receipt_text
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
