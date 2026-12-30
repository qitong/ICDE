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

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from fastapi.testclient import TestClient
import pandas as pd
import pyreadstat
from sqlalchemy import inspect as sa_inspect, text

from app.database import get_db
from app.main import create_app
from app.models.base import Base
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
    expected_tables = set(Base.metadata.tables.keys())
    assert set(names) == expected_tables
    assert not any("define_xml" in t.lower() or "definexml" in t.lower() for t in names)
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


@contextmanager
def _unlocked_for_cleanup(*dirs: Path):
    """Ensure 0o555/0o444 synthetic RAW fixtures are unlocked at teardown so pytest tmp_path cleanup succeeds."""
    try:
        yield
    finally:
        for d in dirs:
            if d.exists() and not d.is_symlink():
                try:
                    os.chmod(d, 0o755)
                except OSError:
                    pass
                for child in d.rglob("*"):
                    if not child.is_symlink():
                        try:
                            os.chmod(child, 0o755 if child.is_dir() else 0o644)
                        except OSError:
                            pass


def _seed_project_and_adsl(
    test_db,
    upload_dir: Path,
    *,
    use_xpt: bool = False,
    rows: list[dict] | None = None,
):
    project_a = Project(id="syn-proj-a", name="SYN Project A")
    project_b = Project(id="syn-proj-b", name="SYN Project B")
    test_db.add_all([project_a, project_b])

    raw_dir = upload_dir / "raw_adsl"
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_b_dir = upload_dir / "raw_b"
    raw_b_dir.mkdir(parents=True, exist_ok=True)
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
    os.chmod(raw_dir, 0o555)
    os.chmod(raw_b_dir, 0o555)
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
        folder_path=str(raw_b_dir),
    )
    test_db.add_all([ds_a, ds_file_a, ds_b])
    test_db.commit()
    return raw_dir, raw_b_dir, file_path, raw_sha


