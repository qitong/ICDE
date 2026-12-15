"""Chat API endpoints with SSE streaming, session recovery, and closed-set local audit export."""

import inspect
import json
import logging
import re
import time
import traceback
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.harness.approval_store import (
    ApprovalProjectScopeRequiredError,
    CrossProjectApprovalAccessError,
)
from app.harness.events import (
    ApprovalCheckpoint,
    HarnessEvent,
    classify_and_sanitize_chat_error,
    normalize_error_code,
    sanitize_diagnostic_message,
)
from app.harness.protocol import ApprovalDecisionRequest, HarnessTurnRequest, ICDEHarnessAdapter
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile
from app.models.reference import ReferenceDocument
from app.models.script import Script
from app.routers.harness import get_harness_adapter
from app.schemas.chat import (
    ChatMessageResponse,
    ChatRequest,
    ChatResponse,
    ConversationResponse,
    ConversationWithMessages,
    MentionRef,
    SessionAuditResponse,
)
from app.services.chat_audit_service import ChatAuditService
from app.services.llm_service import LLMService
from app.services.reference_service import (
    ReferenceNotFoundInProjectError,
    resolve_chat_reference_documents,
)
from app.services.secret_scrubber import (
    MAX_PAYLOAD_BYTES,
    SecretScrubber,
    StreamingSecretScrubber,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])


def get_llm_service(db: Session = Depends(get_db)) -> LLMService:
    """Dependency to get LLM service instance."""
    return LLMService(db)


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="PROJECT_SCOPE_REQUIRED: Explicit project_id is required for project-scoped chat operations",
        )
    return normalized


def _get_scoped_conversation_or_404(
    db: Session,
    conversation_id: str,
    required_project_id: str,
) -> Conversation:
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CONVERSATION_PROJECT_MISMATCH: Conversation does not belong to requested project_id",
        )
    return conv


def _find_preceding_user_message_id(
    db: Session,
    conversation_id: str,
    assistant_message_id: Optional[str],
) -> Optional[str]:
    rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.conversation_id == conversation_id)
        .order_by(ChatMessage.created_at.asc())
        .all()
    )
    last_user_id: Optional[str] = None
    for row in rows:
        if row.role == "user":
            last_user_id = row.id
        elif assistant_message_id and row.id == assistant_message_id:
            return last_user_id
    return last_user_id


def validate_chat_project_scope(
    db: Session,
    *,
    conversation_id: Optional[str],
    project_id: Optional[str],
    mentions: Optional[List[MentionRef]] = None,
    message: Optional[str] = None,
) -> str:
    """
    Fail closed BEFORE streaming or persisting any chat message if:
    0. `project_id` is omitted or blank (`HTTP 422 PROJECT_SCOPE_REQUIRED`),
    1. `conversation_id` belongs to a different `project_id` (or does not exist under `project_id`), OR
    2. Any explicitly `@`-mentioned dataset, file, script, or `@references/<filename>` belongs to a different
       `project_id` or does not exist in `project_id` (`HTTP 404` for cross-project/missing `@references`).
    """
    required_project_id = _require_project_scope(project_id)

    if conversation_id:
        conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
        if conv is None:
            raise HTTPException(
                status_code=404,
                detail="CONVERSATION_PROJECT_MISMATCH: Conversation not found in active project",
            )
        if conv.project_id != required_project_id:
            raise HTTPException(
                status_code=422,
                detail=(
                    "CONVERSATION_PROJECT_MISMATCH: Conversation project_id does not match "
                    "requested project_id"
                ),
            )

    if message and "@references/" in message.lower():
        try:
            resolve_chat_reference_documents(
                db,
                project_id=required_project_id,
                message=message,
                mentions=None,
            )
        except ReferenceNotFoundInProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not mentions:
        return required_project_id

    for mention in mentions:
        if mention.type == "dataset":
            ds = db.query(Dataset).filter(Dataset.id == mention.id).first()
            if not ds or ds.project_id != required_project_id:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "CONVERSATION_PROJECT_MISMATCH: Referenced dataset does not belong to "
                        "requested project_id"
                    ),
                )
        elif mention.type == "file":
            if ":" in mention.id:
                ds_id, file_id = mention.id.split(":", 1)
                ds = db.query(Dataset).filter(Dataset.id == ds_id).first()
                ds_file = (
                    db.query(DatasetFile)
                    .filter(DatasetFile.id == file_id, DatasetFile.dataset_id == ds_id)
                    .first()
                )
                if not ds or not ds_file or ds.project_id != required_project_id:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "CONVERSATION_PROJECT_MISMATCH: Referenced file does not belong to "
                            "requested project_id"
                        ),
                    )
            else:
                ds_file = db.query(DatasetFile).filter(DatasetFile.id == mention.id).first()
                ds = ds_file.dataset if ds_file else None
                if not ds or ds.project_id != required_project_id:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            "CONVERSATION_PROJECT_MISMATCH: Referenced file does not belong to "
                            "requested project_id"
                        ),
                    )
        elif mention.type == "script":
            script = db.query(Script).filter(Script.id == mention.id).first()
            if not script or script.project_id != required_project_id:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "CONVERSATION_PROJECT_MISMATCH: Referenced script does not belong to "
                        "requested project_id"
                    ),
                )
        elif mention.type == "reference":
            try:
                resolve_chat_reference_documents(
                    db,
                    project_id=required_project_id,
                    message="",
                    mentions=[mention],
                )
            except ReferenceNotFoundInProjectError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc

    return required_project_id


