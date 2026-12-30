"""
Immutable content-addressed ScriptRevision service, deterministic Myers line-level diff,
append-only rollback, and derived `DatasetLineage` script-version locking (`qitong/ICDE#18`).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import difflib
from pathlib import Path
import shutil
from typing import Dict, List, Optional, Set, Tuple
import uuid

from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..harness.workspace_guard import WorkspaceGuard
from ..models.dataset import Dataset
from ..models.lineage import DatasetLineage
from ..models.script import (
    Script,
    ScriptRevision,
    build_script_revision_entity,
    compute_code_sha256,
    register_script_revision_orm_listeners,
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
from .script_executor import ExecutionResult, ScriptExecutor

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
        return build_script_revision_entity(
            script_id=script_id,
            project_id=project_id,
            revision_number=revision_number,
            code=code,
            change_kind=change_kind,
            source_revision_number=source_revision_number,
            created_at=created_at,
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
    ) -> int:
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
                DatasetLineage.relationship == "DERIVED_FROM",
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
        return len(edges)

    @classmethod
    def execute_and_save_locked(
        cls,
        db: Session,
        *,
        script: Script,
        source_dataset: Dataset,
        output_name: str,
        output_dir: Path,
        executor: ScriptExecutor,
        dataset_id: Optional[str] = None,
        input_path_override: Optional[Path] = None,
        commit: bool = True,
    ) -> ExecutionResult:
        """Create the revision, derived dataset, and lineage lock in one DB transaction.

        Cohort confirmation owns a larger transaction and passes ``commit=False``. On any
        failure here, discard both the pending rows and the newly written output directory.
        """
        result: Optional[ExecutionResult] = None
        try:
            cls.ensure_initial_revision(db, script)
            result = executor.execute_and_save(
                script=script,
                source_dataset=source_dataset,
                output_name=output_name,
                output_dir=output_dir,
                db=db,
                dataset_id=dataset_id,
                input_path_override=input_path_override,
                commit=False,
            )
            if not result.success or result.dataset is None:
                db.rollback()
                return result

            locked_edges = cls.lock_dataset_lineage_to_script(
                db,
                child_dataset_id=result.dataset.id,
                script=script,
                commit=False,
            )
            if locked_edges != 1:
                raise RuntimeError(
                    f"Expected one locked DERIVED_FROM lineage edge, got {locked_edges}"
                )
            db.flush()
            if commit:
                db.commit()
        except Exception:
            db.rollback()
            if result is not None and result.dataset is not None:
                dataset_dir = Path(output_dir) / result.dataset.id
                WorkspaceGuard.unlock_for_deletion(dataset_dir)
                if dataset_dir.exists():
                    shutil.rmtree(dataset_dir)
            raise

        if commit:
            db.refresh(result.dataset)
        return result

    @classmethod
    async def execute_and_save_locked_async(
        cls,
        db: Session,
        *,
        script: Script,
        source_dataset: Dataset,
        output_name: str,
        output_dir: Path,
        executor: ScriptExecutor,
        dataset_id: Optional[str] = None,
        input_path_override: Optional[Path] = None,
        commit: bool = True,
    ) -> ExecutionResult:
        """Lock revision and lineage atomically while offloading child execution.

        ORM and output writes stay on the request thread. Cohort confirmation owns its
        larger transaction and passes ``commit=False``.
        """
        result: Optional[ExecutionResult] = None
        try:
            cls.ensure_initial_revision(db, script)
            result = await executor.execute_and_save_async(
                script=script,
                source_dataset=source_dataset,
                output_name=output_name,
                output_dir=output_dir,
                db=db,
                dataset_id=dataset_id,
                input_path_override=input_path_override,
                commit=False,
            )
            if not result.success or result.dataset is None:
                db.rollback()
                return result

            locked_edges = cls.lock_dataset_lineage_to_script(
                db,
                child_dataset_id=result.dataset.id,
                script=script,
                commit=False,
            )
            if locked_edges != 1:
                raise RuntimeError(
                    f"Expected one locked DERIVED_FROM lineage edge, got {locked_edges}"
                )
            db.flush()
            if commit:
                db.commit()
        except Exception:
            db.rollback()
            if result is not None and result.dataset is not None:
                dataset_dir = Path(output_dir) / result.dataset.id
                WorkspaceGuard.unlock_for_deletion(dataset_dir)
                if dataset_dir.exists():
                    shutil.rmtree(dataset_dir)
            raise

        if commit:
            db.refresh(result.dataset)
        return result
