"""
REST API endpoints for project-scoped clinical Protocol & SAP `references/` documents
and pure local deterministic Okapi BM25 clause retrieval (`PIS-F15` / `qitong/ICDE#15`).
"""

from __future__ import annotations

from pathlib import Path
import os
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.project import Project
from app.models.reference import ReferenceDocument, ReferenceSection
from app.schemas.reference import (
    ReferenceDocumentDetail,
    ReferenceDocumentSummary,
    ReferenceSearchRequest,
    ReferenceSearchResponse,
)
from app.schemas.usdm import (
    UsdmProtocolDiffResponse,
    UsdmProtocolStructureResponse,
)
from app.services.deletion_coordinator import DeletionCoordinator, DeletionError
from app.services.reference_bm25 import DEFAULT_MAX_TOTAL_CHARS, DEFAULT_TOP_K
from app.services.reference_parser import (
    MAX_REFERENCE_UPLOAD_BYTES,
    ReferenceValidationError,
    persist_locked_reference_file,
    unlock_and_remove_reference_directory,
    validate_and_parse_reference_bytes,
)
from app.services.reference_service import (
    ReferenceNotFoundInProjectError,
    build_reference_detail,
    build_reference_summary,
    resolve_active_upload_dir,
    search_project_references_bm25,
)
from app.services.usdm_parser import (
    ParsedUsdmDocument,
    UsdmValidationError,
    build_usdm_structure_response,
    compute_bytes_sha256,
    diff_usdm_protocols,
    parse_usdm_v4_bytes,
)

router = APIRouter(prefix="/api/references", tags=["references"])
project_references_router = APIRouter(prefix="/api/projects", tags=["references"])


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="PROJECT_SCOPE_REQUIRED: Explicit project_id is required for reference operations",
        )
    return normalized


def _require_existing_project(db: Session, project_id: str) -> Project:
    project = db.query(Project).filter(Project.id == project_id).first()
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _get_scoped_reference_or_404(
    db: Session,
    *,
    reference_id: str,
    project_id: str,
) -> ReferenceDocument:
    doc = db.query(ReferenceDocument).filter(ReferenceDocument.id == reference_id).first()
    if doc is None or doc.project_id != project_id:
        raise HTTPException(status_code=404, detail="Reference document not found")
    return doc


@router.post("/upload", response_model=ReferenceDocumentDetail, status_code=201)
async def upload_reference_document(
    file: UploadFile = File(...),
    project_id: Optional[str] = Form(None),
    query_project_id: Optional[str] = Query(None, alias="project_id"),
    db: Session = Depends(get_db),
):
    """
    Validate, parse, and persist a project-scoped clinical Protocol or SAP document
    (`.md`, `.txt`, `.pdf`, `.docx`, or CDISC USDM v4.0 `.json`) with `0o444` file
    and `0o555` directory read-only locks.
    """
    form_pid = (project_id or "").strip() or None
    q_pid = (query_project_id or "").strip() or None
    if form_pid and q_pid and form_pid != q_pid:
        raise HTTPException(status_code=404, detail="Project not found")

    required_project_id = _require_project_scope(form_pid or q_pid)
    _require_existing_project(db, required_project_id)

    raw_bytes = await file.read(MAX_REFERENCE_UPLOAD_BYTES + 1)
    try:
        parsed = validate_and_parse_reference_bytes(
            filename=file.filename,
            raw_bytes=raw_bytes,
        )
    except ReferenceValidationError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": exc.detail,
                "code": exc.code,
            },
        )

    upload_dir = resolve_active_upload_dir()
    ref_id = str(uuid.uuid4())
    locked_file_path = persist_locked_reference_file(
        upload_dir=upload_dir,
        project_id=required_project_id,
        reference_id=ref_id,
        safe_filename=parsed.safe_filename,
        raw_bytes=raw_bytes,
    )

    try:
        doc = ReferenceDocument(
            id=ref_id,
            project_id=required_project_id,
            filename=parsed.safe_filename,
            title=parsed.title,
            file_type=parsed.file_type,
            file_path=str(locked_file_path),
            file_size=parsed.file_size,
            sha256=parsed.sha256,
            page_count=parsed.page_count,
            section_count=parsed.section_count,
            char_count=parsed.char_count,
            has_text_layer=parsed.has_text_layer,
            parse_status=parsed.parse_status,
            parse_warning=parsed.parse_warning,
        )
        db.add(doc)

        section_entities: List[ReferenceSection] = []
        for draft in parsed.sections:
            sec = ReferenceSection(
                id=str(uuid.uuid4()),
                reference_id=ref_id,
                project_id=required_project_id,
                section_index=draft.section_index,
                heading_level=draft.heading_level,
                section_number=draft.section_number,
                heading_title=draft.heading_title,
                section_path=draft.section_path,
                page_start=draft.page_start,
                page_end=draft.page_end,
                content=draft.content,
                char_count=draft.char_count,
            )
            db.add(sec)
            section_entities.append(sec)

        db.commit()
        db.refresh(doc)
    except Exception:
        db.rollback()
        unlock_and_remove_reference_directory(locked_file_path.parent, upload_dir=upload_dir)
        raise

    return build_reference_detail(doc, section_entities)


