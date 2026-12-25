"""Project-scoped F10-R1a report drafts and verified source snapshots."""

from datetime import datetime
import uuid

from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[str] = mapped_column(String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    cohort_draft_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    file_id: Mapped[str] = mapped_column(String(36), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    locale: Mapped[str] = mapped_column(String(2), nullable=False)
    table1_request: Mapped[dict] = mapped_column(JSON, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    source_digest: Mapped[str] = mapped_column(String(71), nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    binding_allowances: Mapped[dict] = mapped_column(JSON, nullable=False)
    binding_sequence: Mapped[list] = mapped_column(JSON, nullable=False)
    verified_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    template_version: Mapped[str] = mapped_column(String(64), nullable=False)
    format_version: Mapped[str] = mapped_column(String(64), nullable=False, default="f10-display-v1")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
