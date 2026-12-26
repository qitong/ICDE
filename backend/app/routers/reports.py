"""Project-scoped, source-verified F10-R1a report drafts and downloads."""

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.cohort import CohortDraft
from app.models.project import Project
from app.models.report import Report
from app.schemas.table1_result import Table1Request
from app.services.codebook_service import CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.report_format import ReportNumberError, TOKEN_RE, render_bound_text
from app.services.report_renderer import (CURRENT_FORMAT_VERSION, CURRENT_TEMPLATE_VERSIONS,
                                           ReportRenderError, build_docx, build_pdf,
                                           render_report_content, verify_exported_bytes)
from app.services.report_sources import ReportSourceError, SourceBundle, build_report_sources
from app.services.governance_audit_service import append_event, digest_bytes, digest_structured


router = APIRouter(prefix="/api/projects", tags=["reports"])


class CreateReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cohort_draft_id: str
    table1_request: Table1Request
    locale: str = Field(pattern="^(zh|en)$")
    title: str = Field(min_length=1, max_length=255)


class UpdateReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    body: str = Field(max_length=30000)


class BindReportTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    token_id: str = Field(pattern="^[a-z][a-z0-9_]*$")


def _project(db: Session, project_id: str) -> None:
    if db.query(Project.id).filter(Project.id == project_id).first() is None:
        raise HTTPException(status_code=404, detail="PROJECT_NOT_FOUND")


def _report(db: Session, project_id: str, report_id: str) -> Report:
    report = db.query(Report).filter(Report.id == report_id, Report.project_id == project_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="REPORT_NOT_FOUND")
    return report


def _source_bundle(db: Session, project_id: str, draft_id: str,
                   request: Table1Request, locale: str) -> SourceBundle:
    try:
        return build_report_sources(db, project_id, draft_id, request, locale)
    except ReportSourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc
    except (CohortValidationError, CodebookValidationError) as exc:
        raise HTTPException(status_code=422, detail=f"REPORT_UPSTREAM_INVALID:{exc.code}") from exc


def _snapshot(bundle: SourceBundle) -> dict:
    return {"cohort": bundle.cohort, "table1": bundle.table1,
            "catalog": bundle.catalog, "table": bundle.table}


def _payload(report: Report) -> dict:
    snapshot = report.snapshot
    try:
        rendered_body = render_bound_text(report.body, snapshot["catalog"])
    except ReportNumberError:
        rendered_body = None
    return {
        "schema_version": "icde.report.v1",
        "id": report.id, "project_id": report.project_id,
        "cohort_draft_id": report.cohort_draft_id,
        "dataset_id": report.dataset_id, "file_id": report.file_id,
        "title": report.title, "locale": report.locale, "body": report.body,
        "rendered_body": rendered_body, "revision": report.revision,
        "status": report.status, "verified_revision": report.verified_revision,
        "template_version": report.template_version, "format_version": report.format_version,
        "source_digest": report.source_digest,
        "binding_allowances": report.binding_allowances,
        "binding_sequence": report.binding_sequence,
        **snapshot,
    }


def _mark(report: Report, db: Session, status: str) -> None:
    report.status = status
    report.verified_revision = None
    db.commit()


def _ensure_current_versions(report: Report, db: Session) -> None:
    if (report.template_version != CURRENT_TEMPLATE_VERSIONS.get(report.locale) or
            report.format_version != CURRENT_FORMAT_VERSION):
        _mark(report, db, "stale")
        raise HTTPException(status_code=409, detail="STALE_REPORT_VERSION")


def _token_counts(body: str) -> dict[str, int]:
    return dict(Counter(TOKEN_RE.findall(body)))


def _bindings_match(report: Report) -> bool:
    return (_token_counts(report.body) == report.binding_allowances and
            TOKEN_RE.findall(report.body) == report.binding_sequence)


def _is_subsequence(shorter: list[str], longer: list[str]) -> bool:
    iterator = iter(longer)
    return all(any(candidate == token for candidate in iterator) for token in shorter)


def _replay(report: Report, db: Session) -> SourceBundle:
    _ensure_current_versions(report, db)
    request = Table1Request.model_validate(report.table1_request)
    try:
        bundle = _source_bundle(db, report.project_id, report.cohort_draft_id,
                                request, report.locale)
    except HTTPException as exc:
        _mark(report, db, "stale")
        raise HTTPException(status_code=409, detail=f"STALE_SOURCE:{exc.detail}") from exc
    if bundle.source_digest != report.source_digest:
        _mark(report, db, "stale")
        raise HTTPException(status_code=409, detail="STALE_SOURCE")
    return bundle