# ============== Chat Endpoints ==============

@router.post("/message", response_model=ChatResponse)
async def send_message(
    request: ChatRequest,
    db: Session = Depends(get_db),
    llm_service: LLMService = Depends(get_llm_service),
):
    """Send a message and get a non-streaming response."""
    required_project_id = validate_chat_project_scope(
        db,
        conversation_id=request.conversation_id,
        project_id=request.project_id,
        mentions=request.mentions,
        message=request.message,
    )

    turn_started_perf = time.perf_counter()
    try:
        response, conversation_id, message_id = await llm_service.chat(
            message=request.message,
            conversation_id=request.conversation_id,
            project_id=required_project_id,
            mentions=request.mentions,
            provider_name=request.provider,
        )
        elapsed_ms = max(0, int((time.perf_counter() - turn_started_perf) * 1000))
        audit_service = ChatAuditService(db)
        user_msg_id = _find_preceding_user_message_id(db, conversation_id, message_id)
        turn_audit = audit_service.start_turn(
            project_id=required_project_id,
            conversation_id=conversation_id,
            user_message_id=user_msg_id,
            assistant_message_id=message_id,
            model_name=response.model or request.provider,
            execution_mode="direct_llm",
            mentions=request.mentions,
        )

        if response.error:
            err_code, _ = classify_and_sanitize_chat_error(response.error)
            audit_service.record_error_event(
                turn_audit,
                error_code=err_code,
                raw_error_text=response.error,
                tool_name="llm_provider_error",
            )
            audit_service.finalize_turn(
                turn_audit,
                model_name=response.model or request.provider,
                execution_mode="direct_llm",
                provider_usage=response.usage,
                prompt_text_for_estimate=request.message,
                completion_text_for_estimate=response.content,
                turn_latency_ms=elapsed_ms,
                error_code=err_code,
                raw_error_summary=response.error,
            )
            raise HTTPException(
                status_code=500,
                detail=sanitize_diagnostic_message(response.error),
            )

        audit_service.finalize_turn(
            turn_audit,
            model_name=response.model or request.provider,
            execution_mode="direct_llm",
            provider_usage=response.usage,
            prompt_text_for_estimate=request.message,
            completion_text_for_estimate=response.content,
            turn_latency_ms=elapsed_ms,
        )

        return ChatResponse(
            message=SecretScrubber.scrub_string(response.content),
            conversation_id=conversation_id,
            message_id=message_id,
            provider=response.provider,
            model=response.model,
            usage=response.usage,
        )

    except ReferenceNotFoundInProjectError as e:
        raise HTTPException(
            status_code=404,
            detail=sanitize_diagnostic_message(str(e)),
        )
    except PermissionError as e:
        raise HTTPException(
            status_code=422,
            detail=sanitize_diagnostic_message(str(e)),
        )
    except ValueError as e:
        raise HTTPException(
            status_code=400,
            detail=sanitize_diagnostic_message(str(e)),
        )
    except HTTPException:
        raise
    except Exception as e:
        safe_err = sanitize_diagnostic_message(str(e))
        logger.error("Chat error: %s", safe_err)
        raise HTTPException(status_code=500, detail=safe_err)


