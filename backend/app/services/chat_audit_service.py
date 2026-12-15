"""
Local SQLite persistence & closed-set observability service for ICDE chat turns (`PIS-F14`).

Responsibilities:
1. Persist per-turn `ChatTurnAudit` rows (`prompt_tokens`, `completion_tokens`, `total_tokens`,
   `token_source` = `"provider"` | `"estimated"`, `turn_latency_ms`, closed-set `artifact_ids_json`,
   and `SecretScrubber` + `102,400`-byte truncated error summaries).
2. Persist append/evolutionary `ChatTurnEvent` rows (`tool_call`, `approval`, `error`) ordered by
   strictly monotonic `sequence_no`, updating approval rows atomically upon PI resolution
   (`"approved"` | `"rejected"`, `resolved_at`).
3. Rehydrate ordered `tool_events`, `approvals`, and `turn_audit` summaries onto
   `GET /api/chat/conversations/{conversation_id}` for 100% lossless browser refresh recovery.
4. Build and second-pass scrub closed-set (`ConfigDict(extra="forbid")`) local observability
   payloads for `/audit` and `/audit/export` with ZERO external telemetry transmission.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Tuple

from sqlalchemy import func, inspect as sa_inspect
from sqlalchemy.orm import Session

from app.harness.approval_store import HarnessApprovalRecord
from app.harness.events import ApprovalCheckpoint, normalize_error_code
from app.models.chat import ChatMessage, ChatTurnAudit, ChatTurnEvent, Conversation
from app.schemas.chat import (
    AuditArtifactRefs,
    ChatTurnAuditRecord,
    ChatTurnAuditSummary,
    ChatTurnEventRecord,
    MentionRef,
    PersistedApprovalSummary,
    PersistedToolEventSummary,
    SessionAuditAggregate,
    SessionAuditExportPayload,
    SessionAuditResponse,
)
from app.services.secret_scrubber import MAX_PAYLOAD_BYTES, SecretScrubber


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso_datetime(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError:
        return None


def estimate_utf8_tokens(text: Optional[str]) -> int:
    """Deterministic local token estimator (`~4 UTF-8 bytes/token`) when provider usage is absent."""
    if not text:
        return 0
    byte_len = len(text.encode("utf-8"))
    if byte_len <= 0:
        return 0
    return max(1, (byte_len + 3) // 4)


def extract_provider_token_usage(raw: Any) -> Optional[Tuple[int, int, int]]:
    """
    Extract `(prompt_tokens, completion_tokens, total_tokens)` from provider/OpenCode usage dicts.
    Returns `None` if no valid integer usage metrics are present.
    """
    if not isinstance(raw, Mapping):
        return None

    def _to_nonneg_int(val: Any) -> Optional[int]:
        if isinstance(val, bool) or val is None:
            return None
        if isinstance(val, (int, float)):
            return max(0, int(val))
        if isinstance(val, str) and val.strip().isdigit():
            return max(0, int(val.strip()))
        return None

    # Standard OpenAI / LLMResponse keys
    p_tok = _to_nonneg_int(raw.get("prompt_tokens"))
    c_tok = _to_nonneg_int(raw.get("completion_tokens"))
    t_tok = _to_nonneg_int(raw.get("total_tokens"))

    # Anthropic / OpenCode `input_tokens` / `output_tokens` or `input` / `output`
    if p_tok is None:
        p_tok = _to_nonneg_int(raw.get("input_tokens"))
    if p_tok is None:
        p_tok = _to_nonneg_int(raw.get("input"))

    if c_tok is None:
        c_tok = _to_nonneg_int(raw.get("output_tokens"))
    if c_tok is None:
        c_tok = _to_nonneg_int(raw.get("output"))

    reasoning = _to_nonneg_int(raw.get("reasoning")) or _to_nonneg_int(raw.get("reasoning_tokens")) or 0

    if p_tok is None and c_tok is None and t_tok is None:
        return None

    prompt = p_tok if p_tok is not None else 0
    completion = (c_tok if c_tok is not None else 0) + reasoning
    if t_tok is not None:
        total = max(t_tok, prompt + completion)
        if p_tok is None and c_tok is None:
            completion = total
    else:
        total = prompt + completion

    return (prompt, completion, total)


def _extract_artifact_from_tool(
    tool_name: str,
    arguments: Optional[Mapping[str, Any]],
    output: Any,
) -> Tuple[Optional[str], Optional[Literal["dataset", "script"]], List[str], List[str]]:
    """
    Identify primary `(artifact_id, artifact_type)` and all referenced `(dataset_ids, script_ids)`
    from an MCP tool invocation's arguments and structured output.
    """
    dataset_ids: List[str] = []
    script_ids: List[str] = []
    primary_id: Optional[str] = None
    primary_type: Optional[Literal["dataset", "script"]] = None

    def _add_ds(val: Any) -> None:
        nonlocal primary_id, primary_type
        if isinstance(val, str) and val.strip():
            safe = SecretScrubber.scrub_string(val.strip())[:64]
            if safe not in dataset_ids:
                dataset_ids.append(safe)
            if primary_id is None:
                primary_id = safe
                primary_type = "dataset"

    def _add_sc(val: Any) -> None:
        nonlocal primary_id, primary_type
        if isinstance(val, str) and val.strip():
            safe = SecretScrubber.scrub_string(val.strip())[:64]
            if safe not in script_ids:
                script_ids.append(safe)
            if primary_id is None:
                primary_id = safe
                primary_type = "script"

    # Prefer newly created/updated output artifacts as the primary event artifact
    out_dict: Optional[Mapping[str, Any]] = None
    if isinstance(output, Mapping):
        out_dict = output
        if isinstance(out_dict.get("structuredContent"), Mapping):
            out_dict = out_dict["structuredContent"]
    elif isinstance(output, str) and output.strip().startswith("{"):
        try:
            parsed = json.loads(output)
            if isinstance(parsed, Mapping):
                out_dict = parsed
        except (json.JSONDecodeError, TypeError, ValueError):
            out_dict = None

    if out_dict is not None:
        ds_obj = out_dict.get("dataset")
        if isinstance(ds_obj, Mapping):
            _add_ds(ds_obj.get("id"))
        sc_obj = out_dict.get("script")
        if isinstance(sc_obj, Mapping):
            _add_sc(sc_obj.get("id"))
        _add_ds(out_dict.get("dataset_id"))
        _add_sc(out_dict.get("script_id"))

    if isinstance(arguments, Mapping):
        for ds_key in ("dataset_id", "source_dataset_id", "parent_dataset_id"):
            _add_ds(arguments.get(ds_key))
        _add_sc(arguments.get("script_id"))

    if "script" in (tool_name or "").lower() and script_ids and primary_type != "script":
        primary_id = script_ids[0]
        primary_type = "script"

    return primary_id, primary_type, dataset_ids, script_ids


class ChatAuditService:
    """Service managing `ChatTurnAudit` & `ChatTurnEvent` SQLite persistence and closed-set queries."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        bind = self.db.get_bind()
        ChatTurnAudit.__table__.create(bind=bind, checkfirst=True)
        ChatTurnEvent.__table__.create(bind=bind, checkfirst=True)

    def _next_turn_index(self, conversation_id: str) -> int:
        current_max = (
            self.db.query(func.max(ChatTurnAudit.turn_index))
            .filter(ChatTurnAudit.conversation_id == conversation_id)
            .scalar()
        )
        return int(current_max or 0) + 1

    def _next_sequence_no(self, conversation_id: str) -> int:
        current_max = (
            self.db.query(func.max(ChatTurnEvent.sequence_no))
            .filter(ChatTurnEvent.conversation_id == conversation_id)
            .scalar()
        )
        return int(current_max or 0) + 1

    @staticmethod
    def _load_artifacts(raw_json: Optional[str]) -> Tuple[List[str], List[str]]:
        if not raw_json:
            return [], []
        try:
            parsed = json.loads(raw_json)
        except (json.JSONDecodeError, TypeError, ValueError):
            return [], []
        if not isinstance(parsed, Mapping):
            return [], []
        ds_ids = [
            SecretScrubber.scrub_string(str(x).strip())[:64]
            for x in (parsed.get("dataset_ids") or [])
            if str(x).strip()
        ]
        sc_ids = [
            SecretScrubber.scrub_string(str(x).strip())[:64]
            for x in (parsed.get("script_ids") or [])
            if str(x).strip()
        ]
        return list(dict.fromkeys(ds_ids)), list(dict.fromkeys(sc_ids))

    @staticmethod
    def _dump_artifacts(dataset_ids: List[str], script_ids: List[str]) -> str:
        dedup_ds = list(dict.fromkeys(x for x in dataset_ids if x))
        dedup_sc = list(dict.fromkeys(x for x in script_ids if x))
        return json.dumps(
            {"dataset_ids": dedup_ds, "script_ids": dedup_sc},
            ensure_ascii=False,
        )

    def start_turn(
        self,
        *,
        project_id: str,
        conversation_id: str,
        user_message_id: Optional[str],
        assistant_message_id: Optional[str],
        model_name: str,
        execution_mode: str,
        mentions: Optional[List[MentionRef]] = None,
    ) -> ChatTurnAudit:
        """Create a new `ChatTurnAudit` row at the start of a chat turn."""
        dataset_ids: List[str] = []
        script_ids: List[str] = []
        for m in mentions or []:
            if m.type == "dataset" and m.id:
                dataset_ids.append(SecretScrubber.scrub_string(m.id.strip())[:64])
            elif m.type == "file" and m.id:
                ds_part = m.id.split(":", 1)[0].strip()
                if ds_part:
                    dataset_ids.append(SecretScrubber.scrub_string(ds_part)[:64])
            elif m.type == "script" and m.id:
                script_ids.append(SecretScrubber.scrub_string(m.id.strip())[:64])

        safe_model = SecretScrubber.scrub_string((model_name or "unknown").strip())[:120] or "unknown"
        safe_mode = SecretScrubber.scrub_string((execution_mode or "direct_llm").strip())[:64] or "direct_llm"

        turn = ChatTurnAudit(
            project_id=project_id,
            conversation_id=conversation_id,
            user_message_id=user_message_id,
            assistant_message_id=assistant_message_id,
            turn_index=self._next_turn_index(conversation_id),
            model_name=safe_model,
            execution_mode=safe_mode,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            token_source="estimated",
            turn_latency_ms=0,
            status="completed",
            artifact_ids_json=self._dump_artifacts(dataset_ids, script_ids),
            payload_truncated=False,
            created_at=_utc_now(),
        )
        self.db.add(turn)
        self.db.commit()
        self.db.refresh(turn)
        return turn

    def register_turn_artifacts(
        self,
        turn_audit: ChatTurnAudit,
        *,
        dataset_ids: Optional[List[str]] = None,
        script_ids: Optional[List[str]] = None,
    ) -> None:
        cur_ds, cur_sc = self._load_artifacts(turn_audit.artifact_ids_json)
        for d in dataset_ids or []:
            if d and d.strip():
                safe_d = SecretScrubber.scrub_string(d.strip())[:64]
                if safe_d not in cur_ds:
                    cur_ds.append(safe_d)
        for s in script_ids or []:
            if s and s.strip():
                safe_s = SecretScrubber.scrub_string(s.strip())[:64]
                if safe_s not in cur_sc:
                    cur_sc.append(safe_s)
        turn_audit.artifact_ids_json = self._dump_artifacts(cur_ds, cur_sc)

    def record_tool_call_event(
        self,
        turn_audit: ChatTurnAudit,
        *,
        call_id: str,
        tool_name: str,
        raw_status: str,
        summary: Optional[str] = None,
        arguments: Optional[Dict[str, Any]] = None,
        output: Any = None,
        duration_ms: Optional[int] = None,
    ) -> ChatTurnEvent:
        """
        Persist or update a `tool_call` event on `turn_audit`, applying `SecretScrubber`
        and the `102,400` UTF-8 byte ceiling before writing to SQLite.
        """
        norm_status: Literal["running", "completed", "failed"] = (
            "completed"
            if raw_status == "completed"
            else ("failed" if raw_status in ("error", "failed") else "running")
        )
        safe_tool_name = SecretScrubber.scrub_string((tool_name or "tool").strip())[:120] or "tool"
        safe_call_id = SecretScrubber.scrub_string((call_id or "").strip())[:128] or None

        input_scrubbed = (
            SecretScrubber.scrub_json_with_limit(arguments, max_bytes=MAX_PAYLOAD_BYTES)
            if arguments is not None
            else None
        )

        if output is not None:
            if isinstance(output, str):
                output_scrubbed = SecretScrubber.scrub_text_with_limit(
                    output,
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
            else:
                output_scrubbed = SecretScrubber.scrub_json_with_limit(
                    output,
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
        elif summary:
            output_scrubbed = SecretScrubber.scrub_text_with_limit(
                summary,
                max_bytes=MAX_PAYLOAD_BYTES,
            )
        else:
            output_scrubbed = None

        art_id, art_type, ds_ids, sc_ids = _extract_artifact_from_tool(
            safe_tool_name,
            arguments,
            output,
        )
        self.register_turn_artifacts(turn_audit, dataset_ids=ds_ids, script_ids=sc_ids)

        existing: Optional[ChatTurnEvent] = None
        if safe_call_id:
            existing = (
                self.db.query(ChatTurnEvent)
                .filter(
                    ChatTurnEvent.turn_audit_id == turn_audit.id,
                    ChatTurnEvent.event_type == "tool_call",
                    ChatTurnEvent.tool_call_id == safe_call_id,
                )
                .order_by(ChatTurnEvent.sequence_no.desc())
                .first()
            )

        is_truncated = bool(
            (input_scrubbed and input_scrubbed.truncated)
            or (output_scrubbed and output_scrubbed.truncated)
        )
        orig_bytes = max(
            input_scrubbed.original_bytes if input_scrubbed else 0,
            output_scrubbed.original_bytes if output_scrubbed else 0,
        )
        safe_duration = max(0, int(duration_ms)) if duration_ms is not None else None

        if existing is not None:
            existing.status = norm_status
            if input_scrubbed is not None:
                existing.input_summary_json = input_scrubbed.text
            if output_scrubbed is not None:
                existing.output_summary_text = output_scrubbed.text
            if safe_duration is not None:
                existing.duration_ms = safe_duration
            if art_id is not None:
                existing.artifact_id = art_id
                existing.artifact_type = art_type
            if is_truncated:
                existing.truncated = True
                turn_audit.payload_truncated = True
            existing.original_bytes = max(existing.original_bytes or 0, orig_bytes)
            if norm_status in ("completed", "failed"):
                existing.resolved_at = _utc_now()
            self.db.commit()
            self.db.refresh(existing)
            return existing

        if is_truncated:
            turn_audit.payload_truncated = True

        now = _utc_now()
        ev = ChatTurnEvent(
            project_id=turn_audit.project_id,
            conversation_id=turn_audit.conversation_id,
            turn_audit_id=turn_audit.id,
            assistant_message_id=turn_audit.assistant_message_id,
            sequence_no=self._next_sequence_no(turn_audit.conversation_id),
            event_type="tool_call",
            tool_call_id=safe_call_id,
            tool_name=safe_tool_name,
            status=norm_status,
            input_summary_json=input_scrubbed.text if input_scrubbed is not None else None,
            output_summary_text=output_scrubbed.text if output_scrubbed is not None else None,
            duration_ms=safe_duration,
            artifact_id=art_id,
            artifact_type=art_type,
            truncated=is_truncated,
            original_bytes=orig_bytes,
            created_at=now,
            resolved_at=now if norm_status in ("completed", "failed") else None,
        )
        self.db.add(ev)
        self.db.commit()
        self.db.refresh(ev)
        return ev

    def record_approval_event(
        self,
        turn_audit: ChatTurnAudit,
        *,
        approval_id: str,
        action: str,
        title: str,
        summary: str,
        options: Optional[List[str]] = None,
        arguments: Optional[Dict[str, Any]] = None,
        status: str = "pending",
    ) -> ChatTurnEvent:
        """Persist an `approval` checkpoint event scoped to `turn_audit`."""
        safe_approval_id = SecretScrubber.scrub_string((approval_id or "").strip())[:128]
        safe_action = SecretScrubber.scrub_string((action or "clinical_confirmation").strip())[:120]
        norm_status: Literal["pending", "approved", "rejected"] = (
            status if status in ("pending", "approved", "rejected") else "pending"  # type: ignore[assignment]
        )

        existing = (
            self.db.query(ChatTurnEvent)
            .filter(
                ChatTurnEvent.conversation_id == turn_audit.conversation_id,
                ChatTurnEvent.event_type == "approval",
                ChatTurnEvent.approval_request_id == safe_approval_id,
            )
            .first()
        )

        input_payload: Dict[str, Any] = {
            "action": safe_action,
            "title": title or "Confirmation Required",
            "summary": summary or "",
            "options": list(options or ["Approve", "Reject"]),
        }
        if arguments is not None:
            input_payload["arguments"] = arguments
        input_scrubbed = SecretScrubber.scrub_json_with_limit(
            input_payload,
            max_bytes=MAX_PAYLOAD_BYTES,
        )
        summary_scrubbed = SecretScrubber.scrub_text_with_limit(
            summary or title or "",
            max_bytes=MAX_PAYLOAD_BYTES,
        )
        is_truncated = input_scrubbed.truncated or summary_scrubbed.truncated
        orig_bytes = max(input_scrubbed.original_bytes, summary_scrubbed.original_bytes)
        if is_truncated:
            turn_audit.payload_truncated = True

        if existing is not None:
            existing.status = norm_status
            existing.input_summary_json = input_scrubbed.text
            existing.output_summary_text = summary_scrubbed.text
            existing.truncated = existing.truncated or is_truncated
            existing.original_bytes = max(existing.original_bytes or 0, orig_bytes)
            self.db.commit()
            self.db.refresh(existing)
            return existing

        ev = ChatTurnEvent(
            project_id=turn_audit.project_id,
            conversation_id=turn_audit.conversation_id,
            turn_audit_id=turn_audit.id,
            assistant_message_id=turn_audit.assistant_message_id,
            sequence_no=self._next_sequence_no(turn_audit.conversation_id),
            event_type="approval",
            approval_request_id=safe_approval_id,
            tool_name=safe_action or "icde_request_approval",
            status=norm_status,
            input_summary_json=input_scrubbed.text,
            output_summary_text=summary_scrubbed.text,
            truncated=is_truncated,
            original_bytes=orig_bytes,
            created_at=_utc_now(),
            resolved_at=_utc_now() if norm_status in ("approved", "rejected") else None,
        )
        self.db.add(ev)
        self.db.commit()
        self.db.refresh(ev)
        return ev

    def resolve_approval_event(
        self,
        checkpoint: ApprovalCheckpoint,
    ) -> Optional[ChatTurnEvent]:
        """
        Synchronously persist PI approval resolution (`"approved"` | `"rejected"`) onto
        the matching `ChatTurnEvent` and update parent `ChatTurnAudit.status`.
        """
        if not checkpoint.approval_id:
            return None

        q = self.db.query(ChatTurnEvent).filter(
            ChatTurnEvent.event_type == "approval",
            ChatTurnEvent.approval_request_id == checkpoint.approval_id,
        )
        if checkpoint.project_id:
            q = q.filter(ChatTurnEvent.project_id == checkpoint.project_id)

        ev = q.order_by(ChatTurnEvent.sequence_no.desc()).first()
        if ev is None:
            return None

        ev.status = checkpoint.status
        resolved_dt = _parse_iso_datetime(checkpoint.resolved_at) or _utc_now()
        ev.resolved_at = resolved_dt

        resolution_payload = {
            "status": checkpoint.status,
            "selected_option": checkpoint.selected_option,
            "comment": checkpoint.comment,
        }
        res_scrubbed = SecretScrubber.scrub_json_with_limit(
            resolution_payload,
            max_bytes=MAX_PAYLOAD_BYTES,
        )
        ev.output_summary_text = res_scrubbed.text
        if res_scrubbed.truncated:
            ev.truncated = True
        ev.original_bytes = max(ev.original_bytes or 0, res_scrubbed.original_bytes)

        parent_turn = (
            self.db.query(ChatTurnAudit)
            .filter(ChatTurnAudit.id == ev.turn_audit_id)
            .first()
        )
        if parent_turn is not None:
            if res_scrubbed.truncated:
                parent_turn.payload_truncated = True
            remaining_pending = (
                self.db.query(ChatTurnEvent)
                .filter(
                    ChatTurnEvent.turn_audit_id == parent_turn.id,
                    ChatTurnEvent.event_type == "approval",
                    ChatTurnEvent.status == "pending",
                    ChatTurnEvent.id != ev.id,
                )
                .count()
            )
            if parent_turn.status == "awaiting_approval" and remaining_pending == 0:
                parent_turn.status = "completed"

        self.db.commit()
        self.db.refresh(ev)
        return ev

    def record_error_event(
        self,
        turn_audit: ChatTurnAudit,
        *,
        error_code: str,
        raw_error_text: str,
        tool_name: str = "turn_error",
    ) -> ChatTurnEvent:
        """Record a scrubbed & `<= 102,400`-byte truncated error event on `turn_audit`."""
        safe_code = normalize_error_code(error_code, default="OPENCODE_SESSION_ERROR")
        scrubbed_err = SecretScrubber.scrub_text_with_limit(
            raw_error_text,
            max_bytes=MAX_PAYLOAD_BYTES,
        )
        if scrubbed_err.truncated:
            turn_audit.payload_truncated = True

        now = _utc_now()
        ev = ChatTurnEvent(
            project_id=turn_audit.project_id,
            conversation_id=turn_audit.conversation_id,
            turn_audit_id=turn_audit.id,
            assistant_message_id=turn_audit.assistant_message_id,
            sequence_no=self._next_sequence_no(turn_audit.conversation_id),
            event_type="error",
            tool_name=SecretScrubber.scrub_string((tool_name or safe_code).strip())[:120],
            status="failed",
            input_summary_json=json.dumps({"error_code": safe_code}, ensure_ascii=False),
            output_summary_text=scrubbed_err.text,
            truncated=scrubbed_err.truncated,
            original_bytes=scrubbed_err.original_bytes,
            created_at=now,
            resolved_at=now,
        )
        self.db.add(ev)
        self.db.commit()
        self.db.refresh(ev)
        return ev

    def finalize_turn(
        self,
        turn_audit: ChatTurnAudit,
        *,
        model_name: Optional[str] = None,
        execution_mode: Optional[str] = None,
        provider_usage: Optional[Any] = None,
        prompt_text_for_estimate: Optional[str] = None,
        completion_text_for_estimate: Optional[str] = None,
        turn_latency_ms: int = 0,
        has_pending_approval: bool = False,
        error_code: Optional[str] = None,
        raw_error_summary: Optional[str] = None,
    ) -> ChatTurnAudit:
        """Finalize `ChatTurnAudit` token counts, latency, status, and scrubbed error summary."""
        if model_name and model_name.strip():
            turn_audit.model_name = SecretScrubber.scrub_string(model_name.strip())[:120]
        if execution_mode and execution_mode.strip():
            turn_audit.execution_mode = SecretScrubber.scrub_string(execution_mode.strip())[:64]

        parsed_usage = extract_provider_token_usage(provider_usage)
        if parsed_usage is not None:
            p_tok, c_tok, t_tok = parsed_usage
            turn_audit.prompt_tokens = p_tok
            turn_audit.completion_tokens = c_tok
            turn_audit.total_tokens = t_tok
            turn_audit.token_source = "provider"
        else:
            p_tok = estimate_utf8_tokens(prompt_text_for_estimate)
            c_tok = estimate_utf8_tokens(completion_text_for_estimate)
            turn_audit.prompt_tokens = p_tok
            turn_audit.completion_tokens = c_tok
            turn_audit.total_tokens = p_tok + c_tok
            turn_audit.token_source = "estimated"

        turn_audit.turn_latency_ms = max(0, int(turn_latency_ms))
        turn_audit.completed_at = _utc_now()

        if error_code or raw_error_summary:
            safe_code = normalize_error_code(error_code, default="OPENCODE_SESSION_ERROR")
            scrubbed_summary = SecretScrubber.scrub_text_with_limit(
                raw_error_summary or safe_code,
                max_bytes=MAX_PAYLOAD_BYTES,
            )
            turn_audit.status = "error"
            turn_audit.error_code = safe_code
            turn_audit.error_summary = scrubbed_summary.text
            if scrubbed_summary.truncated:
                turn_audit.payload_truncated = True
        elif has_pending_approval:
            turn_audit.status = "awaiting_approval"
        else:
            turn_audit.status = "completed"

        if turn_audit.assistant_message_id:
            msg = (
                self.db.query(ChatMessage)
                .filter(ChatMessage.id == turn_audit.assistant_message_id)
                .first()
            )
            if msg is not None and msg.tokens_used is None:
                msg.tokens_used = turn_audit.total_tokens

        self.db.commit()
        self.db.refresh(turn_audit)
        return turn_audit

    def delete_conversation_audit(self, conversation_id: str, *, project_id: str) -> None:
        """Explicitly purge all turn events, turn audits, and approval checkpoints for a conversation."""
        self.db.query(ChatTurnEvent).filter(
            ChatTurnEvent.conversation_id == conversation_id,
            ChatTurnEvent.project_id == project_id,
        ).delete(synchronize_session="fetch")
        self.db.query(ChatTurnAudit).filter(
            ChatTurnAudit.conversation_id == conversation_id,
            ChatTurnAudit.project_id == project_id,
        ).delete(synchronize_session="fetch")
        bind = self.db.get_bind()
        if sa_inspect(bind).has_table(HarnessApprovalRecord.__tablename__):
            self.db.query(HarnessApprovalRecord).filter(
                HarnessApprovalRecord.conversation_id == conversation_id,
                HarnessApprovalRecord.project_id == project_id,
            ).delete(synchronize_session="fetch")
        self.db.commit()

    def _sync_approval_events_from_store(
        self,
        conversation_id: str,
        project_id: str,
        events: List[ChatTurnEvent],
    ) -> Dict[str, HarnessApprovalRecord]:
        """
        Reconcile approval `ChatTurnEvent` rows with `HarnessApprovalRecord` rows in case
        a whitebox caller resolved `ApprovalStore` directly.
        """
        bind = self.db.get_bind()
        if not sa_inspect(bind).has_table(HarnessApprovalRecord.__tablename__):
            return {}

        approval_ids = [
            ev.approval_request_id
            for ev in events
            if ev.event_type == "approval" and ev.approval_request_id
        ]
        if not approval_ids:
            return {}

        records = (
            self.db.query(HarnessApprovalRecord)
            .filter(
                HarnessApprovalRecord.approval_id.in_(approval_ids),
                HarnessApprovalRecord.project_id == project_id,
            )
            .all()
        )
        by_id = {r.approval_id: r for r in records}
        dirty = False
        for ev in events:
            if ev.event_type != "approval" or not ev.approval_request_id:
                continue
            rec = by_id.get(ev.approval_request_id)
            if rec is None:
                continue
            if rec.status in ("pending", "approved", "rejected") and ev.status != rec.status:
                ev.status = rec.status
                ev.resolved_at = _parse_iso_datetime(rec.resolved_at) or ev.resolved_at or _utc_now()
                res_scrubbed = SecretScrubber.scrub_json_with_limit(
                    {
                        "status": rec.status,
                        "selected_option": rec.selected_option,
                        "comment": rec.comment,
                    },
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
                ev.output_summary_text = res_scrubbed.text
                dirty = True
        if dirty:
            self.db.commit()
        return by_id

    def build_conversation_recovery_maps(
        self,
        conversation_id: str,
        *,
        project_id: str,
    ) -> Tuple[
        Dict[str, List[PersistedToolEventSummary]],
        Dict[str, List[PersistedApprovalSummary]],
        Dict[str, ChatTurnAuditSummary],
        List[PersistedToolEventSummary],
        List[PersistedApprovalSummary],
    ]:
        """
        Build per-message and conversation-level ordered `tool_events`, `approvals`,
        and `turn_audit` summaries for `GET /api/chat/conversations/{conversation_id}`,
        applying second-line `SecretScrubber` defense before response serialization.
        """
        turns = (
            self.db.query(ChatTurnAudit)
            .filter(
                ChatTurnAudit.conversation_id == conversation_id,
                ChatTurnAudit.project_id == project_id,
            )
            .order_by(ChatTurnAudit.turn_index.asc(), ChatTurnAudit.created_at.asc())
            .all()
        )
        events = (
            self.db.query(ChatTurnEvent)
            .filter(
                ChatTurnEvent.conversation_id == conversation_id,
                ChatTurnEvent.project_id == project_id,
            )
            .order_by(ChatTurnEvent.sequence_no.asc(), ChatTurnEvent.created_at.asc())
            .all()
        )

        approval_records_by_id = self._sync_approval_events_from_store(
            conversation_id,
            project_id,
            events,
        )

        turn_by_id: Dict[str, ChatTurnAudit] = {t.id: t for t in turns}
        audit_by_msg_id: Dict[str, ChatTurnAuditSummary] = {}
        for t in turns:
            ds_ids, sc_ids = self._load_artifacts(t.artifact_ids_json)
            norm_status: Literal["completed", "error", "awaiting_approval"] = (
                t.status
                if t.status in ("completed", "error", "awaiting_approval")
                else "completed"  # type: ignore[assignment]
            )
            norm_source: Literal["provider", "estimated"] = (
                "provider" if t.token_source == "provider" else "estimated"
            )
            summary_obj = ChatTurnAuditSummary(
                turn_audit_id=t.id,
                turn_index=max(1, int(t.turn_index or 1)),
                model_name=SecretScrubber.scrub_string(t.model_name or "unknown"),
                execution_mode=SecretScrubber.scrub_string(t.execution_mode or "direct_llm"),
                prompt_tokens=max(0, int(t.prompt_tokens or 0)),
                completion_tokens=max(0, int(t.completion_tokens or 0)),
                total_tokens=max(0, int(t.total_tokens or 0)),
                token_source=norm_source,
                turn_latency_ms=max(0, int(t.turn_latency_ms or 0)),
                status=norm_status,
                artifacts=AuditArtifactRefs(dataset_ids=ds_ids, script_ids=sc_ids),
                payload_truncated=bool(t.payload_truncated),
            )
            if t.assistant_message_id:
                audit_by_msg_id[t.assistant_message_id] = summary_obj

        tools_by_msg: Dict[str, List[PersistedToolEventSummary]] = {}
        approvals_by_msg: Dict[str, List[PersistedApprovalSummary]] = {}
        all_tools: List[PersistedToolEventSummary] = []
        all_approvals: List[PersistedApprovalSummary] = []

        for ev in events:
            msg_id = ev.assistant_message_id
            if not msg_id and ev.turn_audit_id in turn_by_id:
                msg_id = turn_by_id[ev.turn_audit_id].assistant_message_id

            if ev.event_type == "tool_call":
                parsed_args: Optional[Dict[str, Any]] = None
                if ev.input_summary_json:
                    rescrubbed_in = SecretScrubber.scrub_text_with_limit(
                        ev.input_summary_json,
                        max_bytes=MAX_PAYLOAD_BYTES,
                    ).text
                    try:
                        loaded = json.loads(rescrubbed_in)
                        if isinstance(loaded, dict):
                            parsed_args = SecretScrubber.scrub_data(loaded)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        parsed_args = {"_raw": rescrubbed_in}

                safe_out: Optional[str] = None
                if ev.output_summary_text:
                    safe_out = SecretScrubber.scrub_text_with_limit(
                        ev.output_summary_text,
                        max_bytes=MAX_PAYLOAD_BYTES,
                    ).text

                tool_status: Literal["running", "completed", "failed"] = (
                    ev.status
                    if ev.status in ("running", "completed", "failed")
                    else "completed"  # type: ignore[assignment]
                )
                safe_tool_name = SecretScrubber.scrub_string(ev.tool_name or "tool")
                art_type: Optional[Literal["dataset", "script"]] = (
                    ev.artifact_type
                    if ev.artifact_type in ("dataset", "script")
                    else None  # type: ignore[assignment]
                )
                tool_summary_item = PersistedToolEventSummary(
                    sequence_no=max(1, int(ev.sequence_no or 1)),
                    call_id=SecretScrubber.scrub_string(ev.tool_call_id or ev.id),
                    tool_name=safe_tool_name,
                    status=tool_status,
                    summary=f"{safe_tool_name} ({tool_status})",
                    arguments=parsed_args,
                    output_summary=safe_out,
                    duration_ms=max(0, int(ev.duration_ms)) if ev.duration_ms is not None else None,
                    artifact_id=SecretScrubber.scrub_string(ev.artifact_id) if ev.artifact_id else None,
                    artifact_type=art_type,
                    truncated=bool(ev.truncated),
                    original_bytes=max(0, int(ev.original_bytes or 0)),
                    created_at=ev.created_at,
                    resolved_at=ev.resolved_at,
                )
                all_tools.append(tool_summary_item)
                if msg_id:
                    tools_by_msg.setdefault(msg_id, []).append(tool_summary_item)

            elif ev.event_type == "approval":
                appr_id = SecretScrubber.scrub_string(ev.approval_request_id or ev.id)
                action_val = SecretScrubber.scrub_string(ev.tool_name or "clinical_confirmation")
                title_val = "Confirmation Required"
                summary_val = ""
                options_val: List[str] = ["Approve", "Reject"]
                selected_opt: Optional[str] = None
                comment_val: Optional[str] = None

                if ev.input_summary_json:
                    try:
                        in_obj = json.loads(ev.input_summary_json)
                        if isinstance(in_obj, Mapping):
                            action_val = SecretScrubber.scrub_string(
                                str(in_obj.get("action") or action_val)
                            )
                            title_val = SecretScrubber.scrub_string(
                                str(in_obj.get("title") or title_val)
                            )
                            summary_val = SecretScrubber.scrub_text_with_limit(
                                str(in_obj.get("summary") or ""),
                                max_bytes=MAX_PAYLOAD_BYTES,
                            ).text
                            raw_opts = in_obj.get("options")
                            if isinstance(raw_opts, list) and raw_opts:
                                options_val = [
                                    SecretScrubber.scrub_string(str(o))
                                    for o in raw_opts
                                    if str(o).strip()
                                ] or ["Approve", "Reject"]
                    except (json.JSONDecodeError, TypeError, ValueError):
                        pass

                if ev.output_summary_text:
                    try:
                        out_obj = json.loads(ev.output_summary_text)
                        if isinstance(out_obj, Mapping):
                            if out_obj.get("selected_option") is not None:
                                selected_opt = SecretScrubber.scrub_string(
                                    str(out_obj["selected_option"])
                                )
                            if out_obj.get("comment") is not None:
                                comment_val = SecretScrubber.scrub_text_with_limit(
                                    str(out_obj["comment"]),
                                    max_bytes=MAX_PAYLOAD_BYTES,
                                ).text
                    except (json.JSONDecodeError, TypeError, ValueError):
                        if not summary_val:
                            summary_val = SecretScrubber.scrub_text_with_limit(
                                ev.output_summary_text,
                                max_bytes=MAX_PAYLOAD_BYTES,
                            ).text

                store_rec = approval_records_by_id.get(ev.approval_request_id or "")
                if store_rec is not None:
                    if selected_opt is None and store_rec.selected_option:
                        selected_opt = SecretScrubber.scrub_string(store_rec.selected_option)
                    if comment_val is None and store_rec.comment:
                        comment_val = SecretScrubber.scrub_text_with_limit(
                            store_rec.comment,
                            max_bytes=MAX_PAYLOAD_BYTES,
                        ).text

                appr_status: Literal["pending", "approved", "rejected"] = (
                    ev.status
                    if ev.status in ("pending", "approved", "rejected")
                    else "pending"  # type: ignore[assignment]
                )
                appr_item = PersistedApprovalSummary(
                    sequence_no=max(1, int(ev.sequence_no or 1)),
                    approval_id=appr_id,
                    action=action_val,
                    title=title_val,
                    summary=summary_val,
                    options=options_val,
                    status=appr_status,
                    selected_option=selected_opt,
                    comment=comment_val,
                    truncated=bool(ev.truncated),
                    original_bytes=max(0, int(ev.original_bytes or 0)),
                    created_at=ev.created_at,
                    resolved_at=ev.resolved_at,
                )
                all_approvals.append(appr_item)
                if msg_id:
                    approvals_by_msg.setdefault(msg_id, []).append(appr_item)

        return tools_by_msg, approvals_by_msg, audit_by_msg_id, all_tools, all_approvals

    def build_session_audit(
        self,
        conversation: Conversation,
        *,
        project_id: str,
    ) -> SessionAuditResponse:
        """
        Query and second-pass scrub closed-set `SessionAuditResponse` (`extra='forbid'`)
        for `GET /api/chat/conversations/{conversation_id}/audit`.
        """
        turns = (
            self.db.query(ChatTurnAudit)
            .filter(
                ChatTurnAudit.conversation_id == conversation.id,
                ChatTurnAudit.project_id == project_id,
            )
            .order_by(ChatTurnAudit.turn_index.asc(), ChatTurnAudit.created_at.asc())
            .all()
        )
        events = (
            self.db.query(ChatTurnEvent)
            .filter(
                ChatTurnEvent.conversation_id == conversation.id,
                ChatTurnEvent.project_id == project_id,
            )
            .order_by(ChatTurnEvent.sequence_no.asc(), ChatTurnEvent.created_at.asc())
            .all()
        )
        self._sync_approval_events_from_store(conversation.id, project_id, events)

        events_by_turn: Dict[str, List[ChatTurnEventRecord]] = {}
        tool_call_count = 0
        approval_count = 0
        truncated_event_count = 0

        for ev in events:
            if ev.event_type == "tool_call":
                tool_call_count += 1
            elif ev.event_type == "approval":
                approval_count += 1

            in_payload = (
                SecretScrubber.scrub_text_with_limit(
                    ev.input_summary_json,
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
                if ev.input_summary_json is not None
                else None
            )
            out_payload = (
                SecretScrubber.scrub_text_with_limit(
                    ev.output_summary_text,
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
                if ev.output_summary_text is not None
                else None
            )
            ev_truncated = bool(
                ev.truncated
                or (in_payload and in_payload.truncated)
                or (out_payload and out_payload.truncated)
            )
            if ev_truncated:
                truncated_event_count += 1

            ev_type: Literal["tool_call", "approval", "error"] = (
                ev.event_type
                if ev.event_type in ("tool_call", "approval", "error")
                else "tool_call"  # type: ignore[assignment]
            )
            ev_status: Literal["running", "completed", "failed", "pending", "approved", "rejected"] = (
                ev.status
                if ev.status in ("running", "completed", "failed", "pending", "approved", "rejected")
                else "completed"  # type: ignore[assignment]
            )
            art_type: Optional[Literal["dataset", "script"]] = (
                ev.artifact_type
                if ev.artifact_type in ("dataset", "script")
                else None  # type: ignore[assignment]
            )
            rec = ChatTurnEventRecord(
                id=ev.id,
                turn_audit_id=ev.turn_audit_id,
                assistant_message_id=ev.assistant_message_id,
                sequence_no=max(1, int(ev.sequence_no or 1)),
                event_type=ev_type,
                tool_call_id=SecretScrubber.scrub_string(ev.tool_call_id) if ev.tool_call_id else None,
                approval_request_id=(
                    SecretScrubber.scrub_string(ev.approval_request_id)
                    if ev.approval_request_id
                    else None
                ),
                tool_name=SecretScrubber.scrub_string(ev.tool_name or "tool"),
                status=ev_status,
                input_summary_json=in_payload.text if in_payload is not None else None,
                output_summary_text=out_payload.text if out_payload is not None else None,
                duration_ms=max(0, int(ev.duration_ms)) if ev.duration_ms is not None else None,
                artifact_id=SecretScrubber.scrub_string(ev.artifact_id) if ev.artifact_id else None,
                artifact_type=art_type,
                truncated=ev_truncated,
                original_bytes=max(
                    int(ev.original_bytes or 0),
                    in_payload.original_bytes if in_payload else 0,
                    out_payload.original_bytes if out_payload else 0,
                ),
                created_at=ev.created_at,
                resolved_at=ev.resolved_at,
            )
            events_by_turn.setdefault(ev.turn_audit_id, []).append(rec)

        turn_records: List[ChatTurnAuditRecord] = []
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        total_latency = 0

        for t in turns:
            p_tok = max(0, int(t.prompt_tokens or 0))
            c_tok = max(0, int(t.completion_tokens or 0))
            tot_tok = max(0, int(t.total_tokens or 0))
            lat_ms = max(0, int(t.turn_latency_ms or 0))
            total_prompt += p_tok
            total_completion += c_tok
            total_tokens += tot_tok
            total_latency += lat_ms

            ds_ids, sc_ids = self._load_artifacts(t.artifact_ids_json)
            err_scrubbed = (
                SecretScrubber.scrub_text_with_limit(
                    t.error_summary,
                    max_bytes=MAX_PAYLOAD_BYTES,
                )
                if t.error_summary is not None
                else None
            )
            t_events = events_by_turn.get(t.id, [])
            turn_truncated = bool(
                t.payload_truncated
                or (err_scrubbed and err_scrubbed.truncated)
                or any(e.truncated for e in t_events)
            )
            # Count turn-level error summary truncation if no child event already accounted for it
            if turn_truncated and not any(e.truncated for e in t_events):
                truncated_event_count += 1

            t_status: Literal["completed", "error", "awaiting_approval"] = (
                t.status
                if t.status in ("completed", "error", "awaiting_approval")
                else "completed"  # type: ignore[assignment]
            )
            t_source: Literal["provider", "estimated"] = (
                "provider" if t.token_source == "provider" else "estimated"
            )
            safe_err_code = (
                normalize_error_code(t.error_code, default="OPENCODE_SESSION_ERROR")
                if t.error_code
                else None
            )

            turn_records.append(
                ChatTurnAuditRecord(
                    id=t.id,
                    project_id=project_id,
                    conversation_id=conversation.id,
                    user_message_id=t.user_message_id,
                    assistant_message_id=t.assistant_message_id,
                    turn_index=max(1, int(t.turn_index or 1)),
                    model_name=SecretScrubber.scrub_string(t.model_name or "unknown"),
                    execution_mode=SecretScrubber.scrub_string(t.execution_mode or "direct_llm"),
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    total_tokens=tot_tok,
                    token_source=t_source,
                    turn_latency_ms=lat_ms,
                    status=t_status,
                    artifacts=AuditArtifactRefs(dataset_ids=ds_ids, script_ids=sc_ids),
                    error_code=safe_err_code,
                    error_summary=err_scrubbed.text if err_scrubbed is not None else None,
                    payload_truncated=turn_truncated,
                    created_at=t.created_at,
                    completed_at=t.completed_at,
                    events=t_events,
                )
            )

        turn_count = len(turn_records)
        avg_latency = round(total_latency / turn_count) if turn_count > 0 else 0
        safe_title = (
            SecretScrubber.scrub_text_with_limit(conversation.title, max_bytes=1024).text
            if conversation.title
            else None
        )

        aggregate = SessionAuditAggregate(
            total_turns=turn_count,
            total_prompt_tokens=total_prompt,
            total_completion_tokens=total_completion,
            total_tokens=total_tokens,
            total_latency_ms=total_latency,
            average_latency_ms=avg_latency,
            tool_call_count=tool_call_count,
            approval_count=approval_count,
            truncated_event_count=truncated_event_count,
        )

        return SessionAuditResponse(
            conversation_id=conversation.id,
            project_id=project_id,
            conversation_title=safe_title,
            summary=aggregate,
            turns=turn_records,
        )

    def build_session_audit_export(
        self,
        conversation: Conversation,
        *,
        project_id: str,
    ) -> SessionAuditExportPayload:
        """Build closed-set `SessionAuditExportPayload` (`extra='forbid'`) for attachment download."""
        audit_resp = self.build_session_audit(conversation, project_id=project_id)
        payload = SessionAuditExportPayload(
            exported_at=_utc_now(),
            conversation_id=audit_resp.conversation_id,
            project_id=audit_resp.project_id,
            conversation_title=audit_resp.conversation_title,
            summary=audit_resp.summary,
            turns=audit_resp.turns,
        )
        # Re-validate closed-set schema after recursive SecretScrubber check on dumped dict
        scrubbed_dict = SecretScrubber.scrub_data(payload.model_dump(mode="json"))
        return SessionAuditExportPayload.model_validate(scrubbed_dict)