def test_syn_defxml_01_v21_and_v20_alignment_and_selective_backfill(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """SYN-DEFXML-01: v2.1 & v2.0 read-only inspect, selective #17 apply, Table 1 revision sync, RAW 0o444/0o555 intact."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, raw_path, raw_sha = _seed_project_and_adsl(test_db, upload_dir, use_xpt=True)

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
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
        assert "variables" not in applied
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

        # RAW file permissions (0o444), dir mode (0o555), and SHA-256 must be strictly unchanged
        assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(raw_dir.stat().st_mode) == 0o555
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_syn_defxml_02_unmapped_q2_zero_echo_and_manual_override_protection(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """SYN-DEFXML-02: Unmapped CodeList values report count only (Q2 zero raw echo); manual overrides protected."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, raw_path, raw_sha = _seed_project_and_adsl(
        test_db,
        upload_dir,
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

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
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
        # Q2 STRICT: /apply response body MUST NEVER echo any raw cell value!
        assert "SYN_UNMAPPED_SECRET_A" not in apply_protected.text
        assert "SYN_UNMAPPED_SECRET_B" not in apply_protected.text
        res_prot = apply_protected.json()
        assert "variables" not in res_prot
        assert res_prot["preserved_manual_override_count"] == 1
        applied_map = {r["column_name"]: r for r in res_prot["applied_columns"]}
        assert applied_map["AGE"]["updated_fields"] == []
        assert "label" in applied_map["AGE"]["skipped_manual_override_fields"]
        assert "description" in applied_map["AGE"]["skipped_manual_override_fields"]
        assert "label" in applied_map["SEX"]["updated_fields"]
        assert "value_labels" in applied_map["SEX"]["updated_fields"]

        vars_after_prot = {
            v["column_name"]: v
            for v in client.get("/api/datasets/syn-ds-a/variables", params={"project_id": "syn-proj-a"}).json()["variables"]
        }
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
        assert "SYN_UNMAPPED_SECRET_A" not in apply_override.text
        assert "SYN_UNMAPPED_SECRET_B" not in apply_override.text
        vars_after_ov = {
            v["column_name"]: v
            for v in client.get("/api/datasets/syn-ds-a/variables", params={"project_id": "syn-proj-a"}).json()["variables"]
        }
        assert vars_after_ov["AGE"]["label"] == "Age at Screening (Years)"
        assert vars_after_ov["AGE"]["clinical_role"] == "baseline_covariate"

        assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_syn_defxml_03_fail_closed_xxe_corrupt_namespace_oversize_and_cross_project(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """SYN-DEFXML-03: All adversarial, malformed, non-Define, oversized, and cross-project requests fail closed."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, raw_path, raw_sha = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)
    before_upload_entries = sorted(p.relative_to(upload_dir).as_posix() for p in upload_dir.rglob("*"))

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

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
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

        # 3. Oversized (> 10 MB XML part -> 422; > 10 MB + 256 KB envelope -> 413)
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
        after_upload_entries = sorted(p.relative_to(upload_dir).as_posix() for p in upload_dir.rglob("*"))
        assert after_upload_entries == before_upload_entries
        assert stat.S_IMODE(raw_path.stat().st_mode) == 0o444
        assert hashlib.sha256(raw_path.read_bytes()).hexdigest() == raw_sha


def test_r1_p1_1_q2_zero_raw_echo_with_preexisting_overlay_and_apply_summary(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """R1 P1-1: Pre-existing #17 overlay keys outside Define CodeList and /apply never leak raw cell values."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, _, _ = _seed_project_and_adsl(
        test_db,
        upload_dir,
        use_xpt=False,
        rows=[
            {"SUBJID": "SYN-001", "AGE": 52, "SEX": "SYN_UNMAPPED_SECRET_A", "ARM": "SYN-A", "EXTRA_COL": "SYN_EXTRA_CELL"},
            {"SUBJID": "SYN-002", "AGE": 61, "SEX": "M", "ARM": "SYN-B", "EXTRA_COL": "SYN_EXTRA_CELL"},
        ],
    )
    # Seed #17 overlays containing undeclared secret keys on BOTH matched SEX and dataset_only EXTRA_COL
    test_db.add_all(
        [
            DatasetVariable(
                dataset_id="syn-ds-a",
                file_id="syn-file-a",
                column_name="SEX",
                column_order=2,
                inferred_data_type="categorical",
                effective_data_type="categorical",
                is_type_overridden=False,
                value_labels={
                    "SYN_UNMAPPED_SECRET_A": "SECRET_OVERLAY_DECODE",
                    "M": "Male Overlay",
                },
                missing_codes=[],
            ),
            DatasetVariable(
                dataset_id="syn-ds-a",
                file_id="syn-file-a",
                column_name="EXTRA_COL",
                column_order=4,
                inferred_data_type="categorical",
                effective_data_type="categorical",
                is_type_overridden=False,
                value_labels={"SYN_EXTRA_CELL": "SECRET_EXTRA_DECODE"},
                missing_codes=[],
            ),
        ]
    )
    test_db.commit()

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        inspect_resp = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert inspect_resp.status_code == 200, inspect_resp.text
        for forbidden in ("SYN_UNMAPPED_SECRET_A", "SECRET_OVERLAY_DECODE", "SYN_EXTRA_CELL", "SECRET_EXTRA_DECODE"):
            assert forbidden not in inspect_resp.text

        by_col = {v["column_name"]: v for v in inspect_resp.json()["variables"]}
        assert by_col["SEX"]["current_value_labels"] == {"M": "Male Overlay"}
        assert by_col["SEX"]["codelist_differs"] is True
        assert by_col["SEX"]["unmapped_code_count"] == 1
        assert by_col["EXTRA_COL"]["current_value_labels"] is None

        # Apply ONLY AGE (SEX unchecked) AND apply SEX (checked): neither response may echo any raw cell value!
        for selected, preserve in [(["AGE"], True), (["SEX"], False)]:
            apply_resp = client.post(
                "/api/datasets/syn-ds-a/define-xml/apply",
                params={"project_id": "syn-proj-a"},
                json={
                    "define_xml": DEFINE_XML_V21_MULTI,
                    "filename": "SYN_DEFINE_V21.xml",
                    "selected_columns": selected,
                    "preserve_manual_overrides": preserve,
                },
            )
            assert apply_resp.status_code == 200, apply_resp.text
            assert "variables" not in apply_resp.json()
            for forbidden in ("SYN_UNMAPPED_SECRET_A", "SECRET_OVERLAY_DECODE", "SYN_EXTRA_CELL", "SECRET_EXTRA_DECODE"):
                assert forbidden not in apply_resp.text


def test_r1_p1_2_upload_dir_confinement_symlinks_and_raw_mode_enforcement(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """R1 P1-2: Path traversal (..), external symlinks, and tampered RAW 0o644/0o755 modes fail closed with 422."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, raw_path, _ = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)

    # Create an external synthetic file strictly outside UPLOAD_DIR
    external_csv = tmp_path / "SYN_EXTERNAL.csv"
    external_csv.write_text("SUBJID,AGE,SEX,ARM,EXTRA_COL\nSYN-EXT,40,M,SYN-A,E1\n", encoding="utf-8")
    os.chmod(external_csv, 0o444)

    ds_file = test_db.query(DatasetFile).filter(DatasetFile.id == "syn-file-a").first()
    assert ds_file is not None
    original_path_str = ds_file.file_path

    def _assert_both_endpoints_422(client: TestClient):
        r_ins = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_V21.xml", DEFINE_XML_V21_MULTI.encode("utf-8"), "application/xml")},
        )
        assert r_ins.status_code == 422, r_ins.text
        assert r_ins.json()["code"] == "DATASET_PATH_OR_PERMISSION_VIOLATION"

        r_app = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": DEFINE_XML_V21_MULTI,
                "filename": "SYN_DEFINE_V21.xml",
                "selected_columns": ["AGE"],
            },
        )
        assert r_app.status_code == 422, r_app.text
        assert r_app.json()["code"] == "DATASET_PATH_OR_PERMISSION_VIOLATION"

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        # 1. Path traversal with '..' escaping UPLOAD_DIR
        ds_file.file_path = str(raw_dir / ".." / ".." / "SYN_EXTERNAL.csv")
        test_db.commit()
        _assert_both_endpoints_422(client)

        # 2. Symlink inside raw_dir pointing outside UPLOAD_DIR
        os.chmod(raw_dir, 0o755)
        symlink_path = raw_dir / "SYN_LINK.csv"
        symlink_path.symlink_to(external_csv)
        os.chmod(raw_dir, 0o555)
        ds_file.file_path = str(symlink_path)
        test_db.commit()
        _assert_both_endpoints_422(client)

        # Restore original file path and remove symlink
        os.chmod(raw_dir, 0o755)
        symlink_path.unlink()
        ds_file.file_path = original_path_str
        test_db.commit()

        # 3. Tampered RAW directory mode (0o755 instead of 0o555)
        _assert_both_endpoints_422(client)

        # 4. Tampered RAW file mode (0o644 instead of 0o444) while dir is 0o555
        os.chmod(raw_path, 0o644)
        os.chmod(raw_dir, 0o555)
        _assert_both_endpoints_422(client)


def test_r1_p1_3_multipart_zero_disk_spool_and_envelope_size_limits(
    test_db, tmp_path, isolate_upload_and_secret_paths, monkeypatch
):
    """R1 P1-3: 2 MB valid Define-XML multipart upload never triggers SpooledTemporaryFile disk spool; >10 MB + envelope rejected pre-spool."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, _, _ = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)

    spool_calls: list[tuple] = []
    orig_spooled = tempfile.SpooledTemporaryFile

    def _forbid_spooled(*args, **kwargs):
        spool_calls.append((args, kwargs))
        return orig_spooled(*args, **kwargs)

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", _forbid_spooled)

    # Construct a 2 MB valid synthetic Define-XML (well above Starlette's 1 MB disk-spool threshold)
    pad_comment = "<!-- " + ("S" * (2 * 1024 * 1024)) + " -->\n"
    two_mb_xml = DEFINE_XML_V21_MULTI.replace("<Study ", pad_comment + "<Study ", 1).encode("utf-8")
    assert len(two_mb_xml) > 2 * 1024 * 1024

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        res_2mb = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_DEFINE_2MB.xml", two_mb_xml, "application/xml")},
        )
        assert res_2mb.status_code == 200, res_2mb.text
        assert res_2mb.json()["matched_count"] == 4
        assert spool_calls == [], f"Expected zero SpooledTemporaryFile usage, got {len(spool_calls)}"

        # Oversized envelope (> 10 MB + 256 KB headroom) -> immediate 413 pre-parse with zero disk spooling
        over_envelope = b"<ODM>" + (b"X" * (10 * 1024 * 1024 + 512 * 1024)) + b"</ODM>"
        res_413 = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_HUGE.xml", over_envelope, "application/xml")},
        )
        assert res_413.status_code == 413, res_413.text
        assert res_413.json()["code"] == "DEFINE_XML_TOO_LARGE"
        assert spool_calls == []


