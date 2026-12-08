"""
Unified 3-Phase Crash-Safe DeletionCoordinator for projects and single datasets.

Protocol (`DELETE /api/projects/{id}` and `DELETE /api/datasets/{id}`):
1. Pre-Check: Verify every existing target dataset directory shares `st_dev` with
   `<UPLOAD_DIR>/.deleting/` so directory staging is a true same-filesystem atomic rename.
2. Phase 1 (`state="staging"`): Snapshot all `RAW` file SHA-256 digests and POSIX modes,
   persist and `fsync` `<UPLOAD_DIR>/.deleting/<op_id>/manifest.json` + op directory,
   and atomically move target directories into `.deleting/<op_id>/<dataset_id>` via `os.replace`
   without unlocking `0o444` `RAW` files. On any staging `PermissionError` / `OSError`,
   immediately reverse-move staged directories back to `original_path`, re-enforce `0o444/0o555`
   locks, verify SHA-256 digests, and perform ZERO SQLite deletions.
3. Phase 2 (`state="db_committing"`): Persist manifest state + `fsync`, delete SQLite records,
   and call `db.commit()`. On any `db.commit()` exception, call `db.rollback()`, reverse-move
   all staged directories back to `original_path`, re-enforce `0o444/0o555`, verify `RAW`
   SHA-256 against `manifest.json`, or preserve `.deleting/<op_id>/` with
   `state="quarantined_alert"` if recovery fails.
4. Phase 3 (`state="purging"`): Persist manifest state + `fsync`, unlock staged directories via
   `WorkspaceGuard.unlock_for_deletion`, physically purge via `shutil.rmtree`, and clean up
   `manifest.json` + `.deleting/<op_id>/`. Returns HTTP 204 ONLY when all 3 phases succeed.
5. Crash Reconciliation (`reconcile_staged_deletions`): Scans `<UPLOAD_DIR>/.deleting/*/manifest.json`
   on startup or on-demand; completes physical purge if DB rows were committed, or restores
   staged directories with `0o444/0o555` + SHA-256 verification if uncommitted, preserving
   tombstone + `manifest.json` (`state="quarantined_alert"`) on path collision, hash mismatch,
   or persistent permission/I/O failure.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from fastapi.responses import JSONResponse
from sqlalchemy import or_
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import app.config as app_config
from app.harness.workspace_guard import WorkspaceGuard
from app.models.chat import ChatMessage, Conversation
from app.models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from app.models.project import Project
from app.models.script import Script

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
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.op_id = op_id
        self.reconciliation_status = reconciliation_status

    def to_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "detail": self.detail,
            "code": self.code,
        }
        if self.op_id is not None:
            payload["op_id"] = self.op_id
        if self.reconciliation_status is not None:
            payload["reconciliation_status"] = self.reconciliation_status
        return payload

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.to_payload())


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fsync_directory(dir_path: Path) -> None:
    """Flush directory metadata entry changes to disk on POSIX filesystems."""
    try:
        dir_fd = os.open(str(dir_path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        # Some virtual/tmp filesystems do not support fsync on directory FDs
        pass
    finally:
        os.close(dir_fd)


def _write_and_fsync_manifest(manifest_path: Path, manifest: Dict[str, Any]) -> None:
    """Persist `manifest.json` with `flush` + `os.fsync` and `fsync` parent directory."""
    manifest["updated_at"] = _utc_now_iso()
    serialized = json.dumps(manifest, indent=2, ensure_ascii=False)
    with open(manifest_path, "w", encoding="utf-8") as handle:
        handle.write(serialized)
        handle.flush()
        os.fsync(handle.fileno())
    _fsync_directory(manifest_path.parent)


def _try_cleanup_empty_deleting_root(staging_parent: Path) -> None:
    """Remove `<UPLOAD_DIR>/.deleting` if completely empty so clean deletes leave zero residue."""
    try:
        if staging_parent.exists() and staging_parent.is_dir() and not any(staging_parent.iterdir()):
            os.rmdir(staging_parent)
    except OSError:
        pass


def _snapshot_dataset_entry(dataset: Dataset, op_dir: Path, upload_root: Path) -> Dict[str, Any]:
    """Capture original path, target staged path, POSIX modes, and RAW file SHA-256 digests."""
    is_raw = dataset.type == DatasetType.RAW
    raw_folder_str = (dataset.folder_path or "").strip()
    folder_existed = False
    original_path_str = ""
    staged_path_str = ""
    dir_mode = RAW_DIR_LOCK_MODE if is_raw else 0o755
    subdir_modes: Dict[str, int] = {}
    raw_file_hashes: Dict[str, Dict[str, Any]] = {}

    if raw_folder_str:
        resolved_orig = Path(raw_folder_str).expanduser().resolve(strict=False)
        # Never stage the shared upload_root itself
        if resolved_orig != upload_root:
            original_path_str = str(resolved_orig)
            if resolved_orig.exists() and resolved_orig.is_dir():
                folder_existed = True
                staged_path_str = str((op_dir / dataset.id).resolve(strict=False))
                dir_mode = stat.S_IMODE(resolved_orig.stat().st_mode)

                for root_str, subdirs, files in os.walk(resolved_orig, topdown=True):
                    root_path = Path(root_str)
                    for dname in subdirs:
                        dpath = root_path / dname
                        if dpath.is_dir() and not dpath.is_symlink():
                            rel_dir = dpath.relative_to(resolved_orig).as_posix()
                            subdir_modes[rel_dir] = stat.S_IMODE(dpath.stat().st_mode)
                    for fname in files:
                        fpath = root_path / fname
                        if not fpath.is_file() or fpath.is_symlink():
                            continue
                        rel_file = fpath.relative_to(resolved_orig).as_posix()
                        rel_parts = Path(rel_file).parts
                        in_raw_subdir = len(rel_parts) > 1 and rel_parts[0].lower() == "raw"
                        if is_raw or in_raw_subdir:
                            fstat = fpath.stat()
                            raw_file_hashes[rel_file] = {
                                "sha256": WorkspaceGuard.compute_sha256(fpath),
                                "size": fstat.st_size,
                                "mode": stat.S_IMODE(fstat.st_mode),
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


def _atomic_move_directory(src_dir: Path, dst_dir: Path, target_dir_mode: int) -> None:
    """
    Atomically move `src_dir` to `dst_dir` on the same filesystem via `os.replace`.

    POSIX cross-parent `rename(2)` of a directory updates `dir/..` and therefore requires
    owner write permission (`S_IWUSR`) on the moved directory itself, while keeping all
    inner `0o444` RAW files and `0o555` subdirectories untouched.
    """
    current_mode = stat.S_IMODE(src_dir.stat().st_mode)
    temporarily_unlocked = False
    if not (current_mode & stat.S_IWUSR):
        os.chmod(src_dir, current_mode | stat.S_IWUSR)
        temporarily_unlocked = True

    try:
        os.replace(str(src_dir), str(dst_dir))
    except Exception:
        if temporarily_unlocked and src_dir.exists():
            try:
                os.chmod(src_dir, current_mode)
            except OSError:
                pass
        raise

    os.chmod(dst_dir, target_dir_mode)


def _enforce_locks_and_verify_raw_hashes(folder_path: Path, entry: Dict[str, Any]) -> None:
    """
    Re-apply `0o444` RAW file modes and `0o555` RAW directory modes on `folder_path`
    and verify every recorded RAW file's SHA-256 matches `manifest.json` byte-for-byte.
    """
    is_raw = bool(entry.get("is_raw", False))
    raw_file_hashes: Dict[str, Dict[str, Any]] = entry.get("raw_file_hashes") or {}
    subdir_modes: Dict[str, int] = entry.get("subdir_modes") or {}

    for rel_file, meta in raw_file_hashes.items():
        fpath = folder_path / rel_file
        if not fpath.exists() or not fpath.is_file():
            raise OSError(f"RAW file missing during recovery verification: {fpath}")
        expected_sha = meta["sha256"]
        actual_sha = WorkspaceGuard.compute_sha256(fpath)
        if actual_sha != expected_sha:
            raise OSError(
                f"RAW SHA-256 mismatch on '{fpath}' (expected {expected_sha}, got {actual_sha})"
            )
        target_fmode = int(meta.get("mode") or RAW_FILE_LOCK_MODE)
        if is_raw:
            target_fmode = RAW_FILE_LOCK_MODE
        os.chmod(fpath, target_fmode)

    # Lock subdirectories bottom-up before locking top-level directory
    for rel_dir in sorted(subdir_modes.keys(), key=lambda p: len(Path(p).parts), reverse=True):
        dpath = folder_path / rel_dir
        if dpath.exists() and dpath.is_dir() and not dpath.is_symlink():
            dmode = RAW_DIR_LOCK_MODE if is_raw else int(subdir_modes[rel_dir])
            os.chmod(dpath, dmode)

    top_mode = RAW_DIR_LOCK_MODE if is_raw else int(entry.get("dir_mode", 0o755))
    os.chmod(folder_path, top_mode)


def _mark_manifest_quarantined(
    manifest_path: Path,
    manifest: Dict[str, Any],
    reason: str,
) -> None:
    """Preserve `.deleting/<op_id>/` tombstone and mark `manifest.json` as `quarantined_alert`."""
    manifest["state"] = "quarantined_alert"
    manifest["quarantine_reason"] = reason
    try:
        _write_and_fsync_manifest(manifest_path, manifest)
    except OSError as write_exc:
        logger.error(
            "QUARANTINED_ALERT [op_id=%s]: Failed updating manifest '%s' (%s); original reason: %s",
            manifest.get("op_id"),
            manifest_path,
            write_exc,
            reason,
        )
        return
    logger.error(
        "QUARANTINED_ALERT [op_id=%s scope=%s target_id=%s]: %s (tombstone preserved at %s)",
        manifest.get("op_id"),
        manifest.get("scope"),
        manifest.get("target_id"),
        reason,
        manifest_path.parent,
    )


class DeletionCoordinator:
    """Unified 3-phase crash-safe deletion coordinator for projects and single datasets."""

    def __init__(self, db: Session, upload_dir: Optional[Union[str, Path]] = None) -> None:
        self.db = db
        resolved_dir = Path(upload_dir) if upload_dir is not None else Path(app_config.UPLOAD_DIR)
        self.upload_dir = resolved_dir.resolve(strict=False)

    def delete_dataset(self, dataset: Dataset) -> Dict[str, Any]:
        """Execute 3-phase crash-safe deletion for a single `Dataset`."""
        return self._execute_three_phase_delete(
            scope="dataset",
            target_id=dataset.id,
            datasets=[dataset],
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
        return self._execute_three_phase_delete(
            scope="project",
            target_id=project.id,
            datasets=project_datasets,
            project=project,
        )

    def _verify_same_filesystem(self, datasets: List[Dataset]) -> None:
        """Verify `os.stat(src).st_dev == os.stat(staging_probe).st_dev` before any mutation."""
        try:
            self.upload_dir.mkdir(parents=True, exist_ok=True)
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

        staging_parent = self.upload_dir / ".deleting"
        staging_probe = staging_parent if staging_parent.exists() else self.upload_dir
        staging_dev = os.stat(staging_probe).st_dev

        for ds in datasets:
            if not ds.folder_path:
                continue
            src_dir = Path(ds.folder_path).expanduser().resolve(strict=False)
            if src_dir == self.upload_dir or not src_dir.exists():
                continue
            src_dev = os.stat(src_dir).st_dev
            if src_dev != staging_dev:
                raise DeletionError(
                    status_code=409,
                    code="CROSS_DEVICE_STAGING_FORBIDDEN",
                    detail=(
                        f"CROSS_DEVICE_STAGING_FORBIDDEN: Dataset '{ds.id}' folder '{src_dir}' "
                        f"(st_dev={src_dev}) is on a different filesystem than staging root "
                        f"'{staging_probe}' (st_dev={staging_dev})."
                    ),
                )

    def _rollback_staged_entries(
        self,
        entries: List[Dict[str, Any]],
        manifest_path: Path,
        manifest: Dict[str, Any],
        staging_parent: Path,
    ) -> Optional[str]:
        """
        Reverse-move staged directories back to `original_path`, re-enforce `0o444/0o555`
        locks, and verify RAW SHA-256 digests.
        Returns `None` on clean restore, or `"quarantined_alert"` if recovery failed.
        """
        op_dir = manifest_path.parent
        try:
            for entry in reversed(entries):
                if not entry.get("folder_existed"):
                    continue
                orig_path = Path(entry["original_path"])
                staged_path = Path(entry["staged_path"])

                if staged_path.exists():
                    if orig_path.exists():
                        raise FileExistsError(
                            f"Original path '{orig_path}' already occupied while restoring '{staged_path}'"
                        )
                    _atomic_move_directory(
                        staged_path,
                        orig_path,
                        int(entry.get("dir_mode", RAW_DIR_LOCK_MODE if entry.get("is_raw") else 0o755)),
                    )

                if not orig_path.exists():
                    raise FileNotFoundError(
                        f"Neither staged path '{staged_path}' nor original path '{orig_path}' exists"
                    )
                _enforce_locks_and_verify_raw_hashes(orig_path, entry)

            _fsync_directory(self.upload_dir)
            if manifest_path.exists():
                manifest_path.unlink()
            if op_dir.exists():
                os.rmdir(op_dir)
            _try_cleanup_empty_deleting_root(staging_parent)
            return None
        except Exception as rollback_exc:
            reason = f"{type(rollback_exc).__name__}: {rollback_exc}"
            _mark_manifest_quarantined(manifest_path, manifest, reason)
            return "quarantined_alert"

    def _delete_sqlite_records(
        self,
        *,
        scope: str,
        target_id: str,
        datasets: List[Dataset],
        project: Optional[Project],
    ) -> None:
        """Delete target SQLite rows within the caller's transaction prior to `db.commit()`."""
        if scope == "dataset":
            dataset = datasets[0]
            ds_id = dataset.id
            self.db.query(Dataset).filter(Dataset.parent_dataset_id == ds_id).update(
                {Dataset.parent_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.source_dataset_id == ds_id).update(
                {Dataset.source_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(DatasetLineage).filter(
                or_(DatasetLineage.parent_id == ds_id, DatasetLineage.child_id == ds_id)
            ).delete(synchronize_session="fetch")
            # `Dataset.files` has `cascade="all, delete-orphan"`, so `db.delete(dataset)` deletes files cleanly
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

        if dataset_ids:
            self.db.query(Dataset).filter(Dataset.parent_dataset_id.in_(dataset_ids)).update(
                {Dataset.parent_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.source_dataset_id.in_(dataset_ids)).update(
                {Dataset.source_dataset_id: None}, synchronize_session="fetch"
            )
            self.db.query(DatasetLineage).filter(
                or_(
                    DatasetLineage.parent_id.in_(dataset_ids),
                    DatasetLineage.child_id.in_(dataset_ids),
                )
            ).delete(synchronize_session="fetch")
            self.db.query(DatasetFile).filter(DatasetFile.dataset_id.in_(dataset_ids)).delete(
                synchronize_session="fetch"
            )
            self.db.query(Dataset).filter(Dataset.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        if script_ids:
            self.db.query(Dataset).filter(Dataset.script_id.in_(script_ids)).update(
                {Dataset.script_id: None}, synchronize_session="fetch"
            )
            self.db.query(DatasetLineage).filter(DatasetLineage.script_id.in_(script_ids)).update(
                {DatasetLineage.script_id: None}, synchronize_session="fetch"
            )
            self.db.query(Script).filter(Script.parent_script_id.in_(script_ids)).update(
                {Script.parent_script_id: None}, synchronize_session="fetch"
            )
            self.db.query(Script).filter(Script.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        if conv_ids:
            self.db.query(ChatMessage).filter(ChatMessage.conversation_id.in_(conv_ids)).delete(
                synchronize_session="fetch"
            )
            self.db.query(Conversation).filter(Conversation.project_id == target_id).delete(
                synchronize_session="fetch"
            )

        self.db.expire(project)
        self.db.delete(project)

    def _execute_three_phase_delete(
        self,
        *,
        scope: str,
        target_id: str,
        datasets: List[Dataset],
        project: Optional[Project],
    ) -> Dict[str, Any]:
        # Pre-check same filesystem before creating `.deleting/<op_id>/` or touching DB
        self._verify_same_filesystem(datasets)

        op_id = str(uuid.uuid4())
        staging_parent = self.upload_dir / ".deleting"
        op_dir = staging_parent / op_id
        manifest_path = op_dir / "manifest.json"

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

        # Phase 1: Snapshot RAW SHA-256 digests, write + fsync manifest.json, and stage atomically
        entries = [_snapshot_dataset_entry(ds, op_dir, self.upload_dir) for ds in datasets]
        manifest: Dict[str, Any] = {
            "op_id": op_id,
            "scope": scope,
            "target_id": target_id,
            "state": "staging",
            "created_at": _utc_now_iso(),
            "updated_at": _utc_now_iso(),
            "entries": entries,
        }

        try:
            _write_and_fsync_manifest(manifest_path, manifest)
            _fsync_directory(staging_parent)

            for entry in entries:
                if not entry["folder_existed"]:
                    continue
                orig_dir = Path(entry["original_path"])
                staged_dir = Path(entry["staged_path"])
                lock_mode = RAW_DIR_LOCK_MODE if entry["is_raw"] else int(entry["dir_mode"])
                _atomic_move_directory(orig_dir, staged_dir, lock_mode)

            _fsync_directory(op_dir)
            _fsync_directory(self.upload_dir)
        except OSError as stage_exc:
            reconcile_state = self._rollback_staged_entries(
                entries, manifest_path, manifest, staging_parent
            )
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
                reconciliation_status=reconcile_state or "rolled_back",
            ) from stage_exc

        # Phase 2: Persist `state="db_committing"` + fsync, delete SQLite rows, and commit
        try:
            manifest["state"] = "db_committing"
            _write_and_fsync_manifest(manifest_path, manifest)
        except OSError as manifest_exc:
            reconcile_state = self._rollback_staged_entries(
                entries, manifest_path, manifest, staging_parent
            )
            raise DeletionError(
                status_code=500,
                code="MANIFEST_FSYNC_ERROR",
                detail=f"MANIFEST_FSYNC_ERROR: Could not persist db_committing manifest: {manifest_exc}",
                op_id=op_id,
                reconciliation_status=reconcile_state or "rolled_back",
            ) from manifest_exc

        try:
            self._delete_sqlite_records(
                scope=scope,
                target_id=target_id,
                datasets=datasets,
                project=project,
            )
            self.db.commit()
        except Exception as db_exc:
            self.db.rollback()
            reconcile_state = self._rollback_staged_entries(
                entries, manifest_path, manifest, staging_parent
            )
            status_code = 503 if isinstance(db_exc, OperationalError) else 500
            raise DeletionError(
                status_code=status_code,
                code="DB_COMMIT_FAILED",
                detail=(
                    f"DB_COMMIT_FAILED: SQLite commit failed while deleting {scope} '{target_id}': "
                    f"{type(db_exc).__name__}: {db_exc}"
                ),
                op_id=op_id,
                reconciliation_status=reconcile_state or "restored",
            ) from db_exc

        # Phase 3: Post-commit physical purge of staged directories
        try:
            manifest["state"] = "purging"
            _write_and_fsync_manifest(manifest_path, manifest)

            for entry in entries:
                staged_str = entry.get("staged_path") or ""
                if not staged_str:
                    continue
                staged_dir = Path(staged_str)
                if staged_dir.exists():
                    WorkspaceGuard.unlock_for_deletion(staged_dir)
                    shutil.rmtree(staged_dir)

            if manifest_path.exists():
                manifest_path.unlink()
            if op_dir.exists():
                os.rmdir(op_dir)
            _try_cleanup_empty_deleting_root(staging_parent)
        except Exception as purge_exc:
            manifest["state"] = "purge_pending"
            manifest["last_error"] = f"{type(purge_exc).__name__}: {purge_exc}"
            try:
                _write_and_fsync_manifest(manifest_path, manifest)
            except OSError:
                pass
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
    - For `scope == "project"`: committed iff `Project(target_id)` is gone AND zero entry datasets remain.
    - For `scope == "dataset"`: committed iff `Dataset(target_id)` is gone.
    """
    scope = manifest.get("scope")
    target_id = manifest.get("target_id")
    entries = manifest.get("entries") or []
    entry_ds_ids = [e["dataset_id"] for e in entries if e.get("dataset_id")]

    if scope == "project" and target_id:
        proj_exists = db.query(Project.id).filter(Project.id == target_id).first() is not None
        if proj_exists:
            return False
        if entry_ds_ids:
            rem = db.query(Dataset.id).filter(Dataset.id.in_(entry_ds_ids)).first()
            if rem is not None:
                return False
        return True

    if scope == "dataset" and target_id:
        return db.query(Dataset.id).filter(Dataset.id == target_id).first() is None

    if entry_ds_ids:
        return db.query(Dataset.id).filter(Dataset.id.in_(entry_ds_ids)).first() is None

    return False


def reconcile_staged_deletions(
    db: Session,
    upload_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Reconcile all `<UPLOAD_DIR>/.deleting/<op_id>/manifest.json` tombstones:
    - If DB target/datasets are gone (Phase 2 committed): idempotently unlock + `rmtree`
      staged directories and remove manifest/op dir; quarantine on persistent I/O error.
    - If DB target/datasets still exist (crashed before Phase 2 commit): restore staged
      directories to `original_path`, re-enforce `0o444/0o555`, and verify RAW SHA-256
      against `manifest.json`. On ANY path collision, hash mismatch, or permission/I/O
      error, preserve `.deleting/<op_id>/` and `manifest.json` untouched with
      `state="quarantined_alert"` and emit an explicit alert.
    """
    resolved_upload = (
        Path(upload_dir).resolve(strict=False)
        if upload_dir is not None
        else Path(app_config.UPLOAD_DIR).resolve(strict=False)
    )
    staging_parent = resolved_upload / ".deleting"

    report: Dict[str, Any] = {
        "purged": [],
        "restored": [],
        "quarantined": [],
    }

    if not staging_parent.exists() or not staging_parent.is_dir():
        return report

    for op_dir in sorted(staging_parent.iterdir(), key=lambda p: p.name):
        if not op_dir.is_dir():
            continue
        manifest_path = op_dir / "manifest.json"
        if not manifest_path.is_file():
            reason = f"MISSING_MANIFEST: Tombstone directory '{op_dir}' has no manifest.json"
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

        op_id = str(manifest.get("op_id") or op_dir.name)
        scope = manifest.get("scope")
        target_id = manifest.get("target_id")
        entries: List[Dict[str, Any]] = manifest.get("entries") or []

        # Respect already-quarantined tombstones unless operator resolves them; wait —
        # if already quarantined_alert, keep untouched and surface in report!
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
                }
            )
            continue

        committed_in_db = _is_deletion_committed_in_db(db, manifest)

        if committed_in_db:
            # DB rows were committed before crash -> complete physical purge
            try:
                for entry in entries:
                    staged_str = entry.get("staged_path") or ""
                    if not staged_str:
                        continue
                    staged_dir = Path(staged_str)
                    if staged_dir.exists():
                        WorkspaceGuard.unlock_for_deletion(staged_dir)
                        shutil.rmtree(staged_dir)

                manifest_path.unlink()
                os.rmdir(op_dir)
                report["purged"].append(op_id)
            except Exception as purge_exc:
                reason = f"PURGE_RECOVERY_FAILED: {type(purge_exc).__name__}: {purge_exc}"
                _mark_manifest_quarantined(manifest_path, manifest, reason)
                report["quarantined"].append(
                    {
                        "op_id": op_id,
                        "scope": scope,
                        "target_id": target_id,
                        "state": "quarantined_alert",
                        "reason": reason,
                        "manifest_path": str(manifest_path),
                    }
                )
        else:
            # DB rows still exist -> pre-validate collisions/missing dirs BEFORE moving anything
            collision_or_missing_reason: Optional[str] = None
            for entry in entries:
                if not entry.get("folder_existed"):
                    continue
                orig_path = Path(entry["original_path"])
                staged_path = Path(entry["staged_path"])
                orig_exists = orig_path.exists()
                staged_exists = staged_path.exists()

                if staged_exists and orig_exists:
                    collision_or_missing_reason = (
                        f"ORIGINAL_PATH_COLLISION: Original path '{orig_path}' already exists "
                        f"while staged copy '{staged_path}' is present"
                    )
                    break
                if not staged_exists and not orig_exists:
                    collision_or_missing_reason = (
                        f"MISSING_STAGED_DATA: Neither staged path '{staged_path}' nor original "
                        f"path '{orig_path}' exists"
                    )
                    break

            if collision_or_missing_reason is not None:
                _mark_manifest_quarantined(manifest_path, manifest, collision_or_missing_reason)
                report["quarantined"].append(
                    {
                        "op_id": op_id,
                        "scope": scope,
                        "target_id": target_id,
                        "state": "quarantined_alert",
                        "reason": collision_or_missing_reason,
                        "manifest_path": str(manifest_path),
                    }
                )
                continue

            # Safe to attempt restore + RAW lock re-application + SHA-256 verification
            try:
                for entry in reversed(entries):
                    if not entry.get("folder_existed"):
                        continue
                    orig_path = Path(entry["original_path"])
                    staged_path = Path(entry["staged_path"])
                    if staged_path.exists():
                        _atomic_move_directory(
                            staged_path,
                            orig_path,
                            int(
                                entry.get(
                                    "dir_mode",
                                    RAW_DIR_LOCK_MODE if entry.get("is_raw") else 0o755,
                                )
                            ),
                        )
                    _enforce_locks_and_verify_raw_hashes(orig_path, entry)

                _fsync_directory(resolved_upload)
                manifest_path.unlink()
                os.rmdir(op_dir)
                report["restored"].append(op_id)
            except Exception as restore_exc:
                reason = f"RESTORE_RECOVERY_FAILED: {type(restore_exc).__name__}: {restore_exc}"
                _mark_manifest_quarantined(manifest_path, manifest, reason)
                report["quarantined"].append(
                    {
                        "op_id": op_id,
                        "scope": scope,
                        "target_id": target_id,
                        "state": "quarantined_alert",
                        "reason": reason,
                        "manifest_path": str(manifest_path),
                    }
                )

    _try_cleanup_empty_deleting_root(staging_parent)
    return report
