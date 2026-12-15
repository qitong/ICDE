"""
100% Synthetic (`^SYN-`) whitebox & blackbox test suite for `PIS-F06` (`qitong/ICDE#6`):
- 100-subject `SYN_ADSL_CONSORT_100` mathematical conservation & dual-track marginal hit count (`-5` vs `8/100`)
- Incomplete/partial clinical date `待评估组` manual adjudication lifecycle, `Confirm` `422` block,
  standalone `.py` script 100% reproducibility, and `step_signature_sha256` auto-invalidation on threshold edits
- `#17` free-text (`text`) hard `422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG` gate across `nl-parse`, `preview`, and `drafts`
- Fixed `All Inclusions -> All Exclusions` ordering
- Fail-closed `HTTP 422` validation (`UNKNOWN_COLUMN`, `DUPLICATE_SUBJECT_KEY`, lexical `"001"` vs `"1"`,
  operator injection, `TYPE_MISMATCH`, `INVALID_DATE_LITERAL` incl. `"2025-02-30"`) and static zero-`eval/exec` verification
- Multi-draft `v1 <-> v2` comparison, `#3` cross-project `404` isolation, `DeletionCoordinator` cascade cleanup,
  `ICDE_TRIAL_MODE=1` `401` zero-write gate, and `RAW 0o444` + SHA-256 invariance.
"""

from __future__ import annotations

import ast
import base64
import io
import os
from pathlib import Path
import stat
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import get_db, init_db
from app.harness.workspace_guard import WorkspaceGuard
from app.main import create_app
from app.models.cohort import CohortDateAdjudication, CohortDraft
from app.models.dataset import Dataset, DatasetLineage
from app.models.script import Script
from app.services.script_executor import ScriptExecutor


def _build_syn_adsl_consort_100_csv() -> str:
    """
    Construct deterministic 100-subject synthetic `SYN_ADSL_CONSORT_100.csv` (`SYN-SUBJ-0001..0100`):
    - `0001..0006` (6): `RANDFL=N` (`0001..0002` also `PPROTFL=Y`)
    - `0007..0008` (2): `RANDFL=""` (NaN missing)
    - `0009..0010` (2): `RANDFL="UNK"` (`#17` declared missing sentinel)
    - `0011..0014` (4): `RANDFL=Y`, `AGE` outside `[18, 75]` (`16, 17, 79, 81`; `0011` also `PPROTFL=Y`)
    - `0015` (1): `RANDFL=Y`, `AGE=""` (NaN missing)
    - `0016` (1): `RANDFL=Y`, `AGE="999"` (`#17` declared numeric missing sentinel)
    - `0017..0018` (2): `RANDDT=""` (NaN missing)
    - `0019..0020` (2): `RANDDT="UNK"` (`#17` declared date missing sentinel)
    - `0021..0023` (3): partial clinical dates:
        * `0021`: `RANDDT="2025-06"`, `PPROTFL="N"`
        * `0022`: `RANDDT="2025-UNK"`, `PPROTFL="Y"` (downstream exclusion trap for `pass_step` verification!)
        * `0023`: `RANDDT="2025"`, `PPROTFL="N"`
    - `0024..0025` (2): `RANDDT="2024-11-15"` (complete valid date < `2025-01-01`)
    - `0026..0030` (5): `PRIOR_CHEMO="Y"`, `PPROTFL="N"`
    - `0031` (1): `PRIOR_CHEMO=""` (NaN missing)
    - `0032..0035` (4): `PPROTFL="Y"`
    - `0036` (1): `PPROTFL="UNK"` (`#17` declared missing sentinel)
    - `0037..0100` (64): clean eligible subjects (`0037..0068` `AGE=48`, `0069..0100` `AGE=66`)
    Total `PPROTFL == "Y"` across full `N0=100`: `2 + 1 + 1 + 4 = 8` (`8 / 100`).
    """
    rows: List[str] = ["SUBJID,RANDFL,AGE,RANDDT,PRIOR_CHEMO,PPROTFL,MED_HIST_NOTE"]

    for idx in range(1, 101):
        sid = f"SYN-SUBJ-{idx:04d}"
        randfl = "Y"
        age = "48" if idx <= 68 else "66"
        randdt = "2025-05-20"
        prior_chemo = "N"
        pprotfl = "N"
        note = f"SYN clinical history summary for {sid}"

        if 1 <= idx <= 6:
            randfl = "N"
            if idx in (1, 2):
                pprotfl = "Y"
        elif idx in (7, 8):
            randfl = ""
        elif idx in (9, 10):
            randfl = "UNK"
        elif idx == 11:
            age = "16"
            pprotfl = "Y"
        elif idx == 12:
            age = "17"
        elif idx == 13:
            age = "79"
        elif idx == 14:
            age = "81"
        elif idx == 15:
            age = ""
        elif idx == 16:
            age = "999"
        elif idx in (17, 18):
            randdt = ""
        elif idx in (19, 20):
            randdt = "UNK"
        elif idx == 21:
            randdt = "2025-06"
        elif idx == 22:
            randdt = "2025-UNK"
            pprotfl = "Y"
        elif idx == 23:
            randdt = "2025"
        elif idx in (24, 25):
            randdt = "2024-11-15"
        elif 26 <= idx <= 30:
            prior_chemo = "Y"
        elif idx == 31:
            prior_chemo = ""
        elif 32 <= idx <= 35:
            pprotfl = "Y"
        elif idx == 36:
            pprotfl = "UNK"

        rows.append(f"{sid},{randfl},{age},{randdt},{prior_chemo},{pprotfl},{note}")

    return "\n".join(rows) + "\n"


