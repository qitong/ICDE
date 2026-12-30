"""
End-to-end synthetic acceptance tests for `PIS-C30` / `qitong/ICDE#58`:
CDISC USDM v4.0 JSON Digital Protocol Read-Only Parsing, Design Views & Dual-Version Structural Diff.

Covers:
- `SYN-USDM-01`: Full CDISC USDM v4.0 v1/v2 parsing across all 4 read-only views (Arms, Epochs/SoA,
  Eligibility Criteria, Endpoints/Estimands), exact field-level structural diff (`added`/`removed`/
  `modified`/`unchanged`), BM25 & `@references/` compatibility, and `0o444` / SHA-256 invariance.
- `SYN-USDM-02`: Option A graceful degradation when optional sections (e.g. `estimands`) are absent,
  `studyVersions` root variant & name-based fallback matching, and `DeletionCoordinator` 100%
  cascade cleanup (zero DB rows & zero disk files).
- `SYN-USDM-03`: Fail-closed security & isolation negative suite — malformed JSON, NaN/Infinity,
  duplicate keys, deep nesting JSON bomb (depth 40 & depth 5000), node-count bomb, non-USDM
  ordinary JSON, >20 MB upload cap, binary/shebang/double-extension disguises, cross-project `404`,
  non-USDM reference `422`, same-document diff `422`, and `ICDE_TRIAL_MODE=1` `401` guard —
  all with ZERO disk or SQLite residue.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db
from app.main import create_app
from app.models.base import Base
from app.models.cohort import CohortDraft
from app.models.reference import ReferenceDocument, ReferenceSection
from app.routers import datasets as datasets_router


def _build_syn_usdm_v1() -> Dict[str, Any]:
    """Synthetic CDISC USDM v4.0 protocol v1 with all 4 canonical sections populated."""
    return {
        "usdmVersion": "4.0.0",
        "systemName": "SYN-DDF-AUTHOR",
        "systemVersion": "1.0.0",
        "study": {
            "id": "syn-study-001",
            "name": "SYN-ONC-401",
            "label": "Synthetic Phase II Oncology Protocol (USDM v4.0)",
            "description": "100% synthetic digital protocol fixture for PIS-C30 verification.",
            "versions": [
                {
                    "id": "syn-ver-1",
                    "versionIdentifier": "1.0",
                    "rationale": "Initial synthetic protocol baseline",
                    "studyInterventions": [
                        {"id": "iv-a", "name": "SYN-DRUG-A 100mg QD"},
                        {"id": "iv-b", "name": "SYN-PLACEBO QD"},
                    ],
                    "eligibilityCriterionItems": [
                        {
                            "id": "ci-inc-1",
                            "identifier": "INC-01",
                            "name": "Adult Age",
                            "text": "Age >= 18 years at informed consent.",
                        },
                        {
                            "id": "ci-inc-2",
                            "identifier": "INC-02",
                            "name": "Performance Status",
                            "text": "ECOG performance status 0 or 1.",
                        },
                        {
                            "id": "ci-exc-1",
                            "identifier": "EXC-01",
                            "name": "Prior Therapy",
                            "text": "Prior exposure to SYN-DRUG-A within 90 days.",
                        },
                        {
                            "id": "ci-exc-2",
                            "identifier": "EXC-02",
                            "name": "Organ Function",
                            "text": "Baseline AST or ALT > 3.0 x ULN.",
                        },
                    ],
                    "studyDesigns": [
                        {
                            "id": "syn-design-1",
                            "name": "SYN-Parallel-Design",
                            "arms": [
                                {
                                    "id": "arm-exp",
                                    "name": "Experimental Arm",
                                    "label": "SYN-DRUG-A 100mg",
                                    "description": "Oral SYN-DRUG-A once daily in 28-day cycles.",
                                    "type": {
                                        "code": "C174266",
                                        "decode": "Investigational Arm",
                                        "codeSystem": "NCI",
                                    },
                                    "dataOriginType": {
                                        "code": "C188863",
                                        "decode": "Collected",
                                        "codeSystem": "NCI",
                                    },
                                },
                                {
                                    "id": "arm-ctrl",
                                    "name": "Control Arm",
                                    "label": "SYN-PLACEBO",
                                    "description": "Matched oral placebo once daily.",
                                    "type": {
                                        "code": "C49648",
                                        "decode": "Placebo Comparator Arm",
                                        "codeSystem": "NCI",
                                    },
                                    "dataOriginType": {
                                        "code": "C188863",
                                        "decode": "Collected",
                                        "codeSystem": "NCI",
                                    },
                                },
                            ],
                            "epochs": [
                                {
                                    "id": "ep-scr",
                                    "name": "Screening",
                                    "description": "28-day pre-randomization screening window.",
                                    "type": {"code": "C48262", "decode": "Screening"},
                                    "sequenceOrder": 1,
                                },
                                {
                                    "id": "ep-trt",
                                    "name": "Treatment",
                                    "description": "Active blinded treatment cycles.",
                                    "type": {"code": "C101526", "decode": "Treatment"},
                                    "sequenceOrder": 2,
                                },
                            ],
                            "activities": [
                                {"id": "act-icf", "name": "Informed Consent"},
                                {"id": "act-lab", "name": "Central Hematology Lab"},
                                {"id": "act-img", "name": "RECIST Tumor Assessment"},
                            ],
                            "encounters": [
                                {
                                    "id": "enc-v1",
                                    "name": "V1 Screening",
                                    "type": {"code": "C159705", "decode": "Clinic Visit"},
                                },
                                {
                                    "id": "enc-v2",
                                    "name": "V2 Week 4",
                                    "type": {"code": "C159705", "decode": "Clinic Visit"},
                                },
                                {
                                    "id": "enc-v3",
                                    "name": "V3 Week 8",
                                    "type": {"code": "C159705", "decode": "Clinic Visit"},
                                },
                            ],
                            "scheduleTimelines": [
                                {
                                    "id": "tl-main",
                                    "name": "Main SoA Timeline",
                                    "instances": [
                                        {
                                            "id": "inst-1",
                                            "encounterId": "enc-v1",
                                            "epochId": "ep-scr",
                                            "activityIds": ["act-icf", "act-lab"],
                                        },
                                        {
                                            "id": "inst-2",
                                            "encounterId": "enc-v2",
                                            "epochId": "ep-trt",
                                            "activityIds": ["act-lab"],
                                        },
                                        {
                                            "id": "inst-3",
                                            "encounterId": "enc-v3",
                                            "epochId": "ep-trt",
                                            "activityIds": ["act-lab", "act-img"],
                                        },
                                    ],
                                    "timings": [
                                        {
                                            "id": "tim-1",
                                            "relativeFromScheduledInstanceId": "inst-1",
                                            "value": "Day -28 to Day -1",
                                            "windowLower": "0d",
                                            "windowUpper": "0d",
                                            "windowLabel": "Day -28 to -1",
                                        },
                                        {
                                            "id": "tim-2",
                                            "relativeFromScheduledInstanceId": "inst-2",
                                            "value": "Day 28",
                                            "windowLower": "-3d",
                                            "windowUpper": "+3d",
                                        },
                                        {
                                            "id": "tim-3",
                                            "relativeFromScheduledInstanceId": "inst-3",
                                            "value": "Day 56",
                                            "windowLower": "-3d",
                                            "windowUpper": "+3d",
                                        },
                                    ],
                                }
                            ],
                            "eligibilityCriteria": [
                                {
                                    "id": "ec-inc-1",
                                    "identifier": "INC-01",
                                    "name": "Adult Age",
                                    "category": {"code": "C25532", "decode": "Inclusion"},
                                    "criterionItemId": "ci-inc-1",
                                },
                                {
                                    "id": "ec-inc-2",
                                    "identifier": "INC-02",
                                    "name": "Performance Status",
                                    "category": {"code": "C25532", "decode": "Inclusion"},
                                    "criterionItemId": "ci-inc-2",
                                },
                                {
                                    "id": "ec-exc-1",
                                    "identifier": "EXC-01",
                                    "name": "Prior Therapy",
                                    "category": {"code": "C25370", "decode": "Exclusion"},
                                    "criterionItemId": "ci-exc-1",
                                },
                                {
                                    "id": "ec-exc-2",
                                    "identifier": "EXC-02",
                                    "name": "Organ Function",
                                    "category": {"code": "C25370", "decode": "Exclusion"},
                                    "criterionItemId": "ci-exc-2",
                                },
                            ],
                            "objectives": [
                                {
                                    "id": "obj-1",
                                    "name": "Primary Efficacy Objective",
                                    "level": {"code": "C85826", "decode": "Primary"},
                                    "endpoints": [
                                        {
                                            "id": "ep-pfs",
                                            "name": "Progression-Free Survival (PFS)",
                                            "description": "Time from randomization to blinded IRC progression or death.",
                                            "purpose": "Efficacy",
                                        }
                                    ],
                                },
                                {
                                    "id": "obj-2",
                                    "name": "Secondary Safety Objective",
                                    "level": {"code": "C85827", "decode": "Secondary"},
                                    "endpoints": [
                                        {
                                            "id": "ep-ae",
                                            "name": "Grade >= 3 TEAE Incidence",
                                            "description": "Proportion of subjects experiencing CTCAE v5.0 Grade >= 3 TEAEs.",
                                            "purpose": "Safety",
                                        }
                                    ],
                                },
                            ],
                            "estimands": [
                                {
                                    "id": "est-pfs-1",
                                    "name": "Primary PFS Estimand",
                                    "populationSummary": "All randomized subjects in SYN-ONC-401 FAS",
                                    "interventionIds": ["iv-a", "iv-b"],
                                    "variableOfInterestId": "ep-pfs",
                                    "summaryMeasure": "Stratified Cox Hazard Ratio and 95% CI",
                                    "intercurrentEvents": [
                                        {
                                            "id": "ice-1",
                                            "name": "Treatment Discontinuation",
                                            "text": "Discontinuation of assigned drug for toxicity",
                                            "strategy": {"code": "C188827", "decode": "Treatment Policy"},
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }


def _build_syn_usdm_v2() -> Dict[str, Any]:
    """Amendment v2: adds 1 Exclusion Criterion (`EXC-03`) and widens V2 Week 4 visit window."""
    doc = _build_syn_usdm_v1()
    version = doc["study"]["versions"][0]
    version["id"] = "syn-ver-2"
    version["versionIdentifier"] = "2.0"
    version["rationale"] = "Amendment 1: widen Week 4 visit window and add QTcF exclusion criterion"
    version["eligibilityCriterionItems"].append(
        {
            "id": "ci-exc-3",
            "identifier": "EXC-03",
            "name": "QTcF Prolongation",
            "text": "Baseline QTcF > 470 ms on triplicate ECG.",
        }
    )
    design = version["studyDesigns"][0]
    design["eligibilityCriteria"].append(
        {
            "id": "ec-exc-3",
            "identifier": "EXC-03",
            "name": "QTcF Prolongation",
            "category": {"code": "C25370", "decode": "Exclusion"},
            "criterionItemId": "ci-exc-3",
        }
    )
    # Modify V2 Week 4 visit window from -3d/+3d -> -5d/+5d
    timings = design["scheduleTimelines"][0]["timings"]
    timings[1]["windowLower"] = "-5d"
    timings[1]["windowUpper"] = "+5d"
    return doc


@pytest.fixture
def c30_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "syn_c30.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)

    app = create_app()

    def _override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    with TestClient(app) as client:
        yield {
            "client": client,
            "SessionFactory": SessionFactory,
            "upload_dir": upload_dir,
            "db_file": db_file,
        }

    engine.dispose()


def _create_project(client: TestClient, name: str) -> str:
    resp = client.post("/api/projects", json={"name": name, "description": f"Synthetic {name}"})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_syn_usdm_01_parse_four_views_exact_diff_bm25_and_0444_sha_invariance(c30_env):
    """
    `SYN-USDM-01`:
    - Upload `SYN_PROTOCOL_USDM_v1.json` and `SYN_PROTOCOL_USDM_v2.json`.
    - Validate all 4 structured views (Arms, Epochs/SoA, Eligibility Criteria, Endpoints/Estimands).
    - Validate dual-version field-level diff hits exact `1 added / 1 modified / 0 removed` (and reverses cleanly).
    - Validate BM25 search works on USDM references, zero F06 CohortDrafts created, and `0o444`/SHA-256 unchanged.
    """
    client: TestClient = c30_env["client"]
    SessionFactory = c30_env["SessionFactory"]
    pid = _create_project(client, "SYN-C30-USDM-01")

    v1_bytes = json.dumps(_build_syn_usdm_v1(), indent=2).encode("utf-8")
    v2_bytes = json.dumps(_build_syn_usdm_v2(), indent=2).encode("utf-8")
    v1_sha = hashlib.sha256(v1_bytes).hexdigest()
    v2_sha = hashlib.sha256(v2_bytes).hexdigest()

    r1 = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_PROTOCOL_USDM_v1.json", v1_bytes, "application/json")},
    )
    assert r1.status_code == 201, r1.text
    ref1 = r1.json()
    assert ref1["file_type"] == "json"
    assert ref1["has_text_layer"] is True
    assert ref1["parse_status"] == "parsed"
    assert ref1["parse_warning"] is None
    assert ref1["sha256"] == v1_sha

    r2 = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_PROTOCOL_USDM_v2.json", v2_bytes, "application/json")},
    )
    assert r2.status_code == 201, r2.text
    ref2 = r2.json()
    assert ref2["sha256"] == v2_sha

    # Snapshot disk lock modes and file bytes before read-only endpoints
    with SessionFactory() as db:
        doc1 = db.query(ReferenceDocument).filter(ReferenceDocument.id == ref1["id"]).first()
        doc2 = db.query(ReferenceDocument).filter(ReferenceDocument.id == ref2["id"]).first()
        assert doc1 is not None and doc2 is not None
        path1, path2 = Path(doc1.file_path), Path(doc2.file_path)

    for p, expected_sha in ((path1, v1_sha), (path2, v2_sha)):
        assert stat.S_IMODE(p.stat().st_mode) == 0o444
        assert stat.S_IMODE(p.parent.stat().st_mode) == 0o555
        assert hashlib.sha256(p.read_bytes()).hexdigest() == expected_sha

    # Structured read-only USDM view for v1
    usdm1_resp = client.get(f"/api/projects/{pid}/references/{ref1['id']}/usdm")
    assert usdm1_resp.status_code == 200, usdm1_resp.text
    usdm1 = usdm1_resp.json()
    assert usdm1["schema_version"] == "icde.usdm.v1"
    assert usdm1["usdm_version"] == "4.0.0"
    assert usdm1["study"]["study_name"] == "SYN-ONC-401"
    assert usdm1["study"]["version_identifier"] == "1.0"
    assert len(usdm1["arms"]) == 2
    assert len(usdm1["epochs"]) == 2
    assert len(usdm1["encounters"]) == 3
    assert len(usdm1["eligibility_criteria"]) == 4
    assert len(usdm1["endpoints"]) == 2
    assert len(usdm1["estimands"]) == 1
    assert usdm1["missing_optional_sections"] == []
    assert usdm1["warnings"] == []
    assert "F06" in usdm1["read_only_notice"]

    # Check resolved SoA fields on V2 Week 4
    v2_enc = next(e for e in usdm1["encounters"] if e["id"] == "enc-v2")
    assert v2_enc["epoch_name"] == "Treatment"
    assert v2_enc["timing_value"] == "Day 28"
    assert v2_enc["window_label"] == "-3d / +3d"
    assert v2_enc["activities"] == ["Central Hematology Lab"]

    # Check resolved eligibility criteria text & categories
    inc_count = sum(1 for c in usdm1["eligibility_criteria"] if c["category"] == "inclusion")
    exc_count = sum(1 for c in usdm1["eligibility_criteria"] if c["category"] == "exclusion")
    assert inc_count == 2 and exc_count == 2
    assert any("Age >= 18" in c["text"] for c in usdm1["eligibility_criteria"])

    # Check resolved estimand treatment & variable of interest
    est = usdm1["estimands"][0]
    assert "SYN-DRUG-A" in (est["treatment"] or "")
    assert est["variable_of_interest"] == "Progression-Free Survival (PFS)"
    assert len(est["intercurrent_events"]) == 1

    # Dual-version field-level structural diff: v1 -> v2
    diff_resp = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": ref1["id"], "target_id": ref2["id"]},
    )
    assert diff_resp.status_code == 200, diff_resp.text
    diff = diff_resp.json()
    assert diff["schema_version"] == "icde.usdm_diff.v1"
    assert diff["counts"] == {"added": 1, "removed": 0, "modified": 1, "unchanged": 13}

    ec_diff = diff["sections"]["eligibility_criteria"]
    assert ec_diff["added"] == 1
    assert ec_diff["removed"] == 0
    assert ec_diff["modified"] == 0
    assert ec_diff["unchanged"] == 4
    added_crit = next(item for item in ec_diff["items"] if item["status"] == "added")
    assert "EXC-03" in added_crit["display_name"]
    assert "QTcF > 470 ms" in added_crit["target_item"]["text"]

    enc_diff = diff["sections"]["encounters"]
    assert enc_diff["added"] == 0
    assert enc_diff["removed"] == 0
    assert enc_diff["modified"] == 1
    assert enc_diff["unchanged"] == 2
    mod_enc = next(item for item in enc_diff["items"] if item["status"] == "modified")
    assert mod_enc["display_name"] == "V2 Week 4"
    changed_fields = {fc["field"]: (fc["base_value"], fc["target_value"]) for fc in mod_enc["field_changes"]}
    assert changed_fields["window_before"] == ("-3d", "-5d")
    assert changed_fields["window_after"] == ("+3d", "+5d")
    assert changed_fields["window_label"] == ("-3d / +3d", "-5d / +5d")

    # Reverse direction diff: v2 -> v1 swaps added <-> removed symmetrically
    rev_resp = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": ref2["id"], "target_id": ref1["id"]},
    )
    assert rev_resp.status_code == 200
    rev = rev_resp.json()
    assert rev["counts"] == {"added": 0, "removed": 1, "modified": 1, "unchanged": 13}
    assert rev["sections"]["eligibility_criteria"]["removed"] == 1

    # Pure local BM25 search still finds clauses inside USDM JSON reference
    bm25_resp = client.post(
        "/api/references/search",
        json={"project_id": pid, "query": "QTcF Prolongation", "reference_id": ref2["id"]},
    )
    assert bm25_resp.status_code == 200
    bm25 = bm25_resp.json()
    assert bm25["hit_count"] >= 1
    assert "QTcF" in bm25["hits"][0]["excerpt"]

    # Verify zero F06 CohortDrafts created and disk files remain 0o444 with identical SHA-256
    with SessionFactory() as db:
        assert db.query(CohortDraft).count() == 0
    for p, expected_sha in ((path1, v1_sha), (path2, v2_sha)):
        assert stat.S_IMODE(p.stat().st_mode) == 0o444
        assert stat.S_IMODE(p.parent.stat().st_mode) == 0o555
        assert hashlib.sha256(p.read_bytes()).hexdigest() == expected_sha


def test_syn_usdm_02_graceful_optional_section_degradation_and_cascade_delete(c30_env):
    """
    `SYN-USDM-02`:
    - Upload valid USDM v4.0 JSON missing optional `estimands`, `epochs`, `encounters`, `endpoints`
      (and using root `studyVersions` + inline eligibility text without IDs to test fallback matching).
    - Verify Option A graceful degradation (`missing_optional_sections` & `warnings`, no crash).
    - Verify diff with a second degraded revision matches by fallback normalized name and detects
      added/removed/modified across Arms & Criteria.
    - Verify project deletion via `DeletionCoordinator` leaves 0 DB rows and 0 disk files.
    """
    client: TestClient = c30_env["client"]
    SessionFactory = c30_env["SessionFactory"]
    upload_dir: Path = c30_env["upload_dir"]
    pid = _create_project(client, "SYN-C30-USDM-02")

    minimal_v1 = {
        "usdmVersion": "4.0",
        "study": {"name": "SYN-MINIMAL-STUDY"},
        "studyVersions": [
            {
                "versionIdentifier": "0.1",
                "studyDesigns": [
                    {
                        "name": "Minimal Design",
                        "arms": [
                            {"name": "Arm Alpha", "description": "Standard dose"},
                            {"name": "Arm Legacy", "description": "To be removed"},
                        ],
                        "eligibilityCriteria": [
                            {
                                "identifier": "INC-1",
                                "name": "Diagnosis",
                                "category": "Inclusion",
                                "text": "Confirmed synthetic condition.",
                            }
                        ],
                    }
                ],
            }
        ],
    }
    minimal_v2 = {
        "usdmVersion": "4.0",
        "study": {"name": "SYN-MINIMAL-STUDY"},
        "studyVersions": [
            {
                "versionIdentifier": "0.2",
                "studyDesigns": [
                    {
                        "name": "Minimal Design",
                        "arms": [
                            {"name": "Arm Alpha", "description": "High dose"},
                            {"name": "Arm Beta", "description": "Newly added arm"},
                        ],
                        "eligibilityCriteria": [
                            {
                                "identifier": "INC-1",
                                "name": "Diagnosis",
                                "category": "Inclusion",
                                "text": "Confirmed synthetic condition.",
                            }
                        ],
                    }
                ],
            }
        ],
    }

    r1 = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_MINIMAL_v1.json", json.dumps(minimal_v1).encode("utf-8"), "application/json")},
    )
    assert r1.status_code == 201, r1.text
    ref1 = r1.json()
    assert ref1["parse_status"] == "parsed"
    assert ref1["parse_warning"] and "estimands" in ref1["parse_warning"]

    usdm1 = client.get(f"/api/projects/{pid}/references/{ref1['id']}/usdm")
    assert usdm1.status_code == 200, usdm1.text
    body1 = usdm1.json()
    assert body1["estimands"] == []
    assert "estimands" in body1["missing_optional_sections"]
    assert "epochs" in body1["missing_optional_sections"]
    assert "encounters" in body1["missing_optional_sections"]
    assert "endpoints" in body1["missing_optional_sections"]
    assert len(body1["warnings"]) == 4
    assert len(body1["arms"]) == 2
    assert len(body1["eligibility_criteria"]) == 1

    r2 = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_MINIMAL_v2.json", json.dumps(minimal_v2).encode("utf-8"), "application/json")},
    )
    assert r2.status_code == 201, r2.text
    ref2 = r2.json()

    diff_resp = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": ref1["id"], "target_id": ref2["id"]},
    )
    assert diff_resp.status_code == 200, diff_resp.text
    diff = diff_resp.json()
    arms_diff = diff["sections"]["arms"]
    assert arms_diff["added"] == 1
    assert arms_diff["removed"] == 1
    assert arms_diff["modified"] == 1
    assert arms_diff["unchanged"] == 0
    assert diff["sections"]["eligibility_criteria"]["unchanged"] == 1
    assert len(diff["warnings"]) == 2

    # Project cascade delete unlocks 0o555/0o444 and removes 100% of DB rows & disk files
    del_proj = client.delete(f"/api/projects/{pid}")
    assert del_proj.status_code == 204, del_proj.text

    with SessionFactory() as db:
        assert db.query(ReferenceDocument).filter(ReferenceDocument.project_id == pid).count() == 0
        assert db.query(ReferenceSection).filter(ReferenceSection.project_id == pid).count() == 0
    assert [p for p in upload_dir.rglob("*") if p.is_file()] == []


def test_syn_usdm_03_fail_closed_security_nesting_bomb_isolation_and_trial_auth(
    c30_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    `SYN-USDM-03`:
    - Malformed JSON, empty JSON, NaN/Infinity, duplicate keys, deep nesting bomb (depth 40 & 5000),
      node-count bomb, non-USDM ordinary JSON, wrong USDM version, >20 MB payload, binary/shebang/
      double-extension disguises -> ALL fail closed (`400`/`422`) with ZERO disk or SQLite residue.
    - Cross-project `404`, non-USDM `.md` reference `422`, same-document diff `422`, and `ICDE_TRIAL_MODE=1` `401`.
    """
    client: TestClient = c30_env["client"]
    SessionFactory = c30_env["SessionFactory"]
    upload_dir: Path = c30_env["upload_dir"]

    pid_a = _create_project(client, "SYN-C30-SEC-A")
    pid_b = _create_project(client, "SYN-C30-SEC-B")

    # Build nesting bombs (depth 40 object & depth 5000 array — iterative scanner must block without RecursionError)
    nested_obj_40 = ('{"a":' * 40) + "1" + ("}" * 40)
    nested_arr_5000 = ("[" * 5000) + "1" + ("]" * 5000)
    # Node count bomb (>150,000 commas/elements)
    node_bomb = ("[" + ",".join(["0"] * 150_005) + "]").encode("utf-8")
    # >20 MB oversized JSON payload
    oversized_json = b'{"usdmVersion":"4.0.0","pad":"' + (b"A" * (20 * 1024 * 1024 + 64)) + b'"}'

    rejected_cases: List[tuple[str, bytes, int, str]] = [
        ("SYN_MALFORMED.json", b'{"usdmVersion": "4.0.0", broken', 400, "MALFORMED_USDM_JSON"),
        ("SYN_EMPTY.json", b"", 400, "MALFORMED_USDM_JSON"),
        ("SYN_NAN.json", b'{"usdmVersion": "4.0.0", "val": NaN}', 400, "MALFORMED_USDM_JSON"),
        ("SYN_INF.json", b'{"usdmVersion": "4.0.0", "val": Infinity}', 400, "MALFORMED_USDM_JSON"),
        (
            "SYN_DUP_KEY.json",
            b'{"usdmVersion": "4.0.0", "usdmVersion": "4.0.0", "study": {}}',
            400,
            "MALFORMED_USDM_JSON",
        ),
        ("SYN_DEPTH_40.json", nested_obj_40.encode("utf-8"), 400, "USDM_JSON_DEPTH_EXCEEDED"),
        ("SYN_DEPTH_5000.json", nested_arr_5000.encode("utf-8"), 400, "USDM_JSON_DEPTH_EXCEEDED"),
        ("SYN_NODE_BOMB.json", node_bomb, 400, "USDM_JSON_NODE_LIMIT_EXCEEDED"),
        ("SYN_OVERSIZED.json", oversized_json, 400, "REFERENCE_FILE_TOO_LARGE"),
        ("SYN_PE_DISGUISE.json", b"MZ\x90\x00\x03\x00FAKE_JSON", 400, "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_NUL.json", b'{"usdmVersion":"4.0.0"\x00}', 400, "BINARY_DISGUISE_FORBIDDEN"),
        ("SYN_SHEBANG.json", b"#!/bin/sh\necho bad\n", 400, "EXECUTABLE_REFERENCE_FORBIDDEN"),
        (
            "SYN_script.py.json",
            json.dumps(_build_syn_usdm_v1()).encode("utf-8"),
            400,
            "EXECUTABLE_REFERENCE_FORBIDDEN",
        ),
        # Valid JSON but NOT USDM v4.0 -> 422 INVALID_USDM_SCHEMA
        ("SYN_PLAIN_OBJ.json", b'{"hello": "world", "items": [1, 2, 3]}', 422, "INVALID_USDM_SCHEMA"),
        ("SYN_PLAIN_ARR.json", b'[1, 2, 3]', 422, "INVALID_USDM_SCHEMA"),
        (
            "SYN_USDM_V3.json",
            json.dumps({"usdmVersion": "3.0.0", "study": {"versions": [{"studyDesigns": [{}]}]}}).encode("utf-8"),
            422,
            "INVALID_USDM_SCHEMA",
        ),
        (
            "SYN_NO_VERSIONS.json",
            json.dumps({"usdmVersion": "4.0.0", "study": {"name": "Empty"}}).encode("utf-8"),
            422,
            "INVALID_USDM_SCHEMA",
        ),
        (
            "SYN_EMPTY_DESIGNS.json",
            json.dumps({"usdmVersion": "4.0.0", "study": {"versions": [{"studyDesigns": []}]}}).encode("utf-8"),
            422,
            "INVALID_USDM_SCHEMA",
        ),
    ]

    for fname, payload, expected_status, expected_code in rejected_cases:
        resp = client.post(
            "/api/references/upload",
            data={"project_id": pid_a},
            files={"file": (fname, payload, "application/json")},
        )
        assert resp.status_code == expected_status, (
            f"Expected {expected_status} for {fname}, got {resp.status_code}: {resp.text}"
        )
        assert resp.json().get("code") == expected_code, (
            f"Expected code {expected_code} for {fname}, got {resp.json()}"
        )

    # Assert ZERO rows in SQLite and ZERO files on disk after all 18 rejected uploads
    with SessionFactory() as db:
        assert db.query(ReferenceDocument).count() == 0
        assert db.query(ReferenceSection).count() == 0
    assert [p for p in upload_dir.rglob("*") if p.is_file()] == []

    # Upload 2 valid USDM JSONs + 1 valid Markdown in Project A, and 1 valid USDM JSON in Project B
    a1 = client.post(
        "/api/references/upload",
        data={"project_id": pid_a},
        files={"file": ("SYN_A_v1.json", json.dumps(_build_syn_usdm_v1()).encode("utf-8"), "application/json")},
    ).json()
    a2 = client.post(
        "/api/references/upload",
        data={"project_id": pid_a},
        files={"file": ("SYN_A_v2.json", json.dumps(_build_syn_usdm_v2()).encode("utf-8"), "application/json")},
    ).json()
    a_md = client.post(
        "/api/references/upload",
        data={"project_id": pid_a},
        files={"file": ("SYN_A_SAP.md", b"# 1. Overview\nSynthetic markdown SAP.\n", "text/markdown")},
    ).json()
    b1 = client.post(
        "/api/references/upload",
        data={"project_id": pid_b},
        files={"file": ("SYN_B_v1.json", json.dumps(_build_syn_usdm_v1()).encode("utf-8"), "application/json")},
    ).json()

    # Cross-project 404 isolation
    assert client.get(f"/api/projects/{pid_b}/references/{a1['id']}/usdm").status_code == 404
    assert (
        client.get(
            f"/api/projects/{pid_b}/references/usdm-diff",
            params={"base_id": a1["id"], "target_id": a2["id"]},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/projects/{pid_a}/references/usdm-diff",
            params={"base_id": a1["id"], "target_id": b1["id"]},
        ).status_code
        == 404
    )

    # Same-document diff -> 422
    same_resp = client.get(
        f"/api/projects/{pid_a}/references/usdm-diff",
        params={"base_id": a1["id"], "target_id": a1["id"]},
    )
    assert same_resp.status_code == 422

    # Non-USDM markdown reference -> 422
    assert client.get(f"/api/projects/{pid_a}/references/{a_md['id']}/usdm").status_code == 422
    assert (
        client.get(
            f"/api/projects/{pid_a}/references/usdm-diff",
            params={"base_id": a1["id"], "target_id": a_md["id"]},
        ).status_code
        == 422
    )

    # Trial Auth fail-closed 401 guard
    monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-c30-trial-token")
    assert client.get(f"/api/projects/{pid_a}/references/{a1['id']}/usdm").status_code == 401
    assert (
        client.get(
            f"/api/projects/{pid_a}/references/usdm-diff",
            params={"base_id": a1["id"], "target_id": a2["id"]},
        ).status_code
        == 401
    )
    authed = client.get(
        f"/api/projects/{pid_a}/references/usdm-diff",
        params={"base_id": a1["id"], "target_id": a2["id"]},
        headers={"Authorization": "Bearer syn-c30-trial-token"},
    )
    assert authed.status_code == 200


