"""
Immutable content-addressed ScriptRevision service, deterministic Myers line-level diff,
append-only rollback, and derived `DatasetLineage` script-version locking (`qitong/ICDE#18`).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import difflib
from typing import Dict, List, Optional, Set, Tuple
import uuid

from fastapi.responses import JSONResponse
from sqlalchemy import event, inspect as sa_inspect
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models.dataset import Dataset
from ..models.lineage import DatasetLineage
from ..models.script import (
    Script,
    ScriptRevision,
    compute_code_byte_length,
    compute_code_line_count,
    compute_code_sha256,
)
from ..schemas.script import (
    LockedDerivedDatasetRef,
    ScriptDiffLineEnding,
    ScriptDiffLineItem,
    ScriptRevisionChangeKind,
    ScriptRevisionDetailResponse,
    ScriptRevisionDiffResponse,
    ScriptRevisionSummaryResponse,
    ScriptResponse,
    ScriptRollbackResponse,
)

_LISTENERS_REGISTERED = False
_MYERS_EXACT_LINE_THRESHOLD = 4000


class ScriptRevisionNotFoundError(Exception):
    """Raised when a requested `revision_number` does not exist for the target script."""

    code = "SCRIPT_REVISION_NOT_FOUND"

    def __init__(self, script_id: str, revision_number: int) -> None:
        self.script_id = script_id
        self.revision_number = revision_number
        detail = (
            f"SCRIPT_REVISION_NOT_FOUND: Revision v{revision_number} does not exist "
            f"for script '{script_id}'"
        )
        super().__init__(detail)
        self.detail = detail

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={
                "detail": self.detail,
                "code": self.code,
            },
        )


def _normalize_change_kind(raw_kind: Optional[str]) -> ScriptRevisionChangeKind:
    val = (raw_kind or "").strip().lower()
    if val == "edit":
        return "edit"
    if val == "rollback":
        return "rollback"
    return "initial"


def _split_line_content_and_ending(raw_line: str) -> Tuple[str, ScriptDiffLineEnding]:
    """Strip trailing CR/LF from a `splitlines(keepends=True)` token and classify its terminator."""
    if raw_line.endswith("\r\n"):
        return raw_line[:-2], "crlf"
    if raw_line.endswith("\n"):
        return raw_line[:-1], "lf"
    if raw_line.endswith("\r"):
        return raw_line[:-1], "cr"
    return raw_line, "none"


def _make_diff_line_item(
    *,
    tag: str,
    old_line_no: Optional[int],
    new_line_no: Optional[int],
    raw_line: str,
) -> ScriptDiffLineItem:
    content, ending = _split_line_content_and_ending(raw_line)
    return ScriptDiffLineItem(
        tag=tag,  # type: ignore[arg-type]
        old_line_no=old_line_no,
        new_line_no=new_line_no,
        content=content,
        line_ending=ending,
    )


def compute_myers_line_diff(
    old_code: str,
    new_code: str,
) -> Tuple[int, int, int, List[ScriptDiffLineItem]]:
    """
    Compute deterministic line-by-line diff over `splitlines(keepends=True)` tokens using
    Eugene Myers' O(ND) shortest-edit-script algorithm (with `difflib.SequenceMatcher(..., autojunk=False)`
    fallback for huge files).

    Because `"".join(s.splitlines(keepends=True)) == s` is exact for every string `s`, diffing
    `keepends=True` lines guarantees `added_lines + removed_lines > 0` whenever `old_code != new_code`
    (including trailing EOF newline additions/removals `"a\\n"` vs `"a"`, `""` vs `"\\n"`, and
    CRLF vs LF line-ending changes).

    Returns `(added_lines, removed_lines, unchanged_lines, lines)`.
    """
    a = (old_code or "").splitlines(keepends=True)
    b = (new_code or "").splitlines(keepends=True)
    n = len(a)
    m = len(b)

    if n == 0 and m == 0:
        return 0, 0, 0, []
    if n == 0:
        items = [
            _make_diff_line_item(
                tag="insert",
                old_line_no=None,
                new_line_no=j + 1,
                raw_line=b[j],
            )
            for j in range(m)
        ]
        return m, 0, 0, items
    if m == 0:
        items = [
            _make_diff_line_item(
                tag="delete",
                old_line_no=i + 1,
                new_line_no=None,
                raw_line=a[i],
            )
            for i in range(n)
        ]
        return 0, n, 0, items

    if n + m > _MYERS_EXACT_LINE_THRESHOLD:
        return _compute_difflib_line_diff(a, b)

    max_d = n + m
    v: Dict[int, int] = {1: 0}
    trace: List[Dict[int, int]] = []
    found_d = max_d

    for d in range(0, max_d + 1):
        trace.append(dict(v))
        for k in range(-d, d + 1, 2):
            if k == -d or (k != d and v.get(k - 1, -1) < v.get(k + 1, -1)):
                x = v[k + 1]
            else:
                x = v[k - 1] + 1
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x += 1
                y += 1
            v[k] = x
            if x >= n and y >= m:
                found_d = d
                break
        else:
            continue
        break

    rev_items: List[ScriptDiffLineItem] = []
    x = n
    y = m
    for d in range(found_d, 0, -1):
        v_prev = trace[d]
        k = x - y
        if k == -d or (k != d and v_prev.get(k - 1, -1) < v_prev.get(k + 1, -1)):
            prev_k = k + 1
        else:
            prev_k = k - 1
        prev_x = v_prev[prev_k]
        prev_y = prev_x - prev_k

        while x > prev_x and y > prev_y:
            x -= 1
            y -= 1
            rev_items.append(
                _make_diff_line_item(
                    tag="equal",
                    old_line_no=x + 1,
                    new_line_no=y + 1,
                    raw_line=a[x],
                )
            )

        if x == prev_x:
            y -= 1
            rev_items.append(
                _make_diff_line_item(
                    tag="insert",
                    old_line_no=None,
                    new_line_no=y + 1,
                    raw_line=b[y],
                )
            )
        else:
            x -= 1
            rev_items.append(
                _make_diff_line_item(
                    tag="delete",
                    old_line_no=x + 1,
                    new_line_no=None,
                    raw_line=a[x],
                )
            )

    while x > 0 and y > 0:
        x -= 1
        y -= 1
        rev_items.append(
            _make_diff_line_item(
                tag="equal",
                old_line_no=x + 1,
                new_line_no=y + 1,
                raw_line=a[x],
            )
        )

    rev_items.reverse()
    added = sum(1 for item in rev_items if item.tag == "insert")
    removed = sum(1 for item in rev_items if item.tag == "delete")
    unchanged = sum(1 for item in rev_items if item.tag == "equal")
    return added, removed, unchanged, rev_items


def _compute_difflib_line_diff(
    a: List[str],
    b: List[str],
) -> Tuple[int, int, int, List[ScriptDiffLineItem]]:
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    items: List[ScriptDiffLineItem] = []
    added = 0
    removed = 0
    unchanged = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                items.append(
                    _make_diff_line_item(
                        tag="equal",
                        old_line_no=i1 + offset + 1,
                        new_line_no=j1 + offset + 1,
                        raw_line=a[i1 + offset],
                    )
                )
                unchanged += 1
        elif tag in ("delete", "replace"):
            for idx in range(i1, i2):
                items.append(
                    _make_diff_line_item(
                        tag="delete",
                        old_line_no=idx + 1,
                        new_line_no=None,
                        raw_line=a[idx],
                    )
                )
                removed += 1
            if tag == "replace":
                for jdx in range(j1, j2):
                    items.append(
                        _make_diff_line_item(
                            tag="insert",
                            old_line_no=None,
                            new_line_no=jdx + 1,
                            raw_line=b[jdx],
                        )
                    )
                    added += 1
        elif tag == "insert":
            for jdx in range(j1, j2):
                items.append(
                    _make_diff_line_item(
                        tag="insert",
                        old_line_no=None,
                        new_line_no=jdx + 1,
                        raw_line=b[jdx],
                    )
                )
                added += 1
    return added, removed, unchanged, items


class ScriptRevisionService:
    """Service managing immutable `ScriptRevision` chains, Myers diffs, and append-only rollbacks."""

    @staticmethod
    def build_revision_entity(
        *,
        script_id: str,
        project_id: Optional[str],
        revision_number: int,
        code: str,
        change_kind: ScriptRevisionChangeKind,
        source_revision_number: Optional[int] = None,
        created_at: Optional[datetime] = None,
    ) -> ScriptRevision:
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

    @classmethod
    def ensure_initial_revision(cls, db: Session, script: Script) -> ScriptRevision:
        """
        Ensure `script` has at least one `ScriptRevision` (`v1`, `change_kind="initial"`),
        idempotently backfilling legacy rows if needed. Returns the latest revision.
        """
        if not script.id:
            script.id = str(uuid.uuid4())

        latest = (
            db.query(ScriptRevision)
            .filter(ScriptRevision.script_id == script.id)
            .order_by(ScriptRevision.revision_number.desc())
            .first()
        )
        if latest is not None:
            actual_sha = compute_code_sha256(script.code)
            if actual_sha != latest.code_sha256:
                next_rev_num = latest.revision_number + 1
                reconciled_rev = cls.build_revision_entity(
                    script_id=script.id,
                    project_id=script.project_id,
                    revision_number=next_rev_num,
                    code=script.code or "",
                    change_kind="edit",
                    source_revision_number=None,
                )
                script.current_revision_number = next_rev_num
                script.code_sha256 = reconciled_rev.code_sha256
                db.add(reconciled_rev)
                db.flush()
                return reconciled_rev
            script.current_revision_number = latest.revision_number
            script.code_sha256 = latest.code_sha256
            return latest

        for pending in db.new:
            if isinstance(pending, ScriptRevision) and pending.script_id == script.id:
                return pending

        initial = cls.build_revision_entity(
            script_id=script.id,
            project_id=script.project_id,
            revision_number=1,
            code=script.code or "",
            change_kind="initial",
            source_revision_number=None,
            created_at=script.created_at or datetime.utcnow(),
        )
        script.current_revision_number = 1
        script.code_sha256 = initial.code_sha256
        db.add(initial)
        db.flush()
        return initial

    @classmethod
    def record_edit_if_changed(
        cls,
        db: Session,
        script: Script,
        new_code: Optional[str],
    ) -> Tuple[ScriptRevision, bool]:
        """
        Append immutable `v_{N+1}` (`change_kind="edit"`) strictly when `new_code` differs
        from the latest persisted revision's `code`. Never mutates existing `ScriptRevision` rows.

        Returns `(effective_latest_revision, appended_new_revision)`.
        """
        latest = cls.ensure_initial_revision(db, script)
        if new_code is None or new_code == latest.code:
            script.current_revision_number = latest.revision_number
            script.code_sha256 = latest.code_sha256
            return latest, False

        next_rev_num = latest.revision_number + 1
        edit_rev = cls.build_revision_entity(
            script_id=script.id,
            project_id=script.project_id,
            revision_number=next_rev_num,
            code=new_code,
            change_kind="edit",
            source_revision_number=None,
        )
        script.code = new_code
        script.current_revision_number = next_rev_num
        script.code_sha256 = edit_rev.code_sha256
        script.updated_at = datetime.utcnow()
        db.add(edit_rev)
        return edit_rev, True

    @classmethod
    def _collect_locked_datasets_by_revision(
        cls,
        db: Session,
        script: Script,
    ) -> Dict[int, List[LockedDerivedDatasetRef]]:
        """
        Collect all same-project derived datasets locked to each revision of `script`.
        """
        result: Dict[int, List[LockedDerivedDatasetRef]] = defaultdict(list)
        if not script.project_id:
            return result

        rows = (
            db.query(DatasetLineage, Dataset)
            .join(Dataset, Dataset.id == DatasetLineage.child_id)
            .filter(
                DatasetLineage.script_id == script.id,
                Dataset.project_id == script.project_id,
            )
            .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
            .all()
        )
        seen_per_rev: Dict[int, Set[str]] = defaultdict(set)
        for lin, child_ds in rows:
            rev_num = lin.script_revision_number
            if rev_num is None or rev_num < 1:
                continue
            if child_ds.id in seen_per_rev[rev_num]:
                continue
            seen_per_rev[rev_num].add(child_ds.id)
            result[rev_num].append(
                LockedDerivedDatasetRef(
                    dataset_id=child_ds.id,
                    dataset_name=child_ds.name,
                    lineage_id=lin.id,
                    locked_at=lin.created_at or child_ds.created_at,
                )
            )
        return result

    @classmethod
    def list_revisions(
        cls,
        db: Session,
        script: Script,
    ) -> List[ScriptRevisionSummaryResponse]:
        """Return immutable revisions ordered by `revision_number DESC` with locked dataset badges."""
        cls.ensure_initial_revision(db, script)
        revisions = (
            db.query(ScriptRevision)
            .filter(ScriptRevision.script_id == script.id)
            .order_by(ScriptRevision.revision_number.desc())
            .all()
        )
        locked_map = cls._collect_locked_datasets_by_revision(db, script)
        current_rev_num = script.current_revision_number or (
            revisions[0].revision_number if revisions else 1
        )
        return [
            ScriptRevisionSummaryResponse(
                id=rev.id,
                script_id=rev.script_id,
                project_id=rev.project_id,
                revision_number=rev.revision_number,
                code_sha256=rev.code_sha256,
                line_count=rev.line_count,
                byte_length=rev.byte_length,
                change_kind=_normalize_change_kind(rev.change_kind),
                source_revision_number=rev.source_revision_number,
                is_current=(rev.revision_number == current_rev_num),
                locked_datasets=locked_map.get(rev.revision_number, []),
                created_at=rev.created_at,
            )
            for rev in revisions
        ]

    @classmethod
    def _get_revision_or_raise(
        cls,
        db: Session,
        script: Script,
        revision_number: int,
    ) -> ScriptRevision:
        cls.ensure_initial_revision(db, script)
        if revision_number < 1:
            raise ScriptRevisionNotFoundError(script.id, revision_number)
        rev = (
            db.query(ScriptRevision)
            .filter(
                ScriptRevision.script_id == script.id,
                ScriptRevision.revision_number == revision_number,
            )
            .first()
        )
        if rev is None:
            raise ScriptRevisionNotFoundError(script.id, revision_number)
        return rev

    @classmethod
    def get_revision_detail(
        cls,
        db: Session,
        script: Script,
        revision_number: int,
    ) -> ScriptRevisionDetailResponse:
        rev = cls._get_revision_or_raise(db, script, revision_number)
        locked_map = cls._collect_locked_datasets_by_revision(db, script)
        current_rev_num = script.current_revision_number or 1
        return ScriptRevisionDetailResponse(
            id=rev.id,
            script_id=rev.script_id,
            project_id=rev.project_id,
            revision_number=rev.revision_number,
            code=rev.code,
            code_sha256=rev.code_sha256,
            line_count=rev.line_count,
            byte_length=rev.byte_length,
            change_kind=_normalize_change_kind(rev.change_kind),
            source_revision_number=rev.source_revision_number,
            is_current=(rev.revision_number == current_rev_num),
            locked_datasets=locked_map.get(rev.revision_number, []),
            created_at=rev.created_at,
        )

    @classmethod
    def diff_revisions(
        cls,
        db: Session,
        script: Script,
        from_revision: int,
        to_revision: int,
    ) -> ScriptRevisionDiffResponse:
        from_rev = cls._get_revision_or_raise(db, script, from_revision)
        to_rev = cls._get_revision_or_raise(db, script, to_revision)
        added, removed, unchanged, lines = compute_myers_line_diff(
            from_rev.code,
            to_rev.code,
        )
        from_has_eof_nl = bool(from_rev.code) and from_rev.code.endswith(("\n", "\r"))
        to_has_eof_nl = bool(to_rev.code) and to_rev.code.endswith(("\n", "\r"))
        return ScriptRevisionDiffResponse(
            script_id=script.id,
            project_id=script.project_id or "",
            from_revision=from_rev.revision_number,
            to_revision=to_rev.revision_number,
            from_sha256=from_rev.code_sha256,
            to_sha256=to_rev.code_sha256,
            added_lines=added,
            removed_lines=removed,
            unchanged_lines=unchanged,
            eof_newline_changed=(from_has_eof_nl != to_has_eof_nl),
            lines=lines,
        )

    @classmethod
    def rollback_to_revision(
        cls,
        db: Session,
        script: Script,
        target_revision: int,
    ) -> ScriptRollbackResponse:
        """
        Append-only rollback: read `target_revision` snapshot, create a brand-new `v_{max+1}`
        (`change_kind="rollback"`, `source_revision_number=target_revision`), and update `Script`
        in one atomic transaction without modifying or truncating `v1..v_{max}`.
        """
        target_rev = cls._get_revision_or_raise(db, script, target_revision)
        latest_rev = (
            db.query(ScriptRevision)
            .filter(ScriptRevision.script_id == script.id)
            .order_by(ScriptRevision.revision_number.desc())
            .first()
        )
        max_rev_num = latest_rev.revision_number if latest_rev is not None else 1
        new_rev_num = max_rev_num + 1
        now = datetime.utcnow()

        rollback_rev = cls.build_revision_entity(
            script_id=script.id,
            project_id=script.project_id,
            revision_number=new_rev_num,
            code=target_rev.code,
            change_kind="rollback",
            source_revision_number=target_rev.revision_number,
            created_at=now,
        )
        script.code = target_rev.code
        script.current_revision_number = new_rev_num
        script.code_sha256 = rollback_rev.code_sha256
        script.updated_at = now
        db.add(rollback_rev)
        db.commit()
        db.refresh(script)
        db.refresh(rollback_rev)

        locked_map = cls._collect_locked_datasets_by_revision(db, script)
        rev_detail = ScriptRevisionDetailResponse(
            id=rollback_rev.id,
            script_id=rollback_rev.script_id,
            project_id=rollback_rev.project_id,
            revision_number=rollback_rev.revision_number,
            code=rollback_rev.code,
            code_sha256=rollback_rev.code_sha256,
            line_count=rollback_rev.line_count,
            byte_length=rollback_rev.byte_length,
            change_kind="rollback",
            source_revision_number=target_rev.revision_number,
            is_current=True,
            locked_datasets=locked_map.get(rollback_rev.revision_number, []),
            created_at=rollback_rev.created_at,
        )
        return ScriptRollbackResponse(
            script=ScriptResponse.from_orm(script),
            revision=rev_detail,
            revision_number=rollback_rev.revision_number,
            code_sha256=rollback_rev.code_sha256,
            change_kind="rollback",
            source_revision_number=target_rev.revision_number,
        )

    @classmethod
    def lock_dataset_lineage_to_script(
        cls,
        db: Session,
        *,
        child_dataset_id: str,
        script: Script,
        commit: bool = True,
    ) -> None:
        """
        Explicitly freeze `(script.current_revision_number, script.code_sha256)` onto any
        `DERIVED_FROM` `DatasetLineage` edge pointing to `child_dataset_id` via `script.id`.
        """
        latest_rev = cls.ensure_initial_revision(db, script)
        frozen_rev_num = script.current_revision_number or latest_rev.revision_number
        frozen_sha = script.code_sha256 or latest_rev.code_sha256

        edges = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == child_dataset_id,
                DatasetLineage.script_id == script.id,
            )
            .all()
        )
        updated = False
        for edge in edges:
            if (
                edge.script_revision_number != frozen_rev_num
                or edge.script_code_sha256 != frozen_sha
            ):
                edge.script_revision_number = frozen_rev_num
                edge.script_code_sha256 = frozen_sha
                updated = True
        if updated and commit:
            db.commit()


def _resolve_script_in_session(session: Session, script_id: str) -> Optional[Script]:
    for pending in session.new:
        if isinstance(pending, Script) and pending.id == script_id:
            return pending
    with session.no_autoflush:
        return session.query(Script).filter(Script.id == script_id).first()


def _on_session_before_flush(session: Session, flush_context, instances) -> None:  # noqa: ANN001
    """
    Idempotent ORM lifecycle hook guaranteeing:
    1. Every newly inserted `Script` gets `current_revision_number=1`, `code_sha256`, and an
       immutable `v1` `ScriptRevision` (`change_kind="initial"`) in the same transaction.
    2. Reassigning a legacy unassigned `Script.project_id` propagates `project_id` to its revisions.
    3. Every newly created `DatasetLineage` (or re-derived edge whose `script_id` changed) with a
       non-null `script_id` freezes that script's exact `(current_revision_number, code_sha256)`
       at derivation time — covering `ScriptExecutor.execute_and_save`, `/api/datasets/{id}/derive`,
       `/api/scripts/{id}/run`, MCP `icde_derive_dataset`, and `SYN-LINEAGE-DEMO` with zero edits
       to `datasets.py` or `script_executor.py`.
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
                rev_v1 = ScriptRevisionService.build_revision_entity(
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
                    rev_v1 = ScriptRevisionService.build_revision_entity(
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
                    drift_rev = ScriptRevisionService.build_revision_entity(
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
