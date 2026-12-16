import uuid
import enum
from datetime import datetime
from sqlalchemy import String, Integer, Text, DateTime, ForeignKey, Boolean, Enum
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import Optional, List, TYPE_CHECKING

from .base import Base

if TYPE_CHECKING:
    from .script import Script
    from .project import Project
    from .dataset_variable import DatasetVariable


def generate_uuid() -> str:
    return str(uuid.uuid4())


class DatasetType(enum.Enum):
    """Dataset type enumeration."""
    RAW = "RAW"          # Original uploaded data
    DERIVED = "DERIVED"  # Derived from another dataset via script


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    type: Mapped[DatasetType] = mapped_column(
        Enum(DatasetType),
        default=DatasetType.RAW,
        nullable=False
    )

    # Project association
    project_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True
    )

    # Hierarchical organization (Study > Version)
    study_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    version_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    # Version lineage (time dimension)
    parent_dataset_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True
    )

    # Derivation lineage (logic dimension)
    source_dataset_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="SET NULL"),
        nullable=True
    )
    script_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("scripts.id", ondelete="SET NULL"),
        nullable=True
    )

    # CRF information
    crf_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    crf_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    # Data structure
    patient_id_column: Mapped[Optional[str]] = mapped_column(String(100), default="SUBJID")
    row_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    column_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    # Version diff (JSON string)
    diff_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Status
    is_stale: Mapped[bool] = mapped_column(Boolean, default=False)
    stale_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Manual upload flag (for derived datasets created by user upload, not script)
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False)

    # Storage
    folder_path: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    total_size: Mapped[int] = mapped_column(Integer, default=0)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    files: Mapped[List["DatasetFile"]] = relationship(
        "DatasetFile",
        back_populates="dataset",
        cascade="all, delete-orphan"
    )

    variables: Mapped[List["DatasetVariable"]] = relationship(
        "DatasetVariable",
        back_populates="dataset",
        cascade="all, delete-orphan"
    )

    parent_dataset: Mapped[Optional["Dataset"]] = relationship(
        "Dataset",
        remote_side=[id],
        foreign_keys=[parent_dataset_id],
        backref="child_versions"
    )

    source_dataset: Mapped[Optional["Dataset"]] = relationship(
        "Dataset",
        remote_side=[id],
        foreign_keys=[source_dataset_id],
        backref="derived_datasets"
    )

    script: Mapped[Optional["Script"]] = relationship(
        "Script",
        back_populates="datasets"
    )

    project: Mapped[Optional["Project"]] = relationship(
        "Project",
        back_populates="datasets"
    )

    @property
    def primary_file(self) -> Optional["DatasetFile"]:
        """Return primary parsed file if present, otherwise first uploaded file."""
        try:
            ordered = sorted(
                list(self.files or []),
                key=lambda f: (
                    0 if f.parse_status == "parsed" else 1,
                    f.created_at or datetime.min,
                    f.id or "",
                ),
            )
            return ordered[0] if ordered else None
        except Exception:
            return None

    @property
    def parse_status(self) -> Optional[str]:
        pf = self.primary_file
        return pf.parse_status if pf is not None else None

    @property
    def parse_error(self) -> Optional[str]:
        pf = self.primary_file
        return pf.parse_error if pf is not None else None

    @property
    def column_labels(self) -> dict[str, Optional[str]]:
        """Merged CDISC intrinsic variable labels and `#17` DatasetVariable label overlays."""
        pf = self.primary_file
        if pf is None:
            return {}
        merged = dict(pf.column_labels)
        try:
            for var in self.variables or []:
                if var.file_id == pf.id and var.column_name:
                    if var.label is not None and var.label.strip():
                        merged[var.column_name] = var.label
                    elif var.column_name not in merged:
                        merged[var.column_name] = None
        except Exception:
            pass
        return merged


class DatasetFile(Base):
    __tablename__ = "dataset_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=generate_uuid)
    dataset_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("datasets.id", ondelete="CASCADE"),
        nullable=False
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), nullable=False)  # csv, xlsx, xls, sas7bdat, xpt, parquet
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    row_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    column_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    column_info: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON string
    parse_status: Mapped[str] = mapped_column(String(20), default="pending")
    parse_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relationship
    dataset: Mapped["Dataset"] = relationship("Dataset", back_populates="files")
    variables: Mapped[List["DatasetVariable"]] = relationship(
        "DatasetVariable",
        back_populates="file",
        cascade="all, delete-orphan"
    )

    @property
    def column_labels(self) -> dict[str, Optional[str]]:
        """Extract per-column variable labels stored in `column_info` JSON + `#17` overlays."""
        import json

        labels: dict[str, Optional[str]] = {}
        if self.column_info:
            try:
                parsed = json.loads(self.column_info)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict) and item.get("name"):
                            raw_lbl = item.get("label")
                            clean_lbl = (
                                str(raw_lbl).strip()
                                if isinstance(raw_lbl, str) and raw_lbl.strip()
                                else None
                            )
                            labels[str(item["name"])] = clean_lbl
            except Exception:
                pass
        try:
            for var in self.variables or []:
                if var.column_name and var.label is not None and var.label.strip():
                    labels[var.column_name] = var.label
        except Exception:
            pass
        return labels


from .lineage import DatasetLineage  # noqa: F401
