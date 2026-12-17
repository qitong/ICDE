"""
Shared per-dataset atomic concurrency guard and ephemeral upload-shell ownership registry.

Guarantees:
1. Cleanup-eligibility verification (`is_authorized_ephemeral_upload_shell_cleanup`) and 3-phase
   physical/DB deletion (`DeletionCoordinator.delete_dataset`) share the exact same per-dataset
   atomic critical section as all dataset commit operations (`upload_files`, `PATCH /api/datasets/{id}`,
   `PUT /relationship`, project assignment, derivation, and variable codebook updates).
2. Multi-dataset operations acquire non-empty dataset locks in strict lexicographical order so
   deadlocks are impossible, and reference-counted lock entries are evicted when idle.
3. Both thread-pool workers (`dataset_mutation_guard` / `multi_dataset_mutation_guard`) and `async def`
   FastAPI routes (`async_dataset_mutation_guard` / `async_multi_dataset_mutation_guard`) share the
   underlying `threading.Lock` instances with cancellation-safe acquisition.
4. Commit/rollback contract: `is_authorized_ephemeral_upload_shell_cleanup` is a pure predicate, and
   `revoke_ephemeral_upload_shell` is called ONLY after `db.commit()` or `DeletionCoordinator` deletion
   succeeds inside the shared per-dataset lock (never on rollback).
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import asynccontextmanager, contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import threading
from typing import Dict, Iterable, List, Optional, Set, Tuple

import anyio
from sqlalchemy.orm import Session

from ..models.dataset import Dataset, DatasetFile, DatasetLineage
from ..models.dataset_variable import DatasetVariable


_DATASET_LOCKS_META_LOCK = threading.Lock()
_DATASET_LOCKS_TABLE: Dict[str, Tuple[threading.Lock, int]] = {}


def _normalize_sorted_dataset_ids(dataset_ids: Iterable[Optional[str]]) -> List[str]:
    return sorted({(did or "").strip() for did in dataset_ids if (did or "").strip()})


def _checkout_dataset_locks(dataset_ids: Iterable[Optional[str]]) -> List[Tuple[str, threading.Lock]]:
    normalized = _normalize_sorted_dataset_ids(dataset_ids)
    checked_out: List[Tuple[str, threading.Lock]] = []
    if not normalized:
        return checked_out
    with _DATASET_LOCKS_META_LOCK:
        for did in normalized:
            entry = _DATASET_LOCKS_TABLE.get(did)
            if entry is None:
                lock = threading.Lock()
                _DATASET_LOCKS_TABLE[did] = (lock, 1)
            else:
                lock, refcount = entry
                _DATASET_LOCKS_TABLE[did] = (lock, refcount + 1)
            checked_out.append((did, lock))
    return checked_out


def _checkin_single_dataset_lock(did: str, lock: threading.Lock) -> None:
    entry = _DATASET_LOCKS_TABLE.get(did)
    if entry is not None:
        cur_lock, refcount = entry
        if cur_lock is lock:
            if refcount <= 1:
                _DATASET_LOCKS_TABLE.pop(did, None)
            else:
                _DATASET_LOCKS_TABLE[did] = (cur_lock, refcount - 1)


def _checkin_dataset_locks(
    checked_out: List[Tuple[str, threading.Lock]],
    *,
    skip_indices: Optional[Set[int]] = None,
) -> None:
    if not checked_out:
        return
    skipped = skip_indices or set()
    with _DATASET_LOCKS_META_LOCK:
        for idx, (did, lock) in enumerate(checked_out):
            if idx in skipped:
                continue
            _checkin_single_dataset_lock(did, lock)


def active_dataset_lock_count() -> int:
    """Return number of currently checked-out per-dataset lock entries (0 when idle)."""
    with _DATASET_LOCKS_META_LOCK:
        return len(_DATASET_LOCKS_TABLE)


@contextmanager
def multi_dataset_mutation_guard(dataset_ids: Iterable[Optional[str]]):
    """Synchronously acquire per-dataset locks in strict lexicographical order."""
    checked_out = _checkout_dataset_locks(dataset_ids)
    acquired: List[threading.Lock] = []
    try:
        for _, lock in checked_out:
            lock.acquire()
            acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            try:
                lock.release()
            except RuntimeError:
                pass
        _checkin_dataset_locks(checked_out)


@contextmanager
def dataset_mutation_guard(dataset_id: Optional[str]):
    """Synchronously acquire the per-dataset atomic mutation/deletion lock."""
    with multi_dataset_mutation_guard([dataset_id]):
        yield


@asynccontextmanager
async def async_multi_dataset_mutation_guard(dataset_ids: Iterable[Optional[str]]):
    """
    Asynchronously acquire per-dataset locks in strict lexicographical order without blocking
    the event loop, with cancellation-safe worker-thread handoff.
    """
    checked_out = _checkout_dataset_locks(dataset_ids)
    acquired: List[threading.Lock] = []
    deferred_checkins: Set[int] = set()
    try:
        for idx, (did, lock) in enumerate(checked_out):
            if lock.acquire(blocking=False):
                acquired.append(lock)
                continue

            # Contended path: wait in worker thread with atomic cancellation handoff
            state = [False, False]  # [owned_by_caller, caller_cancelled]

            def _blocking_acquire(
                target_did: str = did,
                target_lock: threading.Lock = lock,
                handoff: List[bool] = state,
            ) -> None:
                target_lock.acquire()
                with _DATASET_LOCKS_META_LOCK:
                    if handoff[1]:
                        target_lock.release()
                        _checkin_single_dataset_lock(target_did, target_lock)
                    else:
                        handoff[0] = True

            try:
                await anyio.to_thread.run_sync(_blocking_acquire, abandon_on_cancel=True)
            except BaseException:
                with _DATASET_LOCKS_META_LOCK:
                    if state[0]:
                        state[0] = False
                        lock.release()
                    else:
                        state[1] = True
                        deferred_checkins.add(idx)
                raise

            if state[0]:
                acquired.append(lock)

        yield
    finally:
        for lock in reversed(acquired):
            try:
                lock.release()
            except RuntimeError:
                pass
        _checkin_dataset_locks(checked_out, skip_indices=deferred_checkins)


@asynccontextmanager
async def async_dataset_mutation_guard(dataset_id: Optional[str]):
    """Asynchronously acquire the per-dataset atomic mutation/deletion lock."""
    async with async_multi_dataset_mutation_guard([dataset_id]):
        yield


def refresh_clean_read_snapshot(db: Session) -> None:
    """
    End any clean read-only SQLite snapshot opened prior to acquiring a per-dataset lock
    (such as pre-streaming scope validation in `upload_files`), so queries inside the lock
    observe all commits finalized by prior lock holders without rolling back pending ORM
    mutations on shared test sessions.
    """
    if not db.new and not db.dirty and not db.deleted:
        if db.in_transaction():
            db.rollback()
        db.expire_all()


_EPHEMERAL_UPLOAD_HMAC_KEY: bytes = secrets.token_bytes(32)
_EPHEMERAL_UPLOAD_REGISTRY_MAX: int = 4096
_EPHEMERAL_UPLOAD_LOCK = threading.Lock()
_EPHEMERAL_UPLOAD_SHELLS: "OrderedDict[str, Tuple[str, str]]" = OrderedDict()


def sign_ephemeral_upload_nonce(dataset_id: str, project_id: str, nonce: str) -> str:
    msg = f"{dataset_id}:{project_id}:{nonce}".encode("utf-8")
    return hmac.new(_EPHEMERAL_UPLOAD_HMAC_KEY, msg, hashlib.sha256).hexdigest()


def mint_and_register_ephemeral_upload_shell(dataset_id: str, project_id: str) -> str:
    """
    Mint a cryptographic ownership token proving `dataset_id` was explicitly created
    as an ephemeral shell by the current multi-step upload flow.
    """
    nonce = secrets.token_urlsafe(24)
    sig = sign_ephemeral_upload_nonce(dataset_id, project_id, nonce)
    token = f"{nonce}.{sig}"
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _EPHEMERAL_UPLOAD_LOCK:
        _EPHEMERAL_UPLOAD_SHELLS[dataset_id] = (project_id, token_digest)
        _EPHEMERAL_UPLOAD_SHELLS.move_to_end(dataset_id)
        while len(_EPHEMERAL_UPLOAD_SHELLS) > _EPHEMERAL_UPLOAD_REGISTRY_MAX:
            _EPHEMERAL_UPLOAD_SHELLS.popitem(last=False)
    return token


def revoke_ephemeral_upload_shell(dataset_id: Optional[str]) -> None:
    """
    Revoke ephemeral upload-shell status strictly AFTER a dataset commits files, catalog edits,
    codebook variables, or lineage, or AFTER compensation deletion completes.
    """
    cleaned = (dataset_id or "").strip()
    if not cleaned:
        return
    with _EPHEMERAL_UPLOAD_LOCK:
        _EPHEMERAL_UPLOAD_SHELLS.pop(cleaned, None)


def is_authorized_ephemeral_upload_shell_cleanup(
    db: Session,
    *,
    dataset_id: str,
    project_id: Optional[str],
    raw_token: Optional[str],
    existing_count: int,
) -> bool:
    """
    Pure predicate verifying that `dataset_id` is still an uncommitted temporary upload shell
    explicitly created and owned by the caller holding `raw_token` (`X-ICDE-Upload-Cleanup-Token`).

    Must be evaluated inside the same per-dataset lock (`dataset_mutation_guard` /
    `async_dataset_mutation_guard`) as `DeletionCoordinator.delete_dataset` so no concurrent
    commit can interleave between eligibility verification and deletion.
    Does not mutate `_EPHEMERAL_UPLOAD_SHELLS` so rolled-back transactions retain retryable state.
    """
    token = (raw_token or "").strip()
    scoped_pid = (project_id or "").strip()
    if not token or not scoped_pid or "." not in token or existing_count > 0:
        return False

    nonce, _, presented_sig = token.partition(".")
    if not nonce or not presented_sig:
        return False

    expected_sig = sign_ephemeral_upload_nonce(dataset_id, scoped_pid, nonce)
    if not hmac.compare_digest(presented_sig, expected_sig):
        return False

    presented_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _EPHEMERAL_UPLOAD_LOCK:
        entry = _EPHEMERAL_UPLOAD_SHELLS.get(dataset_id)
        if entry is None:
            return False
        reg_pid, reg_digest = entry
        if reg_pid != scoped_pid or not hmac.compare_digest(presented_digest, reg_digest):
            return False

    shell_ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if shell_ds is None or shell_ds.project_id != scoped_pid:
        return False

    if (shell_ds.file_count or 0) > 0 or (shell_ds.total_size or 0) > 0:
        return False

    if db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).count() > 0:
        return False

    if db.query(DatasetVariable).filter(DatasetVariable.dataset_id == dataset_id).first() is not None:
        return False

    if (
        db.query(Dataset)
        .filter(
            (Dataset.parent_dataset_id == dataset_id)
            | (Dataset.source_dataset_id == dataset_id)
        )
        .first()
        is not None
    ):
        return False

    if (
        db.query(DatasetLineage)
        .filter(DatasetLineage.parent_id == dataset_id)
        .first()
        is not None
    ):
        return False

    if shell_ds.folder_path and shell_ds.folder_path.strip():
        folder = Path(shell_ds.folder_path).expanduser()
        if os.path.lexists(folder):
            if os.path.islink(folder) or not folder.is_dir():
                return False
            try:
                with os.scandir(folder) as entries:
                    if any(True for _ in entries):
                        return False
            except OSError:
                return False

    return True
