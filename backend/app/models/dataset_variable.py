import uuid
from datetime import datetime
from typing import Dict, List, Optional, TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

if TYPE_CHECKING:
    from .dataset import Dataset, DatasetFile


def generate_uuid() -> str:
    return str(uuid.uuid4())


class DatasetVariable(Base):
    """Clinical codebook & manual data-type override overlay per dataset tabular file column."""

    __tablename__ = "dataset_variables"
    __table_args__ = (
        UniqueConstraint("dataset_id", "file_id", "column_name", name="uq_dataset_file_column"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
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
    column_name: Mapped[str] = mapped_column(String(255), nullable=False)
    column_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    inferred_data_type: Mapped[str] = mapped_column(String(32), nullable=False)
    effective_data_type: Mapped[str] = mapped_column(String(32), nullable=False)
    is_type_overridden: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    label: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    unit: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    clinical_role: Mapped[str] = mapped_column(String(64), nullable=False, default="general")

    value_labels: Mapped[Optional[Dict[str, str]]] = mapped_column(JSON, nullable=True)
    missing_codes: Mapped[List[str]] = mapped_column(JSON, nullable=False, default=list)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    dataset: Mapped["Dataset"] = relationship("Dataset", back_populates="variables")
    file: Mapped["DatasetFile"] = relationship("DatasetFile", back_populates="variables")