def test_syn_usdm_04_r1_review_regressions_multipass_matching_reorder_overflow_version_and_sorting(
    c30_env,
):
    """
    Codex PR #67 R1 review regression suite (`P1-1`, `P1-2`, `P2-2`, `P2-3`, `P2-4`):
    - P1-1: Multi-pass fallback matching (`id -> identifier -> normalized name`) across both
      `eligibilityCriteria` and `arms` when `id` changes (`old-id -> new-id`) while `identifier`
      stays `"SYN-A"` and `description`/`text` is modified -> `modified=1, added=0, removed=0`.
    - P1-2: Duplicate unnamed/no-ID entities reordered (`Dose A`/`Dose B` swapped) -> `unchanged=2, modified=0`;
      duplicate group with 1 genuine edit + bidirectional symmetry -> `unchanged=1, modified=1` both ways;
      genuinely ambiguous duplicate group -> deterministic `removed`/`added` + ambiguity warning.
    - P2-2: Exponential float overflow (`1e1000` and `-1e1000`) rejected pre-persistence with `400 MALFORMED_USDM_JSON`.
    - P2-3: Bare `usdmVersion="4"` rejected with `422 INVALID_USDM_SCHEMA`; `"4.0"` and `"4.0.0"` accepted.
    - P2-4: Deterministic diff `items` ordering (`(key, status)`) invariant when input arrays are reordered.
    """
    client: TestClient = c30_env["client"]
    SessionFactory = c30_env["SessionFactory"]
    upload_dir: Path = c30_env["upload_dir"]
    pid = _create_project(client, "SYN-C30-R1-REG")

    # ---- P2-2: Positive & negative exponential overflow -> 400 MALFORMED_USDM_JSON, zero residue ----
    pos_overflow_raw = (
        b'{"usdmVersion":"4.0.0","study":{"name":"SYN-OVF","versions":[{"studyDesigns":'
        b'[{"name":"D1","arms":[{"name":1e1000}]}]}]}}'
    )
    neg_overflow_raw = (
        b'{"usdmVersion":"4.0.0","study":{"name":"SYN-OVF","versions":[{"studyDesigns":'
        b'[{"name":"D1","arms":[{"name":"Arm","description":-1e1000}]}]}]}}'
    )
    for fname, raw_payload in (
        ("SYN_POS_OVERFLOW.json", pos_overflow_raw),
        ("SYN_NEG_OVERFLOW.json", neg_overflow_raw),
    ):
        resp = client.post(
            "/api/references/upload",
            data={"project_id": pid},
            files={"file": (fname, raw_payload, "application/json")},
        )
        assert resp.status_code == 400, f"{fname}: expected 400, got {resp.status_code} {resp.text}"
        assert resp.json().get("code") == "MALFORMED_USDM_JSON"

    # ---- P2-3: Bare "4" rejected with 422 INVALID_USDM_SCHEMA; "4.0" & "4.0.0" accepted ----
    bare_v4 = {
        "usdmVersion": "4",
        "study": {"name": "SYN-BARE-V4", "versions": [{"studyDesigns": [{"name": "D1"}]}]},
    }
    bare_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_BARE_V4.json", json.dumps(bare_v4).encode("utf-8"), "application/json")},
    )
    assert bare_resp.status_code == 422, bare_resp.text
    assert bare_resp.json().get("code") == "INVALID_USDM_SCHEMA"

    with SessionFactory() as db:
        assert db.query(ReferenceDocument).count() == 0
    assert [p for p in upload_dir.rglob("*") if p.is_file()] == []

    for ver_str, fname in (("4.0", "SYN_V4_0.json"), ("4.0.0", "SYN_V4_0_0.json")):
        ok_payload = {
            "usdmVersion": ver_str,
            "study": {"name": f"SYN-OK-{ver_str}", "versions": [{"studyDesigns": [{"name": "D1"}]}]},
        }
        ok_resp = client.post(
            "/api/references/upload",
            data={"project_id": pid},
            files={"file": (fname, json.dumps(ok_payload).encode("utf-8"), "application/json")},
        )
        assert ok_resp.status_code == 201, ok_resp.text

    def _upload(fname: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        res = client.post(
            "/api/references/upload",
            data={"project_id": pid},
            files={"file": (fname, json.dumps(payload).encode("utf-8"), "application/json")},
        )
        assert res.status_code == 201, res.text
        return res.json()

    # ---- P1-1: Multi-pass fallback matching when `id` changes (`old-id -> new-id`) & `identifier="SYN-A"` ----
    p1_1_v1 = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-P1-1",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {
                                    "id": "arm-old-id",
                                    "identifier": "SYN-A",
                                    "name": "SYN-Arm",
                                    "description": "Original arm dose 50mg",
                                }
                            ],
                            "eligibilityCriteria": [
                                {
                                    "id": "old-id",
                                    "identifier": "SYN-A",
                                    "name": "SYN-Arm",
                                    "category": "Inclusion",
                                    "text": "Original inclusion text.",
                                }
                            ],
                        }
                    ]
                }
            ],
        },
    }
    p1_1_v2 = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-P1-1",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {
                                    "id": "arm-new-id",
                                    "identifier": "SYN-A",
                                    "name": "SYN-Arm",
                                    "description": "Updated arm dose 100mg",
                                }
                            ],
                            "eligibilityCriteria": [
                                {
                                    "id": "new-id",
                                    "identifier": "SYN-A",
                                    "name": "SYN-Arm",
                                    "category": "Inclusion",
                                    "text": "Updated inclusion text.",
                                }
                            ],
                        }
                    ]
                }
            ],
        },
    }
    r_p1_v1 = _upload("SYN_P1_1_v1.json", p1_1_v1)
    r_p1_v2 = _upload("SYN_P1_1_v2.json", p1_1_v2)

    # Confirm arm `identifier` is preserved in structured read view
    struct_p1 = client.get(f"/api/projects/{pid}/references/{r_p1_v1['id']}/usdm").json()
    assert struct_p1["arms"][0]["identifier"] == "SYN-A"

    diff_p1 = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_p1_v1["id"], "target_id": r_p1_v2["id"]},
    ).json()
    assert diff_p1["sections"]["arms"]["modified"] == 1
    assert diff_p1["sections"]["arms"]["added"] == 0
    assert diff_p1["sections"]["arms"]["removed"] == 0
    assert diff_p1["sections"]["arms"]["items"][0]["key"] == "ident:syn-a"
    assert diff_p1["sections"]["eligibility_criteria"]["modified"] == 1
    assert diff_p1["sections"]["eligibility_criteria"]["added"] == 0
    assert diff_p1["sections"]["eligibility_criteria"]["removed"] == 0
    assert diff_p1["sections"]["eligibility_criteria"]["items"][0]["key"] == "ident:syn-a"
    ec_fc = {fc["field"]: (fc["base_value"], fc["target_value"]) for fc in diff_p1["sections"]["eligibility_criteria"]["items"][0]["field_changes"]}
    assert ec_fc["text"] == ("Original inclusion text.", "Updated inclusion text.")

    # ---- P1-2: Duplicate unnamed/no-ID arms: reorder only, reorder + 1 genuine edit (symmetric), and ambiguous ----
    dup_v1 = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-DUP",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"name": "SYN-Arm", "description": "Dose A"},
                                {"name": "SYN-Arm", "description": "Dose B"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    dup_v2_reordered = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-DUP",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"name": "SYN-Arm", "description": "Dose B"},
                                {"name": "SYN-Arm", "description": "Dose A"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    dup_v3_one_edited = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-DUP",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"name": "SYN-Arm", "description": "Dose B"},
                                {"name": "SYN-Arm", "description": "Dose A-modified"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    dup_v4_both_changed = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-DUP",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"name": "SYN-Arm", "description": "Dose C"},
                                {"name": "SYN-Arm", "description": "Dose D"},
                            ],
                        }
                    ]
                }
            ],
        },
    }

    r_dup1 = _upload("SYN_DUP_v1.json", dup_v1)
    r_dup2 = _upload("SYN_DUP_v2_reordered.json", dup_v2_reordered)
    r_dup3 = _upload("SYN_DUP_v3_one_edited.json", dup_v3_one_edited)
    r_dup4 = _upload("SYN_DUP_v4_ambiguous.json", dup_v4_both_changed)

    # Pure reorder -> unchanged=2, modified=0
    diff_reorder = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_dup1["id"], "target_id": r_dup2["id"]},
    ).json()
    assert diff_reorder["sections"]["arms"]["unchanged"] == 2
    assert diff_reorder["sections"]["arms"]["modified"] == 0
    assert diff_reorder["sections"]["arms"]["added"] == 0
    assert diff_reorder["sections"]["arms"]["removed"] == 0

    # Reorder + 1 genuinely modified item -> unchanged=1, modified=1 (symmetric both directions)
    diff_one_fwd = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_dup1["id"], "target_id": r_dup3["id"]},
    ).json()
    diff_one_rev = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_dup3["id"], "target_id": r_dup1["id"]},
    ).json()
    for d in (diff_one_fwd, diff_one_rev):
        assert d["sections"]["arms"]["unchanged"] == 1
        assert d["sections"]["arms"]["modified"] == 1
        assert d["sections"]["arms"]["added"] == 0
        assert d["sections"]["arms"]["removed"] == 0
    fwd_mod = next(i for i in diff_one_fwd["sections"]["arms"]["items"] if i["status"] == "modified")
    rev_mod = next(i for i in diff_one_rev["sections"]["arms"]["items"] if i["status"] == "modified")
    assert fwd_mod["field_changes"][0]["base_value"] == "Dose A"
    assert fwd_mod["field_changes"][0]["target_value"] == "Dose A-modified"
    assert rev_mod["field_changes"][0]["base_value"] == "Dose A-modified"
    assert rev_mod["field_changes"][0]["target_value"] == "Dose A"

    # Genuinely ambiguous duplicate group (both changed) -> deterministic removed/added + ambiguity warning
    diff_ambig = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_dup1["id"], "target_id": r_dup4["id"]},
    ).json()
    assert diff_ambig["sections"]["arms"]["modified"] == 0
    assert diff_ambig["sections"]["arms"]["removed"] == 2
    assert diff_ambig["sections"]["arms"]["added"] == 2
    assert any("Ambiguous duplicate key" in w for w in diff_ambig["warnings"])

    # ---- P2-4: Deterministic diff `items` ordering when distinct-ID arrays are swapped ----
    sort_base = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-SORT",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"id": "arm-a", "name": "Arm A", "description": "Desc A"},
                                {"id": "arm-b", "name": "Arm B", "description": "Desc B"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    sort_target_ab = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-SORT",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"id": "arm-a", "name": "Arm A", "description": "Desc A"},
                                {"id": "arm-b", "name": "Arm B", "description": "Desc B"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    sort_target_ba = {
        "usdmVersion": "4.0.0",
        "study": {
            "name": "SYN-SORT",
            "versions": [
                {
                    "studyDesigns": [
                        {
                            "name": "D1",
                            "arms": [
                                {"id": "arm-b", "name": "Arm B", "description": "Desc B"},
                                {"id": "arm-a", "name": "Arm A", "description": "Desc A"},
                            ],
                        }
                    ]
                }
            ],
        },
    }
    r_sort_base = _upload("SYN_SORT_base.json", sort_base)
    r_sort_ab = _upload("SYN_SORT_ab.json", sort_target_ab)
    r_sort_ba = _upload("SYN_SORT_ba.json", sort_target_ba)

    diff_ab = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_sort_base["id"], "target_id": r_sort_ab["id"]},
    ).json()
    diff_ba = client.get(
        f"/api/projects/{pid}/references/usdm-diff",
        params={"base_id": r_sort_base["id"], "target_id": r_sort_ba["id"]},
    ).json()
    keys_ab = [item["key"] for item in diff_ab["sections"]["arms"]["items"]]
    keys_ba = [item["key"] for item in diff_ba["sections"]["arms"]["items"]]
    assert keys_ab == ["id:arm-a", "id:arm-b"]
    assert keys_ba == ["id:arm-a", "id:arm-b"]
