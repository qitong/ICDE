"""
100% Synthetic Whitebox & Blackbox Test Suite for `PIS-F15` (`qitong/ICDE#15`):
- Project-scoped `references/` multi-format upload, heading-aware TOC extraction, and `0o444`/`0o555`
  read-only disk immutability across `.md`, `.txt`, multi-page text-layer `.pdf`, and `.docx`
  (all binary `.pdf` and `.docx` payloads generated programmatically in-memory — zero binary fixtures!)
- Pure local deterministic Okapi BM25 clause retrieval (`k1=1.5, b=0.75`, hybrid English + CJK unigram/bigram
  tokenizer) with strict context character budget across REST `/api/references/search`, MCP `icde_read_reference`,
  and `/api/chat` `@references/<filename>`
- Scanned / blank image-only PDF graceful degradation (`201`, `has_text_layer=False`, `parse_status="no_text_layer"`)
  with zero unhandled exceptions across reader, search, MCP tool, and `@references`
- Fail-closed `HTTP 400` security negative suite (`.sh`, `.exe`, `.py`, PE `MZ` binary disguised as `.pdf`/`.docx`/`.txt`,
  shebang `#!/bin/bash` disguised as `.md`/`.txt`, NUL-byte binary disguised as `.txt`, `.docx` with `vbaProject.bin`
  macro, `.docx` with `<!DOCTYPE`/`<!ENTITY` XXE payload, and `.docx` exceeding uncompressed size ratio cap)
  leaving zero disk or SQLite residue
- `#3` cross-project `404` isolation across GET/search/MCP/chat `@references`, single-reference `DELETE 204` &
  `DELETE /api/projects/{id}` under `PRAGMA foreign_keys = ON` leaving `0` rows across all 17 SQLite tables and
  `0` files on disk, `#14` `SecretScrubber` redaction across all SQLite tables, `#18` `lineage-manifest` closed-set
  invariance, and `ICDE_TRIAL_MODE=1` `401` byte-for-byte SQLite SHA-256 invariance!
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Dict, List, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape
import zipfile

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest
from sqlalchemy import create_engine, event as sa_event, text
from sqlalchemy.orm import sessionmaker

import app.config as app_config
from app.database import get_db, init_db
from app.harness.approval_store import ApprovalStore
from app.main import create_app
from app.mcp.icde_mcp_server import ICDEMCPServer
from app.mcp.tools import CrossProjectToolAccessError, ICDEMCPTools
from app.models.base import Base
from app.models.reference import ReferenceDocument, ReferenceSection
from app.services.chat_audit_service import ChatAuditService
from app.services.lineage_manifest_service import (
    LineageManifestDocument,
    compute_canonical_manifest_sha256,
)


# ============== Programmatic In-Memory Synthetic Document Builders ==============


def _build_programmatic_text_pdf(pages_lines: Sequence[Sequence[str]]) -> bytes:
    """
    Generate a valid multi-page PDF with embedded Type1 Helvetica text streams programmatically
    using `pypdf` — zero binary fixtures committed to git.
    """
    writer = PdfWriter()
    for page_lines in pages_lines:
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        resources = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
            }
        )
        page[NameObject("/Resources")] = resources

        ops: List[str] = ["BT", "/F1 11 Tf"]
        y = 740
        for raw_line in page_lines:
            escaped = (
                raw_line.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            ops.append(f"1 0 0 1 48 {y} Tm ({escaped}) Tj")
            y -= 18
        ops.append("ET")

        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1", errors="replace"))
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref

    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_programmatic_scanned_blank_pdf(page_count: int = 2) -> bytes:
    """Generate a valid image-only/blank PDF with 0 embedded text characters."""
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _build_programmatic_docx(
    paragraphs: Sequence[Tuple[str | None, str]],
    *,
    table_rows: Sequence[Sequence[str]] = (),
    extra_entries: Dict[str, bytes] | None = None,
    custom_document_xml: bytes | None = None,
    custom_content_types_xml: bytes | None = None,
) -> bytes:
    """
    Generate a valid OOXML `.docx` archive in memory using Python stdlib `zipfile`.
    `paragraphs` is a sequence of `(style_id_or_None, text)` tuples.
    """
    content_types_xml = (
        custom_content_types_xml
        if custom_content_types_xml is not None
        else (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            "</Types>"
        ).encode("utf-8")
    )

    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/></w:style>'
        "</w:styles>"
    ).encode("utf-8")

    if custom_document_xml is not None:
        document_xml = custom_document_xml
    else:
        body_parts: List[str] = []
        for style_id, text_val in paragraphs:
            ppr = (
                f'<w:pPr><w:pStyle w:val="{xml_escape(style_id)}"/></w:pPr>'
                if style_id
                else ""
            )
            body_parts.append(
                f"<w:p>{ppr}<w:r><w:t>{xml_escape(text_val)}</w:t></w:r></w:p>"
            )

        if table_rows:
            tr_parts: List[str] = []
            for row in table_rows:
                tc_parts = [
                    f"<w:tc><w:p><w:r><w:t>{xml_escape(cell)}</w:t></w:r></w:p></w:tc>"
                    for cell in row
                ]
                tr_parts.append(f"<w:tr>{''.join(tc_parts)}</w:tr>")
            body_parts.append(f"<w:tbl>{''.join(tr_parts)}</w:tbl>")

        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{''.join(body_parts)}</w:body>"
            "</w:document>"
        ).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", document_xml)
        for extra_name, extra_data in (extra_entries or {}).items():
            zf.writestr(extra_name, extra_data)
    return buf.getvalue()


SYNTH_SAP_MD = """# SYNTH-ONCO-15 Statistical Analysis Plan v1.0

## 1. Study Design & Primary Endpoint
SYNTH-ONCO-15 is a 100% synthetic randomized Phase III clinical study evaluating progression-free survival (PFS) at Week 24.

## 2. Analysis Populations

### 2.1 全分析集 Full Analysis Set (FAS)
全分析集（FAS）定义为所有完成随机化且至少接受过一次合成研究药物给药的受试者（RANDFL == 'Y' 且 SAFFL == 'Y'），遵循意向性治疗（ITT）原则进行主要疗效终点分析。

### 2.2 符合方案集 Per-Protocol Set (PPS)
符合方案集（PPS）为 FAS 中无重大方案违背（PPROTFL != 'Y'）且完成基线及至少一次基线后肿瘤评估的受试者子集。

## 3. Missing Data & Censoring Rules
Subjects without documented progression or death prior to data cut-off are censored at their last evaluable tumor assessment date.

## 4. Safety & Adverse Event Grading
Treatment-emergent adverse events (TEAEs) are graded per synthetic CTCAE v5.0 criteria from first dose through 30 days post-treatment.
"""

SYNTH_PROTOCOL_TXT = """1. Protocol Synopsis
Synthetic multi-center trial SYNTH-ONCO-15 protocol operational notes.

