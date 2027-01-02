"""Project-scoped, source-verified F10-R1a report drafts and downloads."""

from collections import Counter
import hashlib
import json
import platform
from typing import Literal

import numpy as np
import pandas as pd
import scipy

from app.models.dataset import Dataset, DatasetFile
from app.models.dataset_variable import DatasetVariable
from app.models.cohort import CohortDateAdjudication
from app.services.storage_guard import resolve_confined_dataset_file

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.cohort import CohortDraft
from app.models.project import Project
from app.models.report import Report
from app.schemas.table1_result import Table1Request
from app.schemas.survival_result import SurvivalRequestV1
from app.services.codebook_service import CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.report_format import ReportNumberError, TOKEN_RE, render_bound_text
from app.services.report_renderer import (CURRENT_FORMAT_VERSION, CURRENT_TEMPLATE_VERSIONS,
                                           ReportRenderError, build_docx, build_pdf,
                                           render_report_content, verify_exported_bytes)
from app.services.report_sources import (
    ReportSourceError, SourceBundle, build_report_sources, replay_table1_source_read_only,
)
from app.services.report_survival import (
    CHART_STYLES, SURVIVAL_CHART_VERSION, SURVIVAL_FORMAT_VERSION,
    SURVIVAL_TEMPLATE_VERSIONS, build_survival_bundle, default_chart_titles,
)
from app.services.report_survival_charts import build_chart_assets, SurvivalChartError
from app.services.governance_audit_service import append_event, digest_bytes, digest_structured


router = APIRouter(prefix="/api/projects", tags=["reports"])


class ChartTitles(BaseModel):
    model_config = ConfigDict(extra="forbid")
    km_risk: str = Field(min_length=1, max_length=120)
    cox_coefficients: str = Field(min_length=1, max_length=120)


class CreateReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cohort_draft_id: str
    table1_request: Table1Request
    locale: str = Field(pattern="^(zh|en)$")
    title: str = Field(min_length=1, max_length=255)
    survival_request: SurvivalRequestV1 | None = None
    chart_style: Literal["standard", "accessible", "monochrome"] = "standard"
    chart_titles: ChartTitles | None = None


class CreateSurvivalExtensionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    survival_request: SurvivalRequestV1
    locale: str = Field(pattern="^(zh|en)$")
    title: str = Field(min_length=1, max_length=255)
    chart_style: Literal["standard", "accessible", "monochrome"] = "standard"
    chart_titles: ChartTitles | None = None


class UpdateReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1)
    body: str = Field(max_length=30000)
    chart_style: Literal["standard", "accessible", "monochrome"] | None = None
    chart_titles: ChartTitles | None = None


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
                   request: Table1Request, locale: str,
                   survival_request: SurvivalRequestV1 | None = None,
                   chart_style: str = "standard",
                   chart_titles: dict[str, str] | None = None) -> SourceBundle:
    try:
        bundle = build_report_sources(db, project_id, draft_id, request, locale)
        if survival_request is not None:
            bundle = build_survival_bundle(db, bundle, survival_request,
                                           draft_id, locale, chart_style, chart_titles).base
        return bundle
    except ReportSourceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc
    except (CohortValidationError, CodebookValidationError) as exc:
        raise HTTPException(status_code=422, detail=f"REPORT_UPSTREAM_INVALID:{exc.code}") from exc


def _snapshot(bundle: SourceBundle) -> dict:
    snapshot = {"cohort": bundle.cohort, "table1": bundle.table1,
                "catalog": bundle.catalog, "table": bundle.table}
    if bundle.survival is not None:
        snapshot.update({"report_type": "survival", "survival": bundle.survival,
                         "chart_spec": bundle.chart_spec,
                         "survival_paragraphs": bundle.default_body.splitlines()[-2:]})
    return snapshot


def _report_type(report: Report) -> str:
    return report.snapshot.get("report_type", "table1")


