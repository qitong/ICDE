import hashlib
import uuid
from datetime import datetime
from typing import List, Optional, Set, Tuple, TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect as sa_inspect,
    text,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from .base import Base
from .lineage import DatasetLineage

if TYPE_CHECKING:
    from .dataset import Dataset
    from .project import Project

_LISTENERS_REGISTERED = False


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


def build_script_revision_entity(
    *,
    script_id: str,
    project_id: Optional[str],
    revision_number: int,
    code: str,
    change_kind: str,
    source_revision_number: Optional[int] = None,
    created_at: Optional[datetime] = None,
) -> ScriptRevision:
    """Construct an immutable `ScriptRevision` entity purely from model-tier primitives."""
    sha = compute_code_sha256(code)
    return ScriptRevision(
        id=str(uuid.uuid4()),
        script_id=script_id,
        project_id=project_id,
        revision_number=revision_number,
        code=code,
        code_sha256=sha,
        line_count=compute_code_line_count(code),
        byte_length=compute_code_byte_length(code),
        change_kind=change_kind,
        source_revision_number=source_revision_number,
        created_at=created_at or datetime.utcnow(),
    )


def _resolve_script_in_session(session: Session, script_id: str) -> Optional[Script]:
    for pending in session.new:
        if isinstance(pending, Script) and pending.id == script_id:
            return pending
    with session.no_autoflush:
        return session.query(Script).filter(Script.id == script_id).first()