2. Dose Modification Guidelines
2.1 Hematologic Toxicity Dose Hold
Hold synthetic study drug if Grade 3 neutropenia occurs; resume at 75% dose upon recovery to Grade <= 1.
"""


@pytest.fixture
def f15_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "f15_sqlite.db"
    upload_dir = tmp_path / "f15_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(app_config, "UPLOAD_DIR", upload_dir)
    import app.routers.datasets as datasets_router

    monkeypatch.setattr(datasets_router, "UPLOAD_DIR", upload_dir)
    monkeypatch.setenv("ICDE_UPLOAD_DIR", str(upload_dir))

    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    init_db(engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    application = create_app(static_dir=tmp_path / "no_static")

    def override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    application.dependency_overrides[get_db] = override_get_db

    with TestClient(application) as client:
        yield {
            "app": application,
            "client": client,
            "engine": engine,
            "SessionFactory": SessionFactory,
            "db_file": db_file,
            "upload_dir": upload_dir,
        }

    application.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def _create_project(client: TestClient, name: str) -> Dict:
    resp = client.post(
        "/api/projects",
        json={"name": name, "description": f"Synthetic project {name}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _parse_sse_events(raw_sse: str) -> List[Dict]:
    frames: List[Dict] = []
    for line in raw_sse.splitlines():
        stripped = line.strip()
        if stripped.startswith("data:"):
            payload = stripped[5:].strip()
            if payload and payload != "[DONE]":
                frames.append(json.loads(payload))
    return frames


def test_f15_1_multiformat_upload_0o444_locks_toc_and_section_extraction(f15_env):
    """
    Upload synthetic `.md` (`SYNTH_SAP_v1.md`), `.txt` (`SYNTH_PROTOCOL_NOTES.txt`),
    5-page text-layer `.pdf` (`SYNTH_PROTOCOL_5P.pdf`), and `.docx` (`SYNTH_SAP_AMENDMENT.docx`);
    verify `201`, `0o444`/`0o555` disk locks, accurate section/page extraction, and TOC retrieval.
    """
    client: TestClient = f15_env["client"]
    SessionFactory = f15_env["SessionFactory"]
    proj = _create_project(client, "SYN-PROJ-F15-FORMATS")
    pid = proj["id"]

    # 1. Markdown (.md)
    md_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_SAP_v1.md", SYNTH_SAP_MD.encode("utf-8"), "text/markdown")},
    )
    assert md_resp.status_code == 201, md_resp.text
    md_data = md_resp.json()
    assert md_data["filename"] == "SYNTH_SAP_v1.md"
    assert md_data["file_type"] == "md"
    assert md_data["has_text_layer"] is True
    assert md_data["parse_status"] == "parsed"
    assert md_data["section_count"] >= 5
    assert any("全分析集" in item["heading_title"] for item in md_data["toc"])

    # 2. Plain text (.txt)
    txt_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_PROTOCOL_NOTES.txt", SYNTH_PROTOCOL_TXT.encode("utf-8"), "text/plain")},
    )
    assert txt_resp.status_code == 201, txt_resp.text
    txt_data = txt_resp.json()
    assert txt_data["file_type"] == "txt"
    assert txt_data["has_text_layer"] is True
    assert txt_data["section_count"] >= 2

    # 3. Programmatic 5-page text-layer PDF (.pdf)
    pdf_bytes = _build_programmatic_text_pdf(
        [
            [
                "1. Study Overview",
                "SYNTH-ONCO-15 randomized Phase III synthetic protocol.",
            ],
            [
                "2. Study Objectives",
                "2.1 Primary Objective",
                "Compare synthetic PFS between SYNTH-ARM-A and SYNTH-ARM-B.",
            ],
            [
                "3. Subject Eligibility",
                "3.1 Inclusion Criteria",
                "Adults aged 18 to 75 years with confirmed synthetic stage IIIB/IV disease.",
            ],
            [
                "3.2 Exclusion Criteria",
                "Baseline QTcF prolongation > 470 ms or severe synthetic hepatic impairment.",
                "Prior exposure to investigational anti-SYN checkpoint therapy within 90 days.",
            ],
            [
                "4. Statistical Considerations",
                "Sample size of 240 synthetic subjects provides 90% power at two-sided alpha 0.05.",
            ],
        ]
    )
    pdf_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_PROTOCOL_5P.pdf", pdf_bytes, "application/pdf")},
    )
    assert pdf_resp.status_code == 201, pdf_resp.text
    pdf_data = pdf_resp.json()
    assert pdf_data["file_type"] == "pdf"
    assert pdf_data["page_count"] == 5
    assert pdf_data["has_text_layer"] is True
    assert pdf_data["parse_status"] == "parsed"
    excl_sections = [
        s for s in pdf_data["sections"] if "Exclusion Criteria" in s["heading_title"]
    ]
    assert len(excl_sections) == 1
    assert excl_sections[0]["page_start"] == 4
    assert "QTcF prolongation > 470 ms" in excl_sections[0]["content"]

    # 4. Programmatic OOXML Word document (.docx) with Heading styles + clinical table
    docx_bytes = _build_programmatic_docx(
        [
            ("Heading1", "1. SAP Amendment Summary"),
            (None, "Clarifies subgroup sensitivity analysis for SYNTH-ONCO-15."),
            ("Heading2", "1.1 Subgroup Covariates"),
            (None, "Pre-specified stratification by baseline ECOG score (0 vs 1) and PD-L1 stratum."),
        ],
        table_rows=[
            ["Population", "Rule", "Primary Use"],
            ["FAS", "RANDFL == Y and SAFFL == Y", "Primary PFS Efficacy"],
        ],
    )
    docx_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={
            "file": (
                "SYNTH_SAP_AMENDMENT.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert docx_resp.status_code == 201, docx_resp.text
    docx_data = docx_resp.json()
    assert docx_data["file_type"] == "docx"
    assert docx_data["has_text_layer"] is True
    assert docx_data["section_count"] >= 2
    joined_docx_content = "\n".join(s["content"] for s in docx_data["sections"])
    assert "RANDFL == Y and SAFFL == Y" in joined_docx_content

    # Verify list endpoint & 0o444 file / 0o555 directory disk locks on all 4 references
    list_resp = client.get(f"/api/references?project_id={pid}")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 4

    with SessionFactory() as db:
        docs = db.query(ReferenceDocument).filter(ReferenceDocument.project_id == pid).all()
        assert len(docs) == 4
        for doc in docs:
            fpath = Path(doc.file_path)
            assert fpath.is_file()
            assert (fpath.stat().st_mode & 0o777) == 0o444
            assert (fpath.parent.stat().st_mode & 0o777) == 0o555

            detail_resp = client.get(f"/api/references/{doc.id}?project_id={pid}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert len(detail["toc"]) == doc.section_count
            assert len(detail["sections"]) == doc.section_count


def test_f15_2_pure_local_bm25_precision_chinese_cjk_budget_mcp_and_chat_citations(f15_env):
    """
    Verify pure local Okapi BM25 precision, CJK bigram tokenization, context budget cap (not full doc dump),
    deterministic ordering, MCP `icde_read_reference`, and `/api/chat` `@references/SYNTH_SAP_v1.md`.
    """
    client: TestClient = f15_env["client"]
    SessionFactory = f15_env["SessionFactory"]
    upload_dir: Path = f15_env["upload_dir"]
    proj = _create_project(client, "SYN-PROJ-F15-BM25")
    pid = proj["id"]

    # Upload multi-page protocol PDF + bilingual Chinese/English SAP Markdown with many padding sections
    padded_md = SYNTH_SAP_MD + "\n\n" + "\n\n".join(
        f"## {idx}. Operational Appendix {idx}\n" + ("Routine synthetic monitoring log entry. " * 28)
        for idx in range(5, 14)
    )
    sap_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_SAP_v1.md", padded_md.encode("utf-8"), "text/markdown")},
    )
    assert sap_resp.status_code == 201
    sap_doc = sap_resp.json()
    assert sap_doc["char_count"] > 8000

    pdf_bytes = _build_programmatic_text_pdf(
        [
            ["1. Background", "Synthetic trial background text. " * 15],
            ["2. Inclusion Criteria", "Age >= 18 and ECOG 0-1. " * 15],
            [
                "3. Exclusion Criteria",
                "Exclude subjects with QTcF > 470 ms, active autoimmune pneumonitis, or CrCl < 45 mL/min.",
            ],
            ["4. Study Assessments", "Visit schedule and pharmacokinetic sampling. " * 15],
            ["5. Administrative Procedures", "Archiving and synthetic record retention. " * 15],
        ]
    )
    prot_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_PROTOCOL_5P.pdf", pdf_bytes, "application/pdf")},
    )
    assert prot_resp.status_code == 201
    prot_doc = prot_resp.json()

    # 1. English BM25 query: 'Exclusion Criteria' -> top hit is page 3 Exclusion Criteria within budget
    en_res_1 = client.post(
        "/api/references/search",
        json={
            "project_id": pid,
            "query": "Exclusion Criteria",
            "top_k": 2,
            "max_total_chars": 900,
        },
    )
    assert en_res_1.status_code == 200, en_res_1.text
    en_payload = en_res_1.json()
    assert en_payload["hit_count"] >= 1
    assert en_payload["total_chars_returned"] <= 900
    assert en_payload["hits"][0]["filename"] == "SYNTH_PROTOCOL_5P.pdf"
    assert en_payload["hits"][0]["page_start"] == 3
    assert "Exclusion Criteria" in en_payload["hits"][0]["heading_title"]
    assert "QTcF > 470 ms" in en_payload["hits"][0]["excerpt"]

    # Deterministic repeatability check via GET
    en_res_2 = client.get(
        "/api/references/search",
        params={"project_id": pid, "query": "Exclusion Criteria", "top_k": 2, "max_total_chars": 900},
    )
    assert en_res_2.status_code == 200
    assert [h["section_id"] for h in en_res_2.json()["hits"]] == [
        h["section_id"] for h in en_payload["hits"]
    ]

    # 2. Chinese + English hybrid query: '全分析集 FAS' -> top hit is Section 2.1 FAS, NOT full 8KB+ dump
    zh_res = client.post(
        "/api/references/search",
        json={
            "project_id": pid,
            "query": "全分析集 FAS",
            "reference_id": sap_doc["id"],
            "top_k": 2,
            "max_total_chars": 1000,
        },
    )
    assert zh_res.status_code == 200
    zh_payload = zh_res.json()
    assert 1 <= zh_payload["hit_count"] <= 2
    assert zh_payload["total_chars_returned"] <= 1000
    assert zh_payload["total_chars_returned"] < sap_doc["char_count"] // 4
    assert "全分析集" in zh_payload["hits"][0]["heading_title"]
    assert "RANDFL == 'Y'" in zh_payload["hits"][0]["excerpt"]

    # 3. MCP tool `icde_read_reference` (direct Python & JSON-RPC 2.0 `tools/call`)
    with SessionFactory() as db:
        mcp_tools = ICDEMCPTools(db, upload_dir=upload_dir, project_id=pid)
        mcp_out = mcp_tools.icde_read_reference(
            query="全分析集 FAS",
            filename="SYNTH_SAP_v1.md",
            top_k=2,
            max_total_chars=1000,
        )
        assert mcp_out["hit_count"] >= 1
        assert mcp_out["total_chars_returned"] <= 1000
        assert "[Reference: SYNTH_SAP_v1.md | Section:" in mcp_out["hits"][0]["citation"]
        assert "意向性治疗" in mcp_out["hits"][0]["excerpt"]

        mcp_server = ICDEMCPServer.from_session(db, upload_dir=upload_dir, project_id=pid)
        rpc_resp = mcp_server.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "icde_read_reference",
                    "arguments": {
                        "query": "Exclusion Criteria",
                        "reference_id": prot_doc["id"],
                        "top_k": 2,
                    },
                },
            }
        )
        assert rpc_resp is not None
        assert rpc_resp["result"]["isError"] is False
        assert rpc_resp["result"]["structuredContent"]["hits"][0]["page_start"] == 3

    # 4. `/api/chat/mentionables`, `/api/chat/message`, and `/api/chat/stream` with `@references/SYNTH_SAP_v1.md`
    mentionables = client.get(
        "/api/chat/mentionables",
        params={"project_id": pid, "query": "references/SYNTH_SAP"},
    )
    assert mentionables.status_code == 200
    ref_items = mentionables.json()["references"]
    assert any(r["path"] == "@references/SYNTH_SAP_v1.md" for r in ref_items)

    chat_msg_resp = client.post(
        "/api/chat/message",
        json={
            "project_id": pid,
            "message": "请根据 @references/SYNTH_SAP_v1.md 说明全分析集 FAS 的入组定义",
            "mentions": [
                {
                    "type": "reference",
                    "id": sap_doc["id"],
                    "path": "@references/SYNTH_SAP_v1.md",
                    "name": "SYNTH_SAP_v1.md",
                }
            ],
        },
    )
    assert chat_msg_resp.status_code == 200, chat_msg_resp.text
    msg_body = chat_msg_resp.json()["message"]
    assert "[Reference: SYNTH_SAP_v1.md | Section:" in msg_body
    assert "RANDFL == 'Y'" in msg_body

    stream_resp = client.post(
        "/api/chat/stream",
        json={
            "project_id": pid,
            "message": "What are the Exclusion Criteria in @references/SYNTH_PROTOCOL_5P.pdf?",
            "mode": "chat",
        },
    )
    assert stream_resp.status_code == 200
    sse_frames = _parse_sse_events(stream_resp.text)
    assert sse_frames[-1]["type"] == "done"
    joined_stream = "".join(f.get("content", "") for f in sse_frames if f.get("type") == "content")
    assert "[Reference: SYNTH_PROTOCOL_5P.pdf | Section:" in joined_stream
    assert "Page: p.3]" in joined_stream
    assert "QTcF > 470 ms" in joined_stream


def test_f15_3_scanned_pdf_no_text_layer_graceful_degradation(f15_env):
    """
    Scanned / blank image-only PDF (`0` text stream) returns `201` with `has_text_layer=False`,
    `parse_status="no_text_layer"`, readable governance warning, and zero unhandled exceptions
    across GET reader, BM25 search, MCP `icde_read_reference`, and `/api/chat` `@references`.
    """
    client: TestClient = f15_env["client"]
    SessionFactory = f15_env["SessionFactory"]
    upload_dir: Path = f15_env["upload_dir"]
    proj = _create_project(client, "SYN-PROJ-F15-SCANNED")
    pid = proj["id"]

    scanned_pdf = _build_programmatic_scanned_blank_pdf(page_count=3)
    up_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_SCANNED_IMAGE_ONLY.pdf", scanned_pdf, "application/pdf")},
    )
    assert up_resp.status_code == 201, up_resp.text
    doc = up_resp.json()
    assert doc["has_text_layer"] is False
    assert doc["parse_status"] == "no_text_layer"
    assert doc["page_count"] == 3
    assert doc["section_count"] == 0
    assert doc["parse_warning"] and "OCR" in doc["parse_warning"]

    # Reader detail GET
    get_resp = client.get(f"/api/references/{doc['id']}?project_id={pid}")
    assert get_resp.status_code == 200
    assert get_resp.json()["has_text_layer"] is False
    assert get_resp.json()["sections"] == []

    # BM25 Search
    search_resp = client.post(
        "/api/references/search",
        json={"project_id": pid, "query": "Primary Endpoint", "reference_id": doc["id"]},
    )
    assert search_resp.status_code == 200
    s_json = search_resp.json()
    assert s_json["hit_count"] == 0
    assert "SYNTH_SCANNED_IMAGE_ONLY.pdf" in s_json["degraded_references"]
    assert s_json["warning"] and "text layer" in s_json["warning"].lower()

    # MCP `icde_read_reference`
    with SessionFactory() as db:
        tools = ICDEMCPTools(db, upload_dir=upload_dir, project_id=pid)
        mcp_res = tools.icde_read_reference(
            query="Primary Endpoint",
            reference_id=doc["id"],
        )
        assert mcp_res["hit_count"] == 0
        assert "SYNTH_SCANNED_IMAGE_ONLY.pdf" in mcp_res["degraded_references"]
        assert mcp_res["warning"] is not None

    # Chat `@references/SYNTH_SCANNED_IMAGE_ONLY.pdf`
    chat_resp = client.post(
        "/api/chat/message",
        json={
            "project_id": pid,
            "message": "Check criteria in @references/SYNTH_SCANNED_IMAGE_ONLY.pdf",
        },
    )
    assert chat_resp.status_code == 200
    assert "No embedded text layer" in chat_resp.json()["message"]


def test_f15_4_security_negative_suite_blocks_executables_disguises_macros_xxe_and_zip_bombs(
    f15_env,
):
    """
    Verify strict `HTTP 400` rejection with ZERO disk and ZERO SQLite residue for:
    - `.sh`, `.exe`, `.py`, double-extension `.exe.pdf`
    - PE `MZ` executable bytes disguised as `.pdf`, `.docx`, and `.txt`
    - Shebang `#!/bin/bash` disguised as `.md` and `.txt`
    - NUL-byte binary disguised as `.txt`
    - `.docx` containing `word/vbaProject.bin` macro payload
    - `.docx` containing `<!DOCTYPE` / `<!ENTITY` XXE payload
    - `.docx` exceeding uncompressed expansion ratio / size cap (ZIP bomb)
    """
    client: TestClient = f15_env["client"]
    SessionFactory = f15_env["SessionFactory"]
    upload_dir: Path = f15_env["upload_dir"]
    proj = _create_project(client, "SYN-PROJ-F15-SEC")
    pid = proj["id"]

    macro_docx = _build_programmatic_docx(
        [("Heading1", "1. Macro Test")],
        extra_entries={"word/vbaProject.bin": b"SYNTH_FAKE_VBA_MACRO_STREAM"},
    )
    xxe_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>'
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>"
    )
    xxe_docx = _build_programmatic_docx([], custom_document_xml=xxe_xml)

    # Highly compressible 2 MB all-zero XML comment payload (>100x compression ratio > 512KB threshold)
    bomb_docx = _build_programmatic_docx(
        [("Heading1", "1. Bomb Test")],
        extra_entries={"word/media/huge_zero_pad.dat": b"\x00" * (2 * 1024 * 1024)},
    )

    malicious_cases: List[Tuple[str, bytes, str]] = [
        ("exploit.sh", b"echo pwned\n", "text/x-shellscript"),
        ("malware.exe", b"MZ\x90\x00\x03\x00\x00\x00", "application/octet-stream"),
        ("dropper.py", b"import os\nos.system('id')\n", "text/x-python"),
        ("disguise.exe.pdf", _build_programmatic_scanned_blank_pdf(1), "application/pdf"),
        ("pe_disguised.pdf", b"MZ\x90\x00\x03\x00FAKE_PDF_PAYLOAD", "application/pdf"),
        ("pe_disguised.docx", b"MZ\x90\x00\x03\x00FAKE_DOCX_PAYLOAD", "application/octet-stream"),
        ("pe_disguised.txt", b"MZ\x90\x00\x03\x00FAKE_TXT_PAYLOAD", "text/plain"),
        ("elf_disguised.pdf", b"\x7fELF\x02\x01\x01\x00FAKE_ELF", "application/pdf"),
        ("shebang_script.md", b"#!/bin/bash\ncurl http://example.invalid\n", "text/markdown"),
        ("shebang_script.txt", b"#!/usr/bin/env python3\nprint('bad')\n", "text/plain"),
        ("nul_binary.txt", b"Clinical note\x00hidden_binary_payload", "text/plain"),
        ("shell_renamed.pdf", b"echo not a real pdf header\n", "application/pdf"),
        ("macro_payload.docx", macro_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("xxe_payload.docx", xxe_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("ratio_bomb.docx", bomb_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ]

    for fname, raw_payload, mime in malicious_cases:
        resp = client.post(
            "/api/references/upload",
            data={"project_id": pid},
            files={"file": (fname, raw_payload, mime)},
        )
        assert resp.status_code == 400, f"Expected HTTP 400 for {fname}, got {resp.status_code}: {resp.text}"

    # Assert ZERO rows in reference_documents / reference_sections and ZERO files on disk
    with SessionFactory() as db:
        assert db.query(ReferenceDocument).count() == 0
        assert db.query(ReferenceSection).count() == 0

    leftover_files = [p for p in upload_dir.rglob("*") if p.is_file()]
    assert leftover_files == []


def test_f15_5_isolation_17_table_cascade_delete_secret_scrubber_manifest_and_trial_auth(
    f15_env,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Verify:
    1. `#3` cross-project `404` across GET/DELETE/search/chat `@references` and `CrossProjectToolAccessError` in MCP
    2. `#14` `SecretScrubber` redacting synthetic secrets inside `@references` chat turns across all SQLite tables
    3. `#18` `lineage-manifest` closed-set zero-free-text export unaffected by uploaded references
    4. `ICDE_TRIAL_MODE=1` unauthenticated `401` byte-for-byte SQLite SHA-256 invariance across `/api/references*`
    5. Single-reference `DELETE 204` AND `DELETE /api/projects/{id}` under `PRAGMA foreign_keys = ON`
       leaving `0` rows across all 17 SQLite tables and `0` files on disk!
    """
    client: TestClient = f15_env["client"]
    engine = f15_env["engine"]
    SessionFactory = f15_env["SessionFactory"]
    db_file: Path = f15_env["db_file"]
    upload_dir: Path = f15_env["upload_dir"]

    proj_a = _create_project(client, "SYN-PROJ-ALPHA-15")
    proj_b = _create_project(client, "SYN-PROJ-BETA-15")
    pid_a, pid_b = proj_a["id"], proj_b["id"]

    # Populate all remaining project-scoped tables in Project A so all 16 non-settings tables have rows
    raw_csv = (
        "SUBJID,AGE,ARM,RANDFL,PPROTFL,RANDDT\n"
        "SYN-SUBJ-0001,55,SYN-ARM-A,Y,N,2025-04-10\n"
        "SYN-SUBJ-0002,62,SYN-ARM-B,Y,N,2025-06\n"
        "SYN-SUBJ-0003,48,SYN-ARM-A,N,Y,2024-11-20\n"
    )
    ds_resp = client.post("/api/datasets", json={"name": "SYN_ADSL_15", "project_id": pid_a})
    assert ds_resp.status_code == 201
    ds_id = ds_resp.json()["id"]
    up_ds = client.post(
        f"/api/datasets/{ds_id}/files?project_id={pid_a}",
        files={"files": ("SYN_ADSL_15.csv", raw_csv.encode("utf-8"), "text/csv")},
    )
    assert up_ds.status_code == 200
    file_id = up_ds.json()[0]["id"]

    # Materialize dataset_variables (#17) and explicitly declare RANDDT as date for #6 partial-date CONSORT
    vars_resp = client.get(f"/api/datasets/{ds_id}/variables?project_id={pid_a}")
    assert vars_resp.status_code == 200
    patch_vars = client.patch(
        f"/api/datasets/{ds_id}/variables?project_id={pid_a}",
        json={
            "variables": [
                {
                    "column_name": "RANDDT",
                    "effective_data_type": "date",
                    "label": "SYN Randomization Date",
                }
            ]
        },
    )
    assert patch_vars.status_code == 200, patch_vars.text

    # Materialize scripts + script_revisions + derived dataset + dataset_lineage (#18)
    sc_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid_a,
            "name": "syn_fas_15",
            "display_name": "SYN FAS 15",
            "description": "Filter RANDFL == Y",
            "code": "def transform(df):\n    return df[df['RANDFL'] == 'Y'].copy()\n",
        },
    )
    assert sc_resp.status_code == 201
    sc_id = sc_resp.json()["id"]
    der_resp = client.post(
        f"/api/datasets/{ds_id}/derive?project_id={pid_a}",
        json={"script_id": sc_id, "output_name": "SYN_FAS_DERIVED_15"},
    )
    assert der_resp.status_code == 201, der_resp.text

    # Materialize cohort_drafts + cohort_date_adjudications (#6)
    draft_resp = client.post(
        f"/api/datasets/{ds_id}/cohorts/drafts?project_id={pid_a}",
        json={
            "project_id": pid_a,
            "name": "SYN Cohort 15",
            "file_id": file_id,
            "subject_key": "SUBJID",
            "criteria": [
                {
                    "criterion_type": "inclusion",
                    "label": "Randomized in or after 2025",
                    "column_name": "RANDDT",
                    "operator": "gte",
                    "value": "2025-01-01",
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_body = draft_resp.json()
    draft_id = draft_body["id"]
    date_step_id = draft_body["consort"]["steps"][0]["step_id"]
    adj_resp = client.put(
        f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid_a}",
        json={
            "project_id": pid_a,
            "items": [
                {
                    "step_id": date_step_id,
                    "subject_id": "SYN-SUBJ-0002",
                    "raw_date_value": "2025-06",
                    "column_name": "RANDDT",
                    "decision": "pass_step",
                    "note": "SYN PI verified June 2025 randomization",
                }
            ],
        },
    )
    assert adj_resp.status_code == 200, adj_resp.text

    # Upload 2 synthetic references into Project A (one carrying a synthetic secret canary to test #14 scrubbing)
    syn_secret = "sk-" + "SynRefCanarySecretToken9876543210ABCDEF"
    sap_with_canary = (
        SYNTH_SAP_MD
        + f"\n\n## 5. Synthetic Integration Header\nAuthorization: Bearer {syn_secret}\n"
    )
    ref1_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid_a},
        files={"file": ("SYNTH_SAP_CANARY.md", sap_with_canary.encode("utf-8"), "text/markdown")},
    )
    assert ref1_resp.status_code == 201
    ref1 = ref1_resp.json()

    ref2_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid_a},
        files={"file": ("SYNTH_NOTES_TEMP.txt", SYNTH_PROTOCOL_TXT.encode("utf-8"), "text/plain")},
    )
    assert ref2_resp.status_code == 201
    ref2 = ref2_resp.json()
    ref2_disk_dir = Path(upload_dir) / "references" / pid_a / ref2["id"]
    assert ref2_disk_dir.is_dir()

    # Single-reference DELETE 204 removes ref2 from disk & SQLite cleanly while keeping ref1 intact
    assert client.delete(f"/api/references/{ref2['id']}?project_id={pid_b}").status_code == 404
    del_ref2 = client.delete(f"/api/references/{ref2['id']}?project_id={pid_a}")
    assert del_ref2.status_code == 204
    assert not ref2_disk_dir.exists()
    assert client.get(f"/api/references/{ref2['id']}?project_id={pid_a}").status_code == 404

    # 1. Cross-project isolation (#3): Project B gets 404 / 0 foreign hits across every endpoint & MCP
    assert client.get(f"/api/references?project_id={pid_b}").json() == []
    assert client.get(f"/api/references/{ref1['id']}?project_id={pid_b}").status_code == 404
    assert (
        client.post(
            "/api/references/search",
            json={"project_id": pid_b, "query": "全分析集", "reference_id": ref1["id"]},
        ).status_code
        == 404
    )
    cross_search_all = client.post(
        "/api/references/search",
        json={"project_id": pid_b, "query": "全分析集"},
    )
    assert cross_search_all.status_code == 200
    assert cross_search_all.json()["hit_count"] == 0

    cross_chat = client.post(
        "/api/chat/message",
        json={
            "project_id": pid_b,
            "message": "Read @references/SYNTH_SAP_CANARY.md全分析集",
        },
    )
    assert cross_chat.status_code == 404

    with SessionFactory() as db:
        tools_b = ICDEMCPTools(db, upload_dir=upload_dir, project_id=pid_b)
        with pytest.raises(CrossProjectToolAccessError):
            tools_b.icde_read_reference(query="全分析集", reference_id=ref1["id"])

    # 2. #14 SecretScrubber redaction across chat + audit + tool events + approvals
    chat_a = client.post(
        "/api/chat/message",
        json={
            "project_id": pid_a,
            "message": f"Check Authorization Header in @references/SYNTH_SAP_CANARY.md (client key {syn_secret})",
        },
    )
    assert chat_a.status_code == 200
    assert syn_secret not in chat_a.text
    conv_id = chat_a.json()["conversation_id"]

    with SessionFactory() as db:
        cp = ApprovalStore(db).create(
            action="confirm_sap_clause",
            title="Confirm SAP FAS Clause",
            summary="Confirm FAS clause from SYNTH_SAP_CANARY.md",
            project_id=pid_a,
            conversation_id=conv_id,
        )
        audit_svc = ChatAuditService(db)
        turn = audit_svc.start_turn(
            project_id=pid_a,
            conversation_id=conv_id,
            user_message_id=None,
            assistant_message_id=chat_a.json()["message_id"],
            model_name="okapi-bm25-local",
            execution_mode="direct_llm",
        )
        audit_svc.record_approval_event(
            turn,
            approval_id=cp.approval_id,
            action=cp.action,
            title=cp.title,
            summary=cp.summary,
        )

    # Verify secret canary does NOT appear in any chat/audit table
    chat_audit_tables = (
        "conversations",
        "chat_messages",
        "chat_turn_audits",
        "chat_turn_events",
        "harness_approvals",
    )
    with engine.connect() as conn:
        for tbl in chat_audit_tables:
            rows = conn.execute(text(f'SELECT * FROM "{tbl}"')).fetchall()
            assert len(rows) >= 1
            for r in rows:
                assert syn_secret not in str(tuple(r)), f"Secret leaked into SQLite table {tbl}"

    # 3. #18 Closed-set zero-free-text lineage-manifest invariance
    manifest_resp = client.get(f"/api/projects/{pid_a}/lineage-manifest?download=1")
    assert manifest_resp.status_code == 200
    manifest_text = manifest_resp.content.decode("utf-8")
    LineageManifestDocument.model_validate(manifest_resp.json())
    assert "SYNTH_SAP_CANARY" not in manifest_text
    assert syn_secret not in manifest_text

    # Delete empty Project B before testing 17-table 0-row project deletion on Project A
    assert client.delete(f"/api/projects/{pid_b}").status_code == 204

    # 4. ICDE_TRIAL_MODE=1 unauthenticated 401 byte-for-byte SQLite SHA-256 invariance
    engine.dispose()
    sha_before_trial = hashlib.sha256(db_file.read_bytes()).hexdigest()

    monkeypatch.setenv("ICDE_TRIAL_MODE", "1")
    monkeypatch.setenv("ICDE_AUTH_USER", "syn-trial-pi")
    monkeypatch.setenv("ICDE_AUTH_PASSWORD", "syn-trial-pass-2026")
    monkeypatch.setenv("ICDE_AUTH_TOKEN", "syn-trial-bearer-2026")

    unauth_checks = [
        client.get(f"/api/references?project_id={pid_a}"),
        client.get(f"/api/references/{ref1['id']}?project_id={pid_a}"),
        client.post("/api/references/search", json={"project_id": pid_a, "query": "FAS"}),
        client.post(
            "/api/references/upload",
            data={"project_id": pid_a},
            files={"file": ("UNAUTH.md", b"# Unauth\nBody", "text/markdown")},
        ),
        client.delete(f"/api/references/{ref1['id']}?project_id={pid_a}"),
    ]
    for r in unauth_checks:
        assert r.status_code == 401, r.text

    engine.dispose()
    sha_after_trial = hashlib.sha256(db_file.read_bytes()).hexdigest()
    assert sha_after_trial == sha_before_trial

    monkeypatch.delenv("ICDE_TRIAL_MODE", raising=False)
    monkeypatch.delenv("ICDE_AUTH_USER", raising=False)
    monkeypatch.delenv("ICDE_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("ICDE_AUTH_TOKEN", raising=False)

    # 5. Strict `PRAGMA foreign_keys = ON` `DELETE /api/projects/{pid_a}` across ALL 17 SQLite tables
    expected_17_tables = {
        "projects",
        "datasets",
        "dataset_files",
        "dataset_variables",
        "dataset_lineage",
        "scripts",
        "script_revisions",
        "cohort_drafts",
        "cohort_date_adjudications",
        "conversations",
        "chat_messages",
        "chat_turn_audits",
        "chat_turn_events",
        "harness_approvals",
        "llm_settings",
        "reference_documents",
        "reference_sections",
    }

    def _enable_sqlite_fk(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON")
        cur.close()

    engine.dispose()
    sa_event.listen(engine, "connect", _enable_sqlite_fk)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            actual_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                ).fetchall()
            }
            assert actual_tables == expected_17_tables | {"reports", "governance_audit_events"}
            for populated_tbl in expected_17_tables - {"llm_settings"}:
                cnt = conn.execute(text(f'SELECT COUNT(*) FROM "{populated_tbl}"')).scalar()
                assert cnt and cnt >= 1, f"Expected populated table {populated_tbl} before delete"

        del_proj = client.delete(f"/api/projects/{pid_a}")
        assert del_proj.status_code == 204, del_proj.text

        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            for tbl_name in sorted(expected_17_tables):
                rem = conn.execute(text(f'SELECT COUNT(*) FROM "{tbl_name}"')).scalar()
                assert rem == 0, f"Table {tbl_name} still has {rem} row(s) after project deletion"
            assert conn.execute(text("SELECT COUNT(*) FROM governance_audit_events")).scalar() == 0
    finally:
        sa_event.remove(engine, "connect", _enable_sqlite_fk)

    assert list(upload_dir.iterdir()) == []