@router.get("", response_model=List[ReferenceDocumentSummary])
async def list_reference_documents(
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """List all reference documents in `project_id` without heavy section bodies."""
    required_project_id = _require_project_scope(project_id)
    _require_existing_project(db, required_project_id)

    docs = (
        db.query(ReferenceDocument)
        .filter(ReferenceDocument.project_id == required_project_id)
        .order_by(ReferenceDocument.created_at.desc(), ReferenceDocument.id.asc())
        .all()
    )
    return [build_reference_summary(doc) for doc in docs]


@router.get("/search", response_model=ReferenceSearchResponse)
async def search_references_get(
    project_id: Optional[str] = Query(None),
    query: str = Query(..., min_length=1, max_length=1000),
    reference_id: Optional[str] = Query(None),
    top_k: int = Query(DEFAULT_TOP_K, ge=1, le=10),
    max_total_chars: int = Query(DEFAULT_MAX_TOTAL_CHARS, ge=200, le=8000),
    db: Session = Depends(get_db),
):
    """Run pure local Okapi BM25 clause search via GET query parameters."""
    required_project_id = _require_project_scope(project_id)
    _require_existing_project(db, required_project_id)
    try:
        return search_project_references_bm25(
            db,
            project_id=required_project_id,
            query=query,
            reference_id=reference_id,
            top_k=top_k,
            max_total_chars=max_total_chars,
        )
    except ReferenceNotFoundInProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/search", response_model=ReferenceSearchResponse)
async def search_references_post(
    payload: ReferenceSearchRequest,
    db: Session = Depends(get_db),
):
    """Run pure local Okapi BM25 clause search via POST JSON payload."""
    required_project_id = _require_project_scope(payload.project_id)
    _require_existing_project(db, required_project_id)
    try:
        return search_project_references_bm25(
            db,
            project_id=required_project_id,
            query=payload.query,
            reference_id=payload.reference_id,
            top_k=payload.top_k,
            max_total_chars=payload.max_total_chars,
        )
    except ReferenceNotFoundInProjectError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{reference_id}", response_model=ReferenceDocumentDetail)
async def get_reference_document(
    reference_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Return document metadata, ordered TOC, and full structured sections for `ReferenceReaderView`."""
    required_project_id = _require_project_scope(project_id)
    doc = _get_scoped_reference_or_404(
        db,
        reference_id=reference_id,
        project_id=required_project_id,
    )
    sections = (
        db.query(ReferenceSection)
        .filter(
            ReferenceSection.reference_id == doc.id,
            ReferenceSection.project_id == required_project_id,
        )
        .order_by(ReferenceSection.section_index.asc())
        .all()
    )
    return build_reference_detail(doc, sections)


@router.delete("/{reference_id}", status_code=204)
async def delete_reference_document(
    reference_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Unlock `0o555`/`0o444` and atomically delete disk directory + `ReferenceSection` + `ReferenceDocument`."""
    required_project_id = _require_project_scope(project_id)
    doc = _get_scoped_reference_or_404(
        db,
        reference_id=reference_id,
        project_id=required_project_id,
    )
    coordinator = DeletionCoordinator(db, upload_dir=resolve_active_upload_dir())
    try:
        coordinator.delete_reference(doc)
    except DeletionError as exc:
        return exc.to_json_response()
    return Response(status_code=204)


def _read_locked_usdm_document_readonly(doc: ReferenceDocument) -> ParsedUsdmDocument:
    """
    Strictly read-only loader for a persisted `0o444` CDISC USDM v4.0 `.json` reference.
    Enforces file-type check, confined non-symlink path validation, size cap, and SHA-256
    integrity check without mutating disk or database state.
    """
    if doc.file_type != "json":
        raise HTTPException(
            status_code=422,
            detail="NOT_A_USDM_REFERENCE: Structured USDM view and diff are only available for validated CDISC USDM v4.0 .json references.",
        )

    upload_root = Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(resolve_active_upload_dir())))))
    expected_project_refs_root = (upload_root / "references" / doc.project_id).resolve()
    raw_path = Path(doc.file_path)
    if os.path.islink(str(raw_path)):
        raise HTTPException(
            status_code=422,
            detail="UNSAFE_REFERENCE_PATH: Symlinked reference files are forbidden.",
        )
    resolved_path = Path(os.path.realpath(str(raw_path)))
    if not resolved_path.is_relative_to(expected_project_refs_root) or not resolved_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Reference document file not found on disk",
        )

    with open(resolved_path, "rb") as fh:
        raw_bytes = fh.read(MAX_REFERENCE_UPLOAD_BYTES + 1)

    if len(raw_bytes) > MAX_REFERENCE_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail="REFERENCE_FILE_TOO_LARGE: Stored USDM file exceeds 20 MB safety budget.",
        )

    actual_sha256 = compute_bytes_sha256(raw_bytes)
    if actual_sha256 != doc.sha256:
        raise HTTPException(
            status_code=422,
            detail="REFERENCE_INTEGRITY_MISMATCH: Stored USDM file SHA-256 does not match locked digest.",
        )

    try:
        return parse_usdm_v4_bytes(raw_bytes, fallback_title=doc.title)
    except UsdmValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@project_references_router.get(
    "/{project_id}/references/usdm-diff",
    response_model=UsdmProtocolDiffResponse,
)
async def diff_usdm_reference_documents(
    project_id: str,
    base_id: str = Query(..., min_length=1),
    target_id: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """
    Read-only field-level structural diff between two CDISC USDM v4.0 `.json` reference
    documents scoped to `project_id` (`PIS-C30` / `qitong/ICDE#58`).
    """
    required_project_id = _require_project_scope(project_id)
    _require_existing_project(db, required_project_id)

    norm_base = base_id.strip()
    norm_target = target_id.strip()
    if norm_base == norm_target:
        raise HTTPException(
            status_code=422,
            detail="SAME_REFERENCE_COMPARISON_FORBIDDEN: Choose two different USDM references to compare.",
        )

    base_doc = _get_scoped_reference_or_404(
        db, reference_id=norm_base, project_id=required_project_id
    )
    target_doc = _get_scoped_reference_or_404(
        db, reference_id=norm_target, project_id=required_project_id
    )

    base_parsed = _read_locked_usdm_document_readonly(base_doc)
    target_parsed = _read_locked_usdm_document_readonly(target_doc)

    return diff_usdm_protocols(
        project_id=required_project_id,
        base_reference_id=base_doc.id,
        base_filename=base_doc.filename,
        base_sha256=base_doc.sha256,
        base_parsed=base_parsed,
        target_reference_id=target_doc.id,
        target_filename=target_doc.filename,
        target_sha256=target_doc.sha256,
        target_parsed=target_parsed,
    )


@project_references_router.get(
    "/{project_id}/references/{reference_id}/usdm",
    response_model=UsdmProtocolStructureResponse,
)
async def get_usdm_reference_structure(
    project_id: str,
    reference_id: str,
    db: Session = Depends(get_db),
):
    """
    Read-only structured CDISC USDM v4.0 design view (Arms, Epochs/SoA, Eligibility Criteria,
    Endpoints & Estimands) for a project-scoped `.json` reference (`PIS-C30` / `qitong/ICDE#58`).
    """
    required_project_id = _require_project_scope(project_id)
    _require_existing_project(db, required_project_id)

    doc = _get_scoped_reference_or_404(
        db, reference_id=reference_id, project_id=required_project_id
    )
    parsed = _read_locked_usdm_document_readonly(doc)
    return build_usdm_structure_response(
        parsed,
        reference_id=doc.id,
        project_id=doc.project_id,
        filename=doc.filename,
        sha256=doc.sha256,
        file_size=max(0, int(doc.file_size or 0)),
    )
