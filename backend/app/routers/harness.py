"""FastAPI endpoints for the ICDE Agent Harness (`/api/harness/*`)."""

from __future__ import annotations

import inspect
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.harness.approval_store import (
    ApprovalProjectScopeRequiredError,
    ApprovalStore,
    CrossProjectApprovalAccessError,
)
from app.harness.events import (
    ApprovalCheckpoint,
    HarnessEvent,
    sanitize_diagnostic_message,
)
from app.harness.opencode_adapter import OpenCodeHarnessAdapter
from app.harness.protocol import (
    ApprovalDecisionRequest,
    HarnessStatus,
    HarnessTurnRequest,
    HarnessTurnResult,
    ICDEHarnessAdapter,
)
from app.mcp.icde_mcp_server import ICDEMCPServer
from app.models.project import Project

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/harness", tags=["harness"])

_default_adapter = OpenCodeHarnessAdapter()


def get_harness_adapter() -> ICDEHarnessAdapter:
    """Dependency returning the active `ICDEHarnessAdapter` singleton."""
    return _default_adapter


@router.get("/status", response_model=HarnessStatus)
async def get_harness_status(
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
) -> HarnessStatus:
    """Return active harness status, OpenCode server/binary health, MCP tools, and RAW guard state."""
    scoped_pid = (project_id or "").strip() or None
    if scoped_pid is not None:
        exists = db.query(Project.id).filter(Project.id == scoped_pid).first()
        if exists is None:
            raise HTTPException(
                status_code=404,
                detail=f"Project not found: {scoped_pid}",
            )
    sig = inspect.signature(adapter.health_status)
    if "project_id" in sig.parameters:
        return await adapter.health_status(db, project_id=scoped_pid)
    return await adapter.health_status(db)


@router.post("/stream")
async def stream_harness_turn(
    request: HarnessTurnRequest,
    db: Session = Depends(get_db),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
) -> StreamingResponse:
    """Stream standardized `HarnessEvent` SSE chunks for an agent turn."""
    from app.routers.chat import validate_chat_project_scope

    validate_chat_project_scope(
        db,
        conversation_id=request.conversation_id,
        project_id=request.project_id,
        mentions=request.mentions,
        message=request.message,
    )

    async def generate():
        try:
            async for event in adapter.stream_turn(request, db):
                yield event.to_sse()
        except Exception as exc:
            safe_exc = sanitize_diagnostic_message(
                str(exc),
                fallback="Unhandled harness stream error.",
            )
            logger.error("Unhandled harness stream error: %s", safe_exc)
            yield HarnessEvent.error_event(safe_exc, code="STREAM_EXCEPTION").to_sse()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/turn", response_model=HarnessTurnResult)
async def run_harness_turn(
    request: HarnessTurnRequest,
    db: Session = Depends(get_db),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
) -> HarnessTurnResult:
    """Run an agent turn synchronously and return all collected `HarnessEvent` items."""
    from app.routers.chat import validate_chat_project_scope

    validate_chat_project_scope(
        db,
        conversation_id=request.conversation_id,
        project_id=request.project_id,
        mentions=request.mentions,
        message=request.message,
    )
    return await adapter.run_turn(request, db)


def _resolve_approval_route_project_scope(
    *,
    query_project_id: Optional[str] = None,
    header_project_id: Optional[str] = None,
    body_project_id: Optional[str] = None,
) -> str:
    candidates = [
        (src, val.strip())
        for src, val in (
            ("query", query_project_id),
            ("header", header_project_id),
            ("body", body_project_id),
        )
        if val is not None and val.strip()
    ]
    if not candidates:
        raise HTTPException(
            status_code=422,
            detail=(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id (query, X-ICDE-Project-ID header, "
                "or request body) is required for /api/harness/approvals/*"
            ),
        )
    unique_values = {val for _, val in candidates}
    if len(unique_values) > 1:
        raise HTTPException(
            status_code=422,
            detail=(
                "CROSS_PROJECT_APPROVAL_ACCESS_DENIED (CONVERSATION_PROJECT_MISMATCH): "
                "Conflicting project_id values across query, header, and body"
            ),
        )
    return candidates[0][1]


@router.get("/approvals/{approval_id}", response_model=ApprovalCheckpoint)
async def get_approval_checkpoint(
    approval_id: str,
    project_id: Optional[str] = Query(None),
    x_icde_project_id: Optional[str] = Header(None, alias="X-ICDE-Project-ID"),
    db: Session = Depends(get_db),
) -> ApprovalCheckpoint:
    """Retrieve a tracked clinical approval checkpoint by ID within mandatory `project_id` scope."""
    required_pid = _resolve_approval_route_project_scope(
        query_project_id=project_id,
        header_project_id=x_icde_project_id,
    )
    store = ApprovalStore(db)
    try:
        checkpoint = store.get(approval_id, project_id=required_pid)
    except ApprovalProjectScopeRequiredError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except CrossProjectApprovalAccessError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not checkpoint:
        raise HTTPException(status_code=404, detail=f"Approval checkpoint not found: {approval_id}")
    return checkpoint


@router.post("/approvals/{approval_id}", response_model=ApprovalCheckpoint)
async def resolve_approval_checkpoint(
    approval_id: str,
    decision: ApprovalDecisionRequest,
    project_id: Optional[str] = Query(None),
    x_icde_project_id: Optional[str] = Header(None, alias="X-ICDE-Project-ID"),
    db: Session = Depends(get_db),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
) -> ApprovalCheckpoint:
    """Approve, reject, or select an option on a pending checkpoint within mandatory `project_id` scope."""
    required_pid = _resolve_approval_route_project_scope(
        query_project_id=project_id,
        header_project_id=x_icde_project_id,
        body_project_id=decision.project_id,
    )
    try:
        return await adapter.resolve_approval(
            approval_id,
            decision,
            db,
            project_id=required_pid,
        )
    except ApprovalProjectScopeRequiredError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except CrossProjectApprovalAccessError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/mcp")
async def handle_mcp_jsonrpc(
    payload: Dict[str, Any] = Body(...),
    project_id: Optional[str] = Query(None),
    x_icde_project_id: Optional[str] = Header(None, alias="X-ICDE-Project-ID"),
    db: Session = Depends(get_db),
) -> Optional[Dict[str, Any]]:
    """Expose `icde-mcp` over HTTP JSON-RPC 2.0, requiring explicit `project_id` scope."""
    q_norm = (project_id or "").strip() or None
    h_norm = (x_icde_project_id or "").strip() or None
    if q_norm is not None and h_norm is not None and q_norm != h_norm:
        raise HTTPException(
            status_code=422,
            detail=(
                "CROSS_PROJECT_TOOL_ACCESS_DENIED: Conflicting project_id query parameter "
                "and X-ICDE-Project-ID header"
            ),
        )
    bound_project_id = q_norm if q_norm is not None else h_norm
    if bound_project_id is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id query parameter or "
                "X-ICDE-Project-ID header is required for /api/harness/mcp"
            ),
        )
    mcp_server = ICDEMCPServer.from_session(db, project_id=bound_project_id)
    result = mcp_server.handle_rpc(payload)
    if result is None:
        return Response(status_code=204)  # type: ignore[return-value]
    return result
