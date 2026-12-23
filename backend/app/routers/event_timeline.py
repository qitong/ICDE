"""
Read-only preview of structured cross-table event order (`PIS-F07` / `qitong/ICDE#7`).
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas.event_timeline import (
    EventTimelinePreviewRequest,
    EventTimelinePreviewResponse,
    TimelineTextRecallRequest,
    TimelineTextRecallResponse,
)
from ..services.cohort_compiler import CohortValidationError
from ..services.event_timeline import build_event_timeline_preview, recall_timeline_text_candidates

router = APIRouter(prefix="/api", tags=["event-timelines"])


@router.post(
    "/event-timelines/preview",
    response_model=EventTimelinePreviewResponse,
)
async def preview_event_timeline(
    payload: EventTimelinePreviewRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Match one baseline table to one event table. Performs no database or file writes."""
    try:
        return build_event_timeline_preview(db, payload, query_project_id=project_id)
    except CohortValidationError as exc:
        return exc.to_json_response()


@router.post(
    "/event-timelines/text-candidates",
    response_model=TimelineTextRecallResponse,
)
async def text_candidates(
    payload: TimelineTextRecallRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Local SYN-only recall. Confirmation exists only in the browser's current view."""
    try:
        return recall_timeline_text_candidates(db, payload, query_project_id=project_id)
    except CohortValidationError as exc:
        return exc.to_json_response()
