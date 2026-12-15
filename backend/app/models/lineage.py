"""
Explicit dataset lineage edge model with immutable derived script revision locking (`qitong/ICDE#18`).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


def _generate_uuid() -> str:
    return str(uuid.uuid4())


class DatasetLineage(Base):
    """
    Explicit hop-by-hop lineage tracking between datasets.

    When a derived dataset edge is created via a transformation `Script`,
    `script_revision_number` and `script_code_sha256` permanently freeze the exact
    script revision and 64-hex UTF-8 SHA-256 fingerprint active at derivation time,
    even if the script is subsequently edited (`v2`), rolled back (`v3`), or deleted.
    """

    __tablename__ = "dataset_lineage"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_generate_uuid)
    parent_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
    )
    child_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False,
    )
    relationship: Mapped[str] = mapped_column(String(50), nullable=False)  # VERSION_OF, DERIVED_FROM
    script_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("scripts.id", ondelete="SET NULL"),
        nullable=True,
    )
    script_revision_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    script_code_sha256: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
