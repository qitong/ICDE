"""Project-scoped, non-persisting ARS export and SAP shell comparison."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app.routers.reports import _report, read_verified_table1_snapshot
from app.schemas.ars import ArsSource, CompareArsShell, MAX_SHELL_BYTES, Table1ArsSource
from app.schemas.table1_result import Table1ResultV1
from app.services.ars_service import InvalidArs, build_ars_package, compare_shell, parse_shell
from app.services.codebook_service import CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.report_sources import ReportSourceError, replay_table1_source_read_only


router = APIRouter(prefix="/api/projects", tags=["ars"])
_EXPORT_REQUEST = TypeAdapter(ArsSource)
_SOURCE_BODY_BYTES = 64 * 1024
_STALE = "ARS_SOURCE_NOT_VERIFIED_OR_STALE"


async def _bounded_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(status_code=422, detail="INVALID_ARS_SCHEMA")
        body.extend(chunk)
    return bytes(body)


async def _export_request(request: Request) -> ArsSource:
    try:
        return _EXPORT_REQUEST.validate_json(await _bounded_body(request, _SOURCE_BODY_BYTES))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="INVALID_ARS_SOURCE") from exc


async def _compare_request(request: Request) -> CompareArsShell:
    # JSON transports shell text as a string, whose code units may be escaped.
    limit = 6 * MAX_SHELL_BYTES + _SOURCE_BODY_BYTES
    try:
        return CompareArsShell.model_validate_json(await _bounded_body(request, limit))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="INVALID_ARS_SCHEMA") from exc


def _package(db: Session, project_id: str, source: ArsSource) -> dict:
    try:
        with db.no_autoflush:
            if isinstance(source, Table1ArsSource):
                bundle = replay_table1_source_read_only(
                    db, project_id, source.cohort_draft_id, source.table1_request, "en",
                )
                if (bundle.cohort["snapshot_id"] != source.cohort_snapshot_id
                        or bundle.table1["result_id"] != source.result_id):
                    raise ReportSourceError(_STALE, 409)
            else:
                report = _report(db, project_id, source.report_id)
                bundle = read_verified_table1_snapshot(db, report, source.revision)
            table = Table1ResultV1.model_validate(bundle.table1)
            if not all(option.method_confirmed for option in table.configuration.variable_options):
                raise ReportSourceError(_STALE, 409)
    except ReportSourceError as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="ARS_SOURCE_NOT_FOUND") from exc
        raise HTTPException(status_code=409, detail=_STALE) from exc
    except (CodebookValidationError, CohortValidationError, ValidationError, OSError) as exc:
        raise HTTPException(status_code=409, detail=_STALE) from exc
    except HTTPException as exc:
        if exc.status_code == 404 and exc.detail == "REPORT_NOT_FOUND":
            raise HTTPException(status_code=404, detail="ARS_SOURCE_NOT_FOUND") from exc
        raise HTTPException(status_code=409, detail=_STALE) from exc

    try:
        return build_ars_package(table, bundle.cohort, source.source_kind)
    except InvalidArs as exc:
        raise HTTPException(status_code=500, detail="ARS_EXPORT_VALIDATION_FAILED") from exc


@router.post("/{project_id}/ars/export")
def export_ars(project_id: str, response: Response, source: ArsSource = Depends(_export_request),
               db: Session = Depends(get_db)) -> dict:
    package = _package(db, project_id, source)
    response.headers["Cache-Control"] = "no-store"
    return package


@router.post("/{project_id}/ars/compare-shell")
def compare_ars_shell(project_id: str, response: Response,
                      payload: CompareArsShell = Depends(_compare_request),
                      db: Session = Depends(get_db)) -> dict:
    try:
        shell = parse_shell(payload.shell_json)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail="INVALID_ARS_SCHEMA") from exc
    package = _package(db, project_id, payload.source)
    response.headers["Cache-Control"] = "no-store"
    return compare_shell(package["reporting_event"], shell)