def _refresh_reopen_status(report: Report, db: Session) -> None:
    """Revalidate the saved source before a normal list/detail reopen advertises verification."""
    if report.status == "stale":
        return
    try:
        _replay(report, db)
    except HTTPException as exc:
        if exc.status_code != 409 or not str(exc.detail).startswith(("STALE_SOURCE", "STALE_REPORT_VERSION")):
            raise


@router.get("/{project_id}/report-sources")
def list_report_sources(project_id: str, dataset_id: str = Query(...), db: Session = Depends(get_db)):
    _project(db, project_id)
    drafts = db.query(CohortDraft).filter(
        CohortDraft.project_id == project_id,
        CohortDraft.confirmed_dataset_id == dataset_id,
        CohortDraft.status == "confirmed",
    ).order_by(CohortDraft.confirmed_at.desc()).all()
    return [{"draft_id": draft.id, "name": draft.name, "source_dataset_id": draft.dataset_id,
             "confirmed_dataset_id": draft.confirmed_dataset_id, "confirmed_at": draft.confirmed_at}
            for draft in drafts]


@router.post("/{project_id}/reports", status_code=201)
def create_report(project_id: str, payload: CreateReportRequest, db: Session = Depends(get_db)):
    _project(db, project_id)
    if not payload.title.strip():
        raise HTTPException(status_code=422, detail="REPORT_TITLE_REQUIRED")
    bundle = _source_bundle(db, project_id, payload.cohort_draft_id, payload.table1_request,
                            payload.locale)
    try:
        render_report_content(payload.title, bundle.default_body, bundle.table,
                              bundle.catalog, bundle.cohort, bundle.table1)
    except ReportNumberError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report = Report(
        project_id=project_id, cohort_draft_id=payload.cohort_draft_id,
        dataset_id=payload.table1_request.dataset_id, file_id=payload.table1_request.file_id,
        title=payload.title.strip(), locale=payload.locale,
        table1_request=payload.table1_request.model_dump(mode="json"),
        body=bundle.default_body, revision=1, status="draft", source_digest=bundle.source_digest,
        snapshot=_snapshot(bundle), template_version=CURRENT_TEMPLATE_VERSIONS[payload.locale],
        format_version=CURRENT_FORMAT_VERSION, binding_allowances=_token_counts(bundle.default_body),
        binding_sequence=TOKEN_RE.findall(bundle.default_body),
    )
    db.add(report)
    db.flush()
    append_event(db, project_id=project_id, event_type="table1_confirmed",
                 asset_id=report.id, asset_sha256=digest_structured(bundle.table1))
    db.commit()
    db.refresh(report)
    return _payload(report)


@router.get("/{project_id}/reports")
def list_reports(project_id: str, response: Response, db: Session = Depends(get_db)):
    _project(db, project_id)
    rows = db.query(Report).filter(Report.project_id == project_id).order_by(Report.created_at.desc()).all()
    for item in rows:
        _refresh_reopen_status(item, db)
    response.headers["Cache-Control"] = "no-store"
    return [{"id": item.id, "title": item.title, "locale": item.locale, "status": item.status,
             "revision": item.revision, "dataset_id": item.dataset_id,
             "created_at": item.created_at} for item in rows]