def _current_versions(report: Report) -> tuple[str | None, str]:
    if _report_type(report) == "survival":
        return SURVIVAL_TEMPLATE_VERSIONS.get(report.locale), SURVIVAL_FORMAT_VERSION
    return CURRENT_TEMPLATE_VERSIONS.get(report.locale), CURRENT_FORMAT_VERSION


def _versions_match(report: Report) -> bool:
    template, display = _current_versions(report)
    if report.template_version != template or report.format_version != display:
        return False
    if _report_type(report) == "survival":
        result = report.snapshot.get("survival", {})
        chart = report.snapshot.get("chart_spec", {})
        if (result.get("method_spec_version") != "f09-r1-frozen" or
                chart.get("version") != SURVIVAL_CHART_VERSION or
                chart.get("style") not in CHART_STYLES):
            return False
        if result.get("engine") != {"python": platform.python_version(),
                                    "numpy": np.__version__, "scipy": scipy.__version__,
                                    "pandas": pd.__version__}:
            return False
    return True


def _read_only_fingerprint(report: Report, db: Session) -> dict | None:
    """Cheap source identity check with no CONSORT/Table 1 replay or ORM mutations."""
    draft = db.query(CohortDraft).filter(CohortDraft.id == report.cohort_draft_id,
                                         CohortDraft.project_id == report.project_id).first()
    if draft is None:
        return None
    files = db.query(DatasetFile).filter(DatasetFile.id.in_([draft.file_id, report.file_id])).all()
    if len(files) != 2:
        return None
    file_entries = []
    for ds_file in sorted(files, key=lambda item: item.id):
        try:
            path = resolve_confined_dataset_file(ds_file.file_path)
            before = path.stat()
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            after = path.stat()
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                return None
        except (OSError, HTTPException):
            return None
        file_entries.append([ds_file.id, ds_file.dataset_id, str(path),
                             before.st_size, before.st_mtime_ns, digest.hexdigest()])
    variables = db.query(DatasetVariable).filter(DatasetVariable.file_id.in_([draft.file_id, report.file_id])).all()
    variable_entries = sorted([v.file_id, v.column_name, v.effective_data_type, v.clinical_role,
                               v.label, v.unit, v.value_labels, v.missing_codes,
                               v.updated_at.isoformat() if v.updated_at else None]
                              for v in variables)
    adjudications = db.query(CohortDateAdjudication).filter(
        CohortDateAdjudication.draft_id == draft.id,
        CohortDateAdjudication.project_id == report.project_id,
    ).all()
    adjudication_entries = sorted([a.step_id, a.subject_id, a.step_signature_sha256,
                                   a.raw_date_value, a.decision] for a in adjudications)
    derived = db.query(Dataset).filter(Dataset.id == report.dataset_id,
                                        Dataset.project_id == report.project_id).first()
    source_dataset = db.query(Dataset).filter(Dataset.id == draft.dataset_id,
                                               Dataset.project_id == report.project_id).first()
    project = db.query(Project).filter(Project.id == report.project_id).first()
    if derived is None or source_dataset is None or project is None:
        return None
    criteria_digest = hashlib.sha256(json.dumps(
        draft.criteria_json, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    fingerprint = {
        "files": file_entries, "variables": variable_entries,
        "project_name": project.name, "source_dataset_name": source_dataset.name,
        "criteria_digest": criteria_digest,
        "draft": [draft.status, draft.confirmed_dataset_id, draft.confirmed_script_id,
                  draft.updated_at.isoformat() if draft.updated_at else None],
        "adjudications": adjudication_entries,
        "derived": [derived.name, derived.is_stale, derived.source_dataset_id, derived.script_id],
    }
    if _report_type(report) == "survival":
        fingerprint["survival"] = [report.snapshot.get("survival_request"),
                                   report.snapshot.get("chart_spec", {}).get("digest"),
                                   report.snapshot.get("chart_style"),
                                   report.snapshot.get("chart_titles"),
                                   report.table1_request, report.source_digest,
                                   f"sha256:{_digest_snapshot(report.snapshot)}"]
    return fingerprint


def _digest_snapshot(snapshot: dict) -> str:
    from app.services.survival_statistics import _digest
    return _digest({key: snapshot.get(key) for key in (
        "catalog", "table", "survival", "chart_spec", "survival_paragraphs")})


def _result_identity(result: dict | None) -> dict | None:
    if result is None:
        return None
    return {key: value for key, value in result.items() if key != "governance_notice"}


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
        "report_type": _report_type(report),
        "source_digest": report.source_digest,
        "binding_allowances": report.binding_allowances,
        "binding_sequence": report.binding_sequence,
        **{key: snapshot[key] for key in ("cohort", "table1", "catalog", "table")},
        **({"survival": snapshot["survival"], "chart_spec": snapshot["chart_spec"],
            "chart_style": snapshot["chart_style"], "chart_titles": snapshot["chart_titles"]}
           if _report_type(report) == "survival" else {}),
    }


def _mark(report: Report, db: Session, status: str) -> None:
    report.status = status
    report.verified_revision = None
    db.commit()


def _ensure_current_versions(report: Report, db: Session) -> None:
    if not _versions_match(report):
        _mark(report, db, "stale")
        raise HTTPException(status_code=409, detail="STALE_REPORT_VERSION")


def _token_counts(body: str) -> dict[str, int]:
    return dict(Counter(TOKEN_RE.findall(body)))


def _bindings_match(report: Report) -> bool:
    return (_token_counts(report.body) == report.binding_allowances and
            TOKEN_RE.findall(report.body) == report.binding_sequence)


def read_verified_table1_snapshot(db: Session, report: Report, revision: int) -> SourceBundle:
    """Return the frozen R1a values after validation without updating report state."""
    stale = ReportSourceError("ARS_SOURCE_NOT_VERIFIED_OR_STALE", 409)
    if (_report_type(report) != "table1" or report.status != "verified"
            or report.revision != revision or report.verified_revision != revision
            or not _versions_match(report) or not _bindings_match(report)):
        raise stale
    expected_fingerprint = report.snapshot.get("_fingerprint")
    if not expected_fingerprint:
        raise stale
    request = Table1Request.model_validate(report.table1_request)
    if (request.dataset_id, request.file_id) != (report.dataset_id, report.file_id):
        raise stale
    bundle = replay_table1_source_read_only(db, report.project_id, report.cohort_draft_id,
                                           request, report.locale)
    if (report.source_digest != bundle.source_digest
            or any(report.snapshot.get(key) != value for key, value in _snapshot(bundle).items()
                   if key != "table1")
            or _result_identity(report.snapshot.get("table1")) != _result_identity(bundle.table1)
            or _read_only_fingerprint(report, db) != expected_fingerprint):
        raise stale
    bundle.table1 = report.snapshot["table1"]
    return bundle


def _is_subsequence(shorter: list[str], longer: list[str]) -> bool:
    iterator = iter(longer)
    return all(any(candidate == token for candidate in iterator) for token in shorter)


def _replay(report: Report, db: Session) -> SourceBundle:
    _ensure_current_versions(report, db)
    request = Table1Request.model_validate(report.table1_request)
    survival_request = (SurvivalRequestV1.model_validate(report.snapshot["survival_request"])
                        if _report_type(report) == "survival" else None)
    try:
        bundle = _source_bundle(db, report.project_id, report.cohort_draft_id,
                                request, report.locale, survival_request,
                                report.snapshot.get("chart_style", "standard"),
                                report.snapshot.get("chart_titles"))
    except HTTPException as exc:
        _mark(report, db, "stale")
        raise HTTPException(status_code=409, detail=f"STALE_SOURCE:{exc.detail}") from exc
    if (bundle.source_digest != report.source_digest or
            bundle.catalog != report.snapshot.get("catalog") or
            bundle.table != report.snapshot.get("table") or
            (_report_type(report) == "survival" and (
                _result_identity(bundle.survival) != _result_identity(report.snapshot.get("survival")) or
                bundle.chart_spec != report.snapshot.get("chart_spec") or
                bundle.default_body.splitlines()[-2:] != report.snapshot.get("survival_paragraphs")))):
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
    if payload.survival_request is None and (payload.chart_titles is not None or payload.chart_style != "standard"):
        raise HTTPException(status_code=422, detail="CHART_OPTIONS_REQUIRE_SURVIVAL")
    bundle = _source_bundle(db, project_id, payload.cohort_draft_id, payload.table1_request,
                            payload.locale, payload.survival_request, payload.chart_style,
                            payload.chart_titles.model_dump() if payload.chart_titles else None)
    try:
        render_report_content(payload.title, bundle.default_body, bundle.table,
                              bundle.catalog, bundle.cohort, bundle.table1,
                              bundle.survival, bundle.chart_spec, bundle.source_digest)
    except (ReportNumberError, ReportRenderError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report = Report(
        project_id=project_id, cohort_draft_id=payload.cohort_draft_id,
        dataset_id=payload.table1_request.dataset_id, file_id=payload.table1_request.file_id,
        title=payload.title.strip(), locale=payload.locale,
        table1_request=payload.table1_request.model_dump(mode="json"),
        body=bundle.default_body, revision=1, status="draft", source_digest=bundle.source_digest,
        snapshot=_snapshot(bundle), template_version=(SURVIVAL_TEMPLATE_VERSIONS[payload.locale]
             if payload.survival_request else CURRENT_TEMPLATE_VERSIONS[payload.locale]),
        format_version=(SURVIVAL_FORMAT_VERSION if payload.survival_request else CURRENT_FORMAT_VERSION),
        binding_allowances=_token_counts(bundle.default_body),
        binding_sequence=TOKEN_RE.findall(bundle.default_body),
    )
    if payload.survival_request is not None:
        report.snapshot = {**report.snapshot,
                           "survival_request": payload.survival_request.model_dump(mode="json"),
                           "chart_style": payload.chart_style,
                           "chart_titles": (payload.chart_titles.model_dump() if payload.chart_titles else
                                            default_chart_titles(payload.locale))}
    report.snapshot = {**report.snapshot, "_fingerprint": _read_only_fingerprint(report, db)}
    db.add(report)
    db.flush()
    append_event(db, project_id=project_id, event_type="table1_confirmed",
                 asset_id=report.id, asset_sha256=digest_structured(bundle.table1))
    db.commit()
    db.refresh(report)
    return _payload(report)


@router.post("/{project_id}/reports/{report_id}/survival-extension", status_code=201)
def create_survival_extension(project_id: str, report_id: str,
                              payload: CreateSurvivalExtensionRequest,
                              db: Session = Depends(get_db)):
    base = _report(db, project_id, report_id)
    if _report_type(base) != "table1":
        raise HTTPException(status_code=422, detail="BASE_REPORT_MUST_BE_TABLE1")
    if (payload.survival_request.cohort_draft_id != base.cohort_draft_id or
            payload.survival_request.dataset_id != base.dataset_id or
            payload.survival_request.file_id != base.file_id):
        raise HTTPException(status_code=422, detail="SURVIVAL_BASE_REPORT_MISMATCH")
    return create_report(project_id, CreateReportRequest(
        cohort_draft_id=base.cohort_draft_id,
        table1_request=Table1Request.model_validate(base.table1_request),
        survival_request=payload.survival_request, locale=payload.locale,
        title=payload.title, chart_style=payload.chart_style,
        chart_titles=payload.chart_titles,
    ), db)


@router.get("/{project_id}/reports")
def list_reports(project_id: str, response: Response, db: Session = Depends(get_db)):
    _project(db, project_id)
    rows = db.query(Report).filter(Report.project_id == project_id).order_by(Report.created_at.desc()).all()
    response.headers["Cache-Control"] = "no-store"
    return [{"id": item.id, "title": item.title, "locale": item.locale,
             "status": ("stale" if not _versions_match(item)
                        or not item.snapshot.get("_fingerprint")
                        or item.snapshot["_fingerprint"] != _read_only_fingerprint(item, db)
                        else item.status),
             "revision": item.revision, "dataset_id": item.dataset_id, "file_id": item.file_id,
             "cohort_draft_id": item.cohort_draft_id, "report_type": _report_type(item),
             "created_at": item.created_at} for item in rows]


@router.delete("/{project_id}/reports/{report_id}", status_code=204)
def delete_report(project_id: str, report_id: str, db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    db.delete(report)
    db.commit()
    return Response(status_code=204)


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
    if payload.chart_style is not None or payload.chart_titles is not None:
        if _report_type(report) != "survival":
            raise HTTPException(status_code=422, detail="CHART_STYLE_REQUIRES_SURVIVAL")
        if report.status == "stale":
            raise HTTPException(status_code=409, detail="STALE_SOURCE")
        # A visual-only revision must not adopt changed clinical inputs as its new baseline.
        _replay(report, db)
        new_style = payload.chart_style or report.snapshot["chart_style"]
        new_titles = payload.chart_titles.model_dump() if payload.chart_titles else report.snapshot["chart_titles"]
        if new_style != report.snapshot["chart_style"] or new_titles != report.snapshot["chart_titles"]:
            source = _source_bundle(db, report.project_id, report.cohort_draft_id,
                                    Table1Request.model_validate(report.table1_request), report.locale,
                                    SurvivalRequestV1.model_validate(report.snapshot["survival_request"]),
                                    new_style, new_titles)
            report.source_digest = source.source_digest
            report.snapshot = {**_snapshot(source),
                               "survival_request": report.snapshot["survival_request"],
                               "chart_style": new_style, "chart_titles": new_titles,
                               "_fingerprint": report.snapshot.get("_fingerprint")}
            report.snapshot = {**report.snapshot, "_fingerprint": _read_only_fingerprint(report, db)}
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
                              bundle.catalog, bundle.cohort, bundle.table1,
                              bundle.survival, bundle.chart_spec, bundle.source_digest)
    except (ReportNumberError, ReportRenderError) as exc:
        _mark(report, db, "invalid")
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    report.status = "verified"
    report.verified_revision = report.revision
    verification_asset = {"revision": report.revision, "source_digest": report.source_digest}
    if _report_type(report) == "survival":
        verification_asset.update({"body": report.body,
                                   "binding_sequence": report.binding_sequence})
    append_event(db, project_id=project_id, event_type="report_verified_or_exported",
                 asset_id=report.id, asset_sha256=digest_structured(verification_asset))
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


@router.get("/{project_id}/reports/{report_id}/charts/{kind}.png")
def get_survival_chart(project_id: str, report_id: str,
                       kind: Literal["km-risk", "cox-coefficients"],
                       db: Session = Depends(get_db)):
    report = _report(db, project_id, report_id)
    if _report_type(report) != "survival":
        raise HTTPException(status_code=404, detail="CHART_NOT_FOUND")
    bundle = _replay(report, db)
    try:
        charts = build_chart_assets(bundle.survival, bundle.chart_spec, bundle.catalog)
    except SurvivalChartError as exc:
        _mark(report, db, "invalid")
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    asset = next(chart for chart in charts if chart["type"] == kind)
    return Response(content=asset["data"], media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Chart-Source-Digest": asset["source_digest"]})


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
                                        bundle.catalog, bundle.cohort, bundle.table1,
                                        bundle.survival, bundle.chart_spec, bundle.source_digest)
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
