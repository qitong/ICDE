"""SQLite-backed store for Human-in-the-loop clinical `ApprovalCheckpoint` records."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import Column, String, Text, text
from sqlalchemy.orm import Session

from app.models.base import Base
from app.models.chat import Conversation
from app.services.secret_scrubber import MAX_PAYLOAD_BYTES, SecretScrubber
from .events import ApprovalCheckpoint, ApprovalStatus, utc_now_iso


class ApprovalProjectScopeRequiredError(PermissionError):
    """Raised when reading or resolving an approval checkpoint without an explicit `project_id`."""

    code = "PROJECT_SCOPE_REQUIRED"


class CrossProjectApprovalAccessError(PermissionError):
    """Raised when an approval checkpoint does not belong to the requested `project_id`."""

    code = "CROSS_PROJECT_APPROVAL_ACCESS_DENIED"


def _require_approval_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise ApprovalProjectScopeRequiredError(
            "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for harness approval operations"
        )
    return normalized


def _scrub_checkpoint_options(options: Optional[List[str]]) -> List[str]:
    cleaned: List[str] = []
    for opt in options or ["Approve", "Reject"]:
        raw_opt = str(opt).strip()
        if not raw_opt:
            continue
        safe_opt = SecretScrubber.scrub_text_with_limit(raw_opt, max_bytes=4096).text.strip()
        if safe_opt:
            cleaned.append(safe_opt)
    return cleaned or ["Approve", "Reject"]


class HarnessApprovalRecord(Base):
    """Persisted approval checkpoint row shared across FastAPI and `icde-mcp`."""

    __tablename__ = "harness_approvals"

    approval_id = Column(String(64), primary_key=True)
    project_id = Column(String(36), nullable=True, index=True)
    action = Column(String(120), nullable=False)
    title = Column(String(255), nullable=False)
    summary = Column(Text, nullable=False)
    options_json = Column(Text, nullable=False)
    status = Column(String(32), nullable=False, default="pending")
    selected_option = Column(String(255), nullable=True)
    comment = Column(Text, nullable=True)
    conversation_id = Column(String(36), nullable=True)
    session_id = Column(String(128), nullable=True)
    permission_id = Column(String(128), nullable=True)
    created_at = Column(String(64), nullable=False)
    resolved_at = Column(String(64), nullable=True)


class ApprovalStore:
    """CRUD helper for `ApprovalCheckpoint` records with automatic table & column migration."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._ensure_table()

    def _ensure_table(self) -> None:
        bind = self.db.get_bind()
        HarnessApprovalRecord.__table__.create(bind=bind, checkfirst=True)
        if bind.dialect.name == "sqlite":
            with bind.begin() as conn:
                cols = [
                    row[1]
                    for row in conn.execute(
                        text("PRAGMA table_info('harness_approvals')")
                    ).fetchall()
                ]
                if "project_id" not in cols:
                    conn.execute(
                        text("ALTER TABLE harness_approvals ADD COLUMN project_id VARCHAR(36)")
                    )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_harness_approvals_project_id "
                        "ON harness_approvals (project_id)"
                    )
                )

    def _resolve_owning_project_id(self, row: HarnessApprovalRecord) -> Optional[str]:
        direct_pid = (row.project_id or "").strip()
        if direct_pid:
            return direct_pid
        if row.conversation_id:
            conv = (
                self.db.query(Conversation)
                .filter(Conversation.id == row.conversation_id)
                .first()
            )
            if conv and (conv.project_id or "").strip():
                return conv.project_id.strip()
        return None

    def _to_checkpoint(self, row: HarnessApprovalRecord) -> ApprovalCheckpoint:
        try:
            raw_options = json.loads(row.options_json) if row.options_json else ["Approve", "Reject"]
            if not isinstance(raw_options, list):
                raw_options = ["Approve", "Reject"]
        except json.JSONDecodeError:
            raw_options = ["Approve", "Reject"]

        safe_options = _scrub_checkpoint_options([str(o) for o in raw_options])

        status_val: ApprovalStatus = "pending"
        if row.status in ("pending", "approved", "rejected"):
            status_val = row.status  # type: ignore[assignment]

        safe_action = (
            SecretScrubber.scrub_string(str(row.action or "clinical_confirmation").strip())[:120]
            or "clinical_confirmation"
        )
        safe_title = (
            SecretScrubber.scrub_string(str(row.title or "Confirmation Required").strip())[:255]
            or "Confirmation Required"
        )
        safe_summary = SecretScrubber.scrub_text_with_limit(
            row.summary or "",
            max_bytes=MAX_PAYLOAD_BYTES,
        ).text
        safe_selected = (
            SecretScrubber.scrub_string(row.selected_option)[:255]
            if row.selected_option is not None
            else None
        )
        safe_comment = (
            SecretScrubber.scrub_text_with_limit(
                row.comment,
                max_bytes=MAX_PAYLOAD_BYTES,
            ).text
            if row.comment is not None
            else None
        )

        return ApprovalCheckpoint(
            approval_id=row.approval_id,
            project_id=self._resolve_owning_project_id(row),
            action=safe_action,
            title=safe_title,
            summary=safe_summary,
            options=safe_options,
            status=status_val,
            selected_option=safe_selected,
            comment=safe_comment,
            conversation_id=row.conversation_id,
            session_id=row.session_id,
            permission_id=row.permission_id,
            created_at=row.created_at,
            resolved_at=row.resolved_at,
        )

    def create(
        self,
        *,
        action: str,
        title: str,
        summary: str,
        options: Optional[List[str]] = None,
        approval_id: Optional[str] = None,
        project_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        session_id: Optional[str] = None,
        permission_id: Optional[str] = None,
    ) -> ApprovalCheckpoint:
        """
        Persist a new `pending` approval checkpoint bound to its owning `project_id`.
        Dual-layer scrubs `action`, `title`, `summary`, and `options` BEFORE writing to SQLite.
        """
        safe_options = _scrub_checkpoint_options(options)
        safe_action = (
            SecretScrubber.scrub_string(str(action or "clinical_confirmation").strip())[:120]
            or "clinical_confirmation"
        )
        safe_title = (
            SecretScrubber.scrub_string(str(title or "Confirmation Required").strip())[:255]
            or "Confirmation Required"
        )
        safe_summary = SecretScrubber.scrub_text_with_limit(
            str(summary or ""),
            max_bytes=MAX_PAYLOAD_BYTES,
        ).text
        safe_options_json = SecretScrubber.scrub_json_with_limit(
            safe_options,
            max_bytes=MAX_PAYLOAD_BYTES,
        ).text

        resolved_pid = (project_id or "").strip() or None
        if resolved_pid is None and conversation_id:
            conv = (
                self.db.query(Conversation)
                .filter(Conversation.id == conversation_id)
                .first()
            )
            if conv and (conv.project_id or "").strip():
                resolved_pid = conv.project_id.strip()

        required_pid = _require_approval_project_scope(resolved_pid)

        created_at = utc_now_iso()
        record = HarnessApprovalRecord(
            approval_id=approval_id or f"appr_{uuid.uuid4().hex[:12]}",
            project_id=required_pid,
            action=safe_action,
            title=safe_title,
            summary=safe_summary,
            options_json=safe_options_json,
            status="pending",
            conversation_id=conversation_id,
            session_id=session_id,
            permission_id=permission_id,
            created_at=created_at,
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return self._to_checkpoint(record)

    def get(
        self,
        approval_id: str,
        *,
        project_id: Optional[str] = None,
    ) -> Optional[ApprovalCheckpoint]:
        """
        Fetch an approval checkpoint by ID within mandatory `project_id` scope.
        Fails closed if `project_id` is omitted (`PROJECT_SCOPE_REQUIRED`) or does not match
        the checkpoint's owning project (`CROSS_PROJECT_APPROVAL_ACCESS_DENIED`).
        """
        required_pid = _require_approval_project_scope(project_id)
        row = (
            self.db.query(HarnessApprovalRecord)
            .filter(HarnessApprovalRecord.approval_id == approval_id)
            .first()
        )
        if not row:
            return None

        owning_pid = self._resolve_owning_project_id(row)
        if owning_pid != required_pid:
            raise CrossProjectApprovalAccessError(
                "CROSS_PROJECT_APPROVAL_ACCESS_DENIED (CONVERSATION_PROJECT_MISMATCH): "
                "Approval checkpoint does not belong to requested project_id"
            )
        return self._to_checkpoint(row)

    def resolve(
        self,
        approval_id: str,
        *,
        decision: ApprovalStatus,
        selected_option: Optional[str] = None,
        comment: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> ApprovalCheckpoint:
        """
        Resolve an existing checkpoint as `approved` or `rejected` within mandatory `project_id`.
        Scrubs `selected_option` and `comment` BEFORE writing to SQLite.
        """
        required_pid = _require_approval_project_scope(project_id)
        row = (
            self.db.query(HarnessApprovalRecord)
            .filter(HarnessApprovalRecord.approval_id == approval_id)
            .first()
        )
        if not row:
            raise KeyError(f"Approval checkpoint not found: {approval_id}")

        owning_pid = self._resolve_owning_project_id(row)
        if owning_pid != required_pid:
            raise CrossProjectApprovalAccessError(
                "CROSS_PROJECT_APPROVAL_ACCESS_DENIED (CONVERSATION_PROJECT_MISMATCH): "
                "Approval checkpoint does not belong to requested project_id"
            )

        if row.project_id is None:
            row.project_id = required_pid
        row.status = decision
        if selected_option is not None:
            row.selected_option = SecretScrubber.scrub_string(str(selected_option))[:255]
        elif row.selected_option is None:
            row.selected_option = "Approve" if decision == "approved" else "Reject"
        if comment is not None:
            row.comment = SecretScrubber.scrub_text_with_limit(
                str(comment),
                max_bytes=MAX_PAYLOAD_BYTES,
            ).text
        row.resolved_at = datetime.now(timezone.utc).isoformat()

        self.db.commit()
        self.db.refresh(row)
        return self._to_checkpoint(row)
