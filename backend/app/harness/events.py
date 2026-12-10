"""Standardized SSE event models and approval checkpoints for the ICDE Agent Harness."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple, Union
from pydantic import BaseModel, ConfigDict, Field, field_validator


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


_URL_WITH_SCHEME_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>)\],;]+")
_BRACKETED_IPV6_ENDPOINT_RE = re.compile(
    r"\[[0-9a-fA-F:%]+\](?::\d{1,5})?(?:/[^\s'\"<>)\],;]*)?"
)
_BARE_USERINFO_ENDPOINT_RE = re.compile(
    r"\b[^\s:@/'\"<>(\[]+:[^\s@/'\"<>)\]]+@[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[^\s'\"<>)\],;]*)?"
)
_HOST_PORT_ENDPOINT_RE = re.compile(
    r"(?i)(?:"
    r"\b[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+:\d{1,5}(?:/[^\s'\"<>)\],;]*)?"
    r"|\b[A-Za-z0-9][A-Za-z0-9._-]{0,62}:\d{2,5}/[^\s'\"<>)\],;]*"
    r"|\blocalhost:\d{1,5}(?:/[^\s'\"<>)\],;]*)?"
    r")"
)
_INTERNAL_TLD_HOST_RE = re.compile(
    r"(?i)\b[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*"
    r"\.(?:local|internal|corp|lan|intranet|home|localdomain|svc)"
    r"(?::\d{1,5})?(?:/[^\s'\"<>)\],;]*)?"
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
    r")(?::\d{1,5})?(?:/[^\s'\"<>)\],;]*)?"
)
_BARE_IPV6_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}\b"
    r"|(?<![:\w])(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?::[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6}(?![:\w])"
    r"|(?<![:\w])[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6}::(?![:\w])"
    r")(?:/[^\s'\"<>)\],;]*)?"
)
_WIN_ABS_PATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s'\"<>|?*)\],;]+")
_UNIX_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(?:"
    r"/(?:private|Users|home|etc|var|tmp|opt|app|usr|root|srv|mnt|Volumes|Library|proc|sys|dev|run)\b[^\s'\"<>)\],;:]*"
    r"|/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+"
    r")"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(?:Authorization\s*[:=]\s*)?(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{4,}"
)
_API_KEY_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{6,}|AIza[0-9A-Za-z_-]{12,}|ant-[A-Za-z0-9_-]{6,}|ghp_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,})\b"
)
_KEY_VALUE_SECRET_RE = re.compile(
    r"(?i)(['\"]?\b(?:api[_-]?key|x[_-]?api[_-]?key|key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|client[_-]?secret|token|password|passwd|secret|pwd|auth|credential|credentials)\b['\"]?)"
    r"\s*([:=])\s*['\"]?[^\s,'\";)\]&}]+['\"]?"
)

WHITELISTED_ERROR_SUMMARIES: Dict[str, str] = {
    "CONVERSATION_PROJECT_MISMATCH": (
        "Conversation does not belong to the active project workspace."
    ),
    "PROJECT_SCOPE_REQUIRED": (
        "An active project workspace is required for chat execution."
    ),
    "API_KEY_NOT_CONFIGURED": (
        "API key is not configured for the selected LLM provider. "
        "Open LLM Settings to configure a provider key."
    ),
    "PROVIDER_DISABLED": (
        "The selected LLM provider is currently disabled. "
        "Enable it in LLM Settings or switch providers."
    ),
    "UNKNOWN_PROVIDER": (
        "The requested LLM provider is not recognized. "
        "Select a supported provider in LLM Settings."
    ),
    "CONFIGURATION_ERROR": (
        "Invalid LLM or workspace configuration. Review provider settings and retry."
    ),
    "RAW_DATASET_VIOLATION": (
        "Operation blocked by WorkspaceGuard: read-only RAW datasets cannot be modified."
    ),
    "OPENCODE_UNAVAILABLE": (
        "OpenCode tool harness is unavailable. Retry or check harness status."
    ),
    "OPENCODE_SESSION_ERROR": (
        "OpenCode session execution failed. Retry or check harness status."
    ),
    "HARNESS_RUNTIME_ERROR": (
        "OpenCode harness execution failed. Retry or check harness status."
    ),
    "HARNESS_STREAM_ERROR": (
        "OpenCode harness execution failed. Retry or check harness status."
    ),
    "STREAM_EXCEPTION": (
        "Unhandled harness stream error. Retry or check harness status."
    ),
    "LLM_STREAM_ERROR": (
        "Upstream LLM provider request failed. Check provider configuration and retry."
    ),
}


def normalize_error_code(
    raw_code: Optional[str],
    default: str = "OPENCODE_SESSION_ERROR",
) -> str:
    """
    Strictly normalize an error `code` against the trusted `WHITELISTED_ERROR_SUMMARIES` set.
    Any unknown, untrusted, or credential-bearing upstream string maps deterministically to
    `default` (falling back to `"OPENCODE_SESSION_ERROR"` if `default` is not whitelisted).
    """
    safe_default = (
        default if default in WHITELISTED_ERROR_SUMMARIES else "OPENCODE_SESSION_ERROR"
    )
    if not isinstance(raw_code, str):
        return safe_default
    candidate = raw_code.strip()
    if candidate in WHITELISTED_ERROR_SUMMARIES:
        return candidate
    return safe_default


def sanitize_diagnostic_message(
    raw: Optional[str],
    fallback: str = "Unexpected runtime error",
) -> str:
    """
    Redact URLs (including userinfo credentials, IPv4/IPv6 literals, scheme-less host:port
    endpoints, internal TLD hosts, and paths), absolute filesystem paths, Authorization headers,
    and sensitive key-value credentials (`key=`, `api_key=`, `token=`, `secret=`, `password=`, etc.)
    before persisting to SQLite or emitting over HTTP/SSE.
    """
    text = (raw or "").strip()
    if not text:
        return fallback
    sanitized = text
    sanitized = _URL_WITH_SCHEME_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _BRACKETED_IPV6_ENDPOINT_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _BARE_USERINFO_ENDPOINT_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _HOST_PORT_ENDPOINT_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _INTERNAL_TLD_HOST_RE.sub("[REDACTED_ENDPOINT]", sanitized)
    sanitized = _PRIVATE_HOST_OR_IP_RE.sub("[REDACTED_HOST]", sanitized)
    sanitized = _BARE_IPV6_RE.sub("[REDACTED_HOST]", sanitized)
    sanitized = _WIN_ABS_PATH_RE.sub("[REDACTED_PATH]", sanitized)
    sanitized = _UNIX_ABS_PATH_RE.sub("[REDACTED_PATH]", sanitized)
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
    a trusted whitelisted (or strictly sanitized) summary safe for persistence and client display.
    """
    raw_str = str(exc_or_msg)
    lowered = raw_str.lower()
    if isinstance(exc_or_msg, PermissionError) or "conversation_project_mismatch" in lowered:
        code = "CONVERSATION_PROJECT_MISMATCH"
    elif "project_scope_required" in lowered:
        code = "PROJECT_SCOPE_REQUIRED"
    elif "api key not configured" in lowered:
        code = "API_KEY_NOT_CONFIGURED"
    elif "provider is disabled" in lowered:
        code = "PROVIDER_DISABLED"
    elif "unknown provider" in lowered:
        code = "UNKNOWN_PROVIDER"
    elif isinstance(exc_or_msg, ValueError):
        code = "CONFIGURATION_ERROR"
    else:
        code = normalize_error_code(default_code, default="LLM_STREAM_ERROR")

    code = normalize_error_code(code, default="LLM_STREAM_ERROR")
    return code, WHITELISTED_ERROR_SUMMARIES[code]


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

    @field_validator("code")
    @classmethod
    def _enforce_whitelisted_code(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_error_code(value, default="OPENCODE_SESSION_ERROR")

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
        """Create a structured error event with a strictly whitelisted `code`."""
        safe_code = (
            normalize_error_code(code, default="OPENCODE_SESSION_ERROR")
            if code is not None
            else None
        )
        return cls(
            type="error",
            error=sanitize_diagnostic_message(error, fallback="OpenCode execution error."),
            code=safe_code,
            conversation_id=conversation_id,
            message_id=message_id,
        )