def classify_chat_stream_error(
    exc: Exception,
    *,
    default_code: str = "LLM_STREAM_ERROR",
) -> Tuple[str, str]:
    """Map an exception into a structured error code and credential-redacted message."""
    return classify_and_sanitize_chat_error(exc, default_code=default_code)


@router.post("/stream")
async def stream_message(
    request: ChatRequest,
    db: Session = Depends(get_db),
    llm_service: LLMService = Depends(get_llm_service),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
):
    """
    Send a message and get a streaming SSE response.
    Validates `project_id` ownership of `conversation_id` and `mentions` BEFORE streaming.
    When `request.mode == "harness"`, always emits an `execution_mode` leading frame
    (`opencode_harness` or `direct_llm_fallback` with sanitized `degraded_reason`).
    """
    required_project_id = validate_chat_project_scope(
        db,
        conversation_id=request.conversation_id,
        project_id=request.project_id,
        mentions=request.mentions,
        message=request.message,
    )

    leading_mode_event: Optional[HarnessEvent] = None

    if request.mode == "harness":
        sig = inspect.signature(adapter.health_status)
        if "project_id" in sig.parameters:
            status = await adapter.health_status(db, project_id=required_project_id)
        else:
            status = await adapter.health_status(db)

        if status.available:
            turn_req = HarnessTurnRequest(
                message=request.message,
                mentions=request.mentions,
                conversation_id=request.conversation_id,
                provider=request.provider,
                project_id=required_project_id,
            )

            async def generate_harness():
                yield HarnessEvent.execution_mode_event(
                    "opencode_harness",
                    degraded_reason=None,
                ).to_sse()
                try:
                    async for event in adapter.stream_turn(turn_req, db):
                        if event.type == "error":
                            safe_err = sanitize_diagnostic_message(
                                event.error,
                                fallback="OpenCode harness execution error.",
                            )
                            safe_code = normalize_error_code(
                                event.code,
                                default="OPENCODE_SESSION_ERROR",
                            )
                            yield HarnessEvent.error_event(
                                safe_err,
                                code=safe_code,
                                conversation_id=event.conversation_id,
                                message_id=event.message_id,
                            ).to_sse()
                        else:
                            yield event.to_sse()
                except Exception as exc:
                    scrubbed_exc = sanitize_diagnostic_message(
                        str(exc),
                        fallback="OpenCode harness streaming failed.",
                    )
                    logger.error("Harness streaming error: %s", scrubbed_exc)
                    _, safe_summary = classify_chat_stream_error(
                        exc,
                        default_code="HARNESS_STREAM_ERROR",
                    )
                    yield HarnessEvent.error_event(
                        safe_summary,
                        code="HARNESS_STREAM_ERROR",
                    ).to_sse()

            return StreamingResponse(
                generate_harness(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

        fallback_reason = sanitize_diagnostic_message(
            status.diagnostic,
            fallback=(
                "OpenCode tool harness is unavailable; falling back to direct plain-text "
                "LLM mode without deterministic MCP tools."
            ),
        )
        leading_mode_event = HarnessEvent.execution_mode_event(
            "direct_llm_fallback",
            degraded_reason=fallback_reason,
        )

    async def generate():
        active_exec_mode = (
            leading_mode_event.execution_mode if leading_mode_event is not None else None
        )
        active_degraded_reason = (
            leading_mode_event.degraded_reason if leading_mode_event is not None else None
        )
        if leading_mode_event is not None:
            yield leading_mode_event.to_sse()

        turn_started_perf = time.perf_counter()
        captured_conv_id: Optional[str] = request.conversation_id
        captured_msg_id: Optional[str] = None
        direct_stream_scrubber = StreamingSecretScrubber()

        def _record_direct_stream_audit(
            *,
            err_code: Optional[str] = None,
            raw_err_text: Optional[str] = None,
        ) -> None:
            nonlocal captured_conv_id, captured_msg_id
            elapsed_ms = max(0, int((time.perf_counter() - turn_started_perf) * 1000))
            target_conv_id = captured_conv_id
            if not target_conv_id:
                latest_conv = (
                    db.query(Conversation)
                    .filter(Conversation.project_id == required_project_id)
                    .order_by(Conversation.created_at.desc())
                    .first()
                )
                if latest_conv is not None:
                    target_conv_id = latest_conv.id
            if not target_conv_id:
                return

            assistant_row: Optional[ChatMessage] = None
            if captured_msg_id:
                assistant_row = (
                    db.query(ChatMessage)
                    .filter(ChatMessage.id == captured_msg_id)
                    .first()
                )
            if assistant_row is None:
                assistant_row = (
                    db.query(ChatMessage)
                    .filter(
                        ChatMessage.conversation_id == target_conv_id,
                        ChatMessage.role == "assistant",
                    )
                    .order_by(ChatMessage.created_at.desc())
                    .first()
                )

            full_scrubbed_completion = direct_stream_scrubber.full_scrubbed_text(
                max_bytes=MAX_PAYLOAD_BYTES,
            )
            if assistant_row is not None and assistant_row.content != full_scrubbed_completion:
                assistant_row.content = full_scrubbed_completion
                db.commit()

            resolved_msg_id = assistant_row.id if assistant_row is not None else captured_msg_id
            resolved_model = (
                (assistant_row.model if assistant_row and assistant_row.model else None)
                or request.provider
                or "unknown"
            )
            user_msg_id = _find_preceding_user_message_id(db, target_conv_id, resolved_msg_id)
            audit_service = ChatAuditService(db)
            turn_audit = audit_service.start_turn(
                project_id=required_project_id,
                conversation_id=target_conv_id,
                user_message_id=user_msg_id,
                assistant_message_id=resolved_msg_id,
                model_name=resolved_model,
                execution_mode=active_exec_mode or "direct_llm",
                mentions=request.mentions,
            )
            if err_code and raw_err_text:
                audit_service.record_error_event(
                    turn_audit,
                    error_code=err_code,
                    raw_error_text=raw_err_text,
                    tool_name="llm_stream_error",
                )
            finalized_direct_audit = audit_service.finalize_turn(
                turn_audit,
                model_name=resolved_model,
                execution_mode=active_exec_mode or "direct_llm",
                provider_usage=None,
                prompt_text_for_estimate=request.message,
                completion_text_for_estimate=full_scrubbed_completion,
                turn_latency_ms=elapsed_ms,
                error_code=err_code,
                raw_error_summary=raw_err_text,
            )
            if assistant_row is not None and assistant_row.tokens_used is None:
                assistant_row.tokens_used = finalized_direct_audit.total_tokens
                db.commit()

        try:
            async for chunk, conversation_id, message_id in llm_service.stream_chat(
                message=request.message,
                conversation_id=request.conversation_id,
                project_id=required_project_id,
                mentions=request.mentions,
                provider_name=request.provider,
                execution_mode=active_exec_mode,
                degraded_reason=active_degraded_reason,
            ):
                captured_conv_id = conversation_id
                captured_msg_id = message_id
                ready_prefix = direct_stream_scrubber.feed(chunk)
                if ready_prefix:
                    data = {
                        "type": "content",
                        "content": ready_prefix,
                        "conversation_id": conversation_id,
                        "message_id": message_id,
                    }
                    yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"

            flushed_tail = direct_stream_scrubber.flush()
            if flushed_tail:
                tail_data = {
                    "type": "content",
                    "content": flushed_tail,
                    "conversation_id": captured_conv_id,
                    "message_id": captured_msg_id,
                }
                yield f"data: {json.dumps(tail_data, ensure_ascii=False)}\n\n"

            _record_direct_stream_audit()
            yield f"data: {json.dumps({'type': 'done'}, ensure_ascii=False)}\n\n"

        except ValueError as e:
            flushed_on_err = direct_stream_scrubber.flush()
            if flushed_on_err:
                tail_data = {
                    "type": "content",
                    "content": flushed_on_err,
                    "conversation_id": captured_conv_id,
                    "message_id": captured_msg_id,
                }
                yield f"data: {json.dumps(tail_data, ensure_ascii=False)}\n\n"
            raw_tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            code, safe_msg = classify_chat_stream_error(e)
            safe_code = normalize_error_code(code, default="CONFIGURATION_ERROR")
            _record_direct_stream_audit(err_code=safe_code, raw_err_text=raw_tb)
            error_data = {"type": "error", "code": safe_code, "error": safe_msg}
            yield f"data: {json.dumps(error_data, ensure_ascii=False)}\n\n"
        except Exception as e:
            flushed_on_err = direct_stream_scrubber.flush()
            if flushed_on_err:
                tail_data = {
                    "type": "content",
                    "content": flushed_on_err,
                    "conversation_id": captured_conv_id,
                    "message_id": captured_msg_id,
                }
                yield f"data: {json.dumps(tail_data, ensure_ascii=False)}\n\n"
            raw_tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
            code, safe_msg = classify_chat_stream_error(e)
            safe_code = normalize_error_code(code, default="LLM_STREAM_ERROR")
            logger.error("Streaming error (%s): %s", safe_code, safe_msg)
            _record_direct_stream_audit(err_code=safe_code, raw_err_text=raw_tb)
            error_data = {"type": "error", "code": safe_code, "error": safe_msg}
            yield f"data: {json.dumps(error_data, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============== Conversation & F14 Audit Endpoints ==============

@router.get("/conversations", response_model=List[ConversationResponse])
async def list_conversations(
    project_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=100),
    llm_service: LLMService = Depends(get_llm_service),
):
    """List recent conversations scoped strictly to mandatory `project_id`."""
    required_project_id = _require_project_scope(project_id)
    conversations = llm_service.list_conversations(project_id=required_project_id, limit=limit)

    return [
        ConversationResponse(
            id=conv.id,
            title=SecretScrubber.scrub_string(conv.title) if conv.title else None,
            project_id=conv.project_id,
            created_at=conv.created_at,
            updated_at=conv.updated_at,
            message_count=len(conv.messages),
        )
        for conv in conversations
    ]


@router.get("/conversations/{conversation_id}", response_model=ConversationWithMessages)
async def get_conversation(
    conversation_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    llm_service: LLMService = Depends(get_llm_service),
):
    """
    Get a conversation with all its messages and persisted ordered `tool_events`,
    `approvals`, and per-turn `turn_audit` summaries, requiring explicit `project_id`
    and failing closed (`404`) on mismatch.
    """
    required_project_id = _require_project_scope(project_id)
    conversation = _get_scoped_conversation_or_404(db, conversation_id, required_project_id)
    messages = llm_service.get_conversation_messages(conversation_id)

    audit_service = ChatAuditService(db)
    (
        tools_by_msg,
        approvals_by_msg,
        audit_by_msg,
        all_tools,
        all_approvals,
    ) = audit_service.build_conversation_recovery_maps(
        conversation.id,
        project_id=required_project_id,
    )

    return ConversationWithMessages(
        id=conversation.id,
        title=SecretScrubber.scrub_string(conversation.title) if conversation.title else None,
        project_id=conversation.project_id,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=len(messages),
        messages=[
            ChatMessageResponse.from_orm(
                msg,
                tool_events=tools_by_msg.get(msg.id, []),
                approvals=approvals_by_msg.get(msg.id, []),
                turn_audit=audit_by_msg.get(msg.id),
            )
            for msg in messages
        ],
        tool_events=all_tools,
        approvals=all_approvals,
    )


@router.get("/conversations/{conversation_id}/audit", response_model=SessionAuditResponse)
async def get_conversation_audit(
    conversation_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> SessionAuditResponse:
    """
    Return closed-set (`extra='forbid'`) local session observability summary and
    per-turn token/latency/event trajectory scoped strictly to `project_id`.
    """
    required_project_id = _require_project_scope(project_id)
    conversation = _get_scoped_conversation_or_404(db, conversation_id, required_project_id)
    audit_resp = ChatAuditService(db).build_session_audit(
        conversation,
        project_id=required_project_id,
    )
    # Second-line SecretScrubber + strict closed-set schema validation prior to emission
    scrubbed_dict = SecretScrubber.scrub_data(audit_resp.model_dump(mode="json"))
    return SessionAuditResponse.model_validate(scrubbed_dict)


@router.get("/conversations/{conversation_id}/audit/export")
async def export_conversation_audit(
    conversation_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
) -> Response:
    """
    Download closed-set (`extra='forbid'`), dual-layer scrubbed JSON session audit file
    with `Content-Disposition: attachment; filename="session-audit-<conversation_id>.json"`.
    """
    required_project_id = _require_project_scope(project_id)
    conversation = _get_scoped_conversation_or_404(db, conversation_id, required_project_id)
    export_payload = ChatAuditService(db).build_session_audit_export(
        conversation,
        project_id=required_project_id,
    )
    safe_file_id = re.sub(r"[^A-Za-z0-9._-]", "_", conversation.id) or "session"
    serialized = json.dumps(
        export_payload.model_dump(mode="json"),
        indent=2,
        ensure_ascii=False,
    ).encode("utf-8")

    return Response(
        content=serialized,
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="session-audit-{safe_file_id}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/approvals/{approval_id}", response_model=ApprovalCheckpoint)
async def resolve_chat_approval(
    approval_id: str,
    decision: ApprovalDecisionRequest,
    project_id: Optional[str] = Query(None),
    x_icde_project_id: Optional[str] = Header(None, alias="X-ICDE-Project-ID"),
    db: Session = Depends(get_db),
    adapter: ICDEHarnessAdapter = Depends(get_harness_adapter),
) -> ApprovalCheckpoint:
    """Chat-prefixed alias delegating PI approval resolution to `ICDEHarnessAdapter.resolve_approval`."""
    from app.routers.harness import _resolve_approval_route_project_scope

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


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    llm_service: LLMService = Depends(get_llm_service),
):
    """Delete a conversation and all cascaded audit/event records, failing closed on project mismatch."""
    required_project_id = _require_project_scope(project_id)
    _get_scoped_conversation_or_404(db, conversation_id, required_project_id)

    ChatAuditService(db).delete_conversation_audit(
        conversation_id,
        project_id=required_project_id,
    )
    if not llm_service.delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"message": "Conversation deleted"}