def test_r1_p1_4_overlong_order_number_returns_422_no_500(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """R1 P1-4: 5000-digit OrderNumber returns structured HTTP 422 without uncaught Python int() ValueError 500."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, _, _ = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)

    huge_order_xml = DEFINE_XML_V21_MULTI.replace(
        'OrderNumber="1"',
        f'OrderNumber="{"9" * 5000}"',
        1,
    )

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        res = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("SYN_BIG_ORDER.xml", huge_order_xml.encode("utf-8"), "application/xml")},
        )
        assert res.status_code == 422, res.text
        assert res.json()["code"] == "INVALID_DEFINE_XML_ORDER_NUMBER"


def test_r1_p2_1_reject_plain_odm_with_unused_def_namespace_and_empty_groups(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """R1 P2-1: Plain ODM declaring unused xmlns:def or lacking resolved ItemRef/ItemDef variables is rejected."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, _, _ = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)

    unused_def_ns_odm = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        '<Study OID="SYN.PLAIN"><MetaDataVersion OID="MDV.PLAIN">'
        '<ItemGroupDef OID="IG.EMPTY" Name="EMPTY"/>'
        "</MetaDataVersion></Study></ODM>"
    )
    empty_define_vars_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">'
        '<Study OID="SYN.EMPTY"><MetaDataVersion OID="MDV.EMPTY" def:DefineVersion="2.1.0">'
        '<ItemGroupDef OID="IG.EMPTY" Name="EMPTY"/>'
        "</MetaDataVersion></Study></ODM>"
    )

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        r_unused = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("PLAIN_UNUSED_DEF.xml", unused_def_ns_odm.encode("utf-8"), "application/xml")},
        )
        assert r_unused.status_code == 422, r_unused.text
        assert r_unused.json()["code"] == "NOT_DEFINE_XML"

        r_empty = client.post(
            "/api/datasets/syn-ds-a/define-xml/inspect",
            params={"project_id": "syn-proj-a"},
            files={"file": ("EMPTY_GROUPS.xml", empty_define_vars_xml.encode("utf-8"), "application/xml")},
        )
        assert r_empty.status_code == 422, r_empty.text
        assert r_empty.json()["code"] == "NO_DEFINED_VARIABLES_IN_DEFINE_XML"