def _on_session_before_flush(session: Session, flush_context, instances) -> None:  # noqa: ANN001
    """
    Model-tier SQLAlchemy `Session.before_flush` hook (zero `app.services`/`app.schemas` imports):
    1. Ensures every newly inserted `Script` gets `current_revision_number=1`, `code_sha256`,
       and an immutable `v1` `ScriptRevision` (`change_kind="initial"`).
    2. Reconciles any out-of-band `Script.code` mutation by appending `v_{max+1}` (`change_kind="edit"`)
       and propagates `project_id` assignment across revisions.
    3. Freezes `(current_revision_number, code_sha256)` onto newly created or re-bound `DatasetLineage`
       edges carrying a non-null `script_id`.
    """
    has_relevant_new = any(
        isinstance(obj, (Script, DatasetLineage)) and obj not in session.deleted
        for obj in session.new
    )
    has_relevant_dirty = any(
        isinstance(obj, (Script, DatasetLineage)) and obj not in session.deleted
        for obj in session.dirty
    )
    if not has_relevant_new and not has_relevant_dirty:
        return

    queued_revs: Set[Tuple[str, int]] = {
        (obj.script_id, obj.revision_number)
        for obj in session.new
        if isinstance(obj, ScriptRevision) and obj.script_id and obj.revision_number
    }

    # 1. New Script rows -> populate sha256 & queue initial v1 ScriptRevision if not already queued
    new_scripts = [
        obj for obj in list(session.new) if isinstance(obj, Script) and obj not in session.deleted
    ]
    for sc in new_scripts:
        if not sc.id:
            sc.id = str(uuid.uuid4())
        sha = compute_code_sha256(sc.code)
        sc.code_sha256 = sha
        if not sc.current_revision_number or sc.current_revision_number < 1:
            sc.current_revision_number = 1

        if (sc.id, 1) not in queued_revs:
            table_ready = True
            existing_v1 = None
            try:
                with session.no_autoflush:
                    existing_v1 = (
                        session.query(ScriptRevision.id)
                        .filter(
                            ScriptRevision.script_id == sc.id,
                            ScriptRevision.revision_number == 1,
                        )
                        .first()
                    )
            except OperationalError:
                table_ready = False
            if table_ready and existing_v1 is None:
                rev_v1 = build_script_revision_entity(
                    script_id=sc.id,
                    project_id=sc.project_id,
                    revision_number=1,
                    code=sc.code or "",
                    change_kind="initial",
                    source_revision_number=None,
                    created_at=sc.created_at or datetime.utcnow(),
                )
                session.add(rev_v1)
                queued_revs.add((sc.id, 1))

    # 2. Dirty Script rows -> reconcile out-of-band code drift via append-only revision & sync project_id
    queued_script_ids: Set[str] = {
        obj.script_id
        for obj in session.new
        if isinstance(obj, ScriptRevision) and obj.script_id
    }
    dirty_scripts = [
        obj
        for obj in list(session.dirty)
        if isinstance(obj, Script) and obj not in session.deleted
    ]
    for sc in dirty_scripts:
        actual_sha = compute_code_sha256(sc.code)
        sc.code_sha256 = actual_sha
        if not sc.current_revision_number or sc.current_revision_number < 1:
            sc.current_revision_number = 1
        insp = sa_inspect(sc)
        if sc.id and sc.id not in queued_script_ids:
            try:
                with session.no_autoflush:
                    latest_rev = (
                        session.query(ScriptRevision)
                        .filter(ScriptRevision.script_id == sc.id)
                        .order_by(ScriptRevision.revision_number.desc())
                        .first()
                    )
                if latest_rev is None:
                    rev_v1 = build_script_revision_entity(
                        script_id=sc.id,
                        project_id=sc.project_id,
                        revision_number=1,
                        code=sc.code or "",
                        change_kind="initial",
                        source_revision_number=None,
                        created_at=sc.created_at or datetime.utcnow(),
                    )
                    sc.current_revision_number = 1
                    sc.code_sha256 = rev_v1.code_sha256
                    session.add(rev_v1)
                    queued_script_ids.add(sc.id)
                elif latest_rev.code_sha256 != actual_sha:
                    next_rev_num = latest_rev.revision_number + 1
                    drift_rev = build_script_revision_entity(
                        script_id=sc.id,
                        project_id=sc.project_id,
                        revision_number=next_rev_num,
                        code=sc.code or "",
                        change_kind="edit",
                        source_revision_number=None,
                    )
                    sc.current_revision_number = next_rev_num
                    sc.code_sha256 = drift_rev.code_sha256
                    session.add(drift_rev)
                    queued_script_ids.add(sc.id)
                else:
                    sc.current_revision_number = latest_rev.revision_number
            except OperationalError:
                pass
        if insp.attrs.project_id.history.has_changes() and sc.project_id is not None:
            try:
                with session.no_autoflush:
                    revs = (
                        session.query(ScriptRevision)
                        .filter(ScriptRevision.script_id == sc.id)
                        .all()
                    )
                for rev in revs:
                    rev.project_id = sc.project_id
            except OperationalError:
                pass

    # 3. New / re-bound DatasetLineage rows -> freeze `(current_revision_number, code_sha256)`
    new_lineages = [
        obj
        for obj in list(session.new)
        if isinstance(obj, DatasetLineage) and obj not in session.deleted
    ]
    for lin in new_lineages:
        if lin.script_id and (
            lin.script_revision_number is None or not lin.script_code_sha256
        ):
            target_script = _resolve_script_in_session(session, lin.script_id)
            if target_script is not None:
                if lin.script_revision_number is None:
                    lin.script_revision_number = target_script.current_revision_number or 1
                if not lin.script_code_sha256:
                    lin.script_code_sha256 = (
                        target_script.code_sha256
                        or compute_code_sha256(target_script.code)
                    )

    dirty_lineages = [
        obj
        for obj in list(session.dirty)
        if isinstance(obj, DatasetLineage) and obj not in session.deleted
    ]
    for lin in dirty_lineages:
        insp = sa_inspect(lin)
        if insp.attrs.script_id.history.has_changes() and lin.script_id:
            target_script = _resolve_script_in_session(session, lin.script_id)
            if target_script is not None:
                lin.script_revision_number = target_script.current_revision_number or 1
                lin.script_code_sha256 = (
                    target_script.code_sha256
                    or compute_code_sha256(target_script.code)
                )


def register_script_revision_orm_listeners() -> None:
    """Idempotently attach SQLAlchemy `Session.before_flush` hook once per process."""
    global _LISTENERS_REGISTERED
    if _LISTENERS_REGISTERED:
        return
    event.listen(Session, "before_flush", _on_session_before_flush)
    _LISTENERS_REGISTERED = True


register_script_revision_orm_listeners()