# ============== Mentionable Items Endpoints ==============

@router.get("/mentionables")
async def get_mentionable_items(
    project_id: Optional[str] = Query(None),
    query: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Get items that can be mentioned with `@` in chat.
    Requires explicit `project_id` and strictly returns datasets, files, and scripts where
    `project_id == <passed>` (ZERO items from other projects or `NULL`).
    """
    required_project_id = _require_project_scope(project_id)
    result = {
        "datasets": [],
        "files": [],
        "scripts": [],
        "references": [],
    }

    dataset_query = db.query(Dataset).filter(Dataset.project_id == required_project_id)
    if query:
        dataset_query = dataset_query.filter(Dataset.name.ilike(f"%{query}%"))

    datasets = dataset_query.limit(20).all()

    for ds in datasets:
        path = f"@{ds.name}"
        if ds.study_name:
            path = f"@{ds.study_name}/{ds.name}"

        result["datasets"].append({
            "type": "dataset",
            "id": ds.id,
            "name": ds.name,
            "path": path,
            "study_name": ds.study_name,
            "version_name": ds.version_name,
            "row_count": ds.row_count,
            "column_count": ds.column_count,
        })

        for file in ds.files:
            display_file_name = file.original_name or file.file_name
            file_path = f"{path}/{display_file_name}"
            result["files"].append({
                "type": "file",
                "id": f"{ds.id}:{file.id}",
                "name": display_file_name,
                "path": file_path,
                "dataset_id": ds.id,
                "dataset_name": ds.name,
                "row_count": file.row_count,
                "column_count": file.column_count,
                "file_type": file.file_type,
            })

    script_query = db.query(Script).filter(Script.project_id == required_project_id)
    if query:
        script_query = script_query.filter(
            (Script.name.ilike(f"%{query}%")) |
            (Script.display_name.ilike(f"%{query}%"))
        )

    scripts = script_query.limit(20).all()

    for script in scripts:
        result["scripts"].append({
            "type": "script",
            "id": script.id,
            "name": script.name,
            "path": f"@scripts/{script.name}",
            "display_name": script.display_name,
            "description": script.description,
            "language": script.language,
        })

    ref_query = db.query(ReferenceDocument).filter(
        ReferenceDocument.project_id == required_project_id
    )
    if query:
        cleaned_ref_q = query.strip()
        if cleaned_ref_q.lower().startswith("references/"):
            cleaned_ref_q = cleaned_ref_q[len("references/") :]
        if cleaned_ref_q and cleaned_ref_q.lower() != "references":
            ref_query = ref_query.filter(
                (ReferenceDocument.filename.ilike(f"%{cleaned_ref_q}%"))
                | (ReferenceDocument.title.ilike(f"%{cleaned_ref_q}%"))
            )

    references = ref_query.order_by(ReferenceDocument.created_at.desc()).limit(30).all()
    for ref_doc in references:
        result["references"].append({
            "type": "reference",
            "id": ref_doc.id,
            "name": ref_doc.filename,
            "title": ref_doc.title,
            "path": f"@references/{ref_doc.filename}",
            "file_type": ref_doc.file_type,
            "page_count": ref_doc.page_count,
            "section_count": ref_doc.section_count,
            "has_text_layer": bool(ref_doc.has_text_layer),
            "parse_status": ref_doc.parse_status,
        })

    return result
