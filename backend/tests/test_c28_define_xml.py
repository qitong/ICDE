"""
Synthetic acceptance tests for PIS-C28 (`qitong/ICDE#56`):
CDISC Define-XML v2.1 / v2.0 read-only alignment, Q2-redacted CodeList unmapped count,
manual-override-preserving `#17` backfill, and fail-closed XXE / namespace / cross-project defense.

Cases:
- SYN-DEFXML-01: v2.1 + v2.0 alignment, def:Origin rendering, selective backfill to #17,
  downstream Table 1 codebook_revision consistency, RAW 0o444 & SHA-256 immutability.
- SYN-DEFXML-02: Unmapped CodeList values report integer counts ONLY (zero raw cell echo),
  declared #17 missing_codes excluded from unmapped counts, existing manual overrides protected.
- SYN-DEFXML-03: XXE (<!DOCTYPE/<!ENTITY/SYSTEM/PUBLIC, UTF-16 BOM, custom entities),
  corrupted XML, non-Define ODM/generic XML, mixed/unsupported versions, >10 MB payload,
  cross-project 404, invalid selected_columns — all fail-closed with zero residue.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat

from fastapi.testclient import TestClient
import pandas as pd
import pyreadstat
from sqlalchemy import inspect as sa_inspect, text

from app.database import get_db
from app.main import create_app
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project


DEFINE_XML_V21_MULTI = """<?xml version="1.0" encoding="UTF-8"?>
<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"
     xmlns:def="http://www.cdisc.org/ns/def/v2.1"
     ODMVersion="1.3.2"
     FileType="Snapshot"
     FileOID="SYN.DEFINE.V21">
  <Study OID="SYN.STUDY.01">
    <GlobalVariables>
      <StudyName>SYN-STUDY-01</StudyName>
      <StudyDescription>Synthetic Define-XML v2.1 fixture</StudyDescription>
      <ProtocolName>SYN-PROTO-01</ProtocolName>
    </GlobalVariables>
    <MetaDataVersion OID="MDV.SYN.V21" Name="SYN ADaM v2.1" def:DefineVersion="2.1.0">
      <ItemGroupDef OID="IG.ADSL" Name="ADSL" SASDatasetName="ADSL" Repeating="No">
        <Description><TranslatedText xml:lang="en">Subject-Level Analysis Dataset</TranslatedText></Description>
        <ItemRef ItemOID="IT.ADSL.SUBJID" OrderNumber="1" Mandatory="Yes"/>
        <ItemRef ItemOID="IT.ADSL.AGE" OrderNumber="2" Mandatory="Yes"/>
        <ItemRef ItemOID="IT.ADSL.SEX" OrderNumber="3" Mandatory="Yes"/>
        <ItemRef ItemOID="IT.ADSL.ARM" OrderNumber="4" Mandatory="Yes"/>
        <ItemRef ItemOID="IT.ADSL.RACE" OrderNumber="5" Mandatory="No"/>
      </ItemGroupDef>
      <ItemGroupDef OID="IG.ADAE" Name="ADAE" SASDatasetName="ADAE" Repeating="Yes">
        <Description><TranslatedText xml:lang="en">Adverse Events Analysis Dataset</TranslatedText></Description>
        <ItemRef ItemOID="IT.ADAE.AEBODSYS" OrderNumber="1" Mandatory="Yes"/>
      </ItemGroupDef>

      <ItemDef OID="IT.ADSL.SUBJID" Name="SUBJID" DataType="text" SASFieldName="SUBJID">
        <Description><TranslatedText xml:lang="en">Subject Identifier for the Study</TranslatedText></Description>
        <def:Origin Type="Predecessor">
          <Description><TranslatedText xml:lang="en">DM.SUBJID</TranslatedText></Description>
        </def:Origin>
      </ItemDef>
      <ItemDef OID="IT.ADSL.AGE" Name="AGE" DataType="integer" SASFieldName="AGE">
        <Description><TranslatedText xml:lang="en">Age at Screening (Years)</TranslatedText></Description>
        <def:Origin Type="Derived">
          <Description><TranslatedText xml:lang="en">Derived from BRTHDTC and RFSTDTC</TranslatedText></Description>
        </def:Origin>
      </ItemDef>
      <ItemDef OID="IT.ADSL.SEX" Name="SEX" DataType="text" SASFieldName="SEX">
        <Description><TranslatedText xml:lang="en">Sex of Subject</TranslatedText></Description>
        <CodeListRef CodeListOID="CL.SEX"/>
        <def:Origin Type="Collected" Source="Investigator">
          <Description><TranslatedText xml:lang="en">CRF Demography Page 1</TranslatedText></Description>
        </def:Origin>
      </ItemDef>
      <ItemDef OID="IT.ADSL.ARM" Name="ARM" DataType="text" SASFieldName="ARM">
        <Description><TranslatedText xml:lang="en">Description of Planned Arm</TranslatedText></Description>
        <CodeListRef CodeListOID="CL.ARM"/>
        <def:Origin Type="Assigned" Source="Sponsor"/>
      </ItemDef>
      <ItemDef OID="IT.ADSL.RACE" Name="RACE" DataType="text" SASFieldName="RACE">
        <Description><TranslatedText xml:lang="en">Race Category</TranslatedText></Description>
        <def:Origin Type="Collected" Source="Subject"/>
      </ItemDef>
      <ItemDef OID="IT.ADAE.AEBODSYS" Name="AEBODSYS" DataType="text" SASFieldName="AEBODSYS">
        <Description><TranslatedText xml:lang="en">Body System or Organ Class</TranslatedText></Description>
        <def:Origin Type="Protocol"/>
      </ItemDef>

      <CodeList OID="CL.SEX" Name="Sex" DataType="text">
        <CodeListItem CodedValue="M">
          <Decode><TranslatedText xml:lang="en">Male</TranslatedText></Decode>
        </CodeListItem>
        <CodeListItem CodedValue="F">
          <Decode><TranslatedText xml:lang="en">Female</TranslatedText></Decode>
        </CodeListItem>
      </CodeList>
      <CodeList OID="CL.ARM" Name="Planned Arm" DataType="text">
        <EnumeratedItem CodedValue="SYN-A"/>
        <EnumeratedItem CodedValue="SYN-B"/>
      </CodeList>
    </MetaDataVersion>
  </Study>
