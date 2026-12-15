"""
SQLAlchemy ORM models for project-scoped clinical Protocol & SAP Reference Documents
and Heading-Aware Structured Reference Sections (`PIS-F15` / `qitong/ICDE#15`).
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional, TYPE_CHECKING
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .project import Project


def generate_uuid() -> str:
    return str(uuid.uuid4())


class ReferenceDocument(Base):
    """Project-scoped clinical reference document (`.md`, `.txt`, `.pdf`, `.docx`)."""

    __tablename__ = "reference_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    section_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    has_text_layer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    parse_status: Mapped[str] = mapped_column(String(32), nullable=False, default="parsed")
    parse_warning: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    project: Mapped[Optional["Project"]] = relationship("Project")
    sections: Mapped[List["ReferenceSection"]] = relationship(
        "ReferenceSection",
        back_populates="reference",
        cascade="all, delete-orphan",
        order_by="ReferenceSection.section_index",
    )


class ReferenceSection(Base):
    """Bounded chapter/clause section extracted from a `ReferenceDocument` for TOC & local BM25."""

    __tablename__ = "reference_sections"
    __table_args__ = (
        UniqueConstraint(
            "reference_id",
            "section_index",
            name="uq_reference_sections_ref_idx",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    reference_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("reference_documents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    section_index: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    section_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    heading_title: Mapped[str] = mapped_column(String(512), nullable=False)
    section_path: Mapped[str] = mapped_column(Text, nullable=False)
    page_start: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    page_end: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    reference: Mapped["ReferenceDocument"] = relationship(
        "ReferenceDocument",
        back_populates="sections",
    )
