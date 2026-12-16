"""Pydantic schemas for chat functionality, session recovery, and closed-set audit export."""

from datetime import datetime
from typing import Optional, List, Dict, Any, Literal
from pydantic import BaseModel, ConfigDict, Field

from app.harness.events import normalize_error_code, sanitize_diagnostic_message
from app.services.secret_scrubber import SecretScrubber


# ============== Mention/Reference Types ==============

class MentionRef(BaseModel):
    """Reference to a file, dataset, script, or protocol/SAP reference mentioned with @ in the chat."""
    type: Literal["dataset", "file", "script", "reference"]  # Type of reference
    id: str  # ID of the referenced item
    path: str  # Display path like "@ADSL/ADSL.xlsx" or "@references/SYNTH_SAP_v1.md"
    name: Optional[str] = None  # Human-readable name

    # Optional metadata that gets populated when building context
    metadata: Optional[Dict[str, Any]] = None


# ============== F14 Session Recovery & Closed-Set Audit Schemas ==============

class AuditArtifactRefs(BaseModel):
    """Closed-set references to workspace artifacts touched or created in a chat turn."""

    model_config = ConfigDict(extra="forbid")

    dataset_ids: List[str] = Field(default_factory=list)
    script_ids: List[str] = Field(default_factory=list)


class PersistedToolEventSummary(BaseModel):
    """Closed-set persisted tool execution summary restored on GET /api/chat/conversations/{id}."""

    model_config = ConfigDict(extra="forbid")

    sequence_no: int = Field(..., ge=1)
    call_id: str
    tool_name: str
    status: Literal["running", "completed", "failed"]
    summary: str
    arguments: Optional[Dict[str, Any]] = None
    output_summary: Optional[str] = None
    duration_ms: Optional[int] = Field(default=None, ge=0)
    artifact_id: Optional[str] = None
    artifact_type: Optional[Literal["dataset", "script"]] = None
    truncated: bool = False
    original_bytes: int = Field(default=0, ge=0)
    created_at: datetime
    resolved_at: Optional[datetime] = None


class PersistedApprovalSummary(BaseModel):
    """Closed-set persisted PI approval checkpoint summary restored on GET /api/chat/conversations/{id}."""

    model_config = ConfigDict(extra="forbid")

    sequence_no: int = Field(..., ge=1)
    approval_id: str
    action: str
    title: str
    summary: str
    options: List[str] = Field(default_factory=lambda: ["Approve", "Reject"])
    status: Literal["pending", "approved", "rejected"] = "pending"
    selected_option: Optional[str] = None
    comment: Optional[str] = None
    truncated: bool = False
    original_bytes: int = Field(default=0, ge=0)
    created_at: datetime
    resolved_at: Optional[datetime] = None


class ChatTurnAuditSummary(BaseModel):
    """Compact per-turn observability summary attached to an assistant message."""

    model_config = ConfigDict(extra="forbid")

    turn_audit_id: str
    turn_index: int = Field(..., ge=1)
    model_name: str
    execution_mode: str
    prompt_tokens: int = Field(..., ge=0)
    completion_tokens: int = Field(..., ge=0)
    total_tokens: int = Field(..., ge=0)
    token_source: Literal["provider", "estimated"]
    turn_latency_ms: int = Field(..., ge=0)
    status: Literal["completed", "error", "awaiting_approval"]
    artifacts: AuditArtifactRefs = Field(default_factory=AuditArtifactRefs)
    payload_truncated: bool = False


class ChatTurnEventRecord(BaseModel):
    """Closed-set structured turn event record for /audit and /audit/export."""

    model_config = ConfigDict(extra="forbid")

    id: str
    turn_audit_id: str
    assistant_message_id: Optional[str] = None
    sequence_no: int = Field(..., ge=1)
    event_type: Literal["tool_call", "approval", "error"]
    tool_call_id: Optional[str] = None
    approval_request_id: Optional[str] = None
    tool_name: str
    status: Literal["running", "completed", "failed", "pending", "approved", "rejected"]
    input_summary_json: Optional[str] = None
    output_summary_text: Optional[str] = None
    duration_ms: Optional[int] = Field(default=None, ge=0)
    artifact_id: Optional[str] = None
    artifact_type: Optional[Literal["dataset", "script"]] = None
    truncated: bool = False
    original_bytes: int = Field(default=0, ge=0)
    created_at: datetime
    resolved_at: Optional[datetime] = None


class ChatTurnAuditRecord(BaseModel):
    """Closed-set per-turn observability audit record with ordered events."""

    model_config = ConfigDict(extra="forbid")

    id: str
    project_id: str
    conversation_id: str
    user_message_id: Optional[str] = None
    assistant_message_id: Optional[str] = None
    turn_index: int = Field(..., ge=1)
    model_name: str
    execution_mode: str
    prompt_tokens: int = Field(..., ge=0)
    completion_tokens: int = Field(..., ge=0)
    total_tokens: int = Field(..., ge=0)
    token_source: Literal["provider", "estimated"]
    turn_latency_ms: int = Field(..., ge=0)
    status: Literal["completed", "error", "awaiting_approval"]
    artifacts: AuditArtifactRefs = Field(default_factory=AuditArtifactRefs)
    error_code: Optional[str] = None
    error_summary: Optional[str] = None
    payload_truncated: bool = False
    created_at: datetime
    completed_at: Optional[datetime] = None
    events: List[ChatTurnEventRecord] = Field(default_factory=list)


class SessionAuditAggregate(BaseModel):
    """Closed-set conversation-level aggregate observability metrics."""

    model_config = ConfigDict(extra="forbid")

    total_turns: int = Field(default=0, ge=0)
    total_prompt_tokens: int = Field(default=0, ge=0)
    total_completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    total_latency_ms: int = Field(default=0, ge=0)
    average_latency_ms: int = Field(default=0, ge=0)
    tool_call_count: int = Field(default=0, ge=0)
    approval_count: int = Field(default=0, ge=0)
    truncated_event_count: int = Field(default=0, ge=0)


class SessionAuditResponse(BaseModel):
    """Closed-set response schema for GET /api/chat/conversations/{id}/audit."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    project_id: str
    conversation_title: Optional[str] = None
    summary: SessionAuditAggregate
    turns: List[ChatTurnAuditRecord] = Field(default_factory=list)


class SessionAuditExportPayload(BaseModel):
    """Closed-set sanitized JSON file schema for GET /api/chat/conversations/{id}/audit/export."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["icde.session_audit.v1"] = "icde.session_audit.v1"
    exported_at: datetime
    redaction_policy: Literal["dual_layer_secret_scrubber_100kb_utf8"] = (
        "dual_layer_secret_scrubber_100kb_utf8"
    )
    max_payload_bytes: int = 102400
    conversation_id: str
    project_id: str
    conversation_title: Optional[str] = None
    summary: SessionAuditAggregate
    turns: List[ChatTurnAuditRecord] = Field(default_factory=list)


# ============== Chat Message Types ==============

class ChatMessageCreate(BaseModel):
    """Schema for creating a new chat message."""
    content: str = Field(..., min_length=1)
    mentions: List[MentionRef] = Field(default_factory=list)
    conversation_id: Optional[str] = None


class ChatMessageResponse(BaseModel):
    """Schema for chat message response."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    role: Literal["user", "assistant", "system"]
    content: str
    mentions: Optional[List[MentionRef]] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    tokens_used: Optional[int] = None
    status: str = "success"
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    execution_mode: Optional[Literal["opencode_harness", "direct_llm_fallback"]] = None
    degraded_reason: Optional[str] = None
    created_at: datetime
    tool_events: List[PersistedToolEventSummary] = Field(default_factory=list)
    approvals: List[PersistedApprovalSummary] = Field(default_factory=list)
    turn_audit: Optional[ChatTurnAuditSummary] = None

    @classmethod
    def from_orm(
        cls,
        obj,
        *,
        tool_events: Optional[List[PersistedToolEventSummary]] = None,
        approvals: Optional[List[PersistedApprovalSummary]] = None,
        turn_audit: Optional[ChatTurnAuditSummary] = None,
    ):
        """Convert ORM object to response, parsing JSON fields and defensively scrubbing diagnostics."""
        import json
        mentions = None
        if obj.mentions:
            try:
                mentions = json.loads(obj.mentions)
            except json.JSONDecodeError:
                mentions = None

        raw_exec_mode = getattr(obj, "execution_mode", None)
        exec_mode = (
            raw_exec_mode
            if raw_exec_mode in ("opencode_harness", "direct_llm_fallback")
            else None
        )
        raw_degraded = getattr(obj, "degraded_reason", None)
        safe_degraded = (
            SecretScrubber.scrub_text_with_limit(sanitize_diagnostic_message(raw_degraded)).text
            if raw_degraded and exec_mode == "direct_llm_fallback"
            else None
        )
        raw_err_code = getattr(obj, "error_code", None)
        safe_err_code = (
            normalize_error_code(raw_err_code, default="OPENCODE_SESSION_ERROR")
            if raw_err_code is not None
            else None
        )
        raw_err_msg = getattr(obj, "error_message", None)
        safe_err_msg = (
            SecretScrubber.scrub_text_with_limit(sanitize_diagnostic_message(raw_err_msg)).text
            if raw_err_msg
            else None
        )
        raw_content = obj.content or ""
        if obj.status == "error" and raw_content:
            safe_content = SecretScrubber.scrub_text_with_limit(
                sanitize_diagnostic_message(raw_content, fallback="")
            ).text
        else:
            safe_content = SecretScrubber.scrub_text_with_limit(raw_content).text

        return cls(
            id=obj.id,
            conversation_id=obj.conversation_id,
            role=obj.role,
            content=safe_content,
            mentions=mentions,
            provider=obj.provider,
            model=obj.model,
            tokens_used=obj.tokens_used,
            status=obj.status,
            error_code=safe_err_code,
            error_message=safe_err_msg,
            execution_mode=exec_mode,
            degraded_reason=safe_degraded,
            created_at=obj.created_at,
            tool_events=list(tool_events or []),
            approvals=list(approvals or []),
            turn_audit=turn_audit,
        )


# ============== Chat Request/Response Types ==============

class ChatRequest(BaseModel):
    """Schema for chat request to get AI response."""
    message: str = Field(..., min_length=1)
    mentions: List[MentionRef] = Field(default_factory=list)
    conversation_id: Optional[str] = None
    provider: str = "openai"  # kimi | gemini | claude | openai
    project_id: Optional[str] = None
    stream: bool = True  # Whether to use streaming response
    mode: Optional[Literal["chat", "harness"]] = None  # Optional harness execution mode


class ChatResponse(BaseModel):
    """Schema for non-streaming chat response."""
    message: str
    conversation_id: str
    message_id: str
    provider: str
    model: Optional[str] = None
    usage: Optional[Dict[str, int]] = None  # token usage stats


class StreamChunk(BaseModel):
    """Schema for streaming response chunks."""
    type: Literal[
        "execution_mode",
        "content",
        "text_delta",
        "tool_call",
        "approval_required",
        "workspace_event",
        "done",
        "error",
    ]
    execution_mode: Optional[Literal["opencode_harness", "direct_llm_fallback"]] = None
    degraded_reason: Optional[str] = None
    content: Optional[str] = None
    conversation_id: Optional[str] = None
    message_id: Optional[str] = None
    error: Optional[str] = None
    code: Optional[str] = None


# ============== Conversation Types ==============

class ConversationCreate(BaseModel):
    """Schema for creating a new conversation."""
    title: Optional[str] = None
    project_id: Optional[str] = None


class ConversationResponse(BaseModel):
    """Schema for conversation response."""
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: Optional[str] = None
    project_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ConversationWithMessages(ConversationResponse):
    """Conversation response including all messages and ordered session tool/approval trajectory."""
    messages: List[ChatMessageResponse] = Field(default_factory=list)
    tool_events: List[PersistedToolEventSummary] = Field(default_factory=list)
    approvals: List[PersistedApprovalSummary] = Field(default_factory=list)


# ============== LLM Settings Types ==============

class ProviderConfig(BaseModel):
    """Configuration for a single LLM provider."""
    provider: str  # "openai" | "claude" | "gemini" | "kimi"
    display_name: str
    api_key: Optional[str] = None  # Will be masked in responses
    api_key_set: bool = False  # Indicates if API key is configured
    api_base_url: Optional[str] = None
    model: str
    enabled: bool = True
    is_default: bool = False
    available_models: List[str] = Field(default_factory=list)  # Available models for this provider


class LLMSettingsResponse(BaseModel):
    """Response schema for LLM settings."""
    default_provider: Optional[str] = None
    providers: List[ProviderConfig]


class LLMSettingUpdate(BaseModel):
    """Schema for updating a single LLM provider setting."""
    api_key: Optional[str] = None  # New API key (or None to keep existing)
    api_base_url: Optional[str] = None
    model: Optional[str] = None
    enabled: Optional[bool] = None
    is_default: Optional[bool] = None


class LLMSettingsUpdate(BaseModel):
    """Schema for updating multiple LLM settings at once."""
    default_provider: Optional[str] = None
    providers: Dict[str, LLMSettingUpdate] = Field(default_factory=dict)


# ============== Context Building Types ==============

class FileContext(BaseModel):
    """Context information for a file reference."""
    type: str  # "dataset" | "file" | "script"
    id: str
    name: str
    path: str

    # Dataset-specific
    study_name: Optional[str] = None
    version_name: Optional[str] = None
    row_count: Optional[int] = None
    column_count: Optional[int] = None
    columns: Optional[List[Dict[str, Any]]] = None

    # Script-specific
    language: Optional[str] = None
    description: Optional[str] = None
    parameters_schema: Optional[Dict[str, Any]] = None

    # File-specific
    file_type: Optional[str] = None
    file_size: Optional[int] = None


class ChatContext(BaseModel):
    """Full context passed to LLM including project structure."""
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    available_datasets: List[Dict[str, Any]] = Field(default_factory=list)
    available_scripts: List[Dict[str, Any]] = Field(default_factory=list)
    available_references: List[Dict[str, Any]] = Field(default_factory=list)
    mentioned_files: List[FileContext] = Field(default_factory=list)
    cited_reference_clauses: List[Dict[str, Any]] = Field(default_factory=list)
    reference_warnings: List[str] = Field(default_factory=list)
