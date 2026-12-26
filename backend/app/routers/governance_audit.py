"""Read-only project audit views and explicit non-blocking small-cell scan."""

import json
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.governance_audit import GovernanceAuditEvent
from app.models.project import Project
from app.schemas.governance_audit import DisclosureScanRequest
from app.services.governance_audit_service import (
    DISCLAIMER, EVENT_TYPES, event_dict, scan_small_cells, verify_chain, verify_rows,
)
from app.services.secret_scrubber import SecretScrubber

router = APIRouter(prefix="/api/projects/{project_id}/governance-audit", tags=["governance-audit"])


def _project(db: Session, project_id: str) -> None:
    if db.query(Project.id).filter(Project.id == project_id).first() is None:
        raise HTTPException(status_code=404, detail="PROJECT_NOT_FOUND")
    try:
        if str(uuid.UUID(project_id)) != project_id:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=422, detail="AUDIT_PROJECT_UUID_REQUIRED") from None


@router.get("")
def list_events(project_id: str, response: Response,
                event_type: str | None = None, asset_id: str | None = None,
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    _project(db, project_id)
    if event_type is not None and event_type not in EVENT_TYPES:
        raise HTTPException(status_code=422, detail="INVALID_EVENT_TYPE")
    query = db.query(GovernanceAuditEvent).filter(GovernanceAuditEvent.project_id == project_id)
    if event_type is not None:
        query = query.filter(GovernanceAuditEvent.event_type == event_type)
    if asset_id is not None:
        query = query.filter(GovernanceAuditEvent.asset_id == asset_id)
    total = query.count()
    rows = query.order_by(GovernanceAuditEvent.sequence.desc()).offset(offset).limit(limit).all()
    try:
        events = [event_dict(row) for row in rows]
    except ValueError:
        raise HTTPException(status_code=409, detail="AUDIT_METADATA_INVALID") from None
    return {"events": events, "total": total,
            "offset": offset, "limit": limit, "disclaimer": DISCLAIMER}


@router.get("/verify")
def verify(project_id: str, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    _project(db, project_id)
    return verify_chain(db, project_id)


@router.get("/export")
def export(project_id: str, db: Session = Depends(get_db)):
    _project(db, project_id)
    rows = (db.query(GovernanceAuditEvent)
            .filter(GovernanceAuditEvent.project_id == project_id)
            .order_by(GovernanceAuditEvent.sequence, GovernanceAuditEvent.id).all())
    try:
        events = [event_dict(row) for row in rows]
    except ValueError:
        raise HTTPException(status_code=409, detail="AUDIT_METADATA_INVALID") from None
    result = {"schema_version": "icde.governance_audit.v1", "project_id": project_id,
              "events": events,
              "verification": verify_rows(rows), "disclaimer": DISCLAIMER}
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if SecretScrubber.scrub_string(encoded) != encoded:
        raise HTTPException(status_code=500, detail="AUDIT_EXPORT_SCRUB_FAILED")
    return JSONResponse(content=result, headers={"Cache-Control": "no-store",
                       "Content-Disposition": 'attachment; filename="governance-audit.json"'})


@router.post("/disclosure-scan")
def disclosure_scan(project_id: str, request: DisclosureScanRequest,
                    response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    _project(db, project_id)
    if not request.enabled:
        return {"enabled": False, "k": request.k, "small_cell_warning_count": 0,
                "positions": [], "examined_count_cells": 0}
    try:
        return scan_small_cells(request.cells, request.k)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
