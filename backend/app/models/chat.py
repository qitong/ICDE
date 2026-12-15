"""Chat models for conversation persistence and LLM settings."""

from datetime import datetime, timezone
from sqlalchemy import Column, String, Text, DateTime, Boolean, ForeignKey, Integer, Index
from sqlalchemy.orm import relationship
from .base import Base
import uuid


class Conversation(Base):
    """Model for storing chat conversations."""
    __tablename__ = "conversations"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String(255), nullable=True)  # Auto-generated from first message
    project_id = Column(String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    # Relationships
    messages = relationship("ChatMessage", back_populates="conversation", cascade="all, delete-orphan")
    turn_audits = relationship("ChatTurnAudit", back_populates="conversation", cascade="all, delete-orphan")
    turn_events = relationship("ChatTurnEvent", back_populates="conversation", cascade="all, delete-orphan")
    project = relationship("Project")


class ChatMessage(Base):
    """Model for storing individual chat messages."""
    __tablename__ = "chat_messages"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    conversation_id = Column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    role = Column(String(20), nullable=False)  # "user" | "assistant" | "system"
    content = Column(Text, nullable=False)
    mentions = Column(Text, nullable=True)  # JSON: [{type, id, path}]
    provider = Column(String(50), nullable=True)  # LLM provider used (openai, claude, etc.)
    model = Column(String(100), nullable=True)  # Specific model used
    tokens_used = Column(Integer, nullable=True)  # Token usage for billing tracking
    status = Column(String(20), default="success")  # "success" | "error"
    error_code = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    execution_mode = Column(String(64), nullable=True)  # "opencode_harness" | "direct_llm_fallback"
    degraded_reason = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # Relationships
    conversation = relationship("Conversation", back_populates="messages")


class LLMSetting(Base):
    """Model for storing LLM provider settings with encrypted API keys."""
    __tablename__ = "llm_settings"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    provider = Column(String(50), nullable=False, unique=True)  # "openai" | "claude" | "gemini" | "kimi"
    display_name = Column(String(100), nullable=False)  # Human-readable name
    api_key_encrypted = Column(Text, nullable=True)  # Fernet encrypted API key
    api_base_url = Column(String(500), nullable=True)  # Custom API base URL (for Kimi, etc.)
    model = Column(String(100), nullable=False)  # Default model to use
    is_default = Column(Boolean, default=False)  # Is this the default provider?
    enabled = Column(Boolean, default=True)  # Is this provider enabled?
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class ChatTurnAudit(Base):
    """Per-turn local observability summary (tokens, end-to-end latency, artifacts, and scrubbed error)."""
    __tablename__ = "chat_turn_audits"
    __table_args__ = (
        Index("ix_chat_turn_audits_conv_turn", "conversation_id", "turn_index"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id = Column(
        String(36),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_message_id = Column(
        String(36),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
    )
    assistant_message_id = Column(
        String(36),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    turn_index = Column(Integer, nullable=False, default=1)
    model_name = Column(String(120), nullable=False, default="unknown")
    execution_mode = Column(String(64), nullable=False, default="direct_llm")
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    total_tokens = Column(Integer, nullable=False, default=0)
    token_source = Column(String(32), nullable=False, default="estimated")  # "provider" | "estimated"
    turn_latency_ms = Column(Integer, nullable=False, default=0)
    status = Column(String(32), nullable=False, default="completed")  # "completed" | "error" | "awaiting_approval"
    artifact_ids_json = Column(Text, nullable=False, default='{"dataset_ids": [], "script_ids": []}')
    error_code = Column(String(64), nullable=True)
    error_summary = Column(Text, nullable=True)
    payload_truncated = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime, nullable=True)

    # Relationships
    conversation = relationship("Conversation", back_populates="turn_audits")
    events = relationship(
        "ChatTurnEvent",
        back_populates="turn_audit",
        cascade="all, delete-orphan",
        order_by="ChatTurnEvent.sequence_no",
    )


class ChatTurnEvent(Base):
    """Structured tool-call, clinical approval, and error event trajectory row scoped to project_id."""
    __tablename__ = "chat_turn_events"
    __table_args__ = (
        Index("ix_chat_turn_events_conv_seq", "conversation_id", "sequence_no"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id = Column(
        String(36),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    turn_audit_id = Column(
        String(36),
        ForeignKey("chat_turn_audits.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assistant_message_id = Column(
        String(36),
        ForeignKey("chat_messages.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sequence_no = Column(Integer, nullable=False, default=1)
    event_type = Column(String(32), nullable=False)  # "tool_call" | "approval" | "error"
    tool_call_id = Column(String(128), nullable=True, index=True)
    approval_request_id = Column(String(128), nullable=True, index=True)
    tool_name = Column(String(120), nullable=False)
    status = Column(String(32), nullable=False)  # "running" | "completed" | "failed" | "pending" | "approved" | "rejected"
    input_summary_json = Column(Text, nullable=True)
    output_summary_text = Column(Text, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    artifact_id = Column(String(64), nullable=True)
    artifact_type = Column(String(32), nullable=True)  # "dataset" | "script"
    truncated = Column(Boolean, nullable=False, default=False)
    original_bytes = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    resolved_at = Column(DateTime, nullable=True)

    # Relationships
    conversation = relationship("Conversation", back_populates="turn_events")
    turn_audit = relationship("ChatTurnAudit", back_populates="events")