def test_f15_6_codex_r1_hardening_double_dot_citations_and_filename_boundaries(f15_env):
    """
    Regression suite for all Codex Round 1 backend findings (`100% SYN-*`):
    1. `P1-1`: Inner forbidden script/executable suffixes (`SYN_script.py.md`, `SYN_run.sh.txt`,
       `SYN_hook.js.md`, `SYN_macro.docm.docx`, `SYN_probe.Lua.pdf`, `SYN_nested.py.bak.md`)
       and leading-whitespace/BOM `#!` shebangs (`"  #!/bin/sh"`, `"\\n\\t#!/usr/bin/env python3"`,
       `"\\ufeff  \\r\\n#!/bin/zsh"`) -> `HTTP 400 EXECUTABLE_REFERENCE_FORBIDDEN` + zero residue.
    2. `P1-2`: Archive-wide `.bin` entries outside `word/` (`customXml/SYN_payload.bin`),
       OOXML `.rels` relationships with `vbaProject` / external `attachedTemplate` / `file:` / UNC
       targets (even without `word/vbaProject.bin`), and `[Content_Types].xml` `activeX` / `oleObject`
       declarations -> `HTTP 400 MACRO_DOCX_FORBIDDEN` + zero residue.
    3. `P2-1`: Traversal-style / path-separator raw upload filenames (`../../SYN_ESCAPE.md`,
       `..\\SYN_ESCAPE.txt`, `SYN_DIR/SYN_FILE.md`, `..`) -> `HTTP 400 INVALID_REFERENCE_FILENAME`
       + zero residue.
    4. `P2-2`: Benign versioned & double-dot basenames (`SYNTH_SAP_v1.2.md`, `SYN_v1..2.md`) upload
       with `HTTP 201` and resolve cleanly via `@references/SYN_v1..2.md`, trailing sentence period
       `"Check @references/SYN_v1..2.md."`, SSE `/api/chat/stream`, and MCP `icde_read_reference`,
       while `@references/../../SYN_ESCAPE.md` and `@references/..` fail closed with `HTTP 404`.
    """
    client: TestClient = f15_env["client"]
    SessionFactory = f15_env["SessionFactory"]
    upload_dir: Path = f15_env["upload_dir"]
    proj = _create_project(client, "SYN-PROJ-F15-R1-HARDENING")
    pid = proj["id"]

    custom_xml_bin_docx = _build_programmatic_docx(
        [("Heading1", "1. CustomXML Bin Test")],
        extra_entries={"customXml/SYN_payload.bin": b"SYN_ARBITRARY_BINARY_STREAM"},
    )

    vba_rel_only_docx = _build_programmatic_docx(
        [("Heading1", "1. Relationship Macro Test")],
        extra_entries={
            "word/_rels/document.xml.rels": (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                b'<Relationship Id="rId9" '
                b'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                b'Target="vbaProject.xml"/>'
                b"</Relationships>"
            )
        },
    )

    external_template_rel_docx = _build_programmatic_docx(
        [("Heading1", "1. External Template Test")],
        extra_entries={
            "word/_rels/settings.xml.rels": (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                b'<Relationship Id="rId1" '
                b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate" '
                b'Target="file:///tmp/SYN_remote_template.dot" TargetMode="External"/>'
                b"</Relationships>"
            )
        },
    )

    activex_ct_docx = _build_programmatic_docx(
        [("Heading1", "1. ActiveX ContentType Test")],
        custom_content_types_xml=(
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            b'<Default Extension="xml" ContentType="application/xml"/>'
            b'<Override PartName="/word/document.xml" '
            b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            b'<Override PartName="/word/active1.xml" '
            b'ContentType="application/vnd.ms-office.activeX+xml"/>'
            b"</Types>"
        ),
    )

    rejected_uploads: List[Tuple[str, bytes, str, str]] = [
        # Finding 1a: inner forbidden script/executable suffixes
        ("SYN_script.py.md", b"# Synthetic SAP\nValid markdown body.\n", "text/markdown", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_runner.sh.txt", b"1. Synthetic Protocol\nNormal clause.\n", "text/plain", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_hook.js.md", b"# Synthetic Hook\nClause text.\n", "text/markdown", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_macro.docm.docx", _build_programmatic_docx([("Heading1", "1. Benign Body")]), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_probe.Lua.pdf", _build_programmatic_scanned_blank_pdf(1), "application/pdf", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_nested.py.bak.md", b"# Nested Inner Script\nClause.\n", "text/markdown", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        # Finding 1b: whitespace-normalized & BOM-prefixed shebangs
        ("SYN_shebang.md", b"  #!/bin/sh\necho syn\n", "text/markdown", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_shebang_nl.txt", b"\n\t#!/usr/bin/env python3\nprint('syn')\n", "text/plain", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        ("SYN_shebang_bom.md", b"\xef\xbb\xbf  \r\n#!/bin/zsh\necho syn\n", "text/markdown", "EXECUTABLE_REFERENCE_FORBIDDEN"),
        # Finding 2: archive-wide .bin, .rels vbaProject/attachedTemplate/file:, and Content_Types activeX
        ("SYN_customxml_bin.docx", custom_xml_bin_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "MACRO_DOCX_FORBIDDEN"),
        ("SYN_rels_vba.docx", vba_rel_only_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "MACRO_DOCX_FORBIDDEN"),
        ("SYN_rels_ext_tmpl.docx", external_template_rel_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "MACRO_DOCX_FORBIDDEN"),
        ("SYN_ct_activex.docx", activex_ct_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "MACRO_DOCX_FORBIDDEN"),
        # Finding 3: raw filename path separators & traversal
        ("../../SYN_ESCAPE.md", b"# Escape Attempt\nBody.\n", "text/markdown", "INVALID_REFERENCE_FILENAME"),
        ("..\\SYN_ESCAPE.txt", b"1. Escape Attempt\nBody.\n", "text/plain", "INVALID_REFERENCE_FILENAME"),
        ("SYN_SUBDIR/SYN_DOC.md", b"# Subdir\nBody.\n", "text/markdown", "INVALID_REFERENCE_FILENAME"),
        ("..", b"# DotDot\n", "text/markdown", "INVALID_REFERENCE_FILENAME"),
    ]

    for fname, payload, mime, expected_code in rejected_uploads:
        resp = client.post(
            "/api/references/upload",
            data={"project_id": pid},
            files={"file": (fname, payload, mime)},
        )
        assert resp.status_code == 400, f"Expected 400 for {fname!r}, got {resp.status_code}: {resp.text}"
        assert resp.json().get("code") == expected_code, (
            f"Expected code {expected_code} for {fname!r}, got {resp.json()}"
        )

    # Confirm ZERO SQLite rows and ZERO disk files after all 17 rejected uploads
    with SessionFactory() as db:
        assert db.query(ReferenceDocument).filter(ReferenceDocument.project_id == pid).count() == 0
        assert db.query(ReferenceSection).filter(ReferenceSection.project_id == pid).count() == 0
    assert [p for p in upload_dir.rglob("*") if p.is_file()] == []

    # Finding 1 + 3 + 4 positive harmony: benign versioned `SYNTH_SAP_v1.2.md` and double-dot `SYN_v1..2.md`
    v12_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYNTH_SAP_v1.2.md", SYNTH_SAP_MD.encode("utf-8"), "text/markdown")},
    )
    assert v12_resp.status_code == 201, v12_resp.text
    assert v12_resp.json()["filename"] == "SYNTH_SAP_v1.2.md"

    double_dot_md = (
        "# SYN Protocol Amendment v1..2\n\n"
        "## 2.1 Primary FAS Window\n"
        "SYN-DOUBLE-DOT-CLAUSE: Subjects randomized under amendment v1..2 require baseline QTcF <= 450 ms.\n"
    )
    dd_resp = client.post(
        "/api/references/upload",
        data={"project_id": pid},
        files={"file": ("SYN_v1..2.md", double_dot_md.encode("utf-8"), "text/markdown")},
    )
    assert dd_resp.status_code == 201, dd_resp.text
    assert dd_resp.json()["filename"] == "SYN_v1..2.md"

    # Inline `@references/SYN_v1..2.md` citation without trailing punctuation
    chat_exact = client.post(
        "/api/chat/message",
        json={
            "project_id": pid,
            "message": "Summarize QTcF threshold in @references/SYN_v1..2.md",
        },
    )
    assert chat_exact.status_code == 200, chat_exact.text
    assert "[Reference: SYN_v1..2.md | Section:" in chat_exact.json()["message"]
    assert "SYN-DOUBLE-DOT-CLAUSE" in chat_exact.json()["message"]

    # Inline `@references/SYN_v1..2.md.` citation WITH trailing sentence period
    chat_period = client.post(
        "/api/chat/message",
        json={
            "project_id": pid,
            "message": "Check @references/SYN_v1..2.md.",
        },
    )
    assert chat_period.status_code == 200, chat_period.text
    assert "[Reference: SYN_v1..2.md | Section:" in chat_period.json()["message"]
    assert "SYN-DOUBLE-DOT-CLAUSE" in chat_period.json()["message"]

    # Streaming `/api/chat/stream` with trailing period on `@references/SYN_v1..2.md.`
    stream_dd = client.post(
        "/api/chat/stream",
        json={
            "project_id": pid,
            "message": "Check QTcF in @references/SYN_v1..2.md.",
            "mode": "chat",
        },
    )
    assert stream_dd.status_code == 200
    dd_frames = _parse_sse_events(stream_dd.text)
    assert dd_frames[-1]["type"] == "done"
    dd_stream_text = "".join(f.get("content", "") for f in dd_frames if f.get("type") == "content")
    assert "[Reference: SYN_v1..2.md | Section:" in dd_stream_text
    assert "SYN-DOUBLE-DOT-CLAUSE" in dd_stream_text

    # MCP `icde_read_reference` with `filename="SYN_v1..2.md"`
    with SessionFactory() as db:
        mcp_tools = ICDEMCPTools(db, upload_dir=upload_dir, project_id=pid)
        mcp_dd = mcp_tools.icde_read_reference(query="QTcF", filename="SYN_v1..2.md")
        assert mcp_dd["hit_count"] >= 1
        assert mcp_dd["hits"][0]["filename"] == "SYN_v1..2.md"
        assert "SYN-DOUBLE-DOT-CLAUSE" in mcp_dd["hits"][0]["excerpt"]

        with pytest.raises(ValueError):
            mcp_tools.icde_read_reference(query="QTcF", filename="../../SYN_v1..2.md")

    # Traversal @references/ tokens MUST still fail closed with HTTP 404
    for bad_chat_msg in (
        "Check @references/../../SYN_ESCAPE.md",
        "Check @references/..\\SYN_ESCAPE.txt",
        "Check @references/..",
    ):
        bad_chat_resp = client.post(
            "/api/chat/message",
            json={"project_id": pid, "message": bad_chat_msg},
        )
        assert bad_chat_resp.status_code == 404, (
            f"Expected 404 for {bad_chat_msg!r}, got {bad_chat_resp.status_code}: {bad_chat_resp.text}"
        )


def test_f15_7_joint_f22_lineage_write_path_references_bm25_and_17_table_cascade_delete(f15_env):
    """
    Joint `#22 × #15 × #18 × #5 × #3` (`PR #33 × PR #34`) 100% `SYN-*` integration suite:
    1. Positive joint workflow in `SYN-JOINT-F22-F15`:
       - Upload `SYNTH_SAP_v1.md` (`references/`), retrieve FAS clause via `/api/references/search`
         and `@references/SYNTH_SAP_v1.md` chat citation.
       - Upload `SYN_RAW_V1.csv` + `SYN_DERIVED.csv` + two scripts (`SYN_SCRIPT_A`, `SYN_SCRIPT_B`).
       - Bind/unbind/rebind `SYN_DERIVED` via `#22` `PUT /api/datasets/{id}/relationship`:
         * Cycle rejection (`422 LINEAGE_CYCLE_DETECTED` with `cycle_path` & `cycle_display`) on self-loop
           and 2-hop cycle `SYN_RAW_V1 -> SYN_DERIVED -> SYN_RAW_V1` with zero dirty edges.
         * Unbind (`relationship_type="none"`), rebind to `SYN_SCRIPT_A`, and re-derive (`3` rows, `is_stale=False`).
         * Script switch `SYN_SCRIPT_A -> SYN_SCRIPT_B` via `PUT /relationship` marks `is_stale=True`,
           and `POST /api/datasets/{id}/re-derive` recomputes `2` rows, clears `is_stale=False`, and locks
           `ScriptRevision` v1 of `SYN_SCRIPT_B`.
       - Confirm `GET /api/references/{ref_id}`, BM25 search, `@references/SYNTH_SAP_v1.md` chat citation,
         and `#18` closed-set `GET /api/projects/{id}/lineage-manifest` (`0` free-text/canary leak) all
         operate together cleanly.
    2. Negative isolation & 17-table cascade deletion (`PRAGMA foreign_keys = ON`):
       - Create `SYN-JOINT-OTHER` with its own reference, dataset, and script; verify fail-closed
         cross-project `404` / `422 CROSS_PROJECT_RELATIONSHIP_FORBIDDEN` across `#15` and `#22`.
       - Delete `SYN-JOINT-F22-F15` (populated across references, sections, datasets, files, variables,
         derived lineage, scripts, script revisions, cohort drafts/adjudications, chat messages/audits/events,
         and approvals) under `PRAGMA foreign_keys = ON` -> `204`, `0` rows for `SYN-JOINT-F22-F15` across
         all 17 SQLite tables and `0` disk files for `SYN-JOINT-F22-F15`, while `SYN-JOINT-OTHER` references
         and datasets remain 100% intact.
    """
    client: TestClient = f15_env["client"]
    engine = f15_env["engine"]
    SessionFactory = f15_env["SessionFactory"]
    upload_dir: Path = f15_env["upload_dir"]

    proj_joint = _create_project(client, "SYN-JOINT-F22-F15")
    pid_joint = proj_joint["id"]

    # 1. Upload synthetic SAP reference (`SYNTH_SAP_v1.md`) and verify BM25 search + @references chat
    joint_sap_md = (
        SYNTH_SAP_MD
        + "\n\n## 5. Joint Lineage & Cohort Derivation Clause\n"
        "SYN-JOINT-FAS-CLAUSE-2026: Primary derived FAS cohort filters randomized subjects "
        "with AGE >= 60 under locked transformation script provenance.\n"
    )
    ref_up = client.post(
        "/api/references/upload",
        data={"project_id": pid_joint},
        files={"file": ("SYNTH_SAP_v1.md", joint_sap_md.encode("utf-8"), "text/markdown")},
    )
    assert ref_up.status_code == 201, ref_up.text
    ref_doc = ref_up.json()
    ref_id = ref_doc["id"]
    ref_disk_dir = upload_dir / "references" / pid_joint / ref_id
    assert ref_disk_dir.is_dir()

    bm25_pre = client.post(
        "/api/references/search",
        json={"project_id": pid_joint, "query": "SYN-JOINT-FAS-CLAUSE-2026 AGE 60"},
    )
    assert bm25_pre.status_code == 200, bm25_pre.text
    assert bm25_pre.json()["hit_count"] >= 1
    assert bm25_pre.json()["hits"][0]["filename"] == "SYNTH_SAP_v1.md"
    assert "SYN-JOINT-FAS-CLAUSE-2026" in bm25_pre.json()["hits"][0]["excerpt"]

    chat_pre = client.post(
        "/api/chat/message",
        json={
            "project_id": pid_joint,
            "message": "Check derivation age rule in @references/SYNTH_SAP_v1.md",
        },
    )
    assert chat_pre.status_code == 200, chat_pre.text
    assert "[Reference: SYNTH_SAP_v1.md | Section:" in chat_pre.json()["message"]
    assert "SYN-JOINT-FAS-CLAUSE-2026" in chat_pre.json()["message"]
    conv_id = chat_pre.json()["conversation_id"]

    # 2. Upload SYN_RAW_V1.csv + SYN_DERIVED.csv + SYN_SCRIPT_A & SYN_SCRIPT_B
    syn_raw_csv = (
        "SUBJID,AGE,RANDFL,RANDDT\n"
        "SYN-SUBJ-0001,45,Y,2025-02-10\n"
        "SYN-SUBJ-0002,55,Y,2025-06\n"
        "SYN-SUBJ-0003,62,Y,2025-03-18\n"
        "SYN-SUBJ-0004,71,Y,2025-04-22\n"
    )
    ds_raw_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN_RAW_V1",
            "project_id": pid_joint,
            "study_name": "SYN-JOINT-STUDY",
            "version_name": "v1.0",
        },
    )
    assert ds_raw_resp.status_code == 201, ds_raw_resp.text
    raw_v1_id = ds_raw_resp.json()["id"]
    up_raw = client.post(
        f"/api/datasets/{raw_v1_id}/files?project_id={pid_joint}",
        files={"files": ("SYN_RAW_V1.csv", syn_raw_csv.encode("utf-8"), "text/csv")},
    )
    assert up_raw.status_code == 200, up_raw.text
    raw_file_id = up_raw.json()[0]["id"]

    ds_der_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN_DERIVED",
            "project_id": pid_joint,
            "study_name": "SYN-JOINT-STUDY",
            "version_name": "v1.0",
        },
    )
    assert ds_der_resp.status_code == 201, ds_der_resp.text
    derived_id = ds_der_resp.json()["id"]
    up_der = client.post(
        f"/api/datasets/{derived_id}/files?project_id={pid_joint}",
        files={"files": ("SYN_DERIVED.csv", syn_raw_csv.encode("utf-8"), "text/csv")},
    )
    assert up_der.status_code == 200, up_der.text

    script_a_code = (
        "def transform(df):\n"
        "    out = df[df['AGE'] >= 50].copy()\n"
        "    out['COHORT_TAG'] = 'SYN_A_50'\n"
        "    return out\n"
    )
    script_b_code = (
        "def transform(df):\n"
        "    out = df[df['AGE'] >= 60].copy()\n"
        "    out['COHORT_TAG'] = 'SYN_B_60'\n"
        "    return out\n"
    )
    sc_a_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid_joint,
            "name": "SYN_SCRIPT_A",
            "display_name": "SYN Filter AGE >= 50",
            "description": "Synthetic derivation script A",
            "code": script_a_code,
        },
    )
    assert sc_a_resp.status_code == 201, sc_a_resp.text
    script_a = sc_a_resp.json()

    sc_b_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid_joint,
            "name": "SYN_SCRIPT_B",
            "display_name": "SYN Filter AGE >= 60",
            "description": "Synthetic derivation script B aligned with SYNTH_SAP_v1.md",
            "code": script_b_code,
        },
    )
    assert sc_b_resp.status_code == 201, sc_b_resp.text
    script_b = sc_b_resp.json()

    # 3. #22 Bind SYN_DERIVED -> DERIVED_FROM SYN_RAW_V1 via SYN_SCRIPT_A
    bind_a = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "relationship_type": "derived",
            "source_dataset_id": raw_v1_id,
            "script_id": script_a["id"],
        },
    )
    assert bind_a.status_code == 200, bind_a.text
    assert bind_a.json()["type"] == "DERIVED"
    assert bind_a.json()["is_stale"] is False

    # Cycle negative checks (`422 LINEAGE_CYCLE_DETECTED`): self-loop & 2-hop cycle
    self_cycle = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "relationship_type": "derived",
            "source_dataset_id": derived_id,
            "script_id": script_a["id"],
        },
    )
    assert self_cycle.status_code == 422, self_cycle.text
    assert self_cycle.json()["code"] == "LINEAGE_CYCLE_DETECTED"
    assert self_cycle.json()["cycle_display"] == "SYN_DERIVED -> SYN_DERIVED"

    two_hop_cycle = client.put(
        f"/api/datasets/{raw_v1_id}/relationship?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "relationship_type": "version",
            "source_dataset_id": derived_id,
        },
    )
    assert two_hop_cycle.status_code == 422, two_hop_cycle.text
    assert two_hop_cycle.json()["code"] == "LINEAGE_CYCLE_DETECTED"
    assert two_hop_cycle.json()["cycle_display"] == "SYN_DERIVED -> SYN_RAW_V1 -> SYN_DERIVED"
    assert [step["dataset_name"] for step in two_hop_cycle.json()["cycle_path"]] == [
        "SYN_DERIVED",
        "SYN_RAW_V1",
        "SYN_DERIVED",
    ]

    # Unbind (`relationship_type="none"`), rebind to SYN_SCRIPT_A, and re-derive (3 rows)
    unbind_resp = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
        json={"project_id": pid_joint, "relationship_type": "none"},
    )
    assert unbind_resp.status_code == 200, unbind_resp.text
    assert unbind_resp.json()["type"] == "RAW"
    assert unbind_resp.json()["source_dataset_id"] is None
    assert unbind_resp.json()["script_id"] is None

    rebind_a = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "relationship_type": "derived",
            "source_dataset_id": raw_v1_id,
            "script_id": script_a["id"],
        },
    )
    assert rebind_a.status_code == 200, rebind_a.text
    assert rebind_a.json()["is_stale"] is False

    rederive_a = client.post(
        f"/api/datasets/{derived_id}/re-derive?project_id={pid_joint}",
        json={"project_id": pid_joint},
    )
    assert rederive_a.status_code == 200, rederive_a.text
    assert rederive_a.json()["row_count"] == 3
    assert rederive_a.json()["is_stale"] is False

    # Switch script SYN_SCRIPT_A -> SYN_SCRIPT_B via #22 PUT /relationship -> marks is_stale=True
    switch_b = client.put(
        f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "relationship_type": "derived",
            "source_dataset_id": raw_v1_id,
            "script_id": script_b["id"],
        },
    )
    assert switch_b.status_code == 200, switch_b.text
    assert switch_b.json()["script_id"] == script_b["id"]
    assert switch_b.json()["is_stale"] is True
    assert "Transform script provenance changed" in (switch_b.json()["stale_reason"] or "")

    # POST /re-derive executes SYN_SCRIPT_B (2 rows), clears is_stale, and locks ScriptRevision v1
    rederive_b = client.post(
        f"/api/datasets/{derived_id}/re-derive?project_id={pid_joint}",
        json={"project_id": pid_joint},
    )
    assert rederive_b.status_code == 200, rederive_b.text
    assert rederive_b.json()["row_count"] == 2
    assert rederive_b.json()["is_stale"] is False
    assert rederive_b.json()["stale_reason"] is None

    lin_after = client.get(
        f"/api/datasets/{derived_id}/lineage?project_id={pid_joint}"
    ).json()
    assert len(lin_after["edges"]) == 1
    locked_edge = lin_after["edges"][0]
    assert locked_edge["source_id"] == raw_v1_id
    assert locked_edge["target_id"] == derived_id
    assert locked_edge["script_id"] == script_b["id"]
    assert locked_edge["script_revision_number"] == 1
    assert locked_edge["script_code_sha256"] == script_b["code_sha256"]

    # 4. Verify #15 reference detail, BM25 search, @references chat, and #18 closed-set lineage-manifest together
    ref_detail = client.get(f"/api/references/{ref_id}?project_id={pid_joint}")
    assert ref_detail.status_code == 200, ref_detail.text
    assert ref_detail.json()["filename"] == "SYNTH_SAP_v1.md"
    assert len(ref_detail.json()["sections"]) >= 5

    bm25_post = client.post(
        "/api/references/search",
        json={"project_id": pid_joint, "query": "全分析集 FAS"},
    )
    assert bm25_post.status_code == 200, bm25_post.text
    assert bm25_post.json()["hit_count"] >= 1

    chat_post = client.post(
        "/api/chat/message",
        json={
            "project_id": pid_joint,
            "conversation_id": conv_id,
            "message": "Confirm FAS rule in @references/SYNTH_SAP_v1.md after re-derive",
        },
    )
    assert chat_post.status_code == 200, chat_post.text
    assert "[Reference: SYNTH_SAP_v1.md | Section:" in chat_post.json()["message"]

    manifest_resp = client.get(f"/api/projects/{pid_joint}/lineage-manifest?download=1")
    assert manifest_resp.status_code == 200, manifest_resp.text
    manifest_raw = manifest_resp.text
    manifest_doc = LineageManifestDocument.model_validate_json(manifest_raw)
    assert manifest_doc.lineage_edge_count == 1
    assert manifest_doc.lineage_edges[0].is_locked_to_script_revision is True
    assert manifest_doc.lineage_edges[0].locked_script_revision_number == 1
    assert manifest_doc.lineage_edges[0].locked_script_code_sha256 == script_b["code_sha256"]
    manifest_payload = manifest_doc.model_dump(mode="json")
    recorded_manifest_sha = manifest_payload.pop("manifest_content_sha256")
    assert recorded_manifest_sha == compute_canonical_manifest_sha256(manifest_payload)
    for forbidden_free_text in (
        "SYNTH_SAP_v1",
        "SYN-JOINT-FAS-CLAUSE-2026",
        "SYN_RAW_V1",
        "SYN_DERIVED",
        "SYN_SCRIPT_B",
    ):
        assert forbidden_free_text not in manifest_raw

    # Populate remaining project-scoped tables in SYN-JOINT-F22-F15 (variables, cohort draft/adjudication, audit/approval)
    var_resp = client.patch(
        f"/api/datasets/{raw_v1_id}/variables?project_id={pid_joint}",
        json={"variables": [{"column_name": "RANDDT", "effective_data_type": "date"}]},
    )
    assert var_resp.status_code == 200, var_resp.text

    draft_resp = client.post(
        f"/api/datasets/{raw_v1_id}/cohorts/drafts?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "name": "SYN Joint Cohort",
            "file_id": raw_file_id,
            "subject_key": "SUBJID",
            "criteria": [
                {
                    "criterion_type": "inclusion",
                    "label": "Randomized in or after 2025",
                    "column_name": "RANDDT",
                    "operator": "gte",
                    "value": "2025-01-01",
                }
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft_id = draft_resp.json()["id"]
    step_id = draft_resp.json()["consort"]["steps"][0]["step_id"]
    adj_resp = client.put(
        f"/api/cohorts/drafts/{draft_id}/adjudications?project_id={pid_joint}",
        json={
            "project_id": pid_joint,
            "items": [
                {
                    "step_id": step_id,
                    "subject_id": "SYN-SUBJ-0002",
                    "raw_date_value": "2025-06",
                    "column_name": "RANDDT",
                    "decision": "pass_step",
                    "note": "SYN joint date adjudication",
                }
            ],
        },
    )
    assert adj_resp.status_code == 200, adj_resp.text

    with SessionFactory() as db:
        cp = ApprovalStore(db).create(
            action="confirm_joint_lineage",
            title="Confirm SYN Joint Lineage & SAP",
            summary="Verify joint #22 x #15 provenance",
            project_id=pid_joint,
            conversation_id=conv_id,
        )
        audit_svc = ChatAuditService(db)
        turn = audit_svc.start_turn(
            project_id=pid_joint,
            conversation_id=conv_id,
            user_message_id=None,
            assistant_message_id=chat_post.json()["message_id"],
            model_name="okapi-bm25-local",
            execution_mode="direct_llm",
        )
        audit_svc.record_approval_event(
            turn,
            approval_id=cp.approval_id,
            action=cp.action,
            title=cp.title,
            summary=cp.summary,
        )

    # 5. Create second project `SYN-JOINT-OTHER` with its own reference, dataset & script
    proj_other = _create_project(client, "SYN-JOINT-OTHER")
    pid_other = proj_other["id"]

    other_ref_up = client.post(
        "/api/references/upload",
        data={"project_id": pid_other},
        files={
            "file": (
                "SYNTH_OTHER_PROTOCOL.md",
                (
                    "# SYNTH-OTHER Protocol v1\n\n"
                    "## 1. Independent Study Endpoint\n"
                    "SYN-OTHER-ONLY-CLAUSE: Independent synthetic biomarker endpoint.\n"
                ).encode("utf-8"),
                "text/markdown",
            )
        },
    )
    assert other_ref_up.status_code == 201, other_ref_up.text
    other_ref_id = other_ref_up.json()["id"]
    other_ref_disk_dir = upload_dir / "references" / pid_other / other_ref_id
    assert other_ref_disk_dir.is_dir()

    other_ds_resp = client.post(
        "/api/datasets",
        json={
            "name": "SYN_OTHER_RAW",
            "project_id": pid_other,
            "study_name": "SYN-OTHER-STUDY",
            "version_name": "v1.0",
        },
    )
    assert other_ds_resp.status_code == 201, other_ds_resp.text
    other_ds_id = other_ds_resp.json()["id"]
    up_other_ds = client.post(
        f"/api/datasets/{other_ds_id}/files?project_id={pid_other}",
        files={"files": ("SYN_OTHER_RAW.csv", syn_raw_csv.encode("utf-8"), "text/csv")},
    )
    assert up_other_ds.status_code == 200, up_other_ds.text

    other_sc_resp = client.post(
        "/api/scripts",
        json={
            "project_id": pid_other,
            "name": "SYN_OTHER_SCRIPT",
            "display_name": "SYN Other Script",
            "description": "Synthetic script in SYN-JOINT-OTHER",
            "code": script_a_code,
        },
    )
    assert other_sc_resp.status_code == 201, other_sc_resp.text
    other_script_id = other_sc_resp.json()["id"]

    # Cross-project negative checks across #22 and #15
    assert (
        client.put(
            f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
            json={
                "project_id": pid_joint,
                "relationship_type": "derived",
                "source_dataset_id": other_ds_id,
            },
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/api/datasets/{derived_id}/relationship?project_id={pid_joint}",
            json={
                "project_id": pid_joint,
                "relationship_type": "derived",
                "source_dataset_id": raw_v1_id,
                "script_id": other_script_id,
            },
        ).status_code
        == 422
    )
    assert client.get(f"/api/references/{ref_id}?project_id={pid_other}").status_code == 404
    assert client.get(f"/api/references/{other_ref_id}?project_id={pid_joint}").status_code == 404

    # 6. Delete `SYN-JOINT-F22-F15` under `PRAGMA foreign_keys = ON` -> verify 0 rows across all 17 tables
    #    for `SYN-JOINT-F22-F15` & 0 disk files, while `SYN-JOINT-OTHER` remains 100% intact!
    expected_17_tables = {
        "projects",
        "datasets",
        "dataset_files",
        "dataset_variables",
        "dataset_lineage",
        "scripts",
        "script_revisions",
        "cohort_drafts",
        "cohort_date_adjudications",
        "conversations",
        "chat_messages",
        "chat_turn_audits",
        "chat_turn_events",
        "harness_approvals",
        "llm_settings",
        "reference_documents",
        "reference_sections",
    }

    def _enable_sqlite_fk(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys = ON")
        cur.close()

    joint_ds_dirs = [
        upload_dir / raw_v1_id,
        upload_dir / derived_id,
        upload_dir / "references" / pid_joint,
    ]
    for p in joint_ds_dirs:
        assert p.exists(), f"Expected disk directory {p} before project delete"

    engine.dispose()
    sa_event.listen(engine, "connect", _enable_sqlite_fk)
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            actual_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                ).fetchall()
            }
            assert actual_tables == expected_17_tables | {"reports", "governance_audit_events"}

        del_joint = client.delete(f"/api/projects/{pid_joint}")
        assert del_joint.status_code == 204, del_joint.text

        # Verify 0 rows remain for `SYN-JOINT-F22-F15` across ALL 17 SQLite tables
        project_scoped_queries: Dict[str, Tuple[str, Dict[str, str]]] = {
            "projects": ('SELECT COUNT(*) FROM "projects" WHERE id = :pid', {"pid": pid_joint}),
            "datasets": ('SELECT COUNT(*) FROM "datasets" WHERE project_id = :pid', {"pid": pid_joint}),
            "dataset_files": (
                'SELECT COUNT(*) FROM "dataset_files" WHERE dataset_id IN (:d1, :d2)',
                {"d1": raw_v1_id, "d2": derived_id},
            ),
            "dataset_variables": (
                'SELECT COUNT(*) FROM "dataset_variables" WHERE dataset_id IN (:d1, :d2)',
                {"d1": raw_v1_id, "d2": derived_id},
            ),
            "dataset_lineage": (
                'SELECT COUNT(*) FROM "dataset_lineage" WHERE parent_id IN (:d1, :d2) OR child_id IN (:d1, :d2)',
                {"d1": raw_v1_id, "d2": derived_id},
            ),
            "scripts": ('SELECT COUNT(*) FROM "scripts" WHERE project_id = :pid', {"pid": pid_joint}),
            "script_revisions": (
                'SELECT COUNT(*) FROM "script_revisions" WHERE project_id = :pid OR script_id IN (:s1, :s2)',
                {"pid": pid_joint, "s1": script_a["id"], "s2": script_b["id"]},
            ),
            "cohort_drafts": (
                'SELECT COUNT(*) FROM "cohort_drafts" WHERE project_id = :pid',
                {"pid": pid_joint},
            ),
            "cohort_date_adjudications": (
                'SELECT COUNT(*) FROM "cohort_date_adjudications" WHERE project_id = :pid OR draft_id = :dr',
                {"pid": pid_joint, "dr": draft_id},
            ),
            "conversations": (
                'SELECT COUNT(*) FROM "conversations" WHERE project_id = :pid',
                {"pid": pid_joint},
            ),
            "chat_messages": (
                'SELECT COUNT(*) FROM "chat_messages" WHERE conversation_id = :cid',
                {"cid": conv_id},
            ),
            "chat_turn_audits": (
                'SELECT COUNT(*) FROM "chat_turn_audits" WHERE project_id = :pid',
                {"pid": pid_joint},
            ),
            "chat_turn_events": (
                'SELECT COUNT(*) FROM "chat_turn_events" WHERE turn_audit_id NOT IN (SELECT id FROM "chat_turn_audits") '
                'OR turn_audit_id IN (SELECT id FROM "chat_turn_audits" WHERE project_id = :pid)',
                {"pid": pid_joint},
            ),
            "harness_approvals": (
                'SELECT COUNT(*) FROM "harness_approvals" WHERE project_id = :pid',
                {"pid": pid_joint},
            ),
            "llm_settings": ('SELECT COUNT(*) FROM "llm_settings"', {}),
            "reference_documents": (
                'SELECT COUNT(*) FROM "reference_documents" WHERE project_id = :pid',
                {"pid": pid_joint},
            ),
            "reference_sections": (
                'SELECT COUNT(*) FROM "reference_sections" WHERE project_id = :pid OR reference_id = :rid',
                {"pid": pid_joint, "rid": ref_id},
            ),
        }
        assert set(project_scoped_queries.keys()) == expected_17_tables

        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            fk_violations = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            assert fk_violations == [], f"SQLite foreign_key_check violations: {fk_violations}"
            for tbl_name, (sql_q, params) in sorted(project_scoped_queries.items()):
                rem = conn.execute(text(sql_q), params).scalar()
                assert rem == 0, f"Table {tbl_name} still has {rem} row(s) for SYN-JOINT-F22-F15"
            assert conn.execute(text(
                "SELECT COUNT(*) FROM governance_audit_events WHERE project_id = :pid"
            ), {"pid": pid_joint}).scalar() == 0

        for p in joint_ds_dirs:
            assert not p.exists(), f"Disk path {p} still exists after deleting SYN-JOINT-F22-F15"
        assert not (upload_dir / ".deleting").exists()

        # Verify SYN-JOINT-OTHER references, BM25 search, dataset, script & disk files remain 100% intact!
        other_ref_get = client.get(f"/api/references/{other_ref_id}?project_id={pid_other}")
        assert other_ref_get.status_code == 200, other_ref_get.text
        assert other_ref_get.json()["filename"] == "SYNTH_OTHER_PROTOCOL.md"

        other_bm25 = client.post(
            "/api/references/search",
            json={"project_id": pid_other, "query": "SYN-OTHER-ONLY-CLAUSE"},
        )
        assert other_bm25.status_code == 200, other_bm25.text
        assert other_bm25.json()["hit_count"] >= 1
        assert all(h["reference_id"] == other_ref_id for h in other_bm25.json()["hits"])
        assert "SYN-OTHER-ONLY-CLAUSE" in other_bm25.json()["hits"][0]["excerpt"]

        other_ds_get = client.get(f"/api/datasets/{other_ds_id}?project_id={pid_other}")
        assert other_ds_get.status_code == 200, other_ds_get.text
        assert other_ds_get.json()["name"] == "SYN_OTHER_RAW"
        assert other_ref_disk_dir.is_dir()
        assert (upload_dir / other_ds_id).is_dir()

        # Delete SYN-JOINT-OTHER too and confirm global 0 rows across all 17 tables & empty upload_dir
        del_other = client.delete(f"/api/projects/{pid_other}")
        assert del_other.status_code == 204, del_other.text
        with engine.connect() as conn:
            for tbl_name in sorted(expected_17_tables):
                total_rem = conn.execute(text(f'SELECT COUNT(*) FROM "{tbl_name}"')).scalar()
                assert total_rem == 0, f"Table {tbl_name} still has {total_rem} row(s)"
            assert conn.execute(text("SELECT COUNT(*) FROM governance_audit_events")).scalar() == 0
        assert [p for p in upload_dir.rglob("*") if p.is_file()] == []
    finally:
        sa_event.remove(engine, "connect", _enable_sqlite_fk)
