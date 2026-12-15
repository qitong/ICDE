"""
SQLAlchemy ORM models for Cohort Inclusion/Exclusion Drafts and Partial-Date Manual Adjudications
(`PIS-F06` / `qitong/ICDE#6`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, TYPE_CHECKING
import uuid

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .dataset import Dataset, DatasetFile
    from .project import Project
    from .script import Script


def generate_uuid() -> str:
    return str(uuid.uuid4())


class CohortDraft(Base):
    """Project-scoped structured inclusion/exclusion cohort draft bound to a source dataset file."""

    __tablename__ = "cohort_drafts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dataset_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("dataset_files.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    subject_key: Mapped[str] = mapped_column(String(255), nullable=False)

    # Canonical normalized criteria list (all inclusions first, then all exclusions)
    criteria_json: Mapped[List[Dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    nl_prompt: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # "draft" | "confirmed"
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    confirmed_dataset_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True,
    )
    confirmed_script_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("scripts.id", ondelete="SET NULL"),
        nullable=True,
    )
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    adjudications: Mapped[List["CohortDateAdjudication"]] = relationship(
        "CohortDateAdjudication",
        back_populates="draft",
        cascade="all, delete-orphan",
    )
    project: Mapped[Optional["Project"]] = relationship("Project")
    source_dataset: Mapped[Optional["Dataset"]] = relationship(
        "Dataset",
        foreign_keys=[dataset_id],
    )
    source_file: Mapped[Optional["DatasetFile"]] = relationship(
        "DatasetFile",
        foreign_keys=[file_id],
    )
    confirmed_dataset: Mapped[Optional["Dataset"]] = relationship(
        "Dataset",
        foreign_keys=[confirmed_dataset_id],
    )
    confirmed_script: Mapped[Optional["Script"]] = relationship(
        "Script",
        foreign_keys=[confirmed_script_id],
    )


class CohortDateAdjudication(Base):
    """
    Per-subject manual adjudication record for incomplete/partial clinical dates in a cohort draft step.

    Automatically invalidated whenever `step_signature_sha256` or the subject's live `raw_date_value`
    changes so stale decisions are never silently carried across threshold/column/data edits.
    """

    __tablename__ = "cohort_date_adjudications"
    __table_args__ = (
        UniqueConstraint(
            "draft_id",
            "step_id",
            "subject_id",
            name="uq_cohort_draft_step_subject",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    draft_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("cohort_drafts.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_id: Mapped[str] = mapped_column(String(128), nullable=False)
    step_signature_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(255), nullable=False)
    column_name: Mapped[str] = mapped_column(String(255), nullable=False)
    raw_date_value: Mapped[str] = mapped_column(String(255), nullable=False)

    # "pass_step" | "exclude_at_step"
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    adjudicated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    draft: Mapped["CohortDraft"] = relationship("CohortDraft", back_populates="adjudications")