</ODM>
"""

DEFINE_XML_V20 = """<?xml version="1.0" encoding="UTF-8"?>
<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"
     xmlns:def="http://www.cdisc.org/ns/def/v2.0"
     ODMVersion="1.3.2"
     FileType="Snapshot"
     FileOID="SYN.DEFINE.V20">
  <Study OID="SYN.STUDY.V20">
    <GlobalVariables>
      <StudyName>SYN-STUDY-V20</StudyName>
      <StudyDescription>Synthetic Define-XML v2.0 fixture</StudyDescription>
      <ProtocolName>SYN-PROTO-V20</ProtocolName>
    </GlobalVariables>
    <MetaDataVersion OID="MDV.SYN.V20" Name="SYN ADaM v2.0" def:DefineVersion="2.0.0">
      <ItemGroupDef OID="IG.ADSL" Name="ADSL" SASDatasetName="ADSL" Repeating="No">
        <ItemRef ItemOID="IT.AGE" OrderNumber="1" Mandatory="Yes"/>
        <ItemRef ItemOID="IT.SEX" OrderNumber="2" Mandatory="Yes"/>
      </ItemGroupDef>
      <ItemDef OID="IT.AGE" Name="AGE" DataType="integer">
        <Description><TranslatedText xml:lang="en">Age in Years (v2.0)</TranslatedText></Description>
        <def:Origin Type="eDT"/>
      </ItemDef>
      <ItemDef OID="IT.SEX" Name="SEX" DataType="text">
        <Description><TranslatedText xml:lang="en">Subject Sex (v2.0)</TranslatedText></Description>
        <CodeListRef CodeListOID="CL.SEX.V20"/>
        <def:Origin Type="CRF"/>
      </ItemDef>
      <CodeList OID="CL.SEX.V20" Name="Sex v2.0" DataType="text">
        <CodeListItem CodedValue="M"><Decode><TranslatedText>Male</TranslatedText></Decode></CodeListItem>
        <CodeListItem CodedValue="F"><Decode><TranslatedText>Female</TranslatedText></Decode></CodeListItem>
      </CodeList>
    </MetaDataVersion>
  </Study>
