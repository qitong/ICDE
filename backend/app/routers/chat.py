"""Chat API endpoints with SSE streaming support and `project_id` workspace isolation."""

import json
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.harness.protocol import HarnessTurnRequest, ICDEHarnessAdapter
from app.models.chat import Conversation
from app.models.dataset import Dataset, DatasetFile
from app.models.script import Script
from app.routers.harness import get_harness_adapter
from app.schemas.chat import (
    ChatMessageResponse,
    ChatRequest,
    ChatResponse,
    ConversationResponse,
    ConversationWithMessages,
    MentionRef,
)
from app.services.llm_service import LLMService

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


def validate_chat_project_scope(
    db: Session,
    *,
    conversation_id: Optional[str],
    project_id: Optional[str],
    mentions: Optional[List[MentionRef]] = None,
) -> str:
    """
    Fail closed BEFORE streaming or persisting any chat message if:
    0. `project_id` is omitted or blank (`HTTP 422 PROJECT_SCOPE_REQUIRED`),
    1. `conversation_id` belongs to a different `project_id` (or does not exist under `project_id`), OR
    2. Any explicitly `@`-mentioned dataset, file, or script belongs to a different `project_id`.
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
    )

    try:
        response, conversation_id, message_id = await llm_service.chat(
            message=request.message,
            conversation_id=request.conversation_id,
            project_id=required_project_id,
            mentions=request.mentions,
            provider_name=request.provider,
        )

        if response.error:
            raise HTTPException(status_code=500, detail=response.error)

        return ChatResponse(
            message=response.content,
            conversation_id=conversation_id,
            message_id=message_id,
            provider=response.provider,
            model=response.model,
            usage=response.usage,
        )

    except PermissionError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Chat error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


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
    """
    required_project_id = validate_chat_project_scope(
        db,
        conversation_id=request.conversation_id,
        project_id=request.project_id,
        mentions=request.mentions,
    )

    if request.mode == "harness":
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
                async for event in adapter.stream_turn(turn_req, db):
                    yield event.to_sse()

            return StreamingResponse(
                generate_harness(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    async def generate():
        try:
            async for chunk, conversation_id, message_id in llm_service.stream_chat(
                message=request.message,
                conversation_id=request.conversation_id,
                project_id=required_project_id,
                mentions=request.mentions,
                provider_name=request.provider,
            ):
                data = {
                    "type": "content",
                    "content": chunk,
                    "conversation_id": conversation_id,
                    "message_id": message_id,
                }
                yield f"data: {json.dumps(data)}\n\n"

            yield f"data: {json.dumps({'type': 'done'})}\n\n"

        except ValueError as e:
            error_data = {"type": "error", "error": str(e)}
            yield f"data: {json.dumps(error_data)}\n\n"
        except Exception as e:
            logger.error(f"Streaming error: {e}")
            error_data = {"type": "error", "error": str(e)}
            yield f"data: {json.dumps(error_data)}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============== Conversation Endpoints ==============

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
            title=conv.title,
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
    llm_service: LLMService = Depends(get_llm_service),
):
    """Get a conversation with all its messages, requiring explicit `project_id` and failing closed on mismatch."""
    required_project_id = _require_project_scope(project_id)
    conversation = llm_service.get_conversation(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conversation.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CONVERSATION_PROJECT_MISMATCH: Conversation does not belong to requested project_id",
        )

    messages = llm_service.get_conversation_messages(conversation_id)

    return ConversationWithMessages(
        id=conversation.id,
        title=conversation.title,
        project_id=conversation.project_id,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=len(messages),
        messages=[ChatMessageResponse.from_orm(msg) for msg in messages],
    )


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    project_id: Optional[str] = Query(None),
    llm_service: LLMService = Depends(get_llm_service),
):
    """Delete a conversation, requiring explicit `project_id` and failing closed on mismatch with zero deletion."""
    required_project_id = _require_project_scope(project_id)
    conversation = llm_service.get_conversation(conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conversation.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CONVERSATION_PROJECT_MISMATCH: Conversation does not belong to requested project_id",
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

    return result