def test_r1_p2_2_reimport_updated_define_xml_while_protecting_true_manual_edits(
    test_db, tmp_path, isolate_upload_and_secret_paths
):
    """R1 P2-2: Prior Define-XML backfill updates cleanly on newer Define-XML; true manual edits remain protected."""
    upload_dir: Path = isolate_upload_and_secret_paths["upload_dir"]
    raw_dir, raw_b_dir, _, _ = _seed_project_and_adsl(test_db, upload_dir, use_xpt=False)

    define_v2_updated = DEFINE_XML_V21_MULTI.replace(
        "Age at Screening (Years)",
        "Age at Screening Updated",
    )
    define_v3_updated = DEFINE_XML_V21_MULTI.replace(
        "Age at Screening (Years)",
        "Age at Screening V3",
    )

    with _unlocked_for_cleanup(raw_dir, raw_b_dir), _make_client(test_db, tmp_path) as client:
        # Round 1: initial Define-XML backfill of AGE
        r1 = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": DEFINE_XML_V21_MULTI,
                "filename": "SYN_DEFINE_V21.xml",
                "selected_columns": ["AGE"],
                "preserve_manual_overrides": True,
            },
        )
        assert r1.status_code == 200, r1.text
        assert r1.json()["applied_count"] == 1

        # Round 2: updated Define-XML with default preserve_manual_overrides=True SHOULD update AGE!
        r2 = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": define_v2_updated,
                "filename": "SYN_DEFINE_V21_R2.xml",
                "selected_columns": ["AGE"],
                "preserve_manual_overrides": True,
            },
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["applied_count"] == 1
        assert r2.json()["preserved_manual_override_count"] == 0
        vars_r2 = {
            v["column_name"]: v
            for v in client.get("/api/datasets/syn-ds-a/variables", params={"project_id": "syn-proj-a"}).json()["variables"]
        }
        assert vars_r2["AGE"]["label"] == "Age at Screening Updated"

        # Now researcher manually edits AGE label in #17 -> Round 3 MUST protect that manual edit!
        age_row = (
            test_db.query(DatasetVariable)
            .filter(DatasetVariable.dataset_id == "syn-ds-a", DatasetVariable.column_name == "AGE")
            .first()
        )
        assert age_row is not None
        age_row.label = "研究者二次手工年龄标签"
        test_db.commit()

        r3 = client.post(
            "/api/datasets/syn-ds-a/define-xml/apply",
            params={"project_id": "syn-proj-a"},
            json={
                "define_xml": define_v3_updated,
                "filename": "SYN_DEFINE_V21_R3.xml",
                "selected_columns": ["AGE"],
                "preserve_manual_overrides": True,
            },
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["preserved_manual_override_count"] == 1
        assert "label" in r3.json()["applied_columns"][0]["skipped_manual_override_fields"]
        vars_r3 = {
            v["column_name"]: v
            for v in client.get("/api/datasets/syn-ds-a/variables", params={"project_id": "syn-proj-a"}).json()["variables"]
        }
        assert vars_r3["AGE"]["label"] == "研究者二次手工年龄标签"
