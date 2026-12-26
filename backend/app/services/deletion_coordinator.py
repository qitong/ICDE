"""
Unified 3-Phase Crash-Safe DeletionCoordinator for projects and single datasets.

Protocol (`DELETE /api/projects/{id}` and `DELETE /api/datasets/{id}`):
1. Pre-Check & Snapshot (prior to creating `.deleting/<op_id>/`):
   - Strictly confine every target `folder_path` inside `UPLOAD_DIR` (never equal to `UPLOAD_DIR`,
     never inside `.deleting/`, never outside `UPLOAD_DIR`) by walking path components with `lstat`
     without following symlinks, and reject any symlink component or symlink inside the dataset tree.
   - Verify every existing target dataset directory shares `st_dev` with `UPLOAD_DIR` / `.deleting/`.
   - Snapshot all `RAW` file SHA-256 digests and POSIX modes BEFORE creating `.deleting/<op_id>/`
     so a read/hash error never leaves an orphan manifestless staging directory.
2. Phase 1 (`state="staging"`):
   - Create `<UPLOAD_DIR>/.deleting/<op_id>/`, atomically persist `manifest.json` via sibling temp
     file + `fsync(tmp_fd)` + `os.replace` + `fsync(dir_fd)`, and atomically move target directories
     into `.deleting/<op_id>/<dataset_id>` via `os.replace` (re-validating no-symlink + confinement
     immediately before `os.replace`) without unlocking `0o444` `RAW` files.
   - Propagate all file and directory `fsync` `OSError`s (never swallow durability failures).
3. Phase 2 (`state="db_committing"`):
   - Atomically persist manifest state + `fsync`, delete SQLite records, and call `db.commit()`.
   - On any `db.commit()` exception, call `db.rollback()`, prevalidate all staged hashes & paths
     before any reverse move, restore staged directories with `0o444/0o555` + SHA-256 verification,
     or preserve `.deleting/<op_id>/` with `state="quarantined_alert"` if prevalidation/recovery fails.
4. Phase 3 (`state="purging"`):
   - Atomically persist manifest state + `fsync`, revalidate staged path confinement & no-symlinks,
     unlock staged directories via `WorkspaceGuard.unlock_for_deletion`, physically purge via
     `shutil.rmtree`, remove `manifest.json` + `.deleting/<op_id>/`, and `fsync` parent directory.
   - Returns HTTP 204 ONLY when all 3 phases and durability `fsync`s succeed.
5. Crash Reconciliation (`reconcile_staged_deletions`):
   - Scans `<UPLOAD_DIR>/.deleting/*/manifest.json` on startup or on-demand.
   - Completes physical purge if DB rows were committed.
   - If uncommitted, prevalidates EVERY entry (staged tree exists with zero symlinks, `original_path`
     is confined in `UPLOAD_DIR` with zero symlinks and does not exist, and EVERY staged `RAW` file
     SHA-256 matches `manifest.json`) BEFORE performing ANY reverse `os.replace`. On any prevalidation
     or restore failure, performs ZERO reverse moves (or halts safely), leaves staged bytes and
     `manifest.json` intact in `.deleting/<op_id>/`, atomically marks `state="quarantined_alert"`,
     and emits an explicit `QUARANTINED_ALERT` log.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from fastapi.responses import JSONResponse
from sqlalchemy import inspect as sa_inspect, or_
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import app.config as app_config
from app.harness.approval_store import HarnessApprovalRecord
from app.harness.workspace_guard import WorkspaceGuard
from app.models.chat import ChatMessage, ChatTurnAudit, ChatTurnEvent, Conversation
from app.models.cohort import CohortDateAdjudication, CohortDraft
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.models.project import Project
from app.models.governance_audit import GovernanceAuditEvent
from app.models.reference import ReferenceDocument, ReferenceSection
from app.models.report import Report
from app.models.script import Script, ScriptRevision

logger = logging.getLogger(__name__)

RAW_FILE_LOCK_MODE = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
RAW_DIR_LOCK_MODE = (
    stat.S_IRUSR
    | stat.S_IXUSR
    | stat.S_IRGRP
    | stat.S_IXGRP
    | stat.S_IROTH
    | stat.S_IXOTH
)  # 0o555


class ManifestDurabilityError(OSError):
    """Raised when `manifest.json` or its parent directory cannot be durably `fsync`ed."""


@dataclass(frozen=True)
class RollbackOutcome:
    """Result of rolling back staged directories after a pre-commit failure."""

    status: str
    manifest_persisted: Optional[bool] = None
    durability_error: Optional[str] = None


class DeletionError(Exception):
    """Structured error raised when any phase of 3-phase deletion fails closed."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        detail: str,
        op_id: Optional[str] = None,
        reconciliation_status: Optional[str] = None,
        manifest_persisted: Optional[bool] = None,
        durability_error: Optional[str] = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.op_id = op_id
        self.reconciliation_status = reconciliation_status
        self.manifest_persisted = manifest_persisted
        self.durability_error = durability_error

    def to_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "detail": self.detail,
            "code": self.code,
        }
        if self.op_id is not None:
            payload["op_id"] = self.op_id
        if self.reconciliation_status is not None:
            payload["reconciliation_status"] = self.reconciliation_status
        if self.manifest_persisted is not None:
            payload["manifest_persisted"] = self.manifest_persisted
        if self.durability_error is not None:
            payload["durability_error"] = self.durability_error
        return payload

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.to_payload())


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fsync_directory(dir_path: Path) -> None:
    """Flush directory metadata entry changes to disk on POSIX filesystems (never swallows OSError)."""
    dir_fd = os.open(str(dir_path), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _write_and_fsync_manifest(manifest_path: Path, manifest: Dict[str, Any]) -> None:
    """
    Atomically persist `manifest.json` by writing a sibling temp file, `fsync(tmp_fd)`,
    `os.replace(tmp_path, manifest_path)`, and `fsync(parent_dir_fd)`.
    Propagates any file or directory `OSError`.
    """
    manifest["updated_at"] = _utc_now_iso()
    serialized = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    parent_dir = manifest_path.parent
    tmp_path = parent_dir / f"{manifest_path.name}.tmp.{uuid.uuid4().hex}"

    tmp_fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    closed = False
    try:
        view = memoryview(serialized)
        offset = 0
        while offset < len(view):
            written = os.write(tmp_fd, view[offset:])
            if written <= 0:
                raise OSError("Short write while writing temporary deletion manifest")
            offset += written
        os.fsync(tmp_fd)
        os.close(tmp_fd)
        closed = True
        os.replace(str(tmp_path), str(manifest_path))
    except Exception:
        if not closed:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        try:
            if os.path.lexists(str(tmp_path)):
                os.unlink(str(tmp_path))
        except OSError:
            pass
        raise

    _fsync_directory(parent_dir)


def _cleanup_manifest_temp_files(op_dir: Path) -> None:
    """Remove any leftover `manifest.json.tmp.*` sibling files inside `op_dir`."""
    try:
        if not op_dir.exists() or not op_dir.is_dir():
            return
        for child in op_dir.iterdir():
            if child.name.startswith("manifest.json.tmp."):
                try:
                    os.unlink(str(child))
                except OSError:
                    pass
    except OSError:
        pass


def _try_cleanup_empty_deleting_root(staging_parent: Path) -> None:
    """Remove `<UPLOAD_DIR>/.deleting` if completely empty so clean deletes leave zero residue."""
    try:
        if (
            os.path.lexists(str(staging_parent))
            and not os.path.islink(str(staging_parent))
            and staging_parent.is_dir()
            and not any(staging_parent.iterdir())
        ):
            os.rmdir(staging_parent)
    except OSError:
        pass


def _resolve_upload_root(upload_dir: Union[str, Path]) -> Tuple[str, Path]:
    """
    Validate that `upload_dir` itself is not a symlink and return `(raw_upload_abs, upload_real)`.
    System ancestor symlinks ABOVE `upload_dir` (e.g., macOS `/var` -> `/private/var`) are resolved
    in `upload_real`, while symlinks AT or BELOW `upload_dir` are strictly forbidden.
    """
    raw_upload_abs = os.path.abspath(os.path.expanduser(os.fspath(upload_dir)))
    if os.path.islink(raw_upload_abs):
        raise DeletionError(
            status_code=409,
            code="SYMLINK_PATH_FORBIDDEN",
            detail=f"SYMLINK_PATH_FORBIDDEN: UPLOAD_DIR '{raw_upload_abs}' must not be a symlink.",
        )
    upload_real = Path(os.path.realpath(raw_upload_abs))
    return raw_upload_abs, upload_real


def _assert_no_symlinks_in_tree(dir_path: Path) -> None:
    """
    Walk `dir_path` recursively using `lstat` / `os.scandir(..., follow_symlinks=False)`
    and reject ANY symlink (root, subdirectory, file, or broken symlink).
    """
    root_st = os.lstat(str(dir_path))
    if stat.S_ISLNK(root_st.st_mode):
        raise DeletionError(
            status_code=409,
            code="SYMLINK_PATH_FORBIDDEN",
            detail=f"SYMLINK_PATH_FORBIDDEN: Dataset directory '{dir_path}' is a symlink.",
        )
    if not stat.S_ISDIR(root_st.st_mode):
        raise DeletionError(
            status_code=409,
            code="INVALID_DATASET_DIRECTORY",
            detail=f"INVALID_DATASET_DIRECTORY: Expected directory at '{dir_path}'.",
        )

    stack: List[Path] = [dir_path]
    while stack:
        current = stack.pop()
        with os.scandir(str(current)) as it:
            for entry in it:
                entry_st = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(entry_st.st_mode):
                    raise DeletionError(
                        status_code=409,
                        code="SYMLINK_PATH_FORBIDDEN",
                        detail=(
                            f"SYMLINK_PATH_FORBIDDEN: Symlink '{entry.path}' detected inside "
                            f"dataset directory '{dir_path}'."
                        ),
                    )
                if stat.S_ISDIR(entry_st.st_mode):
                    stack.append(Path(entry.path))


def _validate_confined_dataset_path(
    raw_folder_str: str,
    raw_upload_abs: str,
    upload_real: Path,
    *,
    allow_in_deleting: bool = False,
    expected_op_id: Optional[str] = None,
    require_exists: bool = False,
) -> Tuple[Path, bool]:
    """
    Strictly confine `raw_folder_str` inside `UPLOAD_DIR` without following symlinks:
    - Rejects relative paths, `..` traversal segments, paths equal to `UPLOAD_DIR`,
      paths outside `UPLOAD_DIR`, and (unless `allow_in_deleting=True`) paths inside `.deleting`.
    - When `allow_in_deleting=True`, requires `expected_op_id` and enforces that `raw_folder_str`
      is a strict descendant inside `<UPLOAD_DIR>/.deleting/<expected_op_id>/<child...>`
      (NEVER `.deleting` itself, NEVER `<op_id>` itself, and NEVER any sibling `<other_op_id>`).
    - Walks every path component from `upload_real` down to the leaf with `os.lstat`,
      rejecting ANY symlink component (`SYMLINK_PATH_FORBIDDEN`).
    - When the target exists on disk, recursively verifies zero symlinks exist inside the tree.
    """
    stripped = (raw_folder_str or "").strip()
    if not stripped:
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail="UNCONFINED_FOLDER_PATH_FORBIDDEN: Empty dataset folder_path cannot be staged.",
        )

    expanded = os.path.expanduser(stripped)
    raw_parts = Path(expanded).parts
    if ".." in raw_parts:
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Parent traversal '..' is forbidden in "
                f"dataset path '{raw_folder_str}'."
            ),
        )
    if not os.path.isabs(expanded):
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Relative dataset path '{raw_folder_str}' "
                f"is forbidden."
            ),
        )

    trimmed = expanded.rstrip("/\\") or expanded
    upload_real_str = str(upload_real).rstrip("/\\") or str(upload_real)
    raw_upload_trimmed = raw_upload_abs.rstrip("/\\") or raw_upload_abs

    if trimmed in (raw_upload_trimmed, upload_real_str):
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Dataset folder_path '{raw_folder_str}' "
                f"must not equal UPLOAD_DIR '{upload_real}'."
            ),
        )

    rel_str: Optional[str] = None
    if trimmed.startswith(raw_upload_trimmed + os.sep):
        rel_str = trimmed[len(raw_upload_trimmed) + len(os.sep):]
    elif trimmed.startswith(upload_real_str + os.sep):
        rel_str = trimmed[len(upload_real_str) + len(os.sep):]

    if not rel_str:
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Dataset path '{raw_folder_str}' is outside "
                f"UPLOAD_DIR '{upload_real}'."
            ),
        )

    rel_parts = [part for part in Path(rel_str).parts if part not in ("", ".")]
    if not rel_parts or any(part == ".." for part in rel_parts):
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Invalid relative path segments in "
                f"'{raw_folder_str}'."
            ),
        )

    if not allow_in_deleting and rel_parts[0] == ".deleting":
        raise DeletionError(
            status_code=409,
            code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
            detail=(
                f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Dataset folder_path '{raw_folder_str}' "
                f"must not point inside '.deleting'."
            ),
        )
    if allow_in_deleting:
        op_id_clean = (expected_op_id or "").strip()
        if (
            not op_id_clean
            or "/" in op_id_clean
            or "\\" in op_id_clean
            or op_id_clean in (".", "..")
        ):
            raise DeletionError(
                status_code=409,
                code="UNCONFINED_STAGED_PATH_FORBIDDEN",
                detail=(
                    f"UNCONFINED_STAGED_PATH_FORBIDDEN: Valid expected_op_id is required to "
                    f"validate staged_path '{raw_folder_str}'."
                ),
            )
        if len(rel_parts) < 3 or rel_parts[0] != ".deleting" or rel_parts[1] != op_id_clean:
            raise DeletionError(
                status_code=409,
                code="UNCONFINED_STAGED_PATH_FORBIDDEN",
                detail=(
                    f"UNCONFINED_STAGED_PATH_FORBIDDEN: Staged path '{raw_folder_str}' must be "
                    f"strictly confined inside '{upload_real / '.deleting' / op_id_clean}/<entry>' "
                    f"(never '.deleting', op_dir itself, or a sibling operation directory)."
                ),
            )

    cur = upload_real
    exists_on_disk = True
    for part in rel_parts:
        cur = cur / part
        if not exists_on_disk:
            continue
        try:
            st = os.lstat(str(cur))
        except FileNotFoundError as exc:
            if require_exists:
                raise DeletionError(
                    status_code=409,
                    code="MISSING_STAGED_DATA",
                    detail=f"MISSING_STAGED_DATA: Expected directory missing at '{cur}'.",
                ) from exc
            exists_on_disk = False
            continue

        if stat.S_ISLNK(st.st_mode):
            raise DeletionError(
                status_code=409,
                code="SYMLINK_PATH_FORBIDDEN",
                detail=(
                    f"SYMLINK_PATH_FORBIDDEN: Symlink component '{cur}' is forbidden in "
                    f"deletion target '{raw_folder_str}'."
                ),
            )
        if not stat.S_ISDIR(st.st_mode):
            raise DeletionError(
                status_code=409,
                code="INVALID_DATASET_DIRECTORY",
                detail=(
                    f"INVALID_DATASET_DIRECTORY: Non-directory component '{cur}' in "
                    f"deletion target '{raw_folder_str}'."
                ),
            )

    if exists_on_disk:
        _assert_no_symlinks_in_tree(cur)
        resolved_leaf = Path(os.path.realpath(str(cur)))
        if resolved_leaf == upload_real or upload_real not in resolved_leaf.parents:
            raise DeletionError(
                status_code=409,
                code="UNCONFINED_FOLDER_PATH_FORBIDDEN",
                detail=(
                    f"UNCONFINED_FOLDER_PATH_FORBIDDEN: Resolved path '{resolved_leaf}' escapes "
                    f"UPLOAD_DIR '{upload_real}'."
                ),
            )
        if allow_in_deleting:
            expected_op_dir_real = Path(
                os.path.realpath(str(upload_real / ".deleting" / (expected_op_id or "").strip()))
            )
            if (
                resolved_leaf == expected_op_dir_real
                or expected_op_dir_real not in resolved_leaf.parents
            ):
                raise DeletionError(
                    status_code=409,
                    code="UNCONFINED_STAGED_PATH_FORBIDDEN",
                    detail=(
                        f"UNCONFINED_STAGED_PATH_FORBIDDEN: Resolved staged path '{resolved_leaf}' "
                        f"escapes operation directory '{expected_op_dir_real}'."
                    ),
                )

    return cur, exists_on_disk