@pytest.fixture
def f06_app_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated FastAPI TestClient + file-backed SQLite DB + tmp_path uploads (0 workspace residue)."""
    import app.config as app_config
    import app.routers.datasets as datasets_router_mod
    import app.routers.projects as projects_router_mod

    db_path = tmp_path / "syn_f06_cohort.sqlite"
    upload_dir = tmp_path / "syn_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router_mod, "UPLOAD_DIR", upload_dir)
    if hasattr(projects_router_mod, "UPLOAD_DIR"):
        monkeypatch.setattr(projects_router_mod, "UPLOAD_DIR", upload_dir)

    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionTesting = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    app = create_app(static_dir=tmp_path / "nonexistent_static")

    def override_get_db():
        session = SessionTesting()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as client:
        yield {
            "client": client,
            "engine": engine,
            "SessionLocal": SessionTesting,
            "db_path": db_path,
            "upload_dir": upload_dir,
        }

    WorkspaceGuard.unlock_for_deletion(upload_dir)
    engine.dispose()


def _setup_syn_100_dataset(client: TestClient, project_name: str = "SYN-ONCO-F06-TRIAL") -> Tuple[Dict, Dict, Dict]:
    proj_resp = client.post("/api/projects", json={"name": project_name})
    assert proj_resp.status_code == 201, proj_resp.text
    project = proj_resp.json()
    pid = project["id"]

    ds_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN_ADSL_CONSORT_100",
            "description": "100-subject synthetic CONSORT verification table",
            "project_id": pid,
            "patient_id_column": "SUBJID",
            "study_name": "SYN-F06",
            "version_name": "v1.0",
        },
    )
    assert ds_resp.status_code == 201, ds_resp.text
    dataset = ds_resp.json()
    ds_id = dataset["id"]

    csv_bytes = _build_syn_adsl_consort_100_csv().encode("utf-8")
    up_resp = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid}",
        files=[("files", ("SYN_ADSL_CONSORT_100.csv", io.BytesIO(csv_bytes), "text/csv"))],
    )
    assert up_resp.status_code == 200, up_resp.text
    ds_file = up_resp.json()[0]

    # Configure `#17` DatasetVariable overlays (`effective_data_type`, Chinese `label`, `missing_codes`)
    patch_resp = client.patch(
        f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={ds_file['id']}",
        json={
            "variables": [
                {
                    "column_name": "SUBJID",
                    "effective_data_type": "identifier",
                    "clinical_role": "primary_key",
                    "label": "受试者唯一编号",
                },
                {
                    "column_name": "RANDFL",
                    "effective_data_type": "categorical",
                    "clinical_role": "general",
                    "label": "随机化标志",
                    "value_labels": {"Y": "已随机", "N": "未随机"},
                    "missing_codes": ["UNK"],
                },
                {
                    "column_name": "AGE",
                    "effective_data_type": "numeric",
                    "clinical_role": "baseline_covariate",
                    "label": "基线年龄",
                    "unit": "岁",
                    "missing_codes": ["999"],
                },
                {
                    "column_name": "RANDDT",
                    "effective_data_type": "date",
                    "clinical_role": "visit_time",
                    "label": "随机化日期",
                    "missing_codes": ["UNK"],
                },
                {
                    "column_name": "PRIOR_CHEMO",
                    "effective_data_type": "categorical",
                    "clinical_role": "baseline_covariate",
                    "label": "既往化疗标志",
                    "value_labels": {"Y": "有", "N": "无"},
                },
                {
                    "column_name": "PPROTFL",
                    "effective_data_type": "categorical",
                    "clinical_role": "general",
                    "label": "重大方案违背",
                    "value_labels": {"Y": "是", "N": "否"},
                    "missing_codes": ["UNK"],
                },
                {
                    "column_name": "MED_HIST_NOTE",
                    "effective_data_type": "text",
                    "clinical_role": "general",
                    "label": "既往病史自由文本",
                },
            ]
        },
    )
    assert patch_resp.status_code == 200, patch_resp.text
    return project, dataset, ds_file


class TestF06ConsortConservation100:
    """1. 100-subject `SYN_ADSL_CONSORT_100` conservation, `#17` missing codes, and `-5` vs `8/100` dual-track marginal counts."""

    def test_100_subject_trunk_exclusivity_missing_branch_and_n0_marginal_hit(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        project, dataset, ds_file = _setup_syn_100_dataset(client)
        pid, ds_id = project["id"], dataset["id"]

        raw_file_path = f06_app_env["upload_dir"] / ds_id / ds_file["file_name"]
        sha_before = WorkspaceGuard.compute_sha256(raw_file_path)
        mode_before = stat.S_IMODE(raw_file_path.stat().st_mode)
        assert mode_before == 0o444

        resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                    {"step_id": "exc_chemo", "criterion_type": "exclusion", "column_name": "PRIOR_CHEMO", "operator": "eq", "value": "Y"},
                    {"step_id": "exc_pprot", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()

        assert data["n0"] == 100
        assert data["n_final"] == 72
        assert data["total_rule_excluded_count"] == 20  # 6 + 4 + 5 + 5
        assert data["total_missing_excluded_count"] == 8  # 4 + 2 + 1 + 1
        assert data["total_pending_adjudication_count"] == 0
        assert data["total_partial_date_excluded_count"] == 0
        assert data["conservation_holds"] is True

        steps = data["steps"]
        assert len(steps) == 4

        # Step 1: RANDFL == 'Y' -> 6 'N' rule-excluded, 4 missing (2 NaN + 2 'UNK')
        s1 = steps[0]
        assert (s1["n_in"], s1["n_out"], s1["rule_excluded_count"], s1["missing_excluded_count"]) == (100, 90, 6, 4)
        assert {x["subject_id"] for x in s1["missing_subjects"]} == {
            "SYN-SUBJ-0007",
            "SYN-SUBJ-0008",
            "SYN-SUBJ-0009",
            "SYN-SUBJ-0010",
        }

        # Step 2: AGE between [18, 75] -> 4 rule-excluded, 2 missing (1 NaN + 1 '999')
        s2 = steps[1]
        assert (s2["n_in"], s2["n_out"], s2["rule_excluded_count"], s2["missing_excluded_count"]) == (90, 84, 4, 2)

        # Step 3: Exclude PRIOR_CHEMO == 'Y' -> 5 rule-excluded, 1 missing
        s3 = steps[2]
        assert (s3["n_in"], s3["n_out"], s3["rule_excluded_count"], s3["missing_excluded_count"]) == (84, 78, 5, 1)

        # Step 4: Exclude PPROTFL == 'Y' -> sequential trunk deducts -5, while full-source N0 marginal hit is 8 / 100!
        s4 = steps[3]
        assert s4["n_in"] == 78
        assert s4["rule_excluded_count"] == 5
        assert s4["missing_excluded_count"] == 1
        assert s4["n_out"] == 72
        assert s4["n0"] == 100
        assert s4["marginal_hit_count"] == 8
        assert s4["marginal_rule_excluded_count"] == 8
        assert s4["marginal_missing_count"] == 1

        # Preview must perform zero DB writes and preserve RAW 0o444 + SHA-256
        with f06_app_env["SessionLocal"]() as db:
            assert db.query(CohortDraft).count() == 0
        assert stat.S_IMODE(raw_file_path.stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(raw_file_path) == sha_before


class TestF06PartialDateAdjudicationLifecycle:
    """2. Partial clinical dates -> `待评估组` -> `422` Confirm block -> manual adjudication -> `.py` equivalence -> threshold-edit invalidation."""

    def test_partial_date_pending_confirm_block_adjudication_script_equivalence_and_invalidation(
        self,
        f06_app_env,
    ):
        client: TestClient = f06_app_env["client"]
        project, dataset, ds_file = _setup_syn_100_dataset(client)
        pid, ds_id = project["id"], dataset["id"]
        raw_file_path = f06_app_env["upload_dir"] / ds_id / ds_file["file_name"]
        sha_before = WorkspaceGuard.compute_sha256(raw_file_path)

        create_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-FAS-DateAdjudication-v1",
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                    {"step_id": "inc_randdt", "criterion_type": "inclusion", "column_name": "RANDDT", "operator": "gte", "value": "2025-01-01"},
                    {"step_id": "exc_chemo", "criterion_type": "exclusion", "column_name": "PRIOR_CHEMO", "operator": "eq", "value": "Y"},
                    {"step_id": "exc_pprot", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        draft = create_resp.json()
        draft_id = draft["id"]
        consort = draft["consort"]

        # Verify RANDDT step strictly separates 4 Missing (2 NaN + 2 'UNK') vs 3 Pending Partial Dates ("2025-06", "2025-UNK", "2025")
        dt_step = next(s for s in consort["steps"] if s["step_id"] == "inc_randdt")
        assert dt_step["n_in"] == 84
        assert dt_step["missing_excluded_count"] == 4
        assert dt_step["partial_date_pending_count"] == 3
        assert dt_step["rule_excluded_count"] == 2
        assert dt_step["n_out"] == 75
        pending_map = {
            item["subject_id"]: item["raw_value"]
            for item in dt_step["partial_date_pending_subjects"]
        }
        assert pending_map == {
            "SYN-SUBJ-0021": "2025-06",
            "SYN-SUBJ-0022": "2025-UNK",
            "SYN-SUBJ-0023": "2025",
        }
        assert consort["total_pending_adjudication_count"] == 3
        assert consort["confirm_ready"] is False

        # 2a. Confirm MUST fail closed with HTTP 422 UNRESOLVED_PARTIAL_DATE_ADJUDICATION and zero DB/disk writes
        upload_children_before = set(f06_app_env["upload_dir"].iterdir())
        nonexistent_upload_root = f06_app_env["upload_dir"].parent / "syn_uncreated_confirm_upload_dir"
        assert not nonexistent_upload_root.exists()
        prev_env_upload = os.environ.get("ICDE_UPLOAD_DIR")
        os.environ["ICDE_UPLOAD_DIR"] = str(nonexistent_upload_root)
        try:
            blocked_confirm = client.post(
                f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}",
                json={"output_dataset_name": "SYN_SHOULD_NOT_CREATE"},
            )
        finally:
            if prev_env_upload is None:
                os.environ.pop("ICDE_UPLOAD_DIR", None)
            else:
                os.environ["ICDE_UPLOAD_DIR"] = prev_env_upload

        assert blocked_confirm.status_code == 422, blocked_confirm.text
        # P2-1: Rejected 422 confirm MUST NOT mkdir the target upload root or any child directory!
        assert not nonexistent_upload_root.exists()
        assert set(f06_app_env["upload_dir"].iterdir()) == upload_children_before
        blocked_body = blocked_confirm.json()
        assert blocked_body["code"] == "UNRESOLVED_PARTIAL_DATE_ADJUDICATION"
        assert blocked_body["pending_count"] == 3
        assert set(blocked_body["pending_subject_ids"]) == {
            "SYN-SUBJ-0021",
            "SYN-SUBJ-0022",
            "SYN-SUBJ-0023",
        }
        with f06_app_env["SessionLocal"]() as db:
            assert db.query(Dataset).filter(Dataset.name == "SYN_SHOULD_NOT_CREATE").first() is None
            assert db.query(Script).count() == 0

        # 2b. Invalid adjudication target (a Missing NaN subject or wrong raw_date_value) & invalid decision -> HTTP 422
        bad_target = client.put(
            f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {
                        "step_id": "inc_randdt",
                        "subject_id": "SYN-SUBJ-0017",  # NaN missing, NOT partial date!
                        "decision": "pass_step",
                    }
                ]
            },
        )
        assert bad_target.status_code == 422
        assert bad_target.json()["code"] == "INVALID_ADJUDICATION_TARGET"

        bad_decision = client.put(
            f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {
                        "step_id": "inc_randdt",
                        "subject_id": "SYN-SUBJ-0021",
                        "decision": "auto_impute_first_of_month",
                    }
                ]
            },
        )
        assert bad_decision.status_code == 422
        assert bad_decision.json()["code"] == "INVALID_ADJUDICATION_DECISION"

        # 2c. Adjudicate all 3 partial-date subjects:
        # - SYN-SUBJ-0021 ("2025-06") -> pass_step (survives all downstream exclusions -> enters final cohort!)
        # - SYN-SUBJ-0022 ("2025-UNK") -> pass_step (MUST STILL BE EXCLUDED downstream by PPROTFL == 'Y'!)
        # - SYN-SUBJ-0023 ("2025") -> exclude_at_step (counted in partial_date_excluded_count = 1)
        adj_resp = client.put(
            f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {
                        "step_id": "inc_randdt",
                        "subject_id": "SYN-SUBJ-0021",
                        "raw_date_value": "2025-06",
                        "decision": "pass_step",
                        "note": "SYN CRF audit: randomized June 2025 (>= 2025-01-01)",
                    },
                    {
                        "step_id": "inc_randdt",
                        "subject_id": "SYN-SUBJ-0022",
                        "raw_date_value": "2025-UNK",
                        "decision": "pass_step",
                        "note": "SYN CRF audit: randomized in 2025, proceed to downstream checks",
                    },
                    {
                        "step_id": "inc_randdt",
                        "subject_id": "SYN-SUBJ-0023",
                        "raw_date_value": "2025",
                        "decision": "exclude_at_step",
                        "note": "SYN CRF audit: unverified partial year excluded by PI",
                    },
                ]
            },
        )
        assert adj_resp.status_code == 200, adj_resp.text
        adj_detail = adj_resp.json()
        # P2-2: Verify `adjudicated_at` timestamp is persisted and exposed on every adjudication response item
        assert len(adj_detail["adjudications"]) == 3
        for adj_item in adj_detail["adjudications"]:
            assert isinstance(adj_item.get("adjudicated_at"), str) and len(adj_item["adjudicated_at"]) >= 19
        adj_consort = adj_detail["consort"]

        assert adj_consort["total_pending_adjudication_count"] == 0
        assert adj_consort["total_partial_date_excluded_count"] == 1
        assert adj_consort["confirm_ready"] is True
        assert adj_consort["conservation_holds"] is True

        pprot_step = next(s for s in adj_consort["steps"] if s["step_id"] == "exc_pprot")
        pprot_excl_ids = {x["subject_id"] for x in pprot_step["rule_excluded_subjects"]}
        # SYN-SUBJ-0022 passed `inc_randdt` via `pass_step` and WAS caught by downstream `exc_pprot`!
        assert "SYN-SUBJ-0022" in pprot_excl_ids
        assert "SYN-SUBJ-0022" not in adj_consort["final_subject_ids"]
        assert "SYN-SUBJ-0021" in adj_consort["final_subject_ids"]
        assert "SYN-SUBJ-0023" not in adj_consort["final_subject_ids"]
        assert adj_consort["n_final"] == 65  # 64 clean (0037..0100) + SYN-SUBJ-0021

        # 2d. Confirm Cohort now succeeds -> creates DERIVED dataset + Script + DatasetLineage
        confirm_resp = client.post(
            f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}",
            json={
                "output_dataset_name": "SYN_ADSL_FAS_CONFIRMED",
                "script_name": "derive_syn_adsl_fas_confirmed",
            },
        )
        assert confirm_resp.status_code == 201, confirm_resp.text
        confirmed = confirm_resp.json()
        derived_ds = confirmed["derived_dataset"]
        script_obj = confirmed["script"]
        py_code = confirmed["reproducible_python_code"]

        assert derived_ds["type"] == "DERIVED"
        assert derived_ds["row_count"] == 65
        assert derived_ds["project_id"] == pid
        assert script_obj["project_id"] == pid
        assert "MANUAL_DATE_ADJUDICATIONS" in py_code

        # Verify DatasetLineage edge exists in DB and lineage endpoint
        lin_resp = client.get(f"/api/projects/{pid}/lineage?focus_dataset_id={derived_ds['id']}")
        assert lin_resp.status_code == 200, lin_resp.text
        lin_graph = lin_resp.json()
        assert any(
            e["source_id"] == ds_id
            and e["target_id"] == derived_ds["id"]
            and e["relationship"] == "derived_from"
            for e in lin_graph["edges"]
        )

        # 2e. Independent re-execution of generated `.py` script (both via ScriptExecutor and standalone Python)
        exec_rerun = ScriptExecutor().execute(py_code, raw_file_path)
        assert exec_rerun.success is True, exec_rerun.error
        assert exec_rerun.output_df is not None
        assert exec_rerun.output_df["SUBJID"].tolist() == adj_consort["final_subject_ids"]

        standalone_ns: Dict[str, Any] = {}
        exec(compile(py_code, "<syn_standalone_check>", "exec"), standalone_ns)  # noqa: S102
        raw_df_lex = pd.read_csv(raw_file_path, dtype=str, keep_default_na=False)
        standalone_out = standalone_ns["transform"](raw_df_lex)
        assert standalone_out["SUBJID"].tolist() == adj_consort["final_subject_ids"]

        # Mutating SYN-SUBJ-0021's raw_date_value from "2025-06" to "2025-07" MUST raise at runtime (zero silent imputation)
        mutated_df = raw_df_lex.copy()
        mutated_df.loc[mutated_df["SUBJID"] == "SYN-SUBJ-0021", "RANDDT"] = "2025-07"
        with pytest.raises(ValueError, match="UNRESOLVED_PARTIAL_DATE_ADJUDICATION"):
            standalone_ns["transform"](mutated_df)

        # P1-3: Mutating adjudicated "2025-06" to a COMPLETE date "2025-06-15" (or empty "") MUST ALSO fail closed up-front!
        mutated_complete_df = raw_df_lex.copy()
        mutated_complete_df.loc[
            mutated_complete_df["SUBJID"] == "SYN-SUBJ-0021", "RANDDT"
        ] = "2025-06-15"
        with pytest.raises(ValueError, match="UNRESOLVED_PARTIAL_DATE_ADJUDICATION"):
            standalone_ns["transform"](mutated_complete_df)

        tampered_csv_copy = f06_app_env["upload_dir"].parent / "syn_tampered_complete_date.csv"
        mutated_complete_df.to_csv(tampered_csv_copy, index=False)
        tampered_exec = ScriptExecutor().execute(py_code, tampered_csv_copy)
        assert tampered_exec.success is False
        assert "UNRESOLVED_PARTIAL_DATE_ADJUDICATION" in (tampered_exec.error or "")

        # 2f. Editing the date step threshold ("2025-01-01" -> "2025-02-01") automatically invalidates all 3 adjudications!
        patch_draft = client.patch(
            f"/api/cohorts/drafts/{draft_id}?project_id={pid}",
            json={
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                    {"step_id": "inc_randdt", "criterion_type": "inclusion", "column_name": "RANDDT", "operator": "gte", "value": "2025-02-01"},
                    {"step_id": "exc_chemo", "criterion_type": "exclusion", "column_name": "PRIOR_CHEMO", "operator": "eq", "value": "Y"},
                    {"step_id": "exc_pprot", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                ]
            },
        )
        assert patch_draft.status_code == 200, patch_draft.text
        invalidated = patch_draft.json()
        assert invalidated["status"] == "draft"
        assert invalidated["adjudications"] == []
        assert invalidated["consort"]["total_pending_adjudication_count"] == 3
        assert invalidated["consort"]["confirm_ready"] is False

        # Re-confirming after threshold edit is once again blocked with 422
        reconfirm = client.post(f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}")
        assert reconfirm.status_code == 422
        assert reconfirm.json()["code"] == "UNRESOLVED_PARTIAL_DATE_ADJUDICATION"

        # RAW 0o444 & SHA-256 unchanged throughout
        assert stat.S_IMODE(raw_file_path.stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(raw_file_path) == sha_before

    def test_composite_or_condition_and_source_raw_date_change_auto_invalidation(self, f06_app_env):
        """Verify structured composite OR criteria and automatic invalidation when a subject's raw_date_value changes."""
        client: TestClient = f06_app_env["client"]
        proj = client.post("/api/projects", json={"name": "SYN-F06-COMPOSITE-AND-STALE"}).json()
        pid = proj["id"]

        # Derived/mutable tabular dataset to simulate upstream source regeneration changing raw_date_value
        ds = client.post(
            "/api/datasets",
            json={"name": "SYN_COHORT_COMPOSITE", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        ds_id = ds["id"]
        csv_v1 = (
            "SUBJID,ARM,ECOG,ENROLLDT\n"
            "SYN-SUBJ-0101,EXP,1,2025-04-10\n"
            "SYN-SUBJ-0102,CTRL,0,2025-06\n"
            "SYN-SUBJ-0103,CTRL,2,2025-04-12\n"
        )
        ds_file = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[("files", ("SYN_COHORT_COMPOSITE.csv", io.BytesIO(csv_v1.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={ds_file['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "ARM", "effective_data_type": "categorical"},
                    {"column_name": "ECOG", "effective_data_type": "ordinal"},
                    {"column_name": "ENROLLDT", "effective_data_type": "date"},
                ]
            },
        )

        # Composite OR inclusion step + date inclusion step
        draft = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-Composite-OR-Draft",
                "criteria": [
                    {
                        "step_id": "inc_comp",
                        "criterion_type": "inclusion",
                        "logic": "OR",
                        "conditions": [
                            {"column_name": "ARM", "operator": "eq", "value": "EXP"},
                            {"column_name": "ECOG", "operator": "lte", "value": 1},
                        ],
                    },
                    {
                        "step_id": "inc_dt",
                        "criterion_type": "inclusion",
                        "column_name": "ENROLLDT",
                        "operator": "gte",
                        "value": "2025-01-01",
                    },
                ],
            },
        ).json()
        draft_id = draft["id"]
        assert draft["consort"]["steps"][0]["n_out"] == 2  # SYN-SUBJ-0101 & SYN-SUBJ-0102
        assert draft["consort"]["total_pending_adjudication_count"] == 1  # SYN-SUBJ-0102 ("2025-06")

        # Adjudicate SYN-SUBJ-0102 ("2025-06") -> pass_step
        adj_ok = client.put(
            f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
            json={"step_id": "inc_dt", "subject_id": "SYN-SUBJ-0102", "raw_date_value": "2025-06", "decision": "pass_step"},
        )
        assert adj_ok.status_code == 200
        assert adj_ok.json()["consort"]["n_final"] == 2
        assert adj_ok.json()["consort"]["total_pending_adjudication_count"] == 0

        # Confirm composite draft and verify standalone `.py` script matches 100%
        conf = client.post(f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}")
        assert conf.status_code == 201, conf.text
        file_on_disk = f06_app_env["upload_dir"] / ds_id / ds_file["file_name"]
        rerun = ScriptExecutor().execute(conf.json()["reproducible_python_code"], file_on_disk)
        assert rerun.success is True
        assert rerun.output_df["SUBJID"].tolist() == ["SYN-SUBJ-0101", "SYN-SUBJ-0102"]

        # Simulate a new file upload (file_2) where SYN-SUBJ-0102's partial date changed from "2025-06" -> "2025-08":
        # even without editing step signature, evaluating against the mutated raw_date_value MUST invalidate the old adjudication!
        from app.services.cohort_engine import CohortEngine

        with f06_app_env["SessionLocal"]() as db:
            ds_orm = db.query(Dataset).filter(Dataset.id == ds_id).first()
            ctx = CohortEngine.load_context(db, ds_orm, file_id=ds_file["id"])
            ctx.df.loc[ctx.df["SUBJID"] == "SYN-SUBJ-0102", "ENROLLDT"] = "2025-08"
            stored_adjs = db.query(CohortDateAdjudication).filter(CohortDateAdjudication.draft_id == draft_id).all()
            draft_orm = db.query(CohortDraft).filter(CohortDraft.id == draft_id).first()
            re_eval, used_keys = CohortEngine.evaluate_consort(
                ctx,
                draft_orm.criteria_json,
                adjudications=stored_adjs,
            )
            assert used_keys == set()
            assert re_eval.total_pending_adjudication_count == 1
            assert re_eval.steps[1].partial_date_pending_subjects[0].subject_id == "SYN-SUBJ-0102"
            assert re_eval.steps[1].partial_date_pending_subjects[0].raw_value == "2025-08"

    def test_strict_three_tier_precedence_across_null_operators_and_compound_and_or_plus_script_parity(
        self,
        f06_app_env,
    ):
        """
        P1-1 regression test: enforce strict `PARTIAL_DATE > MISSING > BOOLEAN_RULE` precedence
        across `is_null`, `not_null`, compound `OR`, and compound `AND` in both `CohortEngine`
        (trunk + N0 marginal counts) and the generated `.py` script.
        """
        client: TestClient = f06_app_env["client"]
        proj = client.post("/api/projects", json={"name": "SYN-F06-THREE-TIER-PRECEDENCE"}).json()
        pid = proj["id"]

        ds = client.post(
            "/api/datasets",
            json={"name": "SYN_THREE_TIER", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        ds_id = ds["id"]
        csv_text = (
            "SUBJID,DT,FLAG\n"
            "SYN-SUBJ-0301,2025-05-01,Y\n"
            "SYN-SUBJ-0302,,Y\n"
            "SYN-SUBJ-0303,UNK,N\n"
            "SYN-SUBJ-0304,2025-06,Y\n"
            "SYN-SUBJ-0305,2025-07,N\n"
            "SYN-SUBJ-0306,2024-06-15,N\n"
            "SYN-SUBJ-0307,2025-08,\n"
        )
        ds_file = client.post(
            f"/api/datasets/{ds_id}/files?project_id={pid}",
            files=[("files", ("SYN_THREE_TIER.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_id}/variables?project_id={pid}&file_id={ds_file['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "DT", "effective_data_type": "date", "missing_codes": ["UNK"]},
                    {"column_name": "FLAG", "effective_data_type": "categorical", "missing_codes": ["UNK"]},
                ]
            },
        )
        raw_csv_path = f06_app_env["upload_dir"] / ds_id / ds_file["file_name"]

        # 1. Repro 1: `inclusion: DT is_null` -> empty/UNK DT MUST go to Missing (NEVER pass into cohort!), partial DT -> Pending
        r_is_null = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={"criteria": [{"step_id": "s_null", "criterion_type": "inclusion", "column_name": "DT", "operator": "is_null"}]},
        )
        assert r_is_null.status_code == 200, r_is_null.text
        st_null = r_is_null.json()["steps"][0]
        assert st_null["n_out"] == 0
        assert st_null["marginal_hit_count"] == 0
        assert {x["subject_id"] for x in st_null["missing_subjects"]} == {"SYN-SUBJ-0302", "SYN-SUBJ-0303"}
        assert {x["subject_id"] for x in st_null["partial_date_pending_subjects"]} == {
            "SYN-SUBJ-0304",
            "SYN-SUBJ-0305",
            "SYN-SUBJ-0307",
        }
        assert {x["subject_id"] for x in st_null["rule_excluded_subjects"]} == {
            "SYN-SUBJ-0301",
            "SYN-SUBJ-0306",
        }

        # 2. Repro 2: `inclusion: DT not_null` -> partial dates ("2025-06", "2025-07", "2025-08") MUST enter Pending!
        r_not_null = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={"criteria": [{"step_id": "s_notnull", "criterion_type": "inclusion", "column_name": "DT", "operator": "not_null"}]},
        )
        assert r_not_null.status_code == 200, r_not_null.text
        st_notnull = r_not_null.json()["steps"][0]
        assert st_notnull["n_out"] == 2
        assert st_notnull["marginal_hit_count"] == 2
        assert {x["subject_id"] for x in st_notnull["partial_date_pending_subjects"]} == {
            "SYN-SUBJ-0304",
            "SYN-SUBJ-0305",
            "SYN-SUBJ-0307",
        }
        assert {x["subject_id"] for x in st_notnull["missing_subjects"]} == {"SYN-SUBJ-0302", "SYN-SUBJ-0303"}
        assert r_not_null.json()["final_subject_ids"] == ["SYN-SUBJ-0301", "SYN-SUBJ-0306"]

        # 3. Repro 3: `inclusion: OR(DT >= '2025-01-01', FLAG == 'Y')` -> MUST NOT short-circuit past empty/partial DT when FLAG='Y'
        or_criteria = [
            {
                "step_id": "s_or",
                "criterion_type": "inclusion",
                "logic": "OR",
                "conditions": [
                    {"column_name": "DT", "operator": "gte", "value": "2025-01-01"},
                    {"column_name": "FLAG", "operator": "eq", "value": "Y"},
                ],
            }
        ]
        or_draft = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={"name": "SYN-ThreeTier-OR", "criteria": or_criteria},
        )
        assert or_draft.status_code == 201, or_draft.text
        or_draft_id = or_draft.json()["id"]
        st_or = or_draft.json()["consort"]["steps"][0]
        assert st_or["n_out"] == 1  # ONLY SYN-SUBJ-0301
        assert st_or["marginal_hit_count"] == 1
        assert st_or["marginal_partial_date_count"] == 3
        assert st_or["marginal_missing_count"] == 2
        assert {x["subject_id"] for x in st_or["missing_subjects"]} == {"SYN-SUBJ-0302", "SYN-SUBJ-0303"}
        assert {x["subject_id"] for x in st_or["partial_date_pending_subjects"]} == {
            "SYN-SUBJ-0304",
            "SYN-SUBJ-0305",
            "SYN-SUBJ-0307",
        }
        assert {x["subject_id"] for x in st_or["rule_excluded_subjects"]} == {"SYN-SUBJ-0306"}

        # Adjudicate OR draft: 0304 -> pass_step, 0305 -> exclude_at_step, 0307 -> pass_step (still blocked by Tier 2 missing FLAG!)
        adj_or = client.put(
            f"/api/cohorts/drafts/{or_draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {"step_id": "s_or", "subject_id": "SYN-SUBJ-0304", "raw_date_value": "2025-06", "decision": "pass_step"},
                    {"step_id": "s_or", "subject_id": "SYN-SUBJ-0305", "raw_date_value": "2025-07", "decision": "exclude_at_step"},
                    {"step_id": "s_or", "subject_id": "SYN-SUBJ-0307", "raw_date_value": "2025-08", "decision": "pass_step"},
                ]
            },
        )
        assert adj_or.status_code == 200, adj_or.text
        adj_or_consort = adj_or.json()["consort"]
        assert adj_or_consort["final_subject_ids"] == ["SYN-SUBJ-0301", "SYN-SUBJ-0304"]
        assert "SYN-SUBJ-0307" in {
            x["subject_id"] for x in adj_or_consort["steps"][0]["missing_subjects"]
        }
        conf_or = client.post(f"/api/cohorts/drafts/{or_draft_id}/confirm?project_id={pid}")
        assert conf_or.status_code == 201, conf_or.text
        exec_or = ScriptExecutor().execute(conf_or.json()["reproducible_python_code"], raw_csv_path)
        assert exec_or.success is True
        assert exec_or.output_df["SUBJID"].tolist() == ["SYN-SUBJ-0301", "SYN-SUBJ-0304"]

        # 4. Repro 4: `inclusion: AND(DT >= '2025-01-01', FLAG == 'Y')` -> MUST NOT short-circuit on FLAG='N' to misclassify missing/partial DT
        and_criteria = [
            {
                "step_id": "s_and",
                "criterion_type": "inclusion",
                "logic": "AND",
                "conditions": [
                    {"column_name": "DT", "operator": "gte", "value": "2025-01-01"},
                    {"column_name": "FLAG", "operator": "eq", "value": "Y"},
                ],
            }
        ]
        and_draft = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={"name": "SYN-ThreeTier-AND", "criteria": and_criteria},
        )
        assert and_draft.status_code == 201, and_draft.text
        and_draft_id = and_draft.json()["id"]
        st_and = and_draft.json()["consort"]["steps"][0]
        assert st_and["n_out"] == 1  # SYN-SUBJ-0301
        assert st_and["marginal_hit_count"] == 1
        # SYN-SUBJ-0303 (DT=UNK, FLAG=N) MUST be in Missing (NOT rule_excluded!)
        assert {x["subject_id"] for x in st_and["missing_subjects"]} == {"SYN-SUBJ-0302", "SYN-SUBJ-0303"}
        # SYN-SUBJ-0305 (DT=2025-07, FLAG=N) MUST be in Pending (NOT rule_excluded!)
        assert {x["subject_id"] for x in st_and["partial_date_pending_subjects"]} == {
            "SYN-SUBJ-0304",
            "SYN-SUBJ-0305",
            "SYN-SUBJ-0307",
        }
        assert {x["subject_id"] for x in st_and["rule_excluded_subjects"]} == {"SYN-SUBJ-0306"}

        # Adjudicate AND draft: 0304 -> pass_step (FLAG=Y -> passes AND), 0305 -> pass_step (FLAG=N -> fails Tier 3 AND!), 0307 -> exclude_at_step
        adj_and = client.put(
            f"/api/cohorts/drafts/{and_draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {"step_id": "s_and", "subject_id": "SYN-SUBJ-0304", "raw_date_value": "2025-06", "decision": "pass_step"},
                    {"step_id": "s_and", "subject_id": "SYN-SUBJ-0305", "raw_date_value": "2025-07", "decision": "pass_step"},
                    {"step_id": "s_and", "subject_id": "SYN-SUBJ-0307", "raw_date_value": "2025-08", "decision": "exclude_at_step"},
                ]
            },
        )
        assert adj_and.status_code == 200, adj_and.text
        adj_and_consort = adj_and.json()["consort"]
        assert adj_and_consort["final_subject_ids"] == ["SYN-SUBJ-0301", "SYN-SUBJ-0304"]
        assert {x["subject_id"] for x in adj_and_consort["steps"][0]["rule_excluded_subjects"]} == {
            "SYN-SUBJ-0305",
            "SYN-SUBJ-0306",
        }
        conf_and = client.post(f"/api/cohorts/drafts/{and_draft_id}/confirm?project_id={pid}")
        assert conf_and.status_code == 201, conf_and.text
        exec_and = ScriptExecutor().execute(conf_and.json()["reproducible_python_code"], raw_csv_path)
        assert exec_and.success is True
        assert exec_and.output_df["SUBJID"].tolist() == ["SYN-SUBJ-0301", "SYN-SUBJ-0304"]

    def test_r2_p1_1_prefilter_full_source_date_scan_and_upstream_excluded_partial_date_parity(
        self,
        f06_app_env,
    ):
        """
        Codex Round 2 P1-1 regression tests:
        - Test A: Confirm on `SYN-SUBJ-0501 (FLAG=Y, DT=2025-06-15)` + `SYN-SUBJ-0502 (FLAG=N, DT=2025-06-15)`,
          mutate `SYN-SUBJ-0502` `DT` to partial `'2025-06'` in a temp CSV copy -> generated `.py` script MUST
          fail closed up-front with `UNADJUDICATED_PARTIAL_DATE_IN_SOURCE` even though `SYN-SUBJ-0502` would be
          excluded at Step 1!
        - Test B: Confirm on `SYN-SUBJ-0511 (FLAG=Y, DT=2025-06-15)` + `SYN-SUBJ-0512 (FLAG=N, DT=2025-06)`
          (legitimate upstream-excluded partial date at confirm time) -> `preview` has `pending == 0`,
          `POST /confirm` succeeds (`201`), unmodified standalone script replay succeeds (`['SYN-SUBJ-0511']`),
          AND mutating `SYN-SUBJ-0512` to `DT='2025-07'` OR `FLAG='Y'` in temp CSV copies fails closed!
        """
        client: TestClient = f06_app_env["client"]
        proj = client.post("/api/projects", json={"name": "SYN-F06-R2-P1-1-SCAN"}).json()
        pid = proj["id"]

        criteria_two_step = [
            {"step_id": "inc_flag", "criterion_type": "inclusion", "column_name": "FLAG", "operator": "eq", "value": "Y"},
            {"step_id": "inc_dt", "criterion_type": "inclusion", "column_name": "DT", "operator": "gte", "value": "2025-01-01"},
        ]

        # --- Test A: Post-confirm tampering on an upstream-excluded row ---
        ds_a = client.post(
            "/api/datasets",
            json={"name": "SYN_R2_PREFILTER_A", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        csv_a = (
            "SUBJID,FLAG,DT\n"
            "SYN-SUBJ-0501,Y,2025-06-15\n"
            "SYN-SUBJ-0502,N,2025-06-15\n"
        )
        file_a = client.post(
            f"/api/datasets/{ds_a['id']}/files?project_id={pid}",
            files=[("files", ("SYN_R2_PREFILTER_A.csv", io.BytesIO(csv_a.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_a['id']}/variables?project_id={pid}&file_id={file_a['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "FLAG", "effective_data_type": "categorical"},
                    {"column_name": "DT", "effective_data_type": "date"},
                ]
            },
        )
        draft_a = client.post(
            f"/api/datasets/{ds_a['id']}/cohorts/drafts?project_id={pid}",
            json={"name": "SYN-R2-TestA", "criteria": criteria_two_step},
        ).json()
        conf_a = client.post(f"/api/cohorts/drafts/{draft_a['id']}/confirm?project_id={pid}")
        assert conf_a.status_code == 201, conf_a.text
        py_code_a = conf_a.json()["reproducible_python_code"]
        assert "UPSTREAM_EXCLUDED_PARTIAL_DATES = {}" in py_code_a

        ns_a: Dict[str, Any] = {}
        exec(compile(py_code_a, "<syn_r2_test_a>", "exec"), ns_a)  # noqa: S102
        tampered_df_a = pd.DataFrame(
            [
                {"SUBJID": "SYN-SUBJ-0501", "FLAG": "Y", "DT": "2025-06-15"},
                {"SUBJID": "SYN-SUBJ-0502", "FLAG": "N", "DT": "2025-06"},
            ]
        )
        with pytest.raises(ValueError, match="UNADJUDICATED_PARTIAL_DATE_IN_SOURCE"):
            ns_a["transform"](tampered_df_a)

        tampered_csv_a = f06_app_env["upload_dir"].parent / "syn_r2_test_a_tampered.csv"
        tampered_df_a.to_csv(tampered_csv_a, index=False)
        exec_tampered_a = ScriptExecutor().execute(py_code_a, tampered_csv_a)
        assert exec_tampered_a.success is False
        assert "UNADJUDICATED_PARTIAL_DATE_IN_SOURCE" in (exec_tampered_a.error or "")

        # --- Test B: Legitimate upstream-excluded partial date at confirm time ---
        ds_b = client.post(
            "/api/datasets",
            json={"name": "SYN_R2_PREFILTER_B", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        csv_b = (
            "SUBJID,FLAG,DT\n"
            "SYN-SUBJ-0511,Y,2025-06-15\n"
            "SYN-SUBJ-0512,N,2025-06\n"
        )
        file_b = client.post(
            f"/api/datasets/{ds_b['id']}/files?project_id={pid}",
            files=[("files", ("SYN_R2_PREFILTER_B.csv", io.BytesIO(csv_b.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_b['id']}/variables?project_id={pid}&file_id={file_b['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "FLAG", "effective_data_type": "categorical"},
                    {"column_name": "DT", "effective_data_type": "date"},
                ]
            },
        )
        prev_b = client.post(
            f"/api/datasets/{ds_b['id']}/cohorts/preview?project_id={pid}",
            json={"criteria": criteria_two_step},
        )
        assert prev_b.status_code == 200, prev_b.text
        assert prev_b.json()["total_pending_adjudication_count"] == 0
        assert prev_b.json()["confirm_ready"] is True

        draft_b = client.post(
            f"/api/datasets/{ds_b['id']}/cohorts/drafts?project_id={pid}",
            json={"name": "SYN-R2-TestB", "criteria": criteria_two_step},
        ).json()
        conf_b = client.post(f"/api/cohorts/drafts/{draft_b['id']}/confirm?project_id={pid}")
        assert conf_b.status_code == 201, conf_b.text
        py_code_b = conf_b.json()["reproducible_python_code"]
        raw_csv_b = f06_app_env["upload_dir"] / ds_b["id"] / file_b["file_name"]

        # Unmodified standalone replay succeeds with ['SYN-SUBJ-0511']
        replay_b = ScriptExecutor().execute(py_code_b, raw_csv_b)
        assert replay_b.success is True, replay_b.error
        assert replay_b.output_df["SUBJID"].tolist() == ["SYN-SUBJ-0511"]

        ns_b: Dict[str, Any] = {}
        exec(compile(py_code_b, "<syn_r2_test_b>", "exec"), ns_b)  # noqa: S102
        clean_df_b = pd.read_csv(raw_csv_b, dtype=str, keep_default_na=False)
        assert ns_b["transform"](clean_df_b)["SUBJID"].tolist() == ["SYN-SUBJ-0511"]

        # Mutating SYN-SUBJ-0512's DT from '2025-06' -> '2025-07' fails closed up-front
        tamper_dt_b = clean_df_b.copy()
        tamper_dt_b.loc[tamper_dt_b["SUBJID"] == "SYN-SUBJ-0512", "DT"] = "2025-07"
        with pytest.raises(ValueError, match="UNADJUDICATED_PARTIAL_DATE_IN_SOURCE"):
            ns_b["transform"](tamper_dt_b)

        # Mutating SYN-SUBJ-0512's FLAG from 'N' -> 'Y' so it reaches Step 2 without adjudication fails closed!
        tamper_flag_b = clean_df_b.copy()
        tamper_flag_b.loc[tamper_flag_b["SUBJID"] == "SYN-SUBJ-0512", "FLAG"] = "Y"
        with pytest.raises(ValueError, match="UNADJUDICATED_PARTIAL_DATE_IN_SOURCE"):
            ns_b["transform"](tamper_flag_b)

    def test_r2_p2_1_late_confirm_script_failure_removes_newly_created_upload_root_and_ancestors(
        self,
        f06_app_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """
        Codex Round 2 P2-1 regression test: if `ICDE_UPLOAD_DIR` points to a non-existent path
        (with non-existent parent directories) and `ScriptExecutor.execute` fails during `confirm`,
        `POST /api/cohorts/drafts/{id}/confirm` returns `422 COHORT_SCRIPT_EXECUTION_FAILED`,
        commits zero DB rows, and removes all newly created empty upload directories.
        """
        from app.services.script_executor import ExecutionResult

        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client, project_name="SYN-F06-R2-P2-1-CLEANUP")
        pid, ds_id = project["id"], dataset["id"]

        draft = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-R2-LateFail-Draft",
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"}
                ],
            },
        ).json()
        assert draft["consort"]["total_pending_adjudication_count"] == 0

        nonexistent_parent = f06_app_env["upload_dir"].parent / "syn_r2_late_fail_parent"
        nonexistent_upload_root = nonexistent_parent / "nested_upload_root"
        assert not nonexistent_parent.exists()

        monkeypatch.setenv("ICDE_UPLOAD_DIR", str(nonexistent_upload_root))
        monkeypatch.setattr(
            ScriptExecutor,
            "execute",
            lambda self, code, input_file: ExecutionResult(
                success=False,
                error="SYN simulated sandbox failure",
            ),
        )

        failed_resp = client.post(
            f"/api/cohorts/drafts/{draft['id']}/confirm?project_id={pid}",
            json={"output_dataset_name": "SYN_R2_LATE_FAIL_DERIVED"},
        )
        assert failed_resp.status_code == 422, failed_resp.text
        assert failed_resp.json()["code"] == "COHORT_SCRIPT_EXECUTION_FAILED"

        # Zero newly created directories remain on disk and zero Script/Derived Dataset rows in DB!
        assert not nonexistent_upload_root.exists()
        assert not nonexistent_parent.exists()
        with f06_app_env["SessionLocal"]() as db:
            assert db.query(Script).count() == 0
            assert db.query(Dataset).filter(Dataset.name == "SYN_R2_LATE_FAIL_DERIVED").first() is None
            assert db.query(DatasetLineage).count() == 0


class TestF06FreeTextAndOrdering:
    """3 & 4. Free-text `HTTP 422 FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG` gate and fixed `Inclusion -> Exclusion` ordering."""

    def test_free_text_column_rejected_across_nl_parse_preview_and_drafts(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client)
        pid, ds_id = project["id"], dataset["id"]

        # 1. nl-parse referencing free-text column name `MED_HIST_NOTE`
        nl_col_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "纳入 RANDFL = Y；排除 MED_HIST_NOTE = 既往脑转移"},
        )
        assert nl_col_resp.status_code == 422
        assert nl_col_resp.json()["code"] == "FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG"

        # 2. nl-parse referencing free-text Chinese label `既往病史自由文本`
        nl_lbl_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "排除 既往病史自由文本 包含免疫性肺炎"},
        )
        assert nl_lbl_resp.status_code == 422
        assert nl_lbl_resp.json()["code"] == "FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG"

        # 3. nl-parse with unmapped unstructured clinical free-text concept
        nl_unmapped = client.post(
            f"/api/datasets/{ds_id}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "排除出院小结存在未控制感染描述的受试者"},
        )
        assert nl_unmapped.status_code == 422
        assert nl_unmapped.json()["code"] == "UNMAPPED_UNSTRUCTURED_CRITERION"

        # 4. preview referencing `#17` `text` column `MED_HIST_NOTE`
        prev_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"criterion_type": "exclusion", "column_name": "MED_HIST_NOTE", "operator": "eq", "value": "NONE"}
                ]
            },
        )
        assert prev_resp.status_code == 422
        assert prev_resp.json()["code"] == "FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG"

        # 5. drafts creation referencing `MED_HIST_NOTE` -> 422 with 0 rows committed
        draft_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-Illegal-FreeText",
                "criteria": [
                    {"criterion_type": "inclusion", "column_name": "MED_HIST_NOTE", "operator": "not_null"}
                ],
            },
        )
        assert draft_resp.status_code == 422
        assert draft_resp.json()["code"] == "FREE_TEXT_COLUMN_REQUIRES_STRUCTURED_FLAG"

    def test_fixed_inclusion_before_exclusion_order_in_nl_parse_and_compiler(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client)
        pid, ds_id = project["id"], dataset["id"]

        # Deterministic offline nl-parse even when exclusion clause is written BEFORE inclusion clauses
        nl_ok = client.post(
            f"/api/datasets/{ds_id}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "排除重大方案违背 = Y；纳入随机化标志 = Y，基线年龄 >= 18"},
        )
        assert nl_ok.status_code == 200, nl_ok.text
        parsed_steps = nl_ok.json()["criteria"]
        assert [s["criterion_type"] for s in parsed_steps] == ["inclusion", "inclusion", "exclusion"]
        assert [s["column_name"] for s in parsed_steps] == ["RANDFL", "AGE", "PPROTFL"]
        assert [s["step_order"] for s in parsed_steps] == [1, 2, 3]

        # Interleaved `[Exclusion_1, Inclusion_1, Exclusion_2, Inclusion_2]` in preview normalizes to `[Inc_1, Inc_2, Exc_1, Exc_2]`
        interleaved_resp = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"step_id": "exc_1", "criterion_type": "exclusion", "column_name": "PRIOR_CHEMO", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_1", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "exc_2", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_2", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                ]
            },
        )
        assert interleaved_resp.status_code == 200, interleaved_resp.text
        steps = interleaved_resp.json()["steps"]
        assert [s["step_id"] for s in steps] == ["inc_1", "inc_2", "exc_1", "exc_2"]
        assert [s["step_order"] for s in steps] == [1, 2, 3, 4]
        assert interleaved_resp.json()["n_final"] == 72

    def test_nl_parse_requires_100_percent_clause_consumption_and_parses_multi_clause_structured_prompts(
        self,
        f06_app_env,
    ):
        """
        P1-2 regression test: `nl-parse` MUST reject mixed structured + unstructured prompts
        (`'纳入 AGE >= 18 且病理提示肺癌'`, `'AGE >= 18 and pathology report confirms cancer'`,
        or any trailing/unmapped clause) with `HTTP 422 UNMAPPED_UNSTRUCTURED_CRITERION`,
        while cleanly parsing multi-clause structured prompts (`in 0, 1`, `between 18 and 75`).
        """
        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client, project_name="SYN-F06-NL-CLAUSES")
        pid, ds_id = project["id"], dataset["id"]

        for mixed_bad_prompt in [
            "纳入 AGE >= 18 且病理提示肺癌",
            "AGE >= 18 and pathology report confirms cancer",
            "纳入 AGE >= 18 且心功能状态良好",
            "AGE >= 18 unknown clinical qualifier",
        ]:
            resp_bad = client.post(
                f"/api/datasets/{ds_id}/cohorts/nl-parse?project_id={pid}",
                json={"prompt": mixed_bad_prompt},
            )
            assert resp_bad.status_code == 422, f"Expected 422 for {mixed_bad_prompt!r}, got {resp_bad.text}"
            assert resp_bad.json()["code"] == "UNMAPPED_UNSTRUCTURED_CRITERION"

        # Valid multi-clause structured prompt 1: `'纳入 AGE >= 18 且 ECOG in 0, 1，排除 PPROTFL = Y'`
        ds_ecog = client.post(
            "/api/datasets",
            json={"name": "SYN_NL_ECOG", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        ecog_csv = "SUBJID,AGE,ECOG,RANDFL,PPROTFL\nSYN-SUBJ-0401,55,0,Y,N\nSYN-SUBJ-0402,62,1,Y,Y\nSYN-SUBJ-0403,70,2,Y,N\n"
        ecog_file = client.post(
            f"/api/datasets/{ds_ecog['id']}/files?project_id={pid}",
            files=[("files", ("SYN_NL_ECOG.csv", io.BytesIO(ecog_csv.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_ecog['id']}/variables?project_id={pid}&file_id={ecog_file['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "AGE", "effective_data_type": "numeric"},
                    {"column_name": "ECOG", "effective_data_type": "ordinal"},
                    {"column_name": "RANDFL", "effective_data_type": "categorical"},
                    {"column_name": "PPROTFL", "effective_data_type": "categorical"},
                ]
            },
        )

        r_multi_cn = client.post(
            f"/api/datasets/{ds_ecog['id']}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "纳入 AGE >= 18 且 ECOG in 0, 1，排除 PPROTFL = Y"},
        )
        assert r_multi_cn.status_code == 200, r_multi_cn.text
        steps_cn = r_multi_cn.json()["criteria"]
        assert [(s["criterion_type"], s["column_name"], s["operator"], s["value"]) for s in steps_cn] == [
            ("inclusion", "AGE", "gte", 18.0),
            ("inclusion", "ECOG", "in", ["0", "1"]),
            ("exclusion", "PPROTFL", "eq", "Y"),
        ]

        # Valid multi-clause structured prompt 2: `'AGE between 18 and 75 and RANDFL = Y'`
        r_multi_en = client.post(
            f"/api/datasets/{ds_ecog['id']}/cohorts/nl-parse?project_id={pid}",
            json={"prompt": "AGE between 18 and 75 and RANDFL = Y"},
        )
        assert r_multi_en.status_code == 200, r_multi_en.text
        steps_en = r_multi_en.json()["criteria"]
        assert [(s["criterion_type"], s["column_name"], s["operator"], s["value"]) for s in steps_en] == [
            ("inclusion", "AGE", "between", [18.0, 75.0]),
            ("inclusion", "RANDFL", "eq", "Y"),
        ]


class TestF06NegativeValidationAndSecurity:
    """5. `UNKNOWN_COLUMN`, `DUPLICATE_SUBJECT_KEY`, lexical `"001"` vs `"1"`, operator injection, `TYPE_MISMATCH`, `INVALID_DATE_LITERAL`, zero `eval/exec`."""

    def test_unknown_column_operator_injection_type_mismatch_and_invalid_calendar_date(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client)
        pid, ds_id = project["id"], dataset["id"]

        # Hallucinated column -> 422 UNKNOWN_COLUMN
        r_unk = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"criterion_type": "inclusion", "column_name": "SYN_NONEXISTENT_COL", "operator": "eq", "value": "Y"}
                ]
            },
        )
        assert r_unk.status_code == 422
        assert r_unk.json()["code"] == "UNKNOWN_COLUMN"

        # Code-injection operator -> 422 INVALID_OPERATOR
        r_inj = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {
                        "criterion_type": "inclusion",
                        "column_name": "AGE",
                        "operator": "__import__('os').system('echo pwned')",
                        "value": 18,
                    }
                ]
            },
        )
        assert r_inj.status_code == 422
        assert r_inj.json()["code"] == "INVALID_OPERATOR"

        # Range operator on categorical column -> 422 TYPE_MISMATCH
        r_type1 = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"criterion_type": "inclusion", "column_name": "RANDFL", "operator": "gt", "value": "N"}
                ]
            },
        )
        assert r_type1.status_code == 422
        assert r_type1.json()["code"] == "TYPE_MISMATCH"

        # Non-numeric value on numeric column -> 422 TYPE_MISMATCH
        r_type2 = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"criterion_type": "inclusion", "column_name": "AGE", "operator": "gte", "value": "eighteen"}
                ]
            },
        )
        assert r_type2.status_code == 422
        assert r_type2.json()["code"] == "TYPE_MISMATCH"

        # Impossible calendar date "2025-02-30" in threshold -> 422 INVALID_DATE_LITERAL
        r_dt1 = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={
                "criteria": [
                    {"criterion_type": "inclusion", "column_name": "RANDDT", "operator": "gte", "value": "2025-02-30"}
                ]
            },
        )
        assert r_dt1.status_code == 422
        assert r_dt1.json()["code"] == "INVALID_DATE_LITERAL"

    def test_duplicate_subject_key_dirty_date_cells_and_lexical_leading_zero_keys(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        proj = client.post("/api/projects", json={"name": "SYN-F06-KEY-EDGE"}).json()
        pid = proj["id"]

        # A. Longitudinal table with duplicate SUBJID -> 422 DUPLICATE_SUBJECT_KEY
        ds_adae = client.post(
            "/api/datasets",
            json={"name": "SYN_ADAE_LONG", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        adae_csv = "SUBJID,AETERM_CAT,AESEV_NUM\nSYN-SUBJ-0001,RASH,1\nSYN-SUBJ-0001,NAUSEA,2\nSYN-SUBJ-0002,FATIGUE,1\n"
        client.post(
            f"/api/datasets/{ds_adae['id']}/files?project_id={pid}",
            files=[("files", ("SYN_ADAE_LONG.csv", io.BytesIO(adae_csv.encode("utf-8")), "text/csv"))],
        )
        dup_resp = client.post(
            f"/api/datasets/{ds_adae['id']}/cohorts/preview?project_id={pid}",
            json={"criteria": [{"criterion_type": "inclusion", "column_name": "AESEV_NUM", "operator": "gte", "value": 1}]},
        )
        assert dup_resp.status_code == 422
        assert dup_resp.json()["code"] == "DUPLICATE_SUBJECT_KEY"

        # B. Dirty date cell ("abc_not_date" and "2025-02-30") in table -> 422 INVALID_DATE_LITERAL
        ds_dirty_dt = client.post(
            "/api/datasets",
            json={"name": "SYN_DIRTY_DATES", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        dirty_csv = "SUBJID,VISITDT\nSYN-SUBJ-0001,2025-03-01\nSYN-SUBJ-0002,abc_not_date\nSYN-SUBJ-0003,2025-02-30\n"
        up_dirty = client.post(
            f"/api/datasets/{ds_dirty_dt['id']}/files?project_id={pid}",
            files=[("files", ("SYN_DIRTY_DATES.csv", io.BytesIO(dirty_csv.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_dirty_dt['id']}/variables?project_id={pid}&file_id={up_dirty['id']}",
            json={"variables": [{"column_name": "VISITDT", "effective_data_type": "date"}]},
        )
        dirty_resp = client.post(
            f"/api/datasets/{ds_dirty_dt['id']}/cohorts/preview?project_id={pid}",
            json={"criteria": [{"criterion_type": "inclusion", "column_name": "VISITDT", "operator": "gte", "value": "2025-01-01"}]},
        )
        assert dirty_resp.status_code == 422
        assert dirty_resp.json()["code"] == "INVALID_DATE_LITERAL"

        # C. Lexical leading-zero primary keys ("SYN-001"/"001" vs "1"): "001" and "1" MUST NOT collide as int 1!
        ds_lex = client.post(
            "/api/datasets",
            json={"name": "SYN_LEXICAL_KEYS", "project_id": pid, "patient_id_column": "SUBJID"},
        ).json()
        lex_csv = "SUBJID,AGE\n001,45\n1,52\n002,16\n2,61\nSYN-SUBJ-0005,49\n"
        up_lex = client.post(
            f"/api/datasets/{ds_lex['id']}/files?project_id={pid}",
            files=[("files", ("SYN_LEXICAL_KEYS.csv", io.BytesIO(lex_csv.encode("utf-8")), "text/csv"))],
        ).json()[0]
        client.patch(
            f"/api/datasets/{ds_lex['id']}/variables?project_id={pid}&file_id={up_lex['id']}",
            json={
                "variables": [
                    {"column_name": "SUBJID", "effective_data_type": "identifier", "clinical_role": "primary_key"},
                    {"column_name": "AGE", "effective_data_type": "numeric"},
                ]
            },
        )
        lex_draft = client.post(
            f"/api/datasets/{ds_lex['id']}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-Lexical-LeadZero",
                "criteria": [{"criterion_type": "inclusion", "column_name": "AGE", "operator": "gte", "value": 18}],
            },
        )
        assert lex_draft.status_code == 201, lex_draft.text
        lex_consort = lex_draft.json()["consort"]
        assert lex_consort["n0"] == 5
        assert lex_consort["final_subject_ids"] == ["001", "1", "2", "SYN-SUBJ-0005"]

        # Confirming lexical leading-zero dataset preserves "001" vs "1" through ScriptExecutor!
        lex_confirm = client.post(
            f"/api/cohorts/drafts/{lex_draft.json()['id']}/confirm?project_id={pid}",
            json={"output_dataset_name": "SYN_LEXICAL_DERIVED"},
        )
        assert lex_confirm.status_code == 201, lex_confirm.text
        derived_id = lex_confirm.json()["derived_dataset"]["id"]
        derived_csv = f06_app_env["upload_dir"] / derived_id / f"{derived_id}.csv"
        derived_df = pd.read_csv(derived_csv, dtype=str, keep_default_na=False)
        assert derived_df["SUBJID"].tolist() == ["001", "1", "2", "SYN-SUBJ-0005"]

    def test_static_ast_verifies_zero_eval_exec_or_df_query_in_f06_modules(self):
        app_root = Path(__file__).resolve().parent.parent / "app"
        target_files = [
            app_root / "services" / "cohort_compiler.py",
            app_root / "services" / "cohort_engine.py",
            app_root / "routers" / "cohorts.py",
        ]
        for py_file in target_files:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name):
                        assert node.func.id not in {"eval", "exec"}, f"Forbidden {node.func.id} in {py_file}"
                    elif isinstance(node.func, ast.Attribute) and node.func.attr == "query":
                        # SQLAlchemy `db.query(...)` is fine; `df.query(...)` string expression is forbidden
                        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                            raise AssertionError(f"Forbidden DataFrame.query string call in {py_file}")


class TestF06CompareIsolationAndLifecycle:
    """6. Multi-draft `v1 <-> v2` compare, `#3` cross-project `404` isolation, `DeletionCoordinator` cascade, `ICDE_TRIAL_MODE=1` `401` gate."""

    def test_multi_draft_compare_cross_project_isolation_and_deletion_cascade(self, f06_app_env):
        client: TestClient = f06_app_env["client"]
        proj_a, ds_a, _ = _setup_syn_100_dataset(client, project_name="SYN-PROJ-A")
        proj_b, ds_b, _ = _setup_syn_100_dataset(client, project_name="SYN-PROJ-B")
        pid_a, ds_a_id = proj_a["id"], ds_a["id"]
        pid_b, ds_b_id = proj_b["id"], ds_b["id"]

        # Missing project_id -> 422 PROJECT_SCOPE_REQUIRED
        no_pid = client.get(f"/api/datasets/{ds_a_id}/cohorts/drafts")
        assert no_pid.status_code == 422
        assert no_pid.json()["code"] == "PROJECT_SCOPE_REQUIRED"

        # Create v1 (AGE >= 18, exclude PPROTFL == 'Y', RANDDT >= 2025-01-01) and v2 (AGE >= 60, RANDFL == 'Y', RANDDT >= 2025-01-01)
        v1 = client.post(
            f"/api/datasets/{ds_a_id}/cohorts/drafts?project_id={pid_a}",
            json={
                "name": "SYN-Draft-v1-Broad",
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                    {"step_id": "exc_pprot", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                ],
            },
        ).json()
        v2 = client.post(
            f"/api/datasets/{ds_a_id}/cohorts/drafts?project_id={pid_a}",
            json={
                "name": "SYN-Draft-v2-SeniorNoExcl",
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [60, 75]},
                ],
            },
        ).json()

        cmp_resp = client.get(
            f"/api/cohorts/drafts/{v1['id']}/compare/{v2['id']}?project_id={pid_a}"
        )
        assert cmp_resp.status_code == 200, cmp_resp.text
        cmp_data = cmp_resp.json()

        v1_set = set(v1["consort"]["final_subject_ids"])
        v2_set = set(v2["consort"]["final_subject_ids"])
        assert cmp_data["delta_final_count"] == len(v2_set) - len(v1_set)
        assert set(cmp_data["added_subject_ids"]) == (v2_set - v1_set)
        assert set(cmp_data["removed_subject_ids"]) == (v1_set - v2_set)
        assert set(cmp_data["common_subject_ids"]) == (v1_set & v2_set)

        # Cross-project isolation: Project B attempting to read/patch/delete/compare/confirm Project A's draft -> 404
        assert client.get(f"/api/cohorts/drafts/{v1['id']}?project_id={pid_b}").status_code == 404
        assert client.patch(f"/api/cohorts/drafts/{v1['id']}?project_id={pid_b}", json={"name": "Hijack"}).status_code == 404
        assert client.delete(f"/api/cohorts/drafts/{v1['id']}?project_id={pid_b}").status_code == 404
        assert client.post(f"/api/cohorts/drafts/{v1['id']}/confirm?project_id={pid_b}").status_code == 404
        assert client.get(f"/api/datasets/{ds_a_id}/cohorts/drafts?project_id={pid_b}").status_code == 404

        # Create draft + adjudication on Project B, then test DeletionCoordinator dataset & project cascade cleanup
        draft_b = client.post(
            f"/api/datasets/{ds_b_id}/cohorts/drafts?project_id={pid_b}",
            json={
                "name": "SYN-Draft-B",
                "criteria": [
                    {"step_id": "inc_dt", "criterion_type": "inclusion", "column_name": "RANDDT", "operator": "gte", "value": "2025-01-01"}
                ],
            },
        ).json()
        adj_b = client.put(
            f"/api/cohorts/drafts/{draft_b['id']}/adjudications?project_id={pid_b}",
            json={"step_id": "inc_dt", "subject_id": "SYN-SUBJ-0021", "decision": "pass_step"},
        )
        assert adj_b.status_code == 200

        # Delete dataset B -> cascades CohortDraft & CohortDateAdjudication for ds_b_id
        del_ds_resp = client.delete(f"/api/datasets/{ds_b_id}?project_id={pid_b}")
        assert del_ds_resp.status_code == 204
        with f06_app_env["SessionLocal"]() as db:
            assert db.query(CohortDraft).filter(CohortDraft.dataset_id == ds_b_id).count() == 0
            assert db.query(CohortDateAdjudication).filter(CohortDateAdjudication.project_id == pid_b).count() == 0

        # Delete entire Project A -> cascades all Project A drafts, datasets, scripts, lineage
        del_proj_resp = client.delete(f"/api/projects/{pid_a}")
        assert del_proj_resp.status_code == 204
        with f06_app_env["SessionLocal"]() as db:
            assert db.query(CohortDraft).filter(CohortDraft.project_id == pid_a).count() == 0
            assert db.query(CohortDateAdjudication).filter(CohortDateAdjudication.project_id == pid_a).count() == 0
            assert db.query(DatasetLineage).count() == 0

    def test_trial_mode_auth_blocks_unauthenticated_cohort_requests_with_zero_writes(
        self,
        f06_app_env,
        monkeypatch: pytest.MonkeyPatch,
    ):
        client: TestClient = f06_app_env["client"]
        project, dataset, _ = _setup_syn_100_dataset(client, project_name="SYN-TRIAL-AUTH-F06")
        pid, ds_id = project["id"], dataset["id"]

        monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
        monkeypatch.setenv("ICDE_AUTH_USER", "syn-trial-pi")
        monkeypatch.setenv("ICDE_AUTH_PASSWORD", "syn-secret-pass-2026")

        # Unauthenticated calls to new Cohort endpoints MUST return 401 with zero DB writes
        r1 = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-Unauth-Draft",
                "criteria": [{"criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"}],
            },
        )
        assert r1.status_code == 401

        r2 = client.post(
            f"/api/datasets/{ds_id}/cohorts/preview?project_id={pid}",
            json={"criteria": []},
        )
        assert r2.status_code == 401

        with f06_app_env["SessionLocal"]() as db:
            assert db.query(CohortDraft).count() == 0

        # Authenticated Basic credential succeeds
        basic_tok = base64.b64encode(b"syn-trial-pi:syn-secret-pass-2026").decode("ascii")
        r_ok = client.post(
            f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid}",
            headers={"Authorization": f"Basic {basic_tok}"},
            json={
                "name": "SYN-Auth-Draft",
                "criteria": [{"criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"}],
            },
        )
        assert r_ok.status_code == 201, r_ok.text


class TestF05xF06VersionDiffStaleRederiveIntegration:
    """
    7. Cross-feature `#29 × #30` (`PIS-F05 × PIS-F06`) end-to-end interoperability (`100% SYN-*`):
    - `SYNTH_ADSL_V1` cohort confirmation with manual partial-date adjudication -> `DERIVED` dataset +
      reproducible `.py` script + `DERIVED_FROM` lineage
    - `SYNTH_ADSL_V2` linked via `VERSION_OF` -> automatic `#29` stale propagation (`is_stale = True`,
      deterministic `stale_reason`) + version diff verification
    - Case A (compatible `V2` preserving frozen `(step_id, subject_id, raw_date_value)` with zero new
      unadjudicated partial dates) -> `POST /api/datasets/{cohort_ds_id}/re-derive` succeeds cleanly,
      updates derived rows, clears `is_stale = False`, rebinds `DERIVED_FROM` lineage, preserves `RAW 0o444` & SHA-256
    - Case B (incompatible `V3` introducing new unadjudicated partial date AND incompatible `V4` mutating
      an adjudicated subject's raw date value) -> `#30` generated script pre-check deterministically rejects
      execution, and `#29` atomic rollback preserves prior derived file bytes on disk + DB metadata
      (`is_stale = True`) intact with zero orphaned staged files.
    """

    @staticmethod
    def _upload_and_configure_syn_adsl_version(
        client: TestClient,
        *,
        project_id: str,
        name: str,
        version_name: str,
        csv_text: str,
        parent_dataset_id: str | None = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        ds_payload: Dict[str, Any] = {
            "name": name,
            "description": f"Synthetic lock version {version_name} for F05xF06 interop",
            "project_id": project_id,
            "patient_id_column": "SUBJID",
            "study_name": "SYN-F05-F06",
            "version_name": version_name,
        }
        if parent_dataset_id is not None:
            ds_payload["parent_dataset_id"] = parent_dataset_id

        ds_resp = client.post("/api/datasets", json=ds_payload)
        assert ds_resp.status_code == 201, ds_resp.text
        ds = ds_resp.json()

        up_resp = client.post(
            f"/api/datasets/{ds['id']}/files?project_id={project_id}",
            files=[("files", (f"{name}.csv", io.BytesIO(csv_text.encode("utf-8")), "text/csv"))],
        )
        assert up_resp.status_code == 200, up_resp.text
        ds_file = up_resp.json()[0]

        patch_resp = client.patch(
            f"/api/datasets/{ds['id']}/variables?project_id={project_id}&file_id={ds_file['id']}",
            json={
                "variables": [
                    {
                        "column_name": "SUBJID",
                        "effective_data_type": "identifier",
                        "clinical_role": "primary_key",
                        "label": "受试者唯一编号",
                    },
                    {
                        "column_name": "RANDFL",
                        "effective_data_type": "categorical",
                        "clinical_role": "general",
                        "label": "随机化标志",
                        "missing_codes": ["UNK"],
                    },
                    {
                        "column_name": "AGE",
                        "effective_data_type": "numeric",
                        "clinical_role": "baseline_covariate",
                        "label": "基线年龄",
                        "missing_codes": ["999"],
                    },
                    {
                        "column_name": "RANDDT",
                        "effective_data_type": "date",
                        "clinical_role": "visit_time",
                        "label": "随机化日期",
                        "missing_codes": ["UNK"],
                    },
                    {
                        "column_name": "PPROTFL",
                        "effective_data_type": "categorical",
                        "clinical_role": "general",
                        "label": "重大方案违背",
                        "missing_codes": ["UNK"],
                    },
                ]
            },
        )
        assert patch_resp.status_code == 200, patch_resp.text
        refreshed = client.get(f"/api/datasets/{ds['id']}?project_id={project_id}")
        assert refreshed.status_code == 200
        return refreshed.json(), ds_file

    def test_f05_x_f06_version_stale_compatible_rederive_and_incompatible_partial_date_atomic_rollback(
        self,
        f06_app_env,
    ):
        client: TestClient = f06_app_env["client"]
        upload_dir: Path = f06_app_env["upload_dir"]

        proj_resp = client.post("/api/projects", json={"name": "SYN-F05-F06-INTEROP"})
        assert proj_resp.status_code == 201, proj_resp.text
        pid = proj_resp.json()["id"]

        # ------------------------------------------------------------------
        # Step 1: Upload SYNTH_ADSL_V1 with partial dates, adjudicate & confirm cohort (#30)
        # ------------------------------------------------------------------
        v1_csv = "\n".join(
            [
                "SUBJID,RANDFL,AGE,RANDDT,PPROTFL",
                "SYN-SUBJ-0001,Y,52,2025-04-10,N",  # clean eligible
                "SYN-SUBJ-0002,Y,61,2025-06,N",     # partial date -> manual pass_step
                "SYN-SUBJ-0003,Y,58,2025-UNK,N",    # partial date -> manual exclude_at_step
                "SYN-SUBJ-0004,Y,16,2025-05-01,N",  # excluded by AGE between [18, 75] in V1
                "SYN-SUBJ-0005,Y,49,2025-05-12,Y",  # excluded by PPROTFL == 'Y'
                "SYN-SUBJ-0006,N,45,2025-03,N",     # upstream-excluded partial date (RANDFL == 'N')
            ]
        ) + "\n"
        ds_v1, file_v1 = self._upload_and_configure_syn_adsl_version(
            client,
            project_id=pid,
            name="SYNTH_ADSL_V1",
            version_name="v1.0",
            csv_text=v1_csv,
        )
        v1_id = ds_v1["id"]
        v1_raw_path = upload_dir / v1_id / file_v1["file_name"]
        assert stat.S_IMODE(v1_raw_path.stat().st_mode) == 0o444
        v1_sha = WorkspaceGuard.compute_sha256(v1_raw_path)

        draft_resp = client.post(
            f"/api/datasets/{v1_id}/cohorts/drafts?project_id={pid}",
            json={
                "name": "SYN-FAS-Confirmed",
                "criteria": [
                    {"step_id": "inc_rand", "criterion_type": "inclusion", "column_name": "RANDFL", "operator": "eq", "value": "Y"},
                    {"step_id": "inc_age", "criterion_type": "inclusion", "column_name": "AGE", "operator": "between", "value": [18, 75]},
                    {"step_id": "inc_dt", "criterion_type": "inclusion", "column_name": "RANDDT", "operator": "gte", "value": "2025-01-01"},
                    {"step_id": "exc_pprot", "criterion_type": "exclusion", "column_name": "PPROTFL", "operator": "eq", "value": "Y"},
                ],
            },
        )
        assert draft_resp.status_code == 201, draft_resp.text
        draft_id = draft_resp.json()["id"]
        assert draft_resp.json()["consort"]["total_pending_adjudication_count"] == 2
        assert draft_resp.json()["consort"]["confirm_ready"] is False

        adj_resp = client.put(
            f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid}",
            json={
                "items": [
                    {
                        "step_id": "inc_dt",
                        "subject_id": "SYN-SUBJ-0002",
                        "raw_date_value": "2025-06",
                        "decision": "pass_step",
                        "note": "SYN EDC query confirmed June 2025 enrollment",
                    },
                    {
                        "step_id": "inc_dt",
                        "subject_id": "SYN-SUBJ-0003",
                        "raw_date_value": "2025-UNK",
                        "decision": "exclude_at_step",
                        "note": "SYN month unverified before database lock",
                    },
                ]
            },
        )
        assert adj_resp.status_code == 200, adj_resp.text
        assert adj_resp.json()["consort"]["confirm_ready"] is True

        confirm_resp = client.post(
            f"/api/cohorts/drafts/{draft_id}/confirm?project_id={pid}",
            json={"output_dataset_name": "SYNTH_COHORT_CONFIRMED"},
        )
        assert confirm_resp.status_code == 201, confirm_resp.text
        confirm_payload = confirm_resp.json()
        cohort_ds = confirm_payload["derived_dataset"]
        cohort_ds_id = cohort_ds["id"]
        cohort_script_id = confirm_payload["script"]["id"]

        assert cohort_ds["type"] == "DERIVED"
        assert cohort_ds["is_stale"] is False
        assert cohort_ds["stale_reason"] is None
        assert cohort_ds["row_count"] == 2
        assert cohort_ds["source_dataset_id"] == v1_id
        assert cohort_ds["script_id"] == cohort_script_id
        assert confirm_payload["lineage_relationship"] == "DERIVED_FROM"

        with f06_app_env["SessionLocal"]() as db:
            lin_v1 = (
                db.query(DatasetLineage)
                .filter(
                    DatasetLineage.child_id == cohort_ds_id,
                    DatasetLineage.relationship == "DERIVED_FROM",
                )
                .all()
            )
            assert len(lin_v1) == 1
            assert lin_v1[0].parent_id == v1_id
            assert lin_v1[0].script_id == cohort_script_id

        # ------------------------------------------------------------------
        # Step 2: Upload compatible SYNTH_ADSL_V2 linked via VERSION_OF -> #29 marks cohort stale
        # ------------------------------------------------------------------
        v2_csv = "\n".join(
            [
                "SUBJID,RANDFL,AGE,RANDDT,PPROTFL",
                "SYN-SUBJ-0001,Y,52,2025-04-10,N",
                "SYN-SUBJ-0002,Y,61,2025-06,N",     # frozen adjudicated partial date preserved
                "SYN-SUBJ-0003,Y,58,2025-UNK,N",    # frozen adjudicated partial date preserved
                "SYN-SUBJ-0004,Y,34,2025-05-01,N",  # corrected AGE 16 -> 34 (now eligible!)
                "SYN-SUBJ-0005,Y,49,2025-05-12,Y",
                "SYN-SUBJ-0006,N,45,2025-03,N",     # frozen upstream-excluded partial date preserved
                "SYN-SUBJ-0007,Y,44,2025-07-15,N",  # new clean eligible subject
                "SYN-SUBJ-0008,Y,67,2025-08-20,N",  # new clean eligible subject
            ]
        ) + "\n"
        ds_v2, file_v2 = self._upload_and_configure_syn_adsl_version(
            client,
            project_id=pid,
            name="SYNTH_ADSL_V2",
            version_name="v2.0",
            csv_text=v2_csv,
            parent_dataset_id=v1_id,
        )
        v2_id = ds_v2["id"]
        v2_raw_path = upload_dir / v2_id / file_v2["file_name"]
        assert stat.S_IMODE(v2_raw_path.stat().st_mode) == 0o444
        v2_sha = WorkspaceGuard.compute_sha256(v2_raw_path)

        # Verify #29 version diff between V1 and V2
        diff_v1_v2 = client.get(f"/api/datasets/{v2_id}/diff?project_id={pid}")
        assert diff_v1_v2.status_code == 200, diff_v1_v2.text
        diff_body = diff_v1_v2.json()
        assert diff_body["old_dataset_id"] == v1_id
        assert diff_body["new_dataset_id"] == v2_id
        assert diff_body["added_subjects"] == 2
        assert diff_body["removed_subjects"] == 0
        assert diff_body["modified_subjects"] == 1

        # Verify #29 automatic BFS stale propagation onto #30's confirmed cohort dataset
        stale_after_v2 = client.get(f"/api/datasets/{cohort_ds_id}?project_id={pid}")
        assert stale_after_v2.status_code == 200
        stale_v2_json = stale_after_v2.json()
        assert stale_v2_json["is_stale"] is True
        assert stale_v2_json["stale_reason"] == (
            "Upstream source 'SYNTH_ADSL_V1 (v1.0)' has a newer lock version "
            "'SYNTH_ADSL_V2 (v2.0)' (hop 1)."
        )

        # ------------------------------------------------------------------
        # Step 3 (Case A): Compatible V2 re-derive succeeds, updates rows & clears is_stale
        # ------------------------------------------------------------------
        rederive_v2_resp = client.post(
            f"/api/datasets/{cohort_ds_id}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_v2_resp.status_code == 200, rederive_v2_resp.text
        refreshed_cohort = rederive_v2_resp.json()
        assert refreshed_cohort["is_stale"] is False
        assert refreshed_cohort["stale_reason"] is None
        assert refreshed_cohort["source_dataset_id"] == v2_id
        assert refreshed_cohort["version_name"] == "v2.0"
        assert refreshed_cohort["row_count"] == 5

        cohort_dir = upload_dir / cohort_ds_id
        cohort_v2_file_name = refreshed_cohort["files"][0]["file_name"]
        cohort_v2_csv_path = cohort_dir / cohort_v2_file_name
        cohort_v2_parquet_path = cohort_v2_csv_path.with_suffix(".parquet")
        assert cohort_v2_csv_path.is_file()
        assert cohort_v2_parquet_path.is_file()

        df_after_v2 = pd.read_csv(cohort_v2_csv_path, dtype=str, keep_default_na=False)
        assert df_after_v2["SUBJID"].tolist() == [
            "SYN-SUBJ-0001",
            "SYN-SUBJ-0002",
            "SYN-SUBJ-0004",
            "SYN-SUBJ-0007",
            "SYN-SUBJ-0008",
        ]

        # Snapshot post-V2 derived bytes & directory contents before Case B failure rollback checks
        cohort_v2_csv_bytes = cohort_v2_csv_path.read_bytes()
        cohort_v2_parquet_bytes = cohort_v2_parquet_path.read_bytes()
        cohort_v2_dir_entries = sorted(p.name for p in cohort_dir.iterdir())
        assert cohort_v2_dir_entries == sorted([cohort_v2_csv_path.name, cohort_v2_parquet_path.name])

        # Verify DERIVED_FROM lineage rebound cleanly to V2 and RAW files remain 0o444 + SHA-256 unchanged
        with f06_app_env["SessionLocal"]() as db:
            lin_v2 = (
                db.query(DatasetLineage)
                .filter(
                    DatasetLineage.child_id == cohort_ds_id,
                    DatasetLineage.relationship == "DERIVED_FROM",
                )
                .all()
            )
            assert len(lin_v2) == 1
            assert lin_v2[0].parent_id == v2_id
            assert lin_v2[0].script_id == cohort_script_id

        assert stat.S_IMODE(v1_raw_path.stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(v1_raw_path) == v1_sha
        assert stat.S_IMODE(v2_raw_path.stat().st_mode) == 0o444
        assert WorkspaceGuard.compute_sha256(v2_raw_path) == v2_sha

        # ------------------------------------------------------------------
        # Step 4 (Case B1): Incompatible V3 introduces a new unadjudicated partial date ->
        # pre-check rejects execution & #29 atomic rollback preserves disk bytes + DB metadata
        # ------------------------------------------------------------------
        v3_csv = v2_csv + "SYN-SUBJ-0009,Y,53,2025-09,N\n"
        ds_v3, file_v3 = self._upload_and_configure_syn_adsl_version(
            client,
            project_id=pid,
            name="SYNTH_ADSL_V3",
            version_name="v3.0",
            csv_text=v3_csv,
            parent_dataset_id=v2_id,
        )
        v3_id = ds_v3["id"]
        v3_raw_path = upload_dir / v3_id / file_v3["file_name"]
        assert stat.S_IMODE(v3_raw_path.stat().st_mode) == 0o444
        v3_sha = WorkspaceGuard.compute_sha256(v3_raw_path)

        stale_after_v3 = client.get(f"/api/datasets/{cohort_ds_id}?project_id={pid}").json()
        assert stale_after_v3["is_stale"] is True
        expected_v3_stale_reason = (
            "Upstream source 'SYNTH_ADSL_V2 (v2.0)' has a newer lock version "
            "'SYNTH_ADSL_V3 (v3.0)' (hop 1)."
        )
        assert stale_after_v3["stale_reason"] == expected_v3_stale_reason

        rederive_v3_resp = client.post(
            f"/api/datasets/{cohort_ds_id}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_v3_resp.status_code == 422, rederive_v3_resp.text
        err_v3 = rederive_v3_resp.json()
        assert err_v3["code"] == "REDERIVE_EXECUTION_FAILED"
        assert "UNADJUDICATED_PARTIAL_DATE_IN_SOURCE" in err_v3["message"]
        assert "SYN-SUBJ-0009" in err_v3["message"]

        # Verify zero orphaned staged files, byte-for-byte intact derived files, and intact DB metadata
        assert sorted(p.name for p in cohort_dir.iterdir()) == cohort_v2_dir_entries
        assert cohort_v2_csv_path.read_bytes() == cohort_v2_csv_bytes
        assert cohort_v2_parquet_path.read_bytes() == cohort_v2_parquet_bytes

        post_v3_fail_ds = client.get(f"/api/datasets/{cohort_ds_id}?project_id={pid}").json()
        assert post_v3_fail_ds["is_stale"] is True
        assert post_v3_fail_ds["stale_reason"] == expected_v3_stale_reason
        assert post_v3_fail_ds["row_count"] == 5
        assert post_v3_fail_ds["source_dataset_id"] == v2_id
        assert post_v3_fail_ds["files"][0]["file_name"] == cohort_v2_file_name

        # ------------------------------------------------------------------
        # Step 4 (Case B2): Incompatible V4 mutates adjudicated subject SYN-SUBJ-0002's raw date
        # ("2025-06" -> "2025-07") -> tamper guard rejects & atomic rollback preserves prior state
        # ------------------------------------------------------------------
        v4_csv = v2_csv.replace("SYN-SUBJ-0002,Y,61,2025-06,N", "SYN-SUBJ-0002,Y,61,2025-07,N")
        ds_v4, file_v4 = self._upload_and_configure_syn_adsl_version(
            client,
            project_id=pid,
            name="SYNTH_ADSL_V4",
            version_name="v4.0",
            csv_text=v4_csv,
            parent_dataset_id=v3_id,
        )
        v4_id = ds_v4["id"]
        v4_raw_path = upload_dir / v4_id / file_v4["file_name"]
        assert stat.S_IMODE(v4_raw_path.stat().st_mode) == 0o444
        v4_sha = WorkspaceGuard.compute_sha256(v4_raw_path)

        stale_after_v4 = client.get(f"/api/datasets/{cohort_ds_id}?project_id={pid}").json()
        assert stale_after_v4["is_stale"] is True
        expected_v4_stale_reason = (
            "Upstream source 'SYNTH_ADSL_V2 (v2.0)' has a newer lock version "
            "'SYNTH_ADSL_V4 (v4.0)' (hop 1)."
        )
        assert stale_after_v4["stale_reason"] == expected_v4_stale_reason

        rederive_v4_resp = client.post(
            f"/api/datasets/{cohort_ds_id}/re-derive?project_id={pid}",
            json={"project_id": pid},
        )
        assert rederive_v4_resp.status_code == 422, rederive_v4_resp.text
        err_v4 = rederive_v4_resp.json()
        assert err_v4["code"] == "REDERIVE_EXECUTION_FAILED"
        assert "UNRESOLVED_PARTIAL_DATE_ADJUDICATION" in err_v4["message"]
        assert "SYN-SUBJ-0002" in err_v4["message"]

        # Verify atomic rollback again: zero orphaned staged files, identical disk bytes, DB metadata preserved
        assert sorted(p.name for p in cohort_dir.iterdir()) == cohort_v2_dir_entries
        assert cohort_v2_csv_path.read_bytes() == cohort_v2_csv_bytes
        assert cohort_v2_parquet_path.read_bytes() == cohort_v2_parquet_bytes
        assert not any(
            p.name.startswith("icde_rederive_stage_") for p in upload_dir.rglob("*")
        )

        post_v4_fail_ds = client.get(f"/api/datasets/{cohort_ds_id}?project_id={pid}").json()
        assert post_v4_fail_ds["is_stale"] is True
        assert post_v4_fail_ds["stale_reason"] == expected_v4_stale_reason
        assert post_v4_fail_ds["row_count"] == 5
        assert post_v4_fail_ds["source_dataset_id"] == v2_id
        assert post_v4_fail_ds["files"][0]["file_name"] == cohort_v2_file_name

        with f06_app_env["SessionLocal"]() as db:
            lin_final = (
                db.query(DatasetLineage)
                .filter(
                    DatasetLineage.child_id == cohort_ds_id,
                    DatasetLineage.relationship == "DERIVED_FROM",
                )
                .all()
            )
            assert len(lin_final) == 1
            assert lin_final[0].parent_id == v2_id

        # All RAW files across V1..V4 remain 0o444 with unchanged SHA-256
        for raw_p, exp_sha in (
            (v1_raw_path, v1_sha),
            (v2_raw_path, v2_sha),
            (v3_raw_path, v3_sha),
            (v4_raw_path, v4_sha),
        ):
            assert stat.S_IMODE(raw_p.stat().st_mode) == 0o444
            assert WorkspaceGuard.compute_sha256(raw_p) == exp_sha