</ODM>
"""


def _snapshot_all_tables(db):
    names = sorted(sa_inspect(db.bind).get_table_names())
    assert len(names) == 18
    return {
        name: sorted(repr(row) for row in db.execute(text(f'SELECT * FROM "{name}"')).all())
        for name in names
    }


def _make_client(test_db, tmp_path):
    app = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        yield test_db

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def _seed_project_and_adsl(
    test_db,
    tmp_path: Path,
    *,
    use_xpt: bool = False,
    rows: list[dict] | None = None,
):
    project_a = Project(id="syn-proj-a", name="SYN Project A")
    project_b = Project(id="syn-proj-b", name="SYN Project B")
    test_db.add_all([project_a, project_b])

    raw_dir = tmp_path / "raw_adsl"
    raw_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(
        rows
        or [
            {"SUBJID": "SYN-001", "AGE": 52, "SEX": "M", "ARM": "SYN-A", "EXTRA_COL": "E1"},
            {"SUBJID": "SYN-002", "AGE": 61, "SEX": "F", "ARM": "SYN-B", "EXTRA_COL": "E2"},
            {"SUBJID": "SYN-003", "AGE": 48, "SEX": "M", "ARM": "SYN-A", "EXTRA_COL": "E3"},
            {"SUBJID": "SYN-004", "AGE": 59, "SEX": "F", "ARM": "SYN-B", "EXTRA_COL": "E4"},
        ]
    )

    if use_xpt:
        file_path = raw_dir / "SYN_ADSL.xpt"
        pyreadstat.write_xport(
            df,
            str(file_path),
            table_name="ADSL",
            column_labels={"AGE": "Age (XPT intrinsic)"},
        )
        file_type = "xpt"
        col_info = json.dumps(
            [
                {"name": "SUBJID", "data_type": "identifier"},
                {"name": "AGE", "data_type": "numeric", "label": "Age (XPT intrinsic)"},
                {"name": "SEX", "data_type": "categorical"},
                {"name": "ARM", "data_type": "categorical"},
                {"name": "EXTRA_COL", "data_type": "text"},
            ]
        )
    else:
        file_path = raw_dir / "SYN_ADSL.csv"
        df.to_csv(file_path, index=False)
        file_type = "csv"
        col_info = json.dumps(
            [
                {"name": "SUBJID", "data_type": "identifier"},
                {"name": "AGE", "data_type": "numeric"},
                {"name": "SEX", "data_type": "categorical"},
                {"name": "ARM", "data_type": "categorical"},
                {"name": "EXTRA_COL", "data_type": "text"},
            ]
        )

    os.chmod(file_path, 0o444)
    raw_sha = hashlib.sha256(file_path.read_bytes()).hexdigest()

    ds_a = Dataset(
        id="syn-ds-a",
        name="SYN_ADSL",
        project_id="syn-proj-a",
        type=DatasetType.RAW,
        patient_id_column="SUBJID",
        folder_path=str(raw_dir),
        file_count=1,
        row_count=len(df),
        column_count=len(df.columns),
    )
    ds_file_a = DatasetFile(
        id="syn-file-a",
        dataset_id="syn-ds-a",
        file_name=file_path.name,
        original_name=file_path.name,
        file_path=str(file_path),
        file_type=file_type,
        file_size=file_path.stat().st_size,
        row_count=len(df),
        column_count=len(df.columns),
        column_info=col_info,
        parse_status="parsed",
    )
    ds_b = Dataset(
        id="syn-ds-b",
        name="SYN_OTHER_B",
        project_id="syn-proj-b",
        type=DatasetType.RAW,
        folder_path=str(tmp_path / "raw_b"),
    )
    test_db.add_all([ds_a, ds_file_a, ds_b])
    test_db.commit()
    return file_path, raw_sha


def test_syn_defxml_01_v21_and_v20_alignment_and_selective_backfill(test_db, tmp_path):
    """SYN-DEFXML-01: v2.1 & v2.0 read-only inspect, selective #17 apply, Table 1 revision sync, RAW 0o444 intact."""
    raw_path, raw_sha = _seed_project_and_adsl(test_db, tmp_path, use_xpt=True)

    with _make_client(test_db, tmp_path) as client:
        before_db = _snapshot_all_tables(test_db)

        # 1. Read-only inspect with Define-XML v2.1 (multi-domain, auto-matches ADSL)
        resp_v21 = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert resp_v21.status_code == 200, resp_v21.text
        data_v21 = resp_v21.json()
        assert data_v21["read_only"] is True
        assert data_v21["spec_version"] == "v2.1"
        assert data_v21["define_version_attr"] == "2.1.0"
        assert data_v21["matched_item_group_oid"] == "IG.ADSL"
        assert len(data_v21["available_item_groups"]) == 2
        assert data_v21["matched_count"] == 4
        assert data_v21["dataset_only_count"] == 1
        assert data_v21["dataset_only_columns"] == ["EXTRA_COL"]
        assert data_v21["define_only_count"] == 1
        assert data_v21["define_only_columns"] == ["RACE"]
        assert data_v21["total_unmapped_code_count"] == 0

        by_col = {v["column_name"]: v for v in data_v21["variables"]}
        assert by_col["AGE"]["origin"]["type"] == "Derived"
        assert by_col["AGE"]["define_label"] == "Age at Screening (Years)"
        assert by_col["AGE"]["dataset_label"] == "Age (XPT intrinsic)"
        assert by_col["AGE"]["label_differs"] is True
        assert by_col["AGE"]["has_manual_override"] is False
        assert by_col["SEX"]["origin"]["badge"] == "Collected (Investigator)"
        assert by_col["SEX"]["codelist"]["coded_values"] == {"M": "Male", "F": "Female"}
        assert by_col["SEX"]["unmapped_code_count"] == 0
        assert by_col["ARM"]["codelist"]["coded_values"] == {"SYN-A": "SYN-A", "SYN-B": "SYN-B"}
        assert by_col["ARM"]["origin"]["badge"] == "Assigned (Sponsor)"
        assert by_col["EXTRA_COL"]["alignment_status"] == "dataset_only"
        assert by_col["EXTRA_COL"]["can_apply"] is False
        assert by_col["RACE"]["alignment_status"] == "define_only"
        assert by_col["RACE"]["can_apply"] is False

        # 2. Explicit ItemGroupDef switching (ADAE contains "Body System or Organ Class" -> verifies SYSTEM text not false-positive blocked!)
        resp_adae = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a", "item_group_oid": "IG.ADAE"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert resp_adae.status_code == 200, resp_adae.text
        assert resp_adae.json()["matched_item_group_oid"] == "IG.ADAE"
        assert resp_adae.json()["define_only_columns"] == ["AEBODSYS"]

        # 3. Read-only inspect with Define-XML v2.0
        resp_v20 = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V20.xml", DEFINE_XML_V20.encode("utf-8"), "application/xml")},
        )
        assert resp_v20.status_code == 200, resp_v20.text
        data_v20 = resp_v20.json()
        assert data_v20["spec_version"] == "v2.0"
        assert data_v20["define_version_attr"] == "2.0.0"
        v20_cols = {v["column_name"]: v for v in data_v20["variables"]}
        assert v20_cols["AGE"]["origin"]["badge"] == "eDT"
        assert v20_cols["SEX"]["origin"]["badge"] == "CRF"

        # Read-only inspect MUST leave SQLite completely untouched
        assert _snapshot_all_tables(test_db) == before_db

        # 4. Baseline Table 1 revision before apply
        t1_payload = {
            "project_id": "syn-proj-a",
            "dataset_id": "syn-ds-a",
            "file_id": "syn-file-a",
            "study_design": "RCT",
            "group_column": "ARM",
            "variables": [{"column_name": "AGE"}],
        }
        t1_before = client.post("/api/datasets/syn-ds-a/table1-results", json=t1_payload)
        assert t1_before.status_code == 200, t1_before.text
        assert t1_before.json()["source"]["codebook_revision"] == data_v21["codebook_revision"]

        # 5. Explicitly apply ONLY AGE and SEX (ARM remains unchecked and untouched!)
        apply_resp = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
            data={"selected_columns": json.dumps(["AGE", "SEX"]), "preserve_manual_overrides": "true"},
        )
        assert apply_resp.status_code == 200, apply_resp.text
        applied = apply_resp.json()
        assert applied["applied_count"] == 2
        assert applied["preserved_manual_override_count"] == 0
        assert applied["previous_codebook_revision"] == data_v21["codebook_revision"]
        assert applied["codebook_revision_changed"] is True
        assert applied["codebook_revision"] != applied["previous_codebook_revision"]

        # Verify #17 codebook contains AGE & SEX backfills while ARM is untouched
        vars_resp = client.get("/api/datasets/syn-ds-a/variables", params={"project_id": "syn-proj-a"})
        assert vars_resp.status_code == 200
        vars_by_col = {v["column_name"]: v for v in vars_resp.json()["variables"]}
        assert vars_by_col["AGE"]["label"] == "Age at Screening (Years)"
        assert "[Define-XML v2.1 Origin: Derived]" in (vars_by_col["AGE"]["description"] or "")
        assert vars_by_col["SEX"]["label"] == "Sex of Subject"
        assert vars_by_col["SEX"]["value_labels"] == {"M": "Male", "F": "Female"}
        assert "[Define-XML v2.1 Origin: Collected (Investigator)]" in (vars_by_col["SEX"]["description"] or "")
        assert vars_by_col["ARM"]["label"] is None
        assert vars_by_col["ARM"]["value_labels"] is None

        # Verify downstream Table 1 codebook_revision matches apply_resp["codebook_revision"]
        t1_after = client.post("/api/datasets/syn-ds-a/table1-results", json=t1_payload)
        assert t1_after.status_code == 200, t1_after.text
        assert t1_after.json()["source"]["codebook_revision"] == applied["codebook_revision"]
        assert t1_after.json()["source"]["codebook_revision"] != t1_before.json()["source"]["codebook_revision"]

    # RAW file permissions (0o444) and SHA-256 must be strictly unchanged
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_syn_defxml_02_unmapped_q2_zero_echo_and_manual_override_protection(test_db, tmp_path):
    """SYN-DEFXML-02: Unmapped CodeList values report count only (Q2 zero raw echo); manual overrides protected."""
    raw_path, raw_sha = _seed_project_and_adsl(
        test_db,
        tmp_path,
        use_xpt=False,
        rows=[
            {"SUBJID": "SYN-001", "AGE": 52, "SEX": "M", "ARM": "SYN-A", "EXTRA_COL": "E1"},
            {"SUBJID": "SYN-002", "AGE": 61, "SEX": "SYN_UNMAPPED_SECRET_A", "ARM": "SYN-B", "EXTRA_COL": "E2"},
            {"SUBJID": "SYN-003", "AGE": 48, "SEX": "SYN_UNMAPPED_SECRET_B", "ARM": "SYN-A", "EXTRA_COL": "E3"},
            {"SUBJID": "SYN-004", "AGE": 59, "SEX": "UNK", "ARM": "SYN-B", "EXTRA_COL": "E4"},
        ],
    )

    # Pre-seed #17 manual overrides: AGE has researcher manual label/description, SEX has declared missing_code "UNK"
    test_db.add_all(
        [
            DatasetVariable(
                dataset_id="syn-ds-a",
                file_id="syn-file-a",
                column_name="AGE",
                column_order=1,
                inferred_data_type="numeric",
                effective_data_type="numeric",
                is_type_overridden=False,
                label="研究者手工年龄标签",
                clinical_role="baseline_covariate",
                description="手工保留说明",
                missing_codes=[],
            ),
            DatasetVariable(
                dataset_id="syn-ds-a",
                file_id="syn-file-a",
                column_name="SEX",
                column_order=2,
                inferred_data_type="categorical",
                effective_data_type="categorical",
                is_type_overridden=False,
                label=None,
                clinical_role="general",
                missing_codes=["UNK"],
            ),
        ]
    )
    test_db.commit()

    with _make_client(test_db, tmp_path) as client:
        inspect_resp = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert inspect_resp.status_code == 200, inspect_resp.text
        # Q2 STRICT: raw unmapped cell strings must NEVER appear anywhere in response body!
        assert "SYN_UNMAPPED_SECRET_A" not in inspect_resp.text
        assert "SYN_UNMAPPED_SECRET_B" not in inspect_resp.text

        body = inspect_resp.json()
        by_col = {v["column_name"]: v for v in body["variables"]}
        # UNK is excluded as a declared #17 missing_code; only the 2 secret unmapped cells count
        assert by_col["SEX"]["checked_non_missing_count"] == 3
        assert by_col["SEX"]["unmapped_code_count"] == 2
        assert body["total_unmapped_code_count"] == 2
        assert by_col["AGE"]["has_manual_override"] is True
        assert "label" in by_col["AGE"]["manual_override_fields"]
        assert "description" in by_col["AGE"]["manual_override_fields"]

        # Default apply (preserve_manual_overrides=True) must NOT silently overwrite AGE manual label/description
        apply_protected = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": DEFINE_XML_V21_MULTI,
                "filename": "SYN_DEFINE_V21.xml",
                "selected_columns": ["AGE", "SEX"],
                "preserve_manual_overrides": True,
            },
        )
        assert apply_protected.status_code == 200, apply_protected.text
        res_prot = apply_protected.json()
        assert res_prot["preserved_manual_override_count"] == 1
        applied_map = {r["column_name"]: r for r in res_prot["applied_columns"]}
        assert applied_map["AGE"]["updated_fields"] == []
        assert "label" in applied_map["AGE"]["skipped_manual_override_fields"]
        assert "description" in applied_map["AGE"]["skipped_manual_override_fields"]
        assert "label" in applied_map["SEX"]["updated_fields"]
        assert "value_labels" in applied_map["SEX"]["updated_fields"]

        vars_after_prot = {v["column_name"]: v for v in res_prot["variables"]}
        assert vars_after_prot["AGE"]["label"] == "研究者手工年龄标签"
        assert vars_after_prot["AGE"]["description"] == "手工保留说明"
        assert vars_after_prot["SEX"]["label"] == "Sex of Subject"
        assert vars_after_prot["SEX"]["value_labels"] == {"M": "Male", "F": "Female"}
        # Declared missing_codes on SEX must stay intact
        assert vars_after_prot["SEX"]["missing_codes"] == ["UNK"]

        # Explicit opt-out (preserve_manual_overrides=False) updates checked AGE while keeping clinical_role
        apply_override = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": DEFINE_XML_V21_MULTI,
                "filename": "SYN_DEFINE_V21.xml",
                "selected_columns": ["AGE"],
                "preserve_manual_overrides": False,
            },
        )
        assert apply_override.status_code == 200, apply_override.text
        vars_after_ov = {v["column_name"]: v for v in apply_override.json()["variables"]}
        assert vars_after_ov["AGE"]["label"] == "Age at Screening (Years)"
        assert vars_after_ov["AGE"]["clinical_role"] == "baseline_covariate"

    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_syn_defxml_03_fail_closed_xxe_corrupt_namespace_oversize_and_cross_project(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """SYN-DEFXML-03: All adversarial, malformed, non-Define, oversized, and cross-project requests fail closed."""
    raw_path, raw_sha = _seed_project_and_adsl(test_db, tmp_path, use_xpt=False)
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]

    xxe_payload = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        "<Study><MetaDataVersion>&xxe;</MetaDataVersion></Study></ODM>"
    )
    xxe_utf16_bytes = xxe_payload.encode("utf-16")
    public_dtd_payload = (
        '<?xml version="1.0"?><!DOCTYPE odm PUBLIC "-//CDISC//DTD" "http://example.invalid/odm.dtd">'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1"/>'
    )
    custom_entity_payload = (
        '<?xml version="1.0"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        "<Study><MetaDataVersion>&lol;</MetaDataVersion></Study></ODM>"
    )
    corrupt_xml = "<ODM><Study><MetaDataVersion></ODM>"
    plain_odm_xml = (
        '<?xml version="1.0"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3">'
        '<Study OID="S1"><MetaDataVersion OID="M1"/></Study></ODM>'
    )
    generic_xml = '<?xml version="1.0"?><root><item>hello</item></root>'
    mixed_ns_xml = (
        '<?xml version="1.0"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" '
        'xmlns:def="http://www.cdisc.org/ns/def/v2.1" '
        'xmlns:def20="http://www.cdisc.org/ns/def/v2.0">'
        '<Study OID="S1"><MetaDataVersion OID="M1" def:DefineVersion="2.1.0"/></Study></ODM>'
    )
    bad_version_xml = (
        '<?xml version="1.0"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        '<Study OID="S1"><MetaDataVersion OID="M1" def:DefineVersion="1.0.0"/></Study></ODM>'
    )

    with _make_client(test_db, tmp_path) as client:
        before_db = _snapshot_all_tables(test_db)

        # 1. XXE UTF-8, UTF-16 BOM, PUBLIC DTD, custom entity
        for fname, payload_bytes in [
            ("xxe.xml", xxe_payload.encode("utf-8")),
            ("xxe_utf16.xml", xxe_utf16_bytes),
            ("public_dtd.xml", public_dtd_payload.encode("utf-8")),
            ("entity_ref.xml", custom_entity_payload.encode("utf-8")),
        ]:
            res = client.post(
                "/api/datasets/syn-ds-a/define-xml/inspect",
                params={"project_id": "syn-proj-a"},
                files={"file": (fname, payload_bytes, "application/xml")},
            )
            assert res.status_code == 400, (fname, res.status_code, res.text)
            assert res.json()["code"] == "XML_ENTITY_FORBIDDEN"

        # 2. Corrupted XML, non-Define ODM, generic XML, mixed namespace, bad version
        cases = [
            ("corrupt.xml", corrupt_xml.encode("utf-8"), 400, "INVALID_DEFINE_XML_SYNTAX"),
            ("plain_odm.xml", plain_odm_xml.encode("utf-8"), 422, "NOT_DEFINE_XML"),
            ("generic.xml", generic_xml.encode("utf-8"), 422, "NOT_DEFINE_XML"),
            ("mixed.xml", mixed_ns_xml.encode("utf-8"), 422, "AMBIGUOUS_DEFINE_XML_NAMESPACE"),
            ("bad_ver.xml", bad_version_xml.encode("utf-8"), 422, "UNSUPPORTED_DEFINE_XML_VERSION"),
            ("empty.xml", b"   ", 400, "EMPTY_DEFINE_XML"),
            ("evil.py.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), 400, "INVALID_DEFINE_XML_FILENAME"),
            ("binary.xml", b"MZ\x90\x00notxml", 400, "INVALID_DEFINE_XML_SYNTAX"),
        ]
        for fname, payload_bytes, expected_status, expected_code in cases:
            res = client.post(
                "/api/datasets/syn-ds-a/define-xml/inspect",
                params={"project_id": "syn-proj-a"},
                files={"file": (fname, payload_bytes, "application/xml")},
            )
            assert res.status_code == expected_status, (fname, res.status_code, res.text)
            assert res.json()["code"] == expected_code

        # 3. Oversized (> 10 MB)
        oversized = b"<ODM>" + (b"A" * (10 * 1024 * 1024 + 64)) + b"</ODM>"
        res_big = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("huge.xml", oversized, "application/xml")},
        )
        assert res_big.status_code == 422
        assert res_big.json()["code"] == "DEFINE_XML_TOO_LARGE"

        # 4. Cross-project 404 & missing project_id 422 (both inspect and apply)
        res_cross_inspect = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-b"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert res_cross_inspect.status_code == 404

        res_cross_apply = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-b"},
            json={"define_xml": DEFINE_XML_V21_MULTI, "selected_columns": ["AGE"]},
        )
        assert res_cross_apply.status_code == 404

        res_no_proj = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert res_no_proj.status_code == 422

        # 5. Apply with empty or non-matched selected_columns must fail closed atomically
        res_empty_sel = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={"define_xml": DEFINE_XML_V21_MULTI, "selected_columns": []},
        )
        assert res_empty_sel.status_code == 422
        assert res_empty_sel.json()["code"] == "EMPTY_SELECTED_COLUMNS"

        res_bad_sel = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={"define_xml": DEFINE_XML_V21_MULTI, "selected_columns": ["AGE", "RACE"]},
        )
        assert res_bad_sel.status_code == 422
        assert res_bad_sel.json()["code"] == "INVALID_SELECTED_COLUMNS"

        # Zero DB mutations, zero upload disk residue, RAW file untouched
        assert _snapshot_all_tables(test_db) == before_db
        assert list(upload_dir.iterdir()) == []

    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
    assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha
