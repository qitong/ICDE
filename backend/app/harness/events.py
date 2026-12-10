"""Standardized SSE event models and approval checkpoints for the ICDE Agent Harness."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from pydantic import BaseModel, ConfigDict, Field


ExecutionMode = Literal["opencode_harness", "direct_llm_fallback"]

HarnessEventType = Literal[
    "execution_mode",
    "content",
    "text_delta",
    "tool_call",
    "approval_required",
    "workspace_event",
    "done",
    "error",
]

ToolCallStatus = Literal["started", "completed", "error"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
WorkspaceEventName = Literal[
    "dataset_derived",
    "script_saved",
    "lineage_updated",
    "canvas_updated",
]


_URL_WITH_SCHEME_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>)\]]+")
_BARE_USERINFO_ENDPOINT_RE = re.compile(
    r"\b[^\s:@/'\"<>(\[]+:[^\s@/'\"<>)\]]+@[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[^\s'\"<>)\]]*)?"
)
_PRIVATE_HOST_OR_IP_RE = re.compile(
    r"(?i)\b(?:"
    r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|127\.\d{1,3}\.\d{1,3}\.\d{1,3}"
    r"|192\.168\.\d{1,3}\.\d{1,3}"
    r"|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3}"
    r"|169\.254\.\d{1,3}\.\d{1,3}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}"
    r"|localhost"
    r")(?::\d{1,5})?(?:/[^\s'\"<>)\]]*)?"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(?:Authorization\s*[:=]\s*)?(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{4,}"
)
_API_KEY_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{6,}|AIza[0-9A-Za-z_-]{12,}|ant-[A-Za-z0-9_-]{6,})\b"
)
_KEY_VALUE_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|password|passwd|secret|pwd)"
    r"\s*([:=])\s*['\"]?[^\s,'\";)\]]+['\"]?"
)


def sanitize_diagnostic_message(
    raw: Optional[str],
    fallback: str = "Unexpected runtime error",
) -> str:
    """
    Redact URLs (including userinfo credentials, private IPs, ports, and internal paths),
    private/loopback hosts, Authorization headers, and API keys/secrets from diagnostic or
    exception strings before persisting to SQLite or emitting over HTTP/SSE.
    """
    text = (raw or "").strip()
    if not text:
        return fallback
    sanitized = text
    sanitized = _URL_WITH_SCHEME_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _BARE_USERINFO_ENDPOINT_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _PRIVATE_HOST_OR_IP_RE.sub("[REDACTED_HOST]", sanitized)
    sanitized = _API_KEY_TOKEN_RE.sub("[REDACTED_API_KEY]", sanitized)
    sanitized = _AUTH_HEADER_RE.sub(r"\1 [REDACTED]", sanitized)
    sanitized = _KEY_VALUE_SECRET_RE.sub(r"\1\2[REDACTED]", sanitized)
    return sanitized


def classify_and_sanitize_chat_error(
    exc_or_msg: Union[Exception, str],
    *,
    default_code: str = "LLM_STREAM_ERROR",
) -> Tuple[str, str]:
    """
    Map an exception or error string into a canonical structured error code and
    fully sanitized message safe for persistence and client display.
    """
    raw_str = str(exc_or_msg)
    clean_msg = sanitize_diagnostic_message(
        raw_str,
        fallback="Unable to complete AI assistant request.",
    )
    lowered = clean_msg.lower()
    if isinstance(exc_or_msg, PermissionError) or "conversation_project_mismatch" in lowered:
        return "CONVERSATION_PROJECT_MISMATCH", clean_msg
    if "project_scope_required" in lowered:
        return "PROJECT_SCOPE_REQUIRED", clean_msg
    if "api key not configured" in lowered:
        return "API_KEY_NOT_CONFIGURED", clean_msg
    if "provider is disabled" in lowered:
        return "PROVIDER_DISABLED", clean_msg
    if "unknown provider" in lowered:
        return "UNKNOWN_PROVIDER", clean_msg
    if isinstance(exc_or_msg, ValueError):
        return "CONFIGURATION_ERROR", clean_msg
    return default_code, clean_msg


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


class ApprovalCheckpoint(BaseModel):
    """Tracked Human-in-the-loop clinical approval checkpoint."""

    model_config = ConfigDict(extra="ignore")

    approval_id: str = Field(default_factory=lambda: f"appr_{uuid.uuid4().hex[:12]}")
    action: str
    title: str
    summary: str
    options: List[str] = Field(default_factory=lambda: ["Approve", "Reject"])
    status: ApprovalStatus = "pending"
    selected_option: Optional[str] = None
    comment: Optional[str] = None
    project_id: Optional[str] = None
    conversation_id: Optional[str] = None
    session_id: Optional[str] = None
    permission_id: Optional[str] = None
    created_at: str = Field(default_factory=utc_now_iso)
    resolved_at: Optional[str] = None


class HarnessEvent(BaseModel):
    """
    Unified SSE event payload emitted by any ICDEHarnessAdapter implementation.

    Supports backward-compatible `content` text chunks alongside structured
    `tool_call`, `approval_required`, and `workspace_event` frames.
    """

    model_config = ConfigDict(extra="ignore")

    type: HarnessEventType
    conversation_id: Optional[str] = None
    message_id: Optional[str] = None

    # Execution mode status frame (execution_mode)
    execution_mode: Optional[ExecutionMode] = None
    degraded_reason: Optional[str] = None

    # Streaming text fields (content / text_delta)
    content: Optional[str] = None
    delta: Optional[str] = None

    # Tool execution lifecycle (tool_call)
    call_id: Optional[str] = None
    tool_name: Optional[str] = None
    status: Optional[str] = None
    summary: Optional[str] = None
    arguments: Optional[Dict[str, Any]] = None
    output: Optional[Any] = None
    duration_ms: Optional[int] = None

    # Human-in-the-loop clinical checkpoint (approval_required)
    approval_id: Optional[str] = None
    action: Optional[str] = None
    title: Optional[str] = None
    options: Optional[List[str]] = None

    # Workspace synchronization side-effects (workspace_event)
    event_name: Optional[WorkspaceEventName] = None
    dataset_id: Optional[str] = None
    script_id: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None

    # Error diagnostics (error)
    error: Optional[str] = None
    code: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize event into a compact JSON-ready dictionary."""
        data = self.model_dump(exclude_none=True)
        if self.type == "execution_mode":
            data["degraded_reason"] = self.degraded_reason
        return data

    def to_sse(self) -> str:
        """Format event as an SSE `data:` frame."""
        return f"data: {json.dumps(self.to_dict(), ensure_ascii=False)}\n\n"

    @classmethod
    def execution_mode_event(
        cls,
        execution_mode: ExecutionMode,
        *,
        degraded_reason: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create the stream-leading `execution_mode` status frame."""
        cleaned_reason = (
            None
            if execution_mode == "opencode_harness" or degraded_reason is None
            else sanitize_diagnostic_message(
                degraded_reason,
                fallback="OpenCode tool harness is unavailable; running in plain-text LLM fallback mode.",
            )
        )
        return cls(
            type="execution_mode",
            execution_mode=execution_mode,
            degraded_reason=cleaned_reason,
        )

    @classmethod
    def content_chunk(
        cls,
        text: str,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create a backward-compatible streaming assistant text chunk."""
        return cls(
            type="content",
            content=text,
            delta=text,
            conversation_id=conversation_id,
            message_id=message_id,
        )

    @classmethod
    def text_delta_chunk(
        cls,
        delta: str,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create an explicit `text_delta` event while preserving `content` field."""
        return cls(
            type="text_delta",
            content=delta,
            delta=delta,
            conversation_id=conversation_id,
            message_id=message_id,
        )

    @classmethod
    def tool_call_event(
        cls,
        *,
        call_id: str,
        tool_name: str,
        status: ToolCallStatus,
        summary: str,
        arguments: Optional[Dict[str, Any]] = None,
        output: Optional[Any] = None,
        duration_ms: Optional[int] = None,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create a `tool_call` lifecycle event."""
        return cls(
            type="tool_call",
            call_id=call_id,
            tool_name=tool_name,
            status=status,
            summary=summary,
            arguments=arguments,
            output=output,
            duration_ms=duration_ms,
            conversation_id=conversation_id,
            message_id=message_id,
        )

    @classmethod
    def approval_required_event(
        cls,
        checkpoint: ApprovalCheckpoint,
        *,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create an `approval_required` checkpoint event."""
        return cls(
            type="approval_required",
            approval_id=checkpoint.approval_id,
            action=checkpoint.action,
            title=checkpoint.title,
            summary=checkpoint.summary,
            options=list(checkpoint.options),
            status=checkpoint.status,
            conversation_id=conversation_id or checkpoint.conversation_id,
            message_id=message_id,
        )

    @classmethod
    def workspace_event_chunk(
        cls,
        *,
        event_name: WorkspaceEventName,
        dataset_id: Optional[str] = None,
        script_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create a `workspace_event` notification for frontend refresh."""
        return cls(
            type="workspace_event",
            event_name=event_name,
            dataset_id=dataset_id,
            script_id=script_id,
            payload=payload,
            conversation_id=conversation_id,
            message_id=message_id,
        )

    @classmethod
    def done_event(
        cls,
        *,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create a stream completion event."""
        return cls(
            type="done",
            conversation_id=conversation_id,
            message_id=message_id,
        )

    @classmethod
    def error_event(
        cls,
        error: str,
        *,
        code: Optional[str] = None,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
    ) -> "HarnessEvent":
        """Create a structured error event."""
        return cls(
            type="error",
            error=error,
            code=code,
            conversation_id=conversation_id,
            message_id=message_id,
        )