def _snapshot_dataset_entry(
    dataset: Dataset,
    planned_op_dir: Path,
    raw_upload_abs: str,
    upload_real: Path,
) -> Dict[str, Any]:
    """
    Validate confinement + no-symlinks and capture original path, planned staged path,
    POSIX modes, and RAW file SHA-256 digests BEFORE `.deleting/<op_id>/` is created.
    """
    is_raw = dataset.type == DatasetType.RAW
    raw_folder_str = (dataset.folder_path or "").strip()
    folder_existed = False
    original_path_str = ""
    staged_path_str = ""
    dir_mode = RAW_DIR_LOCK_MODE if is_raw else 0o755
    subdir_modes: Dict[str, int] = {}
    raw_file_hashes: Dict[str, Dict[str, Any]] = {}

    if raw_folder_str:
        confined_orig, exists_on_disk = _validate_confined_dataset_path(
            raw_folder_str,
            raw_upload_abs,
            upload_real,
            allow_in_deleting=False,
            require_exists=False,
        )
        original_path_str = str(confined_orig)
        if exists_on_disk:
            folder_existed = True
            staged_path_str = str(planned_op_dir / dataset.id)
            orig_lstat = os.lstat(str(confined_orig))
            dir_mode = stat.S_IMODE(orig_lstat.st_mode)

            stack: List[Path] = [confined_orig]
            while stack:
                cur_dir = stack.pop()
                with os.scandir(str(cur_dir)) as it:
                    for entry in it:
                        entry_st = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(entry_st.st_mode):
                            raise DeletionError(
                                status_code=409,
                                code="SYMLINK_PATH_FORBIDDEN",
                                detail=(
                                    f"SYMLINK_PATH_FORBIDDEN: Symlink '{entry.path}' forbidden "
                                    f"inside dataset '{dataset.id}'."
                                ),
                            )
                        entry_path = Path(entry.path)
                        rel_posix = entry_path.relative_to(confined_orig).as_posix()
                        if stat.S_ISDIR(entry_st.st_mode):
                            subdir_modes[rel_posix] = stat.S_IMODE(entry_st.st_mode)
                            stack.append(entry_path)
                        elif stat.S_ISREG(entry_st.st_mode):
                            rel_parts = Path(rel_posix).parts
                            in_raw_subdir = len(rel_parts) > 1 and rel_parts[0].lower() == "raw"
                            if is_raw or in_raw_subdir:
                                raw_file_hashes[rel_posix] = {
                                    "sha256": WorkspaceGuard.compute_sha256(entry_path),
                                    "size": entry_st.st_size,
                                    "mode": stat.S_IMODE(entry_st.st_mode),
                                }

    return {
        "dataset_id": dataset.id,
        "dataset_name": dataset.name,
        "is_raw": is_raw,
        "folder_existed": folder_existed,
        "original_path": original_path_str,
        "staged_path": staged_path_str,
        "dir_mode": dir_mode,
        "subdir_modes": subdir_modes,
        "raw_file_hashes": raw_file_hashes,
    }


def _snapshot_reference_entry(
    ref_doc: ReferenceDocument,
    planned_op_dir: Path,
    raw_upload_abs: str,
    upload_real: Path,
) -> Dict[str, Any]:
    """
    Validate confinement + no-symlinks and capture reference directory path, planned staged path,
    POSIX modes, and `0o444` file SHA-256 digests BEFORE `.deleting/<op_id>/` is created.
    """
    raw_file_str = (ref_doc.file_path or "").strip()
    raw_folder_str = ""
    if raw_file_str:
        file_candidate = Path(os.path.expanduser(raw_file_str))
        raw_folder_str = str(file_candidate.parent) if file_candidate.suffix else raw_file_str

    folder_existed = False
    original_path_str = ""
    staged_path_str = ""
    dir_mode = RAW_DIR_LOCK_MODE
    subdir_modes: Dict[str, int] = {}
    raw_file_hashes: Dict[str, Dict[str, Any]] = {}

    if raw_folder_str:
        confined_orig, exists_on_disk = _validate_confined_dataset_path(
            raw_folder_str,
            raw_upload_abs,
            upload_real,
            allow_in_deleting=False,
            require_exists=False,
        )
        original_path_str = str(confined_orig)
        if exists_on_disk:
            folder_existed = True
            staged_path_str = str(planned_op_dir / f"ref_{ref_doc.id}")
            orig_lstat = os.lstat(str(confined_orig))
            dir_mode = stat.S_IMODE(orig_lstat.st_mode)

            stack: List[Path] = [confined_orig]
            while stack:
                cur_dir = stack.pop()
                with os.scandir(str(cur_dir)) as it:
                    for entry in it:
                        entry_st = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(entry_st.st_mode):
                            raise DeletionError(
                                status_code=409,
                                code="SYMLINK_PATH_FORBIDDEN",
                                detail=(
                                    f"SYMLINK_PATH_FORBIDDEN: Symlink '{entry.path}' forbidden "
                                    f"inside reference '{ref_doc.id}'."
                                ),
                            )
                        entry_path = Path(entry.path)
                        rel_posix = entry_path.relative_to(confined_orig).as_posix()
                        if stat.S_ISDIR(entry_st.st_mode):
                            subdir_modes[rel_posix] = stat.S_IMODE(entry_st.st_mode)
                            stack.append(entry_path)
                        elif stat.S_ISREG(entry_st.st_mode):
                            raw_file_hashes[rel_posix] = {
                                "sha256": WorkspaceGuard.compute_sha256(entry_path),
                                "size": entry_st.st_size,
                                "mode": stat.S_IMODE(entry_st.st_mode),
                            }

    return {
        "entry_kind": "reference",
        "reference_id": ref_doc.id,
        "dataset_id": None,
        "dataset_name": ref_doc.filename,
        "is_raw": True,
        "folder_existed": folder_existed,
        "original_path": original_path_str,
        "staged_path": staged_path_str,
        "dir_mode": dir_mode,
        "subdir_modes": subdir_modes,
        "raw_file_hashes": raw_file_hashes,
    }


def _cleanup_empty_reference_ancestors(upload_real: Path) -> None:
    """Remove empty `<UPLOAD_DIR>/references/<project_id>` and `<UPLOAD_DIR>/references` folders."""
    refs_root = upload_real / "references"
    try:
        if not os.path.lexists(str(refs_root)) or os.path.islink(str(refs_root)) or not refs_root.is_dir():
            return
        for child in list(refs_root.iterdir()):
            if not os.path.islink(str(child)) and child.is_dir():
                try:
                    if not any(child.iterdir()):
                        os.rmdir(str(child))
                except OSError:
                    pass
        if not any(refs_root.iterdir()):
            os.rmdir(str(refs_root))
    except OSError:
        pass


def _atomic_move_directory(
    src_dir: Path,
    dst_dir: Path,
    target_dir_mode: int,
    *,
    raw_upload_abs: str,
    upload_real: Path,
    src_in_deleting: bool,
    dst_in_deleting: bool,
    expected_op_id: str,
) -> None:
    """
    Revalidate confinement + no-symlinks on `src_dir` and `dst_dir` immediately prior to
    `os.replace`, then atomically move `src_dir` to `dst_dir` on the same filesystem.

    POSIX cross-parent `rename(2)` of a directory updates `dir/..` and therefore requires
    owner write permission (`S_IWUSR`) on the moved directory itself, while keeping all
    inner `0o444` RAW files and `0o555` subdirectories untouched.
    """
    validated_src, _ = _validate_confined_dataset_path(
        str(src_dir),
        raw_upload_abs,
        upload_real,
        allow_in_deleting=src_in_deleting,
        expected_op_id=expected_op_id if src_in_deleting else None,
        require_exists=True,
    )
    validated_dst, dst_exists = _validate_confined_dataset_path(
        str(dst_dir),
        raw_upload_abs,
        upload_real,
        allow_in_deleting=dst_in_deleting,
        expected_op_id=expected_op_id if dst_in_deleting else None,
        require_exists=False,
    )
    if dst_exists or os.path.lexists(str(validated_dst)):
        raise FileExistsError(f"Destination path '{validated_dst}' already exists")

    if not dst_in_deleting and validated_dst.parent != upload_real:
        validated_dst.parent.mkdir(parents=True, exist_ok=True)
    src_lstat = os.lstat(str(validated_src))
    current_mode = stat.S_IMODE(src_lstat.st_mode)
    temporarily_unlocked = False
    if not (current_mode & stat.S_IWUSR):
        os.chmod(str(validated_src), current_mode | stat.S_IWUSR)
        temporarily_unlocked = True

    try:
        # Final lstat check right before rename syscall to narrow TOCTOU window
        if stat.S_ISLNK(os.lstat(str(validated_src)).st_mode):
            raise DeletionError(
                status_code=409,
                code="SYMLINK_PATH_FORBIDDEN",
                detail=f"SYMLINK_PATH_FORBIDDEN: '{validated_src}' became a symlink before os.replace.",
            )
        if os.path.lexists(str(validated_dst)):
            raise FileExistsError(f"Destination path '{validated_dst}' already exists")
        os.replace(str(validated_src), str(validated_dst))
    except Exception:
        if temporarily_unlocked and os.path.lexists(str(validated_src)) and not os.path.islink(str(validated_src)):
            try:
                os.chmod(str(validated_src), current_mode)
            except OSError:
                pass
        raise

    os.chmod(str(validated_dst), target_dir_mode)


def _collect_regular_relative_files(folder_path: Path) -> Set[str]:
    """Collect relative POSIX paths of all regular files inside `folder_path` (verifying zero symlinks)."""
    _assert_no_symlinks_in_tree(folder_path)
    rel_files: Set[str] = set()
    stack: List[Path] = [folder_path]
    while stack:
        cur = stack.pop()
        with os.scandir(str(cur)) as it:
            for entry in it:
                st = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    raise DeletionError(
                        status_code=409,
                        code="SYMLINK_PATH_FORBIDDEN",
                        detail=f"SYMLINK_PATH_FORBIDDEN: Symlink '{entry.path}' inside '{folder_path}'.",
                    )
                p = Path(entry.path)
                if stat.S_ISDIR(st.st_mode):
                    stack.append(p)
                elif stat.S_ISREG(st.st_mode):
                    rel_files.add(p.relative_to(folder_path).as_posix())
    return rel_files


def _prevalidate_entries_before_restore(
    entries: List[Dict[str, Any]],
    *,
    raw_upload_abs: str,
    upload_real: Path,
    expected_op_id: str,
    require_all_in_staging: bool,
) -> None:
    """
    Prevalidate EVERY manifest entry BEFORE performing ANY reverse `os.replace`:
    1. `original_path` is strictly confined inside `UPLOAD_DIR` (outside `.deleting`) with zero symlinks.
    2. `staged_path` is strictly confined inside `<UPLOAD_DIR>/.deleting/<expected_op_id>/` with zero symlinks.
    3. No collision (`staged_path` and `original_path` cannot both exist); when `require_all_in_staging=True`,
       `staged_path` MUST exist and `original_path` MUST NOT exist.
    4. Active directory subtree has zero symlinks, EVERY recorded `RAW` file SHA-256 matches
       `manifest.json` byte-for-byte, and `RAW` datasets contain zero unexpected extra files.
    """
    for entry in entries:
        orig_str = str(entry.get("original_path") or "").strip()
        staged_str = str(entry.get("staged_path") or "").strip()
        folder_existed = bool(entry.get("folder_existed"))

        if orig_str:
            orig_path, orig_dir_exists = _validate_confined_dataset_path(
                orig_str,
                raw_upload_abs,
                upload_real,
                allow_in_deleting=False,
                require_exists=False,
            )
        else:
            orig_path, orig_dir_exists = None, False

        if staged_str:
            staged_path, staged_dir_exists = _validate_confined_dataset_path(
                staged_str,
                raw_upload_abs,
                upload_real,
                allow_in_deleting=True,
                expected_op_id=expected_op_id,
                require_exists=False,
            )
        else:
            staged_path, staged_dir_exists = None, False

        if not folder_existed:
            continue

        if orig_path is None or staged_path is None:
            raise ValueError(
                f"INVALID_MANIFEST_ENTRY: Missing original_path or staged_path for dataset "
                f"'{entry.get('dataset_id')}'"
            )

        orig_lexists = orig_dir_exists or os.path.lexists(str(orig_path))
        staged_lexists = staged_dir_exists or os.path.lexists(str(staged_path))

        if staged_lexists and orig_lexists:
            raise FileExistsError(
                f"ORIGINAL_PATH_COLLISION: Original path '{orig_path}' already exists while "
                f"staged copy '{staged_path}' is present"
            )
        if not staged_lexists and not orig_lexists:
            raise FileNotFoundError(
                f"MISSING_STAGED_DATA: Neither staged path '{staged_path}' nor original path "
                f"'{orig_path}' exists"
            )
        if require_all_in_staging and not staged_lexists:
            raise FileNotFoundError(
                f"MISSING_STAGED_DATA: Expected staged directory '{staged_path}' is missing"
            )

        active_dir = staged_path if staged_lexists else orig_path
        actual_rel_files = _collect_regular_relative_files(active_dir)

        raw_file_hashes: Dict[str, Dict[str, Any]] = entry.get("raw_file_hashes") or {}
        for rel_file, meta in raw_file_hashes.items():
            rel_p = Path(rel_file)
            if rel_p.is_absolute() or ".." in rel_p.parts:
                raise ValueError(f"INVALID_MANIFEST_RELPATH: Unsafe relative path '{rel_file}'")
            fpath = active_dir / rel_file
            try:
                fst = os.lstat(str(fpath))
            except FileNotFoundError as exc:
                raise FileNotFoundError(
                    f"MISSING_RAW_FILE: Recorded RAW file '{fpath}' is missing in '{active_dir}'"
                ) from exc
            if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
                raise ValueError(
                    f"INVALID_RAW_FILE_TYPE: Recorded RAW file '{fpath}' is not a regular file"
                )
            expected_sha = str(meta.get("sha256") or "")
            actual_sha = WorkspaceGuard.compute_sha256(fpath)
            if not expected_sha or actual_sha != expected_sha:
                raise ValueError(
                    f"RAW_HASH_MISMATCH: Staged RAW file '{fpath}' SHA-256 mismatch "
                    f"(expected {expected_sha}, got {actual_sha})"
                )

        if bool(entry.get("is_raw", False)):
            expected_rel_files = set(raw_file_hashes.keys())
            if actual_rel_files != expected_rel_files:
                extra = sorted(actual_rel_files - expected_rel_files)
                missing = sorted(expected_rel_files - actual_rel_files)
                raise ValueError(
                    f"RAW_INVENTORY_MISMATCH: Staged RAW inventory mismatch in '{active_dir}' "
                    f"(extra={extra}, missing={missing})"
                )


def _enforce_locks_and_verify_raw_hashes(folder_path: Path, entry: Dict[str, Any]) -> None:
    """
    Re-apply `0o444` RAW file modes and `0o555` RAW directory modes on `folder_path`
    (verifying zero symlinks) and verify every recorded RAW file's SHA-256 matches `manifest.json`.
    """
    _assert_no_symlinks_in_tree(folder_path)
    is_raw = bool(entry.get("is_raw", False))
    raw_file_hashes: Dict[str, Dict[str, Any]] = entry.get("raw_file_hashes") or {}
    subdir_modes: Dict[str, int] = entry.get("subdir_modes") or {}

    for rel_file, meta in raw_file_hashes.items():
        fpath = folder_path / rel_file
        fst = os.lstat(str(fpath))
        if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
            raise OSError(f"RAW file missing or non-regular during recovery verification: {fpath}")
        expected_sha = meta["sha256"]
        actual_sha = WorkspaceGuard.compute_sha256(fpath)
        if actual_sha != expected_sha:
            raise OSError(
                f"RAW SHA-256 mismatch on '{fpath}' (expected {expected_sha}, got {actual_sha})"
            )
        target_fmode = int(meta.get("mode") or RAW_FILE_LOCK_MODE)
        if is_raw:
            target_fmode = RAW_FILE_LOCK_MODE
        os.chmod(str(fpath), target_fmode)

    # Lock subdirectories bottom-up before locking top-level directory
    for rel_dir in sorted(subdir_modes.keys(), key=lambda p: len(Path(p).parts), reverse=True):
        dpath = folder_path / rel_dir
        if os.path.lexists(str(dpath)):
            dst = os.lstat(str(dpath))
            if stat.S_ISLNK(dst.st_mode):
                raise OSError(f"Symlink detected in subdirectory during lock restore: {dpath}")
            if stat.S_ISDIR(dst.st_mode):
                dmode = RAW_DIR_LOCK_MODE if is_raw else int(subdir_modes[rel_dir])
                os.chmod(str(dpath), dmode)

    top_mode = RAW_DIR_LOCK_MODE if is_raw else int(entry.get("dir_mode", 0o755))
    os.chmod(str(folder_path), top_mode)


def _mark_manifest_quarantined(
    manifest_path: Path,
    manifest: Dict[str, Any],
    reason: str,
    *,
    raise_on_durability_error: bool = False,
) -> Tuple[bool, Optional[str]]:
    """
    Preserve `.deleting/<op_id>/` tombstone and atomically persist `state="quarantined_alert"`.

    Never silently swallows `fsync` / write `OSError`s: logs `CRITICAL_DURABILITY_ALERT`,
    returns `(False, durability_error)` (or raises `ManifestDurabilityError` when
    `raise_on_durability_error=True`) so callers never falsely claim durable quarantine.
    """
    manifest["state"] = "quarantined_alert"
    manifest["quarantine_reason"] = reason
    try:
        _write_and_fsync_manifest(manifest_path, manifest)
    except OSError as write_exc:
        dur_err = f"{type(write_exc).__name__}: {write_exc}"
        logger.critical(
            "CRITICAL_DURABILITY_ALERT [op_id=%s scope=%s target_id=%s]: "
            "Failed durably persisting quarantined_alert manifest '%s' (%s); original reason: %s",
            manifest.get("op_id"),
            manifest.get("scope"),
            manifest.get("target_id"),
            manifest_path,
            dur_err,
            reason,
        )
        if raise_on_durability_error:
            raise ManifestDurabilityError(
                f"Failed to durably persist quarantined_alert manifest '{manifest_path}': {dur_err}"
            ) from write_exc
        return False, dur_err

    logger.error(
        "QUARANTINED_ALERT [op_id=%s scope=%s target_id=%s]: %s (tombstone preserved at %s)",
        manifest.get("op_id"),
        manifest.get("scope"),
        manifest.get("target_id"),
        reason,
        manifest_path.parent,
    )
    return True, None


class DeletionCoordinator:
    """Unified 3-phase crash-safe deletion coordinator for projects and single datasets."""

    def __init__(self, db: Session, upload_dir: Optional[Union[str, Path]] = None) -> None:
        self.db = db
        target_dir = Path(upload_dir) if upload_dir is not None else Path(app_config.UPLOAD_DIR)
        self._configured_upload_dir = target_dir
        self.upload_dir = Path(os.path.abspath(os.path.expanduser(os.fspath(target_dir))))

    def delete_dataset(self, dataset: Dataset) -> Dict[str, Any]:
        """Execute 3-phase crash-safe deletion for a single `Dataset`."""
        return self._execute_three_phase_delete(
            scope="dataset",
            target_id=dataset.id,
            datasets=[dataset],
            references=[],
            project=None,
        )

    def delete_reference(self, reference: ReferenceDocument) -> Dict[str, Any]:
        """Execute 3-phase crash-safe deletion for a single `ReferenceDocument`."""
        return self._execute_three_phase_delete(
            scope="reference",
            target_id=reference.id,
            datasets=[],
            references=[reference],
            project=None,
        )

    def delete_project(self, project: Project) -> Dict[str, Any]:
        """Execute 3-phase crash-safe deletion for a `Project` and all its scoped assets."""
        project_datasets = (
            self.db.query(Dataset)
            .filter(Dataset.project_id == project.id)
            .order_by(Dataset.created_at.asc())
            .all()
        )
        bind = self.db.get_bind()
        project_references: List[ReferenceDocument] = []
        if bind.dialect.has_table(self.db.connection(), ReferenceDocument.__tablename__):
            project_references = (
                self.db.query(ReferenceDocument)
                .filter(ReferenceDocument.project_id == project.id)
                .order_by(ReferenceDocument.created_at.asc())
                .all()
            )
        return self._execute_three_phase_delete(
            scope="project",
            target_id=project.id,
            datasets=project_datasets,
            references=project_references,
            project=project,
        )

    def _verify_same_filesystem_and_confinement(
        self,
        datasets: List[Dataset],
        references: Optional[List[ReferenceDocument]] = None,
    ) -> Tuple[str, Path]:
        """
        Verify `UPLOAD_DIR` is not a symlink, confine all dataset `folder_path`s inside `UPLOAD_DIR`
        with zero symlinks, and verify `os.stat(src).st_dev == os.stat(staging_probe).st_dev`
        BEFORE creating `.deleting/<op_id>/` or mutating SQLite.
        """
        raw_upload_abs, upload_real = _resolve_upload_root(self._configured_upload_dir)
        try:
            upload_real.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise DeletionError(
                status_code=409,
                code="STAGING_PERMISSION_ERROR",
                detail=f"STAGING_PERMISSION_ERROR: Upload directory is not writable: {exc}",
            ) from exc
        except OSError as exc:
            raise DeletionError(
                status_code=500,
                code="STAGING_IO_ERROR",
                detail=f"STAGING_IO_ERROR: Upload directory unavailable: {exc}",
            ) from exc

        staging_parent = upload_real / ".deleting"
        if os.path.lexists(str(staging_parent)):
            if os.path.islink(str(staging_parent)):
                raise DeletionError(
                    status_code=409,
                    code="SYMLINK_PATH_FORBIDDEN",
                    detail=f"SYMLINK_PATH_FORBIDDEN: Staging root '{staging_parent}' is a symlink.",
                )
            staging_probe = staging_parent
        else:
            staging_probe = upload_real

        staging_dev = os.stat(staging_probe).st_dev

        for ds in datasets:
            raw_folder = (ds.folder_path or "").strip()
            if not raw_folder:
                continue
            confined_src, exists_on_disk = _validate_confined_dataset_path(
                raw_folder,
                raw_upload_abs,
                upload_real,
                allow_in_deleting=False,
                require_exists=False,
            )
            if not exists_on_disk:
                continue
            src_dev = os.stat(confined_src).st_dev
            if src_dev != staging_dev:
                raise DeletionError(
                    status_code=409,
                    code="CROSS_DEVICE_STAGING_FORBIDDEN",
                    detail=(
                        f"CROSS_DEVICE_STAGING_FORBIDDEN: Dataset '{ds.id}' folder '{confined_src}' "
                        f"(st_dev={src_dev}) is on a different filesystem than staging root "
                        f"'{staging_probe}' (st_dev={staging_dev})."
                    ),
                )

        for ref_doc in references or []:
            raw_file = (ref_doc.file_path or "").strip()
            if not raw_file:
                continue
            file_cand = Path(os.path.expanduser(raw_file))
            raw_ref_dir = str(file_cand.parent) if file_cand.suffix else raw_file
            confined_ref, ref_exists = _validate_confined_dataset_path(
                raw_ref_dir,
                raw_upload_abs,
                upload_real,
                allow_in_deleting=False,
                require_exists=False,
            )
            if not ref_exists:
                continue
            ref_dev = os.stat(confined_ref).st_dev
            if ref_dev != staging_dev:
                raise DeletionError(
                    status_code=409,
                    code="CROSS_DEVICE_STAGING_FORBIDDEN",
                    detail=(
                        f"CROSS_DEVICE_STAGING_FORBIDDEN: Reference '{ref_doc.id}' folder "
                        f"'{confined_ref}' (st_dev={ref_dev}) is on a different filesystem than "
                        f"staging root '{staging_probe}' (st_dev={staging_dev})."
                    ),
                )

        return raw_upload_abs, upload_real

    def _rollback_staged_entries(
        self,
        entries: List[Dict[str, Any]],
        manifest_path: Path,
        manifest: Dict[str, Any],
        staging_parent: Path,
        *,
        raw_upload_abs: str,
        upload_real: Path,
        expected_op_id: str,
        require_all_in_staging: bool,
    ) -> RollbackOutcome:
        """
        Prevalidate ALL entries first (hashes, confinement, no-symlinks, no collisions), then
        reverse-move staged directories back to `original_path`, re-enforce `0o444/0o555` locks,
        and verify RAW SHA-256 digests.
        Returns `RollbackOutcome` distinguishing clean restore, durable quarantine, and
        unpersisted quarantine durability failure.
        """
        op_dir = manifest_path.parent
        try:
            _prevalidate_entries_before_restore(
                entries,
                raw_upload_abs=raw_upload_abs,
                upload_real=upload_real,
                expected_op_id=expected_op_id,
                require_all_in_staging=require_all_in_staging,
            )

            for entry in reversed(entries):
                if not entry.get("folder_existed"):
                    continue
                orig_path = Path(entry["original_path"])
                staged_path = Path(entry["staged_path"])

                if os.path.lexists(str(staged_path)):
                    _atomic_move_directory(
                        staged_path,
                        orig_path,
                        int(
                            entry.get(
                                "dir_mode",
                                RAW_DIR_LOCK_MODE if entry.get("is_raw") else 0o755,
                            )
                        ),
                        raw_upload_abs=raw_upload_abs,
                        upload_real=upload_real,
                        src_in_deleting=True,
                        dst_in_deleting=False,
                        expected_op_id=expected_op_id,
                    )

                if not os.path.lexists(str(orig_path)):
                    raise FileNotFoundError(
                        f"Neither staged path '{staged_path}' nor original path '{orig_path}' exists"
                    )
                _enforce_locks_and_verify_raw_hashes(orig_path, entry)

            _fsync_directory(upload_real)
            _cleanup_manifest_temp_files(op_dir)
            if os.path.lexists(str(manifest_path)):
                manifest_path.unlink()
            if os.path.lexists(str(op_dir)):
                os.rmdir(op_dir)
            _fsync_directory(staging_parent)
            _try_cleanup_empty_deleting_root(staging_parent)
            return RollbackOutcome(status="rolled_back")
        except Exception as rollback_exc:
            reason = f"{type(rollback_exc).__name__}: {rollback_exc}"
            persisted, dur_err = _mark_manifest_quarantined(manifest_path, manifest, reason)
            if not persisted:
                return RollbackOutcome(
                    status="quarantine_durability_failed",
                    manifest_persisted=False,
                    durability_error=dur_err,
                )
            return RollbackOutcome(
                status="quarantined_alert",
                manifest_persisted=True,
                durability_error=None,
            )

    def _session_has_table(self, table_name: str) -> bool:
        """Check table existence on the active `Session` connection without opening a nested `Inspector` connection."""
        return bool(self.db.get_bind().dialect.has_table(self.db.connection(), table_name))

    def _delete_sqlite_records(
        self,
        *,
        scope: str,
        target_id: str,
        datasets: List[Dataset],
        references: Optional[List[ReferenceDocument]] = None,
        project: Optional[Project],
    ) -> None:
        """Delete target SQLite rows within the caller's transaction prior to `db.commit()`."""
        if scope == "reference":
            assert references
            ref_doc = references[0]
            ref_id = ref_doc.id
            if self._session_has_table(ReferenceSection.__tablename__):
                self.db.query(ReferenceSection).filter(
                    ReferenceSection.reference_id == ref_id
                ).delete(synchronize_session="fetch")
            self.db.expire(ref_doc)
            self.db.delete(ref_doc)
            return

        if scope == "dataset":
            dataset = datasets[0]
            ds_id = dataset.id
            if self._session_has_table(Report.__tablename__):
                self.db.query(Report).filter(
                    or_(Report.dataset_id == ds_id, Report.cohort_draft_id.in_(
                        self.db.query(CohortDraft.id).filter(CohortDraft.dataset_id == ds_id)
                    ))
                ).delete(synchronize_session="fetch")
            if self._session_has_table(CohortDraft.__tablename__):
                draft_ids = [
                    row[0]
                    for row in self.db.query(CohortDraft.id)
                    .filter(CohortDraft.dataset_id == ds_id)
                    .all()
                ]
                if draft_ids and self._session_has_table(CohortDateAdjudication.__tablename__):
                    self.db.query(CohortDateAdjudication).filter(
                        CohortDateAdjudication.draft_id.in_(draft_ids)
                    ).delete(synchronize_session="fetch")
                self.db.query(CohortDraft).filter(
                    CohortDraft.confirmed_dataset_id == ds_id
                ).update({CohortDraft.confirmed_dataset_id: None}, synchronize_session="fetch")
                self.db.query(CohortDraft).filter(CohortDraft.dataset_id == ds_id).delete(
                    synchronize_session="fetch"
                )
            if self._session_has_table(DatasetVariable.__tablename__):
                self.db.query(DatasetVariable).filter(
                    DatasetVariable.dataset_id == ds_id
                ).delete(synchronize_session="fetch")
            self.db.query(Dataset).filter(Dataset.parent_dataset_id == ds_id).update(
                {Dataset.parent_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.source_dataset_id == ds_id).update(
                {Dataset.source_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(DatasetLineage).filter(
                or_(DatasetLineage.parent_id == ds_id, DatasetLineage.child_id == ds_id)
            ).delete(synchronize_session="fetch")
            self.db.query(DatasetFile).filter(DatasetFile.dataset_id == ds_id).delete(
                synchronize_session="fetch"
            )
            self.db.expire(dataset)
            self.db.delete(dataset)
            return

        # scope == "project"
        assert project is not None
        dataset_ids = [ds.id for ds in datasets]
        project_scripts = self.db.query(Script).filter(Script.project_id == target_id).all()
        script_ids = [sc.id for sc in project_scripts]
        project_convs = (
            self.db.query(Conversation).filter(Conversation.project_id == target_id).all()
        )
        conv_ids = [c.id for c in project_convs]

        # 1. Dataset / Cohort / Script subtree in strict FK topological order:
        #    CohortDateAdjudication -> CohortDraft -> DatasetVariable -> DatasetLineage -> DatasetFile -> Dataset -> ScriptRevision -> Script
        if self._session_has_table(Report.__tablename__):
            self.db.query(Report).filter(Report.project_id == target_id).delete(
                synchronize_session="fetch"
            )
        if self._session_has_table(CohortDateAdjudication.__tablename__):
            adj_filters = [CohortDateAdjudication.project_id == target_id]
            if self._session_has_table(CohortDraft.__tablename__):
                draft_filters = [CohortDraft.project_id == target_id]
                if dataset_ids:
                    draft_filters.append(CohortDraft.dataset_id.in_(dataset_ids))
                scoped_draft_ids = [
                    row[0]
                    for row in self.db.query(CohortDraft.id).filter(or_(*draft_filters)).all()
                ]
                if scoped_draft_ids:
                    adj_filters.append(CohortDateAdjudication.draft_id.in_(scoped_draft_ids))
            self.db.query(CohortDateAdjudication).filter(or_(*adj_filters)).delete(
                synchronize_session="fetch"
            )

        if self._session_has_table(CohortDraft.__tablename__):
            if dataset_ids:
                self.db.query(CohortDraft).filter(
                    CohortDraft.confirmed_dataset_id.in_(dataset_ids)
                ).update({CohortDraft.confirmed_dataset_id: None}, synchronize_session="fetch")
            if script_ids:
                self.db.query(CohortDraft).filter(
                    CohortDraft.confirmed_script_id.in_(script_ids)
                ).update({CohortDraft.confirmed_script_id: None}, synchronize_session="fetch")
            draft_del_filters = [CohortDraft.project_id == target_id]
            if dataset_ids:
                draft_del_filters.append(CohortDraft.dataset_id.in_(dataset_ids))
            self.db.query(CohortDraft).filter(or_(*draft_del_filters)).delete(
                synchronize_session="fetch"
            )

        if dataset_ids and self._session_has_table(DatasetVariable.__tablename__):
            self.db.query(DatasetVariable).filter(
                DatasetVariable.dataset_id.in_(dataset_ids)
            ).delete(synchronize_session="fetch")

        if dataset_ids:
            self.db.query(DatasetLineage).filter(
                or_(
                    DatasetLineage.parent_id.in_(dataset_ids),
                    DatasetLineage.child_id.in_(dataset_ids),
                )
            ).delete(synchronize_session="fetch")
        if script_ids:
            self.db.query(DatasetLineage).filter(DatasetLineage.script_id.in_(script_ids)).update(
                {DatasetLineage.script_id: None}, synchronize_session="fetch"
            )

        if dataset_ids:
            self.db.query(DatasetFile).filter(DatasetFile.dataset_id.in_(dataset_ids)).delete(
                synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.parent_dataset_id.in_(dataset_ids)).update(
                {Dataset.parent_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.source_dataset_id.in_(dataset_ids)).update(
                {Dataset.source_dataset_id: None}, synchronize_session="fetch"
            )
        if script_ids:
            self.db.query(Dataset).filter(Dataset.script_id.in_(script_ids)).update(
                {Dataset.script_id: None}, synchronize_session="fetch"
            )
        if dataset_ids:
            self.db.query(Dataset).filter(Dataset.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        if self._session_has_table(ScriptRevision.__tablename__):
            rev_filters = [ScriptRevision.project_id == target_id]
            if script_ids:
                rev_filters.append(ScriptRevision.script_id.in_(script_ids))
            self.db.query(ScriptRevision).filter(or_(*rev_filters)).delete(
                synchronize_session="fetch"
            )

        if script_ids:
            self.db.query(Script).filter(Script.parent_script_id.in_(script_ids)).update(
                {Script.parent_script_id: None}, synchronize_session="fetch"
            )
            self.db.query(Script).filter(Script.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        # 2. Chat / Audit / Harness subtree in strict FK topological order:
        #    ChatTurnEvent -> ChatTurnAudit -> HarnessApprovalRecord -> ChatMessage -> Conversation -> Project
        if self._session_has_table(ChatTurnEvent.__tablename__):
            event_filters = [ChatTurnEvent.project_id == target_id]
            if conv_ids:
                event_filters.append(ChatTurnEvent.conversation_id.in_(conv_ids))
            self.db.query(ChatTurnEvent).filter(or_(*event_filters)).delete(
                synchronize_session="fetch"
            )

        if self._session_has_table(ChatTurnAudit.__tablename__):
            audit_filters = [ChatTurnAudit.project_id == target_id]
            if conv_ids:
                audit_filters.append(ChatTurnAudit.conversation_id.in_(conv_ids))
            self.db.query(ChatTurnAudit).filter(or_(*audit_filters)).delete(
                synchronize_session="fetch"
            )

        if self._session_has_table(HarnessApprovalRecord.__tablename__):
            approval_filters = [HarnessApprovalRecord.project_id == target_id]
            if conv_ids:
                approval_filters.append(HarnessApprovalRecord.conversation_id.in_(conv_ids))
            self.db.query(HarnessApprovalRecord).filter(or_(*approval_filters)).delete(
                synchronize_session="fetch"
            )

        if conv_ids:
            self.db.query(ChatMessage).filter(ChatMessage.conversation_id.in_(conv_ids)).delete(
                synchronize_session="fetch"
            )
            self.db.query(Conversation).filter(Conversation.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        # 3. Reference Document / Section subtree in strict FK topological order:
        #    ReferenceSection -> ReferenceDocument (before Project)
        if self._session_has_table(ReferenceSection.__tablename__):
            ref_ids = [r.id for r in (references or [])]
            sec_filters = [ReferenceSection.project_id == target_id]
            if ref_ids:
                sec_filters.append(ReferenceSection.reference_id.in_(ref_ids))
            self.db.query(ReferenceSection).filter(or_(*sec_filters)).delete(
                synchronize_session="fetch"
            )
        if self._session_has_table(ReferenceDocument.__tablename__):
            self.db.query(ReferenceDocument).filter(
                ReferenceDocument.project_id == target_id
            ).delete(synchronize_session="fetch")

        if self._session_has_table(GovernanceAuditEvent.__tablename__):
            self.db.query(GovernanceAuditEvent).filter(
                GovernanceAuditEvent.project_id == target_id
            ).delete(synchronize_session="fetch")

        self.db.expire(project)
        self.db.delete(project)

    def _execute_three_phase_delete(
        self,
        *,
        scope: str,
        target_id: str,
        datasets: List[Dataset],
        references: Optional[List[ReferenceDocument]] = None,
        project: Optional[Project],
    ) -> Dict[str, Any]:
        ref_list = list(references or [])
        # Pre-check confinement, symlinks, and same filesystem BEFORE creating `.deleting/<op_id>/`
        raw_upload_abs, upload_real = self._verify_same_filesystem_and_confinement(
            datasets,
            ref_list,
        )
        self.upload_dir = upload_real

        op_id = str(uuid.uuid4())
        staging_parent = upload_real / ".deleting"
        op_dir = staging_parent / op_id
        manifest_path = op_dir / "manifest.json"

        # P2-1: Compute all RAW SHA-256 digests and POSIX mode snapshots BEFORE creating `.deleting/<op_id>/`
        try:
            entries = [
                _snapshot_dataset_entry(ds, op_dir, raw_upload_abs, upload_real)
                for ds in datasets
            ] + [
                _snapshot_reference_entry(ref_doc, op_dir, raw_upload_abs, upload_real)
                for ref_doc in ref_list
            ]
        except DeletionError:
            raise
        except PermissionError as exc:
            raise DeletionError(
                status_code=409,
                code="STAGING_PERMISSION_ERROR",
                detail=f"STAGING_PERMISSION_ERROR: Cannot snapshot dataset files for {scope} '{target_id}': {exc}",
                op_id=op_id,
            ) from exc
        except OSError as exc:
            raise DeletionError(
                status_code=500,
                code="STAGING_IO_ERROR",
                detail=f"STAGING_IO_ERROR: Cannot snapshot dataset files for {scope} '{target_id}': {exc}",
                op_id=op_id,
            ) from exc

        try:
            staging_parent.mkdir(parents=True, exist_ok=True)
            op_dir.mkdir(parents=True, exist_ok=False)
        except PermissionError as exc:
            raise DeletionError(
                status_code=409,
                code="STAGING_PERMISSION_ERROR",
                detail=f"STAGING_PERMISSION_ERROR: Cannot create staging directory '{op_dir}': {exc}",
                op_id=op_id,
            ) from exc
        except OSError as exc:
            raise DeletionError(
                status_code=500,
                code="STAGING_IO_ERROR",
                detail=f"STAGING_IO_ERROR: Cannot create staging directory '{op_dir}': {exc}",
                op_id=op_id,
            ) from exc

        manifest: Dict[str, Any] = {
            "op_id": op_id,
            "scope": scope,
            "target_id": target_id,
            "state": "staging",
            "created_at": _utc_now_iso(),
            "updated_at": _utc_now_iso(),
            "entries": entries,
        }

        # Persist initial manifest + fsync BEFORE moving any dataset folder;
        # if initial manifest write/fsync fails, remove empty op_dir so zero orphan directory remains.
        try:
            _write_and_fsync_manifest(manifest_path, manifest)
            _fsync_directory(staging_parent)
        except OSError as init_manifest_exc:
            _cleanup_manifest_temp_files(op_dir)
            try:
                if os.path.lexists(str(manifest_path)):
                    manifest_path.unlink()
            except OSError:
                pass
            try:
                if os.path.lexists(str(op_dir)):
                    os.rmdir(op_dir)
            except OSError:
                pass
            _try_cleanup_empty_deleting_root(staging_parent)
            raise DeletionError(
                status_code=500,
                code="MANIFEST_FSYNC_ERROR",
                detail=(
                    f"MANIFEST_FSYNC_ERROR: Could not persist initial deletion manifest for "
                    f"{scope} '{target_id}': {init_manifest_exc}"
                ),
                op_id=op_id,
                reconciliation_status="aborted_before_staging",
            ) from init_manifest_exc

        # Phase 1: Atomically stage dataset directories via `os.replace`
        try:
            for entry in entries:
                if not entry["folder_existed"]:
                    continue
                orig_dir = Path(entry["original_path"])
                staged_dir = Path(entry["staged_path"])
                lock_mode = RAW_DIR_LOCK_MODE if entry["is_raw"] else int(entry["dir_mode"])
                _atomic_move_directory(
                    orig_dir,
                    staged_dir,
                    lock_mode,
                    raw_upload_abs=raw_upload_abs,
                    upload_real=upload_real,
                    src_in_deleting=False,
                    dst_in_deleting=True,
                    expected_op_id=op_id,
                )

            _fsync_directory(op_dir)
            _fsync_directory(upload_real)
        except DeletionError as stage_del_exc:
            rb = self._rollback_staged_entries(
                entries,
                manifest_path,
                manifest,
                staging_parent,
                raw_upload_abs=raw_upload_abs,
                upload_real=upload_real,
                expected_op_id=op_id,
                require_all_in_staging=False,
            )
            if rb.manifest_persisted is False:
                raise DeletionError(
                    status_code=500,
                    code="MANIFEST_DURABILITY_FAILURE",
                    detail=(
                        f"MANIFEST_DURABILITY_FAILURE: Staging failed ({stage_del_exc.detail}) "
                        f"AND persisting quarantined_alert manifest failed ({rb.durability_error})"
                    ),
                    op_id=op_id,
                    reconciliation_status=rb.status,
                    manifest_persisted=False,
                    durability_error=rb.durability_error,
                ) from stage_del_exc
            raise DeletionError(
                status_code=stage_del_exc.status_code,
                code=stage_del_exc.code,
                detail=stage_del_exc.detail,
                op_id=op_id,
                reconciliation_status=rb.status,
                manifest_persisted=rb.manifest_persisted,
            ) from stage_del_exc
        except OSError as stage_exc:
            rb = self._rollback_staged_entries(
                entries,
                manifest_path,
                manifest,
                staging_parent,
                raw_upload_abs=raw_upload_abs,
                upload_real=upload_real,
                expected_op_id=op_id,
                require_all_in_staging=False,
            )
            if rb.manifest_persisted is False:
                raise DeletionError(
                    status_code=500,
                    code="MANIFEST_DURABILITY_FAILURE",
                    detail=(
                        f"MANIFEST_DURABILITY_FAILURE: Staging failed ({stage_exc}) "
                        f"AND persisting quarantined_alert manifest failed ({rb.durability_error})"
                    ),
                    op_id=op_id,
                    reconciliation_status=rb.status,
                    manifest_persisted=False,
                    durability_error=rb.durability_error,
                ) from stage_exc
            status_code = 409 if isinstance(stage_exc, PermissionError) else 500
            err_code = (
                "STAGING_PERMISSION_ERROR"
                if isinstance(stage_exc, PermissionError)
                else "STAGING_IO_ERROR"
            )
            raise DeletionError(
                status_code=status_code,
                code=err_code,
                detail=f"{err_code}: Failed staging directories for {scope} '{target_id}': {stage_exc}",
                op_id=op_id,
                reconciliation_status=rb.status,
                manifest_persisted=rb.manifest_persisted,
            ) from stage_exc

        # Phase 2: Persist `state="db_committing"` + fsync, delete SQLite rows, and commit
        try:
            manifest["state"] = "db_committing"
            _write_and_fsync_manifest(manifest_path, manifest)
        except OSError as manifest_exc:
            rb = self._rollback_staged_entries(
                entries,
                manifest_path,
                manifest,
                staging_parent,
                raw_upload_abs=raw_upload_abs,
                upload_real=upload_real,
                expected_op_id=op_id,
                require_all_in_staging=True,
            )
            if rb.manifest_persisted is False:
                raise DeletionError(
                    status_code=500,
                    code="MANIFEST_DURABILITY_FAILURE",
                    detail=(
                        f"MANIFEST_DURABILITY_FAILURE: Could not persist db_committing manifest "
                        f"({manifest_exc}) AND persisting quarantined_alert manifest failed "
                        f"({rb.durability_error})"
                    ),
                    op_id=op_id,
                    reconciliation_status=rb.status,
                    manifest_persisted=False,
                    durability_error=rb.durability_error,
                ) from manifest_exc
            raise DeletionError(
                status_code=500,
                code="MANIFEST_FSYNC_ERROR",
                detail=f"MANIFEST_FSYNC_ERROR: Could not persist db_committing manifest: {manifest_exc}",
                op_id=op_id,
                reconciliation_status=rb.status,
                manifest_persisted=rb.manifest_persisted,
            ) from manifest_exc

        try:
            self._delete_sqlite_records(
                scope=scope,
                target_id=target_id,
                datasets=datasets,
                references=ref_list,
                project=project,
            )
            self.db.commit()
        except Exception as db_exc:
            self.db.rollback()
            rb = self._rollback_staged_entries(
                entries,
                manifest_path,
                manifest,
                staging_parent,
                raw_upload_abs=raw_upload_abs,
                upload_real=upload_real,
                expected_op_id=op_id,
                require_all_in_staging=True,
            )
            if rb.manifest_persisted is False:
                raise DeletionError(
                    status_code=500,
                    code="MANIFEST_DURABILITY_FAILURE",
                    detail=(
                        f"MANIFEST_DURABILITY_FAILURE: SQLite commit failed ({db_exc}) "
                        f"AND persisting quarantined_alert manifest failed ({rb.durability_error})"
                    ),
                    op_id=op_id,
                    reconciliation_status=rb.status,
                    manifest_persisted=False,
                    durability_error=rb.durability_error,
                ) from db_exc
            status_code = 503 if isinstance(db_exc, OperationalError) else 500
            rec_status = "restored" if rb.status == "rolled_back" else rb.status
            raise DeletionError(
                status_code=status_code,
                code="DB_COMMIT_FAILED",
                detail=(
                    f"DB_COMMIT_FAILED: SQLite commit failed while deleting {scope} '{target_id}': "
                    f"{type(db_exc).__name__}: {db_exc}"
                ),
                op_id=op_id,
                reconciliation_status=rec_status,
                manifest_persisted=rb.manifest_persisted,
            ) from db_exc

        # Phase 3: Post-commit physical purge of staged directories
        try:
            manifest["state"] = "purging"
            _write_and_fsync_manifest(manifest_path, manifest)

            validated_purge_dirs: List[Path] = []
            for entry in entries:
                staged_str = (entry.get("staged_path") or "").strip()
                if not staged_str:
                    continue
                staged_dir, staged_exists = _validate_confined_dataset_path(
                    staged_str,
                    raw_upload_abs,
                    upload_real,
                    allow_in_deleting=True,
                    expected_op_id=op_id,
                    require_exists=False,
                )
                if staged_exists:
                    validated_purge_dirs.append(staged_dir)

            for staged_dir in validated_purge_dirs:
                WorkspaceGuard.unlock_for_deletion(staged_dir)
                shutil.rmtree(staged_dir)

            _cleanup_manifest_temp_files(op_dir)
            if os.path.lexists(str(manifest_path)):
                manifest_path.unlink()
            if os.path.lexists(str(op_dir)):
                os.rmdir(op_dir)
            _fsync_directory(staging_parent)
            _try_cleanup_empty_deleting_root(staging_parent)
            _cleanup_empty_reference_ancestors(upload_real)
            _fsync_directory(upload_real)
        except Exception as purge_exc:
            purge_err_str = f"{type(purge_exc).__name__}: {purge_exc}"
            manifest["state"] = "purge_pending"
            manifest["last_error"] = purge_err_str

            if not os.path.lexists(str(op_dir)):
                logger.critical(
                    "CRITICAL_DURABILITY_ALERT [op_id=%s scope=%s target_id=%s]: "
                    "Post-commit directory fsync failed after tombstone unlink: %s",
                    op_id,
                    scope,
                    target_id,
                    purge_err_str,
                )
                raise DeletionError(
                    status_code=500,
                    code="POST_COMMIT_DURABILITY_FAILURE",
                    detail=(
                        f"POST_COMMIT_DURABILITY_FAILURE: SQLite records deleted for {scope} "
                        f"'{target_id}', but post-commit directory fsync failed after tombstone "
                        f"unlink (op_id={op_id}): {purge_err_str}"
                    ),
                    op_id=op_id,
                    reconciliation_status="post_commit_fsync_failed",
                    manifest_persisted=False,
                    durability_error=purge_err_str,
                ) from purge_exc

            try:
                _write_and_fsync_manifest(manifest_path, manifest)
            except OSError as dur_exc:
                dur_err_str = f"{type(dur_exc).__name__}: {dur_exc}"
                logger.critical(
                    "CRITICAL_DURABILITY_ALERT [op_id=%s scope=%s target_id=%s]: "
                    "Failed durably persisting purge_pending manifest '%s' (%s) after purge error (%s)",
                    op_id,
                    scope,
                    target_id,
                    manifest_path,
                    dur_err_str,
                    purge_err_str,
                )
                raise DeletionError(
                    status_code=500,
                    code="POST_COMMIT_DURABILITY_FAILURE",
                    detail=(
                        f"POST_COMMIT_DURABILITY_FAILURE: SQLite records deleted for {scope} "
                        f"'{target_id}', staged purge failed ({purge_err_str}), AND persisting "
                        f"purge_pending manifest failed ({dur_err_str})"
                    ),
                    op_id=op_id,
                    reconciliation_status="purge_pending_durability_failed",
                    manifest_persisted=False,
                    durability_error=dur_err_str,
                ) from dur_exc

            logger.error(
                "POST_COMMIT_PURGE_FAILED [op_id=%s scope=%s target_id=%s]: %s",
                op_id,
                scope,
                target_id,
                purge_exc,
            )
            raise DeletionError(
                status_code=500,
                code="POST_COMMIT_PURGE_FAILED",
                detail=(
                    f"POST_COMMIT_PURGE_FAILED: SQLite records deleted for {scope} '{target_id}', "
                    f"but staged purge failed (op_id={op_id}): {purge_exc}"
                ),
                op_id=op_id,
                reconciliation_status="purge_pending",
                manifest_persisted=True,
                durability_error=None,
            ) from purge_exc

        return {
            "op_id": op_id,
            "scope": scope,
            "target_id": target_id,
            "status": "completed",
        }


def _is_deletion_committed_in_db(db: Session, manifest: Dict[str, Any]) -> bool:
    """
    Determine whether Phase 2 SQLite commit succeeded before crash:
    - For `scope == "project"`: committed iff `Project(target_id)` is gone AND zero entry datasets/references remain.
    - For `scope == "dataset"`: committed iff `Dataset(target_id)` is gone.
    - For `scope == "reference"`: committed iff `ReferenceDocument(target_id)` is gone.
    """
    scope = manifest.get("scope")
    target_id = manifest.get("target_id")
    entries = manifest.get("entries") or []
    entry_ds_ids = [e["dataset_id"] for e in entries if e.get("dataset_id")]
    entry_ref_ids = [e["reference_id"] for e in entries if e.get("reference_id")]
    has_ref_tbl = bool(
        db.get_bind().dialect.has_table(db.connection(), ReferenceDocument.__tablename__)
    )

    if scope == "project" and target_id:
        proj_exists = db.query(Project.id).filter(Project.id == target_id).first() is not None
        if proj_exists:
            return False
        if entry_ds_ids:
            rem = db.query(Dataset.id).filter(Dataset.id.in_(entry_ds_ids)).first()
            if rem is not None:
                return False
        if entry_ref_ids and has_ref_tbl:
            rem_ref = (
                db.query(ReferenceDocument.id)
                .filter(ReferenceDocument.id.in_(entry_ref_ids))
                .first()
            )
            if rem_ref is not None:
                return False
        return True

    if scope == "dataset" and target_id:
        return db.query(Dataset.id).filter(Dataset.id == target_id).first() is None

    if scope == "reference" and target_id and has_ref_tbl:
        return (
            db.query(ReferenceDocument.id)
            .filter(ReferenceDocument.id == target_id)
            .first()
            is None
        )

    if entry_ds_ids:
        return db.query(Dataset.id).filter(Dataset.id.in_(entry_ds_ids)).first() is None

    if entry_ref_ids and has_ref_tbl:
        return (
            db.query(ReferenceDocument.id)
            .filter(ReferenceDocument.id.in_(entry_ref_ids))
            .first()
            is None
        )

    return False


def reconcile_staged_deletions(
    db: Session,
    upload_dir: Optional[Union[str, Path]] = None,
    *,
    raise_on_durability_error: bool = False,
) -> Dict[str, Any]:
    """
    Reconcile all `<UPLOAD_DIR>/.deleting/<op_id>/manifest.json` tombstones:
    - Strictly confines every `staged_path` inside THAT tombstone's exact `<UPLOAD_DIR>/.deleting/<op_id>/`
      subdirectory (never `.deleting`, `<op_id>` itself, or any sibling tombstone).
    - Never silently swallows manifest write / directory `fsync` errors: surfaces `manifest_persisted`
      and `durability_error` (and raises `ManifestDurabilityError` if `raise_on_durability_error=True`).
    """
    target_upload = Path(upload_dir) if upload_dir is not None else Path(app_config.UPLOAD_DIR)
    raw_upload_abs, resolved_upload = _resolve_upload_root(target_upload)
    staging_parent = resolved_upload / ".deleting"

    report: Dict[str, Any] = {
        "purged": [],
        "restored": [],
        "quarantined": [],
        "durability_errors": [],
    }

    def _quarantine_tombstone(
        *,
        op_id_val: str,
        scope_val: Any,
        target_id_val: Any,
        mpath: Path,
        mdata: Dict[str, Any],
        reason_str: str,
    ) -> None:
        persisted, dur_err = _mark_manifest_quarantined(
            mpath,
            mdata,
            reason_str,
            raise_on_durability_error=raise_on_durability_error,
        )
        state_val = "quarantined_alert" if persisted else "quarantine_durability_failed"
        item: Dict[str, Any] = {
            "op_id": op_id_val,
            "scope": scope_val,
            "target_id": target_id_val,
            "state": state_val,
            "reason": reason_str,
            "manifest_path": str(mpath),
            "manifest_persisted": persisted,
            "durability_error": dur_err,
        }
        report["quarantined"].append(item)
        if not persisted and dur_err:
            report["durability_errors"].append(
                {
                    "op_id": op_id_val,
                    "manifest_path": str(mpath),
                    "reason": reason_str,
                    "durability_error": dur_err,
                }
            )

    if not os.path.lexists(str(staging_parent)):
        return report
    if os.path.islink(str(staging_parent)) or not staging_parent.is_dir():
        reason = f"INVALID_STAGING_ROOT: '{staging_parent}' is a symlink or not a directory"
        logger.error("QUARANTINED_ALERT [staging_root=%s]: %s", staging_parent, reason)
        report["quarantined"].append(
            {
                "op_id": ".deleting",
                "scope": None,
                "target_id": None,
                "state": "quarantined_alert",
                "reason": reason,
                "tombstone_dir": str(staging_parent),
            }
        )
        return report

    for op_dir in sorted(staging_parent.iterdir(), key=lambda p: p.name):
        if os.path.islink(str(op_dir)):
            reason = f"SYMLINK_TOMBSTONE: Tombstone entry '{op_dir}' is a symlink"
            logger.error("QUARANTINED_ALERT [op_dir=%s]: %s", op_dir, reason)
            report["quarantined"].append(
                {
                    "op_id": op_dir.name,
                    "scope": None,
                    "target_id": None,
                    "state": "quarantined_alert",
                    "reason": reason,
                    "tombstone_dir": str(op_dir),
                }
            )
            continue
        if not op_dir.is_dir():
            continue

        manifest_path = op_dir / "manifest.json"
        if os.path.islink(str(manifest_path)) or not manifest_path.is_file():
            reason = f"MISSING_MANIFEST: Tombstone directory '{op_dir}' has no regular manifest.json"
            logger.error("QUARANTINED_ALERT [op_dir=%s]: %s", op_dir, reason)
            report["quarantined"].append(
                {
                    "op_id": op_dir.name,
                    "scope": None,
                    "target_id": None,
                    "state": "quarantined_alert",
                    "reason": reason,
                    "tombstone_dir": str(op_dir),
                }
            )
            continue

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as parse_exc:
            reason = f"CORRUPT_MANIFEST: {type(parse_exc).__name__}: {parse_exc}"
            logger.error("QUARANTINED_ALERT [op_dir=%s]: %s", op_dir, reason)
            report["quarantined"].append(
                {
                    "op_id": op_dir.name,
                    "scope": None,
                    "target_id": None,
                    "state": "quarantined_alert",
                    "reason": reason,
                    "manifest_path": str(manifest_path),
                }
            )
            continue

        raw_manifest_op_id = manifest.get("op_id")
        scope = manifest.get("scope")
        target_id = manifest.get("target_id")
        entries: List[Dict[str, Any]] = manifest.get("entries") or []

        if (
            raw_manifest_op_id is not None
            and str(raw_manifest_op_id).strip()
            and str(raw_manifest_op_id).strip() != op_dir.name
        ):
            reason = (
                f"MANIFEST_OP_ID_MISMATCH: Manifest op_id '{raw_manifest_op_id}' does not match "
                f"tombstone directory '{op_dir.name}'"
            )
            _quarantine_tombstone(
                op_id_val=op_dir.name,
                scope_val=scope,
                target_id_val=target_id,
                mpath=manifest_path,
                mdata=manifest,
                reason_str=reason,
            )
            continue

        op_id = op_dir.name

        if manifest.get("state") == "quarantined_alert":
            reason = str(manifest.get("quarantine_reason") or "Previously quarantined tombstone")
            logger.warning(
                "QUARANTINED_ALERT [op_id=%s]: Tombstone remains quarantined (%s)",
                op_id,
                reason,
            )
            report["quarantined"].append(
                {
                    "op_id": op_id,
                    "scope": scope,
                    "target_id": target_id,
                    "state": "quarantined_alert",
                    "reason": reason,
                    "manifest_path": str(manifest_path),
                    "manifest_persisted": True,
                    "durability_error": None,
                }
            )
            continue

        committed_in_db = _is_deletion_committed_in_db(db, manifest)

        if committed_in_db:
            # R2-P1-3: Prevalidate EVERY entry's strict confinement inside `op_dir` + no-symlinks
            # BEFORE unlocking or executing `shutil.rmtree` on ANY entry!
            try:
                validated_purge_dirs: List[Path] = []
                for entry in entries:
                    staged_str = (entry.get("staged_path") or "").strip()
                    if not staged_str:
                        if entry.get("folder_existed"):
                            raise ValueError(
                                f"INVALID_MANIFEST_ENTRY: Missing staged_path for dataset "
                                f"'{entry.get('dataset_id')}'"
                            )
                        continue
                    staged_dir, staged_exists = _validate_confined_dataset_path(
                        staged_str,
                        raw_upload_abs,
                        resolved_upload,
                        allow_in_deleting=True,
                        expected_op_id=op_dir.name,
                        require_exists=False,
                    )
                    if staged_exists:
                        validated_purge_dirs.append(staged_dir)

                for staged_dir in validated_purge_dirs:
                    WorkspaceGuard.unlock_for_deletion(staged_dir)
                    shutil.rmtree(staged_dir)

                _cleanup_manifest_temp_files(op_dir)
                manifest_path.unlink()
                os.rmdir(op_dir)
                _fsync_directory(staging_parent)
                report["purged"].append(op_id)
            except Exception as purge_exc:
                reason = f"PURGE_RECOVERY_FAILED: {type(purge_exc).__name__}: {purge_exc}"
                _quarantine_tombstone(
                    op_id_val=op_id,
                    scope_val=scope,
                    target_id_val=target_id,
                    mpath=manifest_path,
                    mdata=manifest,
                    reason_str=reason,
                )
        else:
            # P1-4 & R2-P1-3: Prevalidate EVERY entry (strict `op_dir` confinement, zero symlinks,
            # no collision, and EVERY staged RAW file SHA-256) BEFORE executing ANY reverse `os.replace`!
            try:
                _prevalidate_entries_before_restore(
                    entries,
                    raw_upload_abs=raw_upload_abs,
                    upload_real=resolved_upload,
                    expected_op_id=op_dir.name,
                    require_all_in_staging=False,
                )
            except Exception as precheck_exc:
                reason = f"PREVALIDATION_FAILED: {type(precheck_exc).__name__}: {precheck_exc}"
                _quarantine_tombstone(
                    op_id_val=op_id,
                    scope_val=scope,
                    target_id_val=target_id,
                    mpath=manifest_path,
                    mdata=manifest,
                    reason_str=reason,
                )
                continue

            # Prevalidation passed for ALL entries -> safe to restore + lock + verify hashes
            try:
                for entry in reversed(entries):
                    if not entry.get("folder_existed"):
                        continue
                    orig_path = Path(entry["original_path"])
                    staged_path = Path(entry["staged_path"])
                    if os.path.lexists(str(staged_path)):
                        _atomic_move_directory(
                            staged_path,
                            orig_path,
                            int(
                                entry.get(
                                    "dir_mode",
                                    RAW_DIR_LOCK_MODE if entry.get("is_raw") else 0o755,
                                )
                            ),
                            raw_upload_abs=raw_upload_abs,
                            upload_real=resolved_upload,
                            src_in_deleting=True,
                            dst_in_deleting=False,
                            expected_op_id=op_dir.name,
                        )
                    _enforce_locks_and_verify_raw_hashes(orig_path, entry)

                _fsync_directory(resolved_upload)
                _cleanup_manifest_temp_files(op_dir)
                manifest_path.unlink()
                os.rmdir(op_dir)
                _fsync_directory(staging_parent)
                report["restored"].append(op_id)
            except Exception as restore_exc:
                reason = f"RESTORE_RECOVERY_FAILED: {type(restore_exc).__name__}: {restore_exc}"
                _quarantine_tombstone(
                    op_id_val=op_id,
                    scope_val=scope,
                    target_id_val=target_id,
                    mpath=manifest_path,
                    mdata=manifest,
                    reason_str=reason,
                )

    _try_cleanup_empty_deleting_root(staging_parent)
    _cleanup_empty_reference_ancestors(resolved_upload)
    return report