@router.get("/{project_id}/reports/{report_id}")
def get_report(project_id: str, report_id: str, response: Response,
               db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    _refresh_reopen_status(report, db)
    response.headers["Cache-Control"] = "no-store"
    return _payload(report)


@router.patch("/{project_id}/reports/{report_id}")
def update_report(project_id: str, report_id: str, payload: UpdateReportRequest,
                  db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    if report.revision != payload.expected_revision:
        raise HTTPException(status_code=409, detail="REPORT_REVISION_CONFLICT")
    _ensure_current_versions(report, db)
    report.body = payload.body
    counts = _token_counts(payload.body)
    sequence = TOKEN_RE.findall(payload.body)
    if (_is_subsequence(sequence, report.binding_sequence) and
            all(count <= report.binding_allowances.get(token, 0) for token, count in counts.items())):
        report.binding_allowances = counts
        report.binding_sequence = sequence
    report.revision += 1
    report.status = "stale" if report.status == "stale" else "draft"
    report.verified_revision = None
    db.commit()
    db.refresh(report)
    return _payload(report)


@router.post("/{project_id}/reports/{report_id}/bind")
def bind_report_token(project_id: str, report_id: str, payload: BindReportTokenRequest,
                      db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    if report.revision != payload.expected_revision:
        raise HTTPException(status_code=409, detail="REPORT_REVISION_CONFLICT")
    _ensure_current_versions(report, db)
    if payload.token_id not in report.snapshot["catalog"]:
        raise HTTPException(status_code=422, detail="UNKNOWN_TOKEN")
    counts = _token_counts(report.body)
    sequence = TOKEN_RE.findall(report.body)
    old = report.binding_allowances
    if (counts.get(payload.token_id, 0) != old.get(payload.token_id, 0) + 1 or
            len(sequence) != len(report.binding_sequence) + 1 or
            not _is_subsequence(report.binding_sequence, sequence) or
            any(count > old.get(token, 0) for token, count in counts.items()
                if token != payload.token_id)):
        raise HTTPException(status_code=422, detail="BINDING_CHANGE_NOT_EXPLICIT")
    report.binding_allowances = counts
    report.binding_sequence = sequence
    report.revision += 1
    report.status = "stale" if report.status == "stale" else "draft"
    report.verified_revision = None
    db.commit()
    db.refresh(report)
    return _payload(report)


@router.post("/{project_id}/reports/{report_id}/verify")
def verify_report(project_id: str, report_id: str, db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    bundle = _replay(report, db)
    if not _bindings_match(report):
        _mark(report, db, "invalid")
        raise HTTPException(status_code=422, detail="UNAUTHORIZED_BINDING_CHANGE")
    try:
        render_report_content(report.title, report.body, bundle.table,
                              bundle.catalog, bundle.cohort, bundle.table1)
    except ReportNumberError as exc:
        _mark(report, db, "invalid")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report.status = "verified"
    report.verified_revision = report.revision
    append_event(db, project_id=project_id, event_type="report_verified_or_exported",
                 asset_id=report.id, asset_sha256=digest_structured({
                     "revision": report.revision, "source_digest": report.source_digest,
                 }))
    db.commit()
    db.refresh(report)
    return _payload(report)


@router.get("/{project_id}/reports/{report_id}/tokens/{token_id}/cells")
def get_token_cells(project_id: str, report_id: str, token_id: str,
                    db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    bundle = _replay(report, db)
    if not _bindings_match(report):
        _mark(report, db, "invalid")
        raise HTTPException(status_code=409, detail="UNAUTHORIZED_BINDING_CHANGE")
    if token_id not in bundle.catalog:
        raise HTTPException(status_code=404, detail="TOKEN_NOT_FOUND")
    return {"token_id": token_id, "source": bundle.catalog[token_id]["source"],
            "source_cell_set_digest": bundle.catalog[token_id]["source_cell_set_digest"],
            "cells": bundle.cells[token_id],
            "denominator_cell_set_digest": bundle.catalog[token_id]["denominator_cell_set_digest"],
            "denominator_cells": bundle.denominator_cells.get(token_id, [])}


@router.get("/{project_id}/reports/{report_id}/export")
def export_report(project_id: str, report_id: str,
                  format: str = Query(pattern="^(docx|pdf)$"), db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    _ensure_current_versions(report, db)
    if report.status != "verified" or report.verified_revision != report.revision:
        raise HTTPException(status_code=409, detail="REPORT_NOT_VERIFIED")
    bundle = _replay(report, db)
    try:
        content = render_report_content(report.title, report.body, bundle.table,
                                        bundle.catalog, bundle.cohort, bundle.table1)
        data = build_docx(content) if format == "docx" else build_pdf(content)
        verify_exported_bytes(data, format, content)
    except (ReportNumberError, ReportRenderError, ValueError) as exc:
        _mark(report, db, "invalid")
        raise HTTPException(status_code=409, detail=f"REPORT_EXPORT_INVALID:{exc}") from exc
    media_type = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                  if format == "docx" else "application/pdf")
    append_event(db, project_id=project_id, event_type="report_verified_or_exported",
                 asset_id=report.id, asset_sha256=digest_bytes(data))
    db.commit()
    return Response(content=data, media_type=media_type,
                    headers={"Content-Disposition": f'attachment; filename="icde-report-{report.id}.{format}"',
                             "Cache-Control": "no-store"})
