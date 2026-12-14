import hashlib
import uuid
from datetime import datetime
from typing import List, Optional, TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .dataset import Dataset
    from .project import Project


def generate_uuid() -> str:
    return str(uuid.uuid4())


def compute_code_sha256(code: Optional[str]) -> str:
    """Compute canonical 64-char lowercase hex SHA-256 over UTF-8 script code."""
    return hashlib.sha256((code or "").encode("utf-8")).hexdigest()


def compute_code_line_count(code: Optional[str]) -> int:
    """Return non-negative line count of script source code."""
    return len((code or "").splitlines())


def compute_code_byte_length(code: Optional[str]) -> int:
    """Return non-negative UTF-8 byte length of script source code."""
    return len((code or "").encode("utf-8"))


class Script(Base):
    """Script model for storing reusable data transformation scripts scoped by project_id."""
    __tablename__ = "scripts"
    __table_args__ = (
        Index(
            "uq_scripts_project_name",
            "project_id",
            "name",
            unique=True,
            sqlite_where=text("project_id IS NOT NULL"),
        ),
        Index(
            "uq_scripts_unassigned_name",
            "name",
            unique=True,
            sqlite_where=text("project_id IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)

    # Project workspace association (NULL = legacy unassigned asset requiring manual assignment)
    project_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )

    # Identification (unique per project_id, or unique among unassigned project_id IS NULL)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)

    # Description for LLM matching
    description: Mapped[str] = mapped_column(Text, nullable=False)
    keywords: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON array

    # Code
    language: Mapped[str] = mapped_column(String(20), default="python")
    code: Mapped[str] = mapped_column(Text, nullable=False)

    # Input/Output specification (legacy, kept for backward compatibility)
    input_requirements: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    output_description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Structured metadata for LLM tool calling
    parameters_schema: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    returns_schema: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    functions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    use_cases: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    example_calls: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON

    # Origin
    created_by: Mapped[str] = mapped_column(String(50), default="user")  # user | llm
    created_from_prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Usage statistics
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Versioning & content-addressed revision tracking (PIS-F18 / ICDE#18)
    version: Mapped[int] = mapped_column(Integer, default=1)
    current_revision_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    code_sha256: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    parent_script_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("scripts.id", ondelete="SET NULL"),
        nullable=True
    )

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    project: Mapped[Optional["Project"]] = relationship(
        "Project",
        back_populates="scripts"
    )

    datasets: Mapped[List["Dataset"]] = relationship(
        "Dataset",
        back_populates="script"
    )

    parent_script: Mapped[Optional["Script"]] = relationship(
        "Script",
        remote_side=[id],
        backref="child_scripts"
    )

    revisions: Mapped[List["ScriptRevision"]] = relationship(
        "ScriptRevision",
        back_populates="script",
        cascade="all, delete-orphan",
        order_by="desc(ScriptRevision.revision_number)",
    )


class ScriptRevision(Base):
    """
    Append-only immutable content-addressed revision snapshot of a `Script` (`qitong/ICDE#18`).

    Note: `code` is strictly restricted to same-project local editor preview/diff/rollback APIs
    and MUST NEVER be queried or serialized into external `manifest.json` exports (`#19` boundary).
    """
    __tablename__ = "script_revisions"
    __table_args__ = (
        UniqueConstraint(
            "script_id",
            "revision_number",
            name="uq_script_revisions_script_rev",
        ),
        Index("ix_script_revisions_project_id", "project_id"),
        Index("ix_script_revisions_script_id", "script_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    script_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("scripts.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    code_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    byte_length: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    change_kind: Mapped[str] = mapped_column(String(20), default="initial", nullable=False)
    source_revision_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    script: Mapped["Script"] = relationship("Script", back_populates="revisions")
