from collections import OrderedDict
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple, Union
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Body, Depends, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from .. import config as app_config
from ..config import (
    ALLOWED_EXTENSIONS,
    DATASET_JSON_EXTENSIONS,
    DEFAULT_PREVIEW_LIMIT,
    MAX_DATASET_FILES_PER_UPLOAD,
    MAX_DATASET_TOTAL_UPLOAD_BYTES,
    MAX_DATASET_UPLOAD_BYTES,
    MAX_FILE_SIZE,
    MAX_PREVIEW_LIMIT,
    UPLOAD_DIR,
)
from ..database import get_db
from ..models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from ..models.dataset_variable import DatasetVariable
from ..models.project import Project
from ..models.script import Script
from ..schemas.dataset import (
    AssignProjectRequest,
    DatasetCreate,
    DatasetDiffRequest,
    DatasetDiffResponse,
    DatasetFileResponse,
    DatasetResponse,
    DatasetUpdate,
    FilePreview,
    ReDeriveDatasetRequest,
    SetRelationshipRequest,
)
from ..schemas.script import DeriveDatasetRequest
from ..schemas.subject_coverage import SubjectCoverageRequest, SubjectCoverageResponse
from ..services.codebook_service import CodebookService
from ..services.dataset_json_parser import DatasetJSONError
from ..services.governance_audit_service import append_event, digest_structured
from ..services.dataset_concurrency import (
    _EPHEMERAL_UPLOAD_HMAC_KEY,
    _EPHEMERAL_UPLOAD_LOCK,
    _EPHEMERAL_UPLOAD_REGISTRY_MAX,
    _EPHEMERAL_UPLOAD_SHELLS,
    active_dataset_lock_count,
    async_dataset_mutation_guard,
    async_multi_dataset_mutation_guard,
    dataset_mutation_guard,
    is_authorized_ephemeral_upload_shell_cleanup as _is_authorized_ephemeral_upload_shell_cleanup,
    mint_and_register_ephemeral_upload_shell as _mint_and_register_ephemeral_upload_shell,
    multi_dataset_mutation_guard,
    refresh_clean_read_snapshot as _refresh_clean_read_snapshot,
    revoke_ephemeral_upload_shell as _revoke_ephemeral_upload_shell,
    sign_ephemeral_upload_nonce as _sign_ephemeral_upload_nonce,
)
from ..services.deletion_coordinator import DeletionCoordinator, DeletionError
from ..services.diff_calculator import (
    DEFAULT_CELL_DIFF_LIMIT,
    DiffValidationError,
    compare_project_datasets,
    validate_single_column_pk_input,
)
from ..services.file_parser import FileParser, PreviewCancelled, PreviewValidationError
from ..services.lineage_graph_service import (
    build_connected_dataset_lineage_graph,
    find_rebind_lineage_cycle,
)
from ..services.script_executor import ScriptExecutor
from ..services.script_revision_service import ScriptRevisionService
from ..services.stale_propagation import (
    StaleRederiveError,
    evaluate_and_propagate_stale_on_derived_bind,
    propagate_stale_downstream_of_dataset,
    propagate_stale_on_new_version,
    re_derive_dataset,
    sync_dataset_relationship_lineage,
)
from ..services.synthetic_lineage_demo_seeder import (
    is_verified_official_synthetic_lineage_demo_project,
)
from ..services.subject_coverage import build_subject_coverage
from ..services.cohort_compiler import CohortValidationError

router = APIRouter(prefix="/api/datasets", tags=["datasets"])
_PREVIEW_READ_SLOTS = threading.BoundedSemaphore(4)
_PREVIEW_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="icde-preview")


def _reject_preview_path_tokens(*tokens: Optional[str]) -> None:
    if any(token is not None and (".." in token or "/" in token or "\\" in token or "\x00" in token)
           for token in tokens):
        raise HTTPException(status_code=422, detail="INVALID_PREVIEW_RESOURCE_ID")


@router.post("/subject-coverage/preview", response_model=SubjectCoverageResponse)
async def preview_subject_coverage(
    payload: SubjectCoverageRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Compare lexical subject key sets without persisting data or returning keys."""
    try:
        _require_project_scope(project_id)
        scoped_id = _resolve_dual_project_scope(
            project_id, payload.project_id, "PROJECT_SCOPE_MISMATCH"
        )
        return build_subject_coverage(db, scoped_id, payload)
    except CohortValidationError as exc:
        return exc.to_json_response()


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="PROJECT_SCOPE_REQUIRED: Explicit project_id is required for project-scoped dataset operations",
        )
    return normalized


def _resolve_dual_project_scope(
    query_project_id: Optional[str],
    body_project_id: Optional[str],
    mismatch_code: str,
) -> str:
    q_norm = (query_project_id or "").strip() or None
    b_norm = (body_project_id or "").strip() or None
    if q_norm is not None and b_norm is not None and q_norm != b_norm:
        raise HTTPException(
            status_code=422,
            detail=f"{mismatch_code}: Conflicting project_id in query and request body",
        )
    return _require_project_scope(q_norm if q_norm is not None else b_norm)


def _get_scoped_dataset(
    db: Session,
    dataset_id: str,
    project_id: Optional[str] = None,
) -> Dataset:
    required_project_id = _require_project_scope(project_id)
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_DATASET_ACCESS_DENIED: Dataset does not belong to requested project_id",
        )
    return dataset


@router.post("", response_model=DatasetResponse, status_code=201)
async def create_dataset(
    dataset_in: DatasetCreate,
    db: Session = Depends(get_db),
):
    """Create a new dataset, requiring explicit `project_id` and validating ownership before touching disk."""
    required_project_id = _require_project_scope(dataset_in.project_id)

    async with async_dataset_mutation_guard(dataset_in.parent_dataset_id):
        _refresh_clean_read_snapshot(db)
        project = db.query(Project).filter(Project.id == required_project_id).first()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        dataset_type = DatasetType.RAW
        parent: Optional[Dataset] = None
        if dataset_in.parent_dataset_id:
            parent = db.query(Dataset).filter(Dataset.id == dataset_in.parent_dataset_id).first()
            if not parent:
                raise HTTPException(status_code=404, detail="Parent dataset not found")
            if parent.project_id != required_project_id:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "CROSS_PROJECT_LINK_FORBIDDEN: Parent dataset and target dataset must "
                        "belong to the exact same project_id"
                    ),
                )

        dataset_id = str(uuid.uuid4())
        folder_path = UPLOAD_DIR / dataset_id
        folder_path.mkdir(parents=True, exist_ok=True)

        dataset = Dataset(
            id=dataset_id,
            name=dataset_in.name,
            description=dataset_in.description,
            folder_path=str(folder_path),
            file_count=0,
            total_size=0,
            type=dataset_type,
            parent_dataset_id=dataset_in.parent_dataset_id,
            crf_version=dataset_in.crf_version,
            patient_id_column=dataset_in.patient_id_column or "SUBJID",
            project_id=required_project_id,
            study_name=dataset_in.study_name,
            version_name=dataset_in.version_name,
        )

        create_committed = False
        try:
            db.add(dataset)
            db.flush()

            if parent is not None:
                sync_dataset_relationship_lineage(
                    db,
                    dataset_id=dataset.id,
                    relationship_type="version",
                    parent_id=parent.id,
                )
                propagate_stale_on_new_version(
                    db,
                    parent_version=parent,
                    new_version=dataset,
                    bound_project_id=required_project_id,
                )

            if dataset_type == DatasetType.RAW:
                os.chmod(folder_path, 0o555)
                folder_st = os.lstat(folder_path)
                if (
                    stat.S_ISLNK(folder_st.st_mode)
                    or not stat.S_ISDIR(folder_st.st_mode)
                    or stat.S_IMODE(folder_st.st_mode) != 0o555
                ):
                    raise OSError("Failed to verify read-only 0o555 permission on RAW dataset directory")

            db.commit()
            create_committed = True
        except Exception:
            if not create_committed:
                db.rollback()
                try:
                    if folder_path.exists() and not folder_path.is_symlink():
                        os.chmod(folder_path, 0o755)
                        folder_path.rmdir()
                except OSError:
                    pass
            raise

        if parent is not None:
            _revoke_ephemeral_upload_shell(parent.id)

        minted_cleanup_token: Optional[str] = None
        if dataset_in.ephemeral_upload_shell:
            minted_cleanup_token = _mint_and_register_ephemeral_upload_shell(
                dataset_id=dataset.id,
                project_id=required_project_id,
            )

        try:
            db.refresh(dataset)
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
            raise

        if minted_cleanup_token is not None:
            dataset.upload_cleanup_token = minted_cleanup_token

        return dataset


def _dataset_has_downstream_lineage(db: Session, dataset_id: str) -> bool:
    """Return True when any dataset or lineage edge references `dataset_id`."""
    if (
        db.query(Dataset)
        .filter(
            (Dataset.parent_dataset_id == dataset_id)
            | (Dataset.source_dataset_id == dataset_id)
        )
        .first()
        is not None
    ):
        return True
    if (
        db.query(DatasetLineage)
        .filter(
            (DatasetLineage.parent_id == dataset_id)
            | (DatasetLineage.child_id == dataset_id)
        )
        .first()
        is not None
    ):
        return True
    return False


def _sanitize_upload_filename(raw_filename: Optional[str]) -> Tuple[str, str]:
    """Validate uploaded filename and allowed extension before touching disk."""
    raw = (raw_filename or "").strip()
    if not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise HTTPException(status_code=400, detail="Invalid or empty upload filename")

    normalized = raw.replace("\\", "/")
    base_name = Path(normalized).name.strip()
    if not base_name or base_name in (".", ".."):
        raise HTTPException(status_code=400, detail="Invalid upload filename")

    ext = Path(base_name).suffix.lower()
    allowed_sorted = ", ".join(sorted(ALLOWED_EXTENSIONS))
    if not ext or ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"File type '{ext}' not allowed. Allowed types: {allowed_sorted}",
        )
    return base_name, ext


def _build_rfc5987_content_disposition(download_name: str) -> str:
    """Build a header-injection-safe RFC 5987 `Content-Disposition: attachment` header."""
    clean_name = (
        Path(download_name).name.replace("\r", "").replace("\n", "").replace("\x00", "").strip()
        or "dataset_file"
    )
    ascii_fallback = re.sub(r'[^A-Za-z0-9._\- ]', "_", clean_name).strip() or "dataset_file"
    encoded_utf8 = quote(clean_name, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_utf8}"


_DOWNLOAD_MEDIA_TYPES: Dict[str, str] = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "parquet": "application/vnd.apache.parquet",
    "sas7bdat": "application/x-sas-data",
    "xpt": "application/x-sas-xport",
    "json": "application/json",
    "ndjson": "application/x-ndjson",
}


def _resolve_scoped_dataset_file_or_404(
    db: Session,
    dataset: Dataset,
    file_id: Optional[str] = None,
) -> DatasetFile:
    """
    Resolve a `DatasetFile` strictly owned by `dataset`.
    Returns HTTP 404 when `file_id` is forged, missing, or belongs to a different dataset,
    or when `dataset` has no uploaded files.
    """
    if file_id is not None and file_id.strip():
        target_fid = file_id.strip()
        ds_file = (
            db.query(DatasetFile)
            .filter(DatasetFile.id == target_fid, DatasetFile.dataset_id == dataset.id)
            .first()
        )
        if not ds_file:
            raise HTTPException(status_code=404, detail="File not found")
        return ds_file

    ordered = (
        db.query(DatasetFile)
        .filter(DatasetFile.dataset_id == dataset.id)
        .order_by(DatasetFile.created_at.asc(), DatasetFile.id.asc())
        .all()
    )
    if not ordered:
        raise HTTPException(status_code=404, detail="No files found in dataset")

    parsed_first = sorted(
        ordered,
        key=lambda f: (0 if f.parse_status == "parsed" else 1),
    )
    return parsed_first[0]


def _verify_confined_disk_file_or_404(raw_file_path: Optional[str]) -> Path:
    """Verify physical dataset file exists inside `UPLOAD_DIR` with zero symlinks or `.deleting` segments."""
    from ..harness.workspace_guard import WorkspaceGuard

    if not raw_file_path or not raw_file_path.strip():
        raise HTTPException(status_code=404, detail="File not found on disk")

    raw_root = Path(UPLOAD_DIR).expanduser()
    try:
        root_st = os.lstat(raw_root)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Upload directory unavailable") from exc
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        raise HTTPException(status_code=404, detail="Invalid upload directory")

    resolved_root = raw_root.resolve(strict=True)
    candidate = Path(raw_file_path).expanduser()
    resolved_file = WorkspaceGuard._verify_confined_nonsymlink_path(candidate, resolved_root)
    if resolved_file is None or not resolved_file.is_file():
        raise HTTPException(status_code=404, detail="File not found on disk")

    rel_parts = resolved_file.relative_to(resolved_root).parts
    if not rel_parts or rel_parts[0] in (".deleting", ".staging"):
        raise HTTPException(status_code=404, detail="File not found on disk")

    return resolved_file


async def _build_paginated_dataset_preview(
    db: Session,
    *,
    request: Request,
    response: Response,
    dataset: Dataset,
    dataset_file: DatasetFile,
    offset: int,
    limit: int,
    column_filter: Optional[str] = None,
    projected_columns: Optional[List[str]] = None,
    metadata_only: bool = False,
) -> Dict:
    """Build paginated `FilePreview` payload, returning safe degraded payload when `parse_status == 'error'`."""
    started = time.perf_counter()
    display_name = dataset_file.original_name or dataset_file.file_name
    if dataset_file.parse_status == "error":
        return {
            "dataset_id": dataset.id,
            "file_id": dataset_file.id,
            "file_name": display_name,
            "file_type": dataset_file.file_type,
            "parse_status": "error",
            "parse_error": dataset_file.parse_error or "File parsing failed",
            "row_count": 0,
            "total_rows": 0,
            "column_count": 0,
            "total_columns": 0,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "columns": [],
            "all_columns": [],
            "column_labels": {},
            "rows": [],
            "sample_rows": [],
        }

    resolved_file = _verify_confined_disk_file_or_404(dataset_file.file_path)

    var_rows = (
        db.query(DatasetVariable)
        .filter(
            DatasetVariable.dataset_id == dataset.id,
            DatasetVariable.file_id == dataset_file.id,
        )
        .all()
    )
    label_overrides: Dict[str, Optional[str]] = {
        row.column_name: row.label
        for row in var_rows
        if row.column_name and row.label and row.label.strip()
    }

    scope_ms = (time.perf_counter() - started) * 1000
    file_id = dataset_file.id
    dataset_id = dataset.id
    file_type = dataset_file.file_type
    row_count = dataset_file.row_count
    column_info = dataset_file.column_info
    if not _PREVIEW_READ_SLOTS.acquire(blocking=False):
        raise HTTPException(
            status_code=503, detail="PREVIEW_BUSY", headers={"Retry-After": "1"}
        )

    cancelled = threading.Event()

    def read_file() -> Dict:
        try:
            return FileParser.read_preview_slice(
                resolved_file,
                file_id=file_id,
                file_name=display_name,
                dataset_id=dataset_id,
                file_type=file_type,
                offset=offset,
                limit=limit,
                known_total_rows=row_count,
                stored_column_info_json=column_info,
                label_overrides=label_overrides,
                column_filter=column_filter,
                projected_columns=projected_columns,
                should_cancel=cancelled.is_set,
                metadata_only=metadata_only,
            )
        finally:
            _PREVIEW_READ_SLOTS.release()

    try:
        worker = _PREVIEW_EXECUTOR.submit(read_file)
    except Exception as exc:
        _PREVIEW_READ_SLOTS.release()
        raise HTTPException(status_code=503, detail="PREVIEW_BUSY", headers={"Retry-After": "1"}) from exc

    try:
        task = asyncio.wrap_future(worker)
        while not task.done():
            if await request.is_disconnected():
                cancelled.set()
                break
            await asyncio.wait({task}, timeout=0.05)
        result = await asyncio.shield(task)
        read_ms = max(0.0, (time.perf_counter() - started) * 1000 - scope_ms)
        response.headers["Server-Timing"] = (
            f"scope;dur={scope_ms:.3f}, read;dur={read_ms:.3f}, "
            f"total;dur={(time.perf_counter() - started) * 1000:.3f}"
        )
        return result
    except PreviewValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PreviewCancelled as exc:
        raise HTTPException(status_code=499, detail="PREVIEW_CANCELLED") from exc
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except Exception:
        cancelled.set()
        return {
            "dataset_id": dataset_id,
            "file_id": file_id,
            "file_name": display_name,
            "file_type": file_type,
            "parse_status": "error",
            "parse_error": "Error reading file preview",
            "row_count": 0,
            "total_rows": 0,
            "column_count": 0,
            "total_columns": 0,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "columns": [],
            "all_columns": [],
            "column_labels": {},
            "rows": [],
            "sample_rows": [],
        }


UPLOAD_STREAM_CHUNK_SIZE: int = 1024 * 1024  # 1 MB streamed chunks
_BASELINE_MAX_PER_FILE_BYTES: int = MAX_DATASET_UPLOAD_BYTES
_BASELINE_MAX_FILES_PER_UPLOAD: int = MAX_DATASET_FILES_PER_UPLOAD
_BASELINE_MAX_TOTAL_UPLOAD_BYTES: int = MAX_DATASET_TOTAL_UPLOAD_BYTES


@dataclass(frozen=True)
class _StagedUploadFile:
    file_id: str
    file_name: str
    safe_original_name: str
    ext: str
    staged_path: Path
    byte_size: int
    sha256: str
    has_nul_bytes: bool


def _resolve_dataset_upload_limits() -> Tuple[int, int, int]:
    """
    Resolve `(max_files_per_upload, max_per_file_bytes, max_total_upload_bytes)`,
    honoring runtime/test overrides on either `app.routers.datasets` or `app.config`.
    """
    max_files = MAX_DATASET_FILES_PER_UPLOAD
    if max_files == _BASELINE_MAX_FILES_PER_UPLOAD:
        max_files = app_config.MAX_DATASET_FILES_PER_UPLOAD

    max_per_file = _BASELINE_MAX_PER_FILE_BYTES
    for candidate in (
        MAX_DATASET_UPLOAD_BYTES,
        MAX_FILE_SIZE,
        app_config.MAX_DATASET_UPLOAD_BYTES,
        app_config.MAX_FILE_SIZE,
    ):
        if candidate != _BASELINE_MAX_PER_FILE_BYTES:
            max_per_file = candidate
            break

    max_total = MAX_DATASET_TOTAL_UPLOAD_BYTES
    if max_total == _BASELINE_MAX_TOTAL_UPLOAD_BYTES:
        max_total = app_config.MAX_DATASET_TOTAL_UPLOAD_BYTES

    return int(max_files), int(max_per_file), int(max_total)


def _format_byte_limit_label(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 and num_bytes % (1024 * 1024) == 0:
        return f"{num_bytes // (1024 * 1024)}MB"
    return f"{num_bytes} bytes"


def _cleanup_request_staging_dir(request_staging_dir: Path, staging_root: Path) -> None:
    """Restore write bits (`chmod u+w`), recursively delete request staging dir, and prune empty `.staging`."""
    if request_staging_dir.exists() or request_staging_dir.is_symlink():
        try:
            if request_staging_dir.is_symlink():
                request_staging_dir.unlink(missing_ok=True)
            else:
                from ..harness.workspace_guard import WorkspaceGuard

                WorkspaceGuard.unlock_for_deletion(request_staging_dir)
                shutil.rmtree(request_staging_dir, ignore_errors=True)
        except OSError:
            shutil.rmtree(request_staging_dir, ignore_errors=True)

    try:
        if staging_root.exists() and not staging_root.is_symlink():
            staging_root.rmdir()
    except OSError:
        pass


class _RawUploadPermissionVerificationError(OSError):
    """Raised pre-commit when `RAW` dataset files or directories fail `0o444`/`0o555` locking or verification."""


def _lock_and_verify_raw_upload_tree_or_raise(
    folder: Path,
    *,
    required_files: Iterable[Path] = (),
) -> None:
    """
    Strictly lock and verify POSIX read-only permissions (`0o444` on all regular files, `0o555`
    on all directories) across `folder` BEFORE `db.commit()` on the upload path.

    Never swallows directory traversal (`os.walk(..., onerror=...)`), `os.lstat`, or `os.chmod`
    failures, rejects symlinks or irregular filesystem entries, and re-verifies via fresh
    `os.lstat` that `folder`, every subdirectory, every discovered file, and every path in
    `required_files` actually holds `0o444` / `0o555` on disk.
    """
    try:
        root_st = os.lstat(folder)
    except OSError as exc:
        raise _RawUploadPermissionVerificationError(
            "Unable to lstat RAW dataset directory prior to commit."
        ) from exc

    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        raise _RawUploadPermissionVerificationError(
            "RAW dataset folder path is not a regular non-symlink directory."
        )

    file_mode = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
    dir_mode = (
        stat.S_IRUSR
        | stat.S_IXUSR
        | stat.S_IRGRP
        | stat.S_IXGRP
        | stat.S_IROTH
        | stat.S_IXOTH
    )  # 0o555

    def _raise_walk_error(walk_err: OSError) -> None:
        raise _RawUploadPermissionVerificationError(
            "Directory traversal failed while locking RAW dataset files."
        ) from walk_err

    discovered_files: List[Path] = []
    discovered_file_keys: Set[str] = set()
    dir_paths: List[Path] = []

    try:
        for root_str, subdirs, files_in_dir in os.walk(
            folder,
            topdown=False,
            followlinks=False,
            onerror=_raise_walk_error,
        ):
            root_p = Path(root_str)
            for fname in files_in_dir:
                fp = root_p / fname
                fst = os.lstat(fp)
                if stat.S_ISLNK(fst.st_mode) or not stat.S_ISREG(fst.st_mode):
                    raise _RawUploadPermissionVerificationError(
                        "RAW dataset directory contains a symlink or non-regular file entry."
                    )
                if stat.S_IMODE(fst.st_mode) != file_mode:
                    os.chmod(fp, file_mode)
                discovered_files.append(fp)
                discovered_file_keys.add(os.path.abspath(os.fspath(fp)))

            for dname in subdirs:
                dp = root_p / dname
                dst = os.lstat(dp)
                if stat.S_ISLNK(dst.st_mode) or not stat.S_ISDIR(dst.st_mode):
                    raise _RawUploadPermissionVerificationError(
                        "RAW dataset directory contains a symlink or non-directory child entry."
                    )
                dir_paths.append(dp)

        dir_paths.append(folder)
        for dp in dir_paths:
            dst = os.lstat(dp)
            if stat.S_ISLNK(dst.st_mode) or not stat.S_ISDIR(dst.st_mode):
                raise _RawUploadPermissionVerificationError(
                    "RAW dataset directory entry became invalid during permission locking."
                )
            if stat.S_IMODE(dst.st_mode) != dir_mode:
                os.chmod(dp, dir_mode)

        # Post-chmod verification pass: confirm actual POSIX modes on disk via fresh `os.lstat`
        files_to_verify: List[Path] = list(discovered_files)
        for req_fp in required_files:
            req_key = os.path.abspath(os.fspath(req_fp))
            if req_key not in discovered_file_keys:
                raise _RawUploadPermissionVerificationError(
                    "Promoted RAW dataset file is missing from dataset directory prior to commit."
                )
                # (Unreachable after raise, kept explicit)
            files_to_verify.append(req_fp)

        seen_verified_files: Set[str] = set()
        for fp in files_to_verify:
            fkey = os.path.abspath(os.fspath(fp))
            if fkey in seen_verified_files:
                continue
            seen_verified_files.add(fkey)
            vf_st = os.lstat(fp)
            if (
                stat.S_ISLNK(vf_st.st_mode)
                or not stat.S_ISREG(vf_st.st_mode)
                or stat.S_IMODE(vf_st.st_mode) != file_mode
            ):
                raise _RawUploadPermissionVerificationError(
                    f"RAW dataset file failed read-only 0o444 verification (actual mode {oct(stat.S_IMODE(vf_st.st_mode))})."
                )

        seen_verified_dirs: Set[str] = set()
        for dp in dir_paths:
            dkey = os.path.abspath(os.fspath(dp))
            if dkey in seen_verified_dirs:
                continue
            seen_verified_dirs.add(dkey)
            vd_st = os.lstat(dp)
            if (
                stat.S_ISLNK(vd_st.st_mode)
                or not stat.S_ISDIR(vd_st.st_mode)
                or stat.S_IMODE(vd_st.st_mode) != dir_mode
            ):
                raise _RawUploadPermissionVerificationError(
                    f"RAW dataset directory failed read-only 0o555 verification (actual mode {oct(stat.S_IMODE(vd_st.st_mode))})."
                )
    except _RawUploadPermissionVerificationError:
        raise
    except OSError as exc:
        raise _RawUploadPermissionVerificationError(
            "Filesystem permission locking or verification failed on RAW dataset upload."
        ) from exc


def _best_effort_restore_raw_modes_after_rollback(folder: Path) -> None:
    """
    Best-effort helper used ONLY during pre-commit rollback recovery to restore `0o444`/`0o555`
    on any pre-existing `RAW` files and directory remaining after newly promoted files were unlinked.
    """
    if not os.path.lexists(folder) or os.path.islink(folder) or not folder.is_dir():
        return
    file_mode = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
    dir_mode = (
        stat.S_IRUSR
        | stat.S_IXUSR
        | stat.S_IRGRP
        | stat.S_IXGRP
        | stat.S_IROTH
        | stat.S_IXOTH
    )  # 0o555
    dir_paths: List[Path] = []
    for root_str, subdirs, files_in_dir in os.walk(folder, topdown=False, followlinks=False):
        root_p = Path(root_str)
        for fname in files_in_dir:
            fp = root_p / fname
            try:
                fst = os.lstat(fp)
                if not stat.S_ISLNK(fst.st_mode) and stat.S_ISREG(fst.st_mode):
                    if stat.S_IMODE(fst.st_mode) != file_mode:
                        os.chmod(fp, file_mode)
            except OSError:
                pass
        for dname in subdirs:
            dp = root_p / dname
            try:
                dst = os.lstat(dp)
                if not stat.S_ISLNK(dst.st_mode) and stat.S_ISDIR(dst.st_mode):
                    dir_paths.append(dp)
            except OSError:
                pass
    dir_paths.append(folder)
    for dp in dir_paths:
        try:
            os.chmod(dp, dir_mode)
        except OSError:
            pass


def _verify_persisted_upload_commit_state(
    db: Session,
    *,
    dataset_id: str,
    promoted_file_ids: List[str],
) -> Tuple[str, Optional[List[DatasetFileResponse]]]:
    """
    Inspect authoritative persistent SQLite state via an independent connection/session on
    `db.get_bind()` when `db.commit()` raises an ambiguous exception during `upload_files`.

    Returns `(outcome, persisted_responses)`:
    - `("committed", [...])`: All `promoted_file_ids` are durably persisted in `dataset_files` for
      `dataset_id` (serialized into `DatasetFileResponse` snapshots if readable).
    - `("uncommitted", None)`: Query succeeded and proved `0` of `promoted_file_ids` exist in
      persistent `dataset_files` storage.
    - `("indeterminate", None)`: Bind unavailable, query failed, or partial count observed —
      non-commit CANNOT be proven, so promoted files must be preserved rather than deleted.
    """
    if not promoted_file_ids:
        return "uncommitted", None
    try:
        bind = db.get_bind()
        if bind is None:
            return "indeterminate", None
        from sqlalchemy import bindparam, text

        count_stmt = (
            text(
                "SELECT COUNT(*) FROM dataset_files "
                "WHERE dataset_id = :dataset_id AND id IN :file_ids"
            ).bindparams(bindparam("file_ids", expanding=True))
        )
        with bind.connect() as probe_conn:
            persisted_count = int(
                probe_conn.execute(
                    count_stmt,
                    {"dataset_id": dataset_id, "file_ids": list(promoted_file_ids)},
                ).scalar_one()
            )
        if persisted_count == 0:
            return "uncommitted", None
        if persisted_count != len(promoted_file_ids):
            return "indeterminate", None

        # Persisted state is proven `"committed"`; attempt to build response models via a clean session
        snapshots: Optional[List[DatasetFileResponse]] = None
        try:
            with Session(bind=bind) as probe_session:
                rows = (
                    probe_session.query(DatasetFile)
                    .filter(
                        DatasetFile.dataset_id == dataset_id,
                        DatasetFile.id.in_(promoted_file_ids),
                    )
                    .all()
                )
                by_id = {r.id: r for r in rows}
                if len(by_id) == len(promoted_file_ids):
                    snapshots = [
                        DatasetFileResponse.model_validate(by_id[fid])
                        for fid in promoted_file_ids
                    ]
        except Exception:
            snapshots = None
        return "committed", snapshots
    except Exception:
        return "indeterminate", None


@router.post("/{dataset_id}/files", response_model=List[DatasetFileResponse])
async def upload_files(
    dataset_id: str,
    files: List[UploadFile] = File(...),
    project_id: Optional[str] = Query(None),
    patient_id_column: Optional[str] = Query(None),
    x_icde_upload_cleanup_token: Optional[str] = Header(
        default=None,
        alias="X-ICDE-Upload-Cleanup-Token",
    ),
    db: Session = Depends(get_db),
):
    """
    Upload supported tabular files, including CDISC Dataset-JSON v1.1, to a dataset
    using bounded 1 MB chunked streaming into a request-scoped staging directory (zero full-payload
    `list[bytes]` buffering in RAM, enforcing per-file, file-count, and aggregate request byte caps).
    When `patient_id_column` is supplied, validates it against the parsed tabular header pre-commit
    so invalid primary keys never leave committed half-finished `SUBJID`-fallback datasets.
    """
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    max_files_per_upload, max_per_file_bytes, max_total_upload_bytes = (
        _resolve_dataset_upload_limits()
    )

    validated_upload_pk: Optional[str] = None
    if patient_id_column is not None:
        cand_upload_pk = patient_id_column.strip()
        if not cand_upload_pk:
            return _catalog_error_response(
                422,
                "EMPTY_PATIENT_ID_COLUMN",
                "patient_id_column must not be empty or whitespace-only.",
            )
        if len(cand_upload_pk) > 100:
            return _catalog_error_response(
                422,
                "CATALOG_FIELD_TOO_LONG",
                "patient_id_column must not exceed 100 characters.",
            )
        try:
            validate_single_column_pk_input(raw_key_column=cand_upload_pk, known_columns=None)
        except DiffValidationError as exc:
            return _catalog_error_response(422, exc.code, exc.message)
        validated_upload_pk = cand_upload_pk

    # Step A: Validate file count and pre-validate all filenames & allowed extensions BEFORE touching disk
    if not files or len(files) < 1:
        raise HTTPException(status_code=400, detail="At least one file is required for upload")
    if len(files) > max_files_per_upload:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Too many files in a single upload ({len(files)} exceeds maximum of "
                f"{max_files_per_upload} files per request)"
            ),
        )

    prevalidated_files: List[Tuple[UploadFile, str, str]] = []
    for upload_file in files:
        safe_original_name, ext = _sanitize_upload_filename(upload_file.filename)
        prevalidated_files.append((upload_file, safe_original_name, ext))

    # Step B & C: Stream each UploadFile in 1 MB chunks to UPLOAD_DIR / ".staging" / <uuid>
    staging_root = Path(UPLOAD_DIR) / ".staging"
    request_staging_dir = staging_root / str(uuid.uuid4())
    staged_items: List[_StagedUploadFile] = []
    aggregate_request_bytes = 0

    try:
        request_staging_dir.mkdir(parents=True, exist_ok=False)
        for upload_file, safe_original_name, ext in prevalidated_files:
            file_id = str(uuid.uuid4())
            file_name = f"{file_id}{ext}"
            staged_path = request_staging_dir / file_name
            per_file_bytes = 0
            hasher = hashlib.sha256()
            has_nul_bytes = False

            with open(staged_path, "wb") as out_f:
                while True:
                    chunk = await upload_file.read(UPLOAD_STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    chunk_len = len(chunk)
                    per_file_bytes += chunk_len
                    aggregate_request_bytes += chunk_len

                    if per_file_bytes > max_per_file_bytes:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"File '{safe_original_name}' exceeds maximum size of "
                                f"{_format_byte_limit_label(max_per_file_bytes)}"
                            ),
                        )
                    if aggregate_request_bytes > max_total_upload_bytes:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"Total upload size exceeds maximum aggregate request size of "
                                f"{_format_byte_limit_label(max_total_upload_bytes)}"
                            ),
                        )

                    hasher.update(chunk)
                    if not has_nul_bytes and b"\x00" in chunk:
                        has_nul_bytes = True
                    out_f.write(chunk)

            await upload_file.close()
            staged_items.append(
                _StagedUploadFile(
                    file_id=file_id,
                    file_name=file_name,
                    safe_original_name=safe_original_name,
                    ext=ext,
                    staged_path=staged_path,
                    byte_size=per_file_bytes,
                    sha256=hasher.hexdigest(),
                    has_nul_bytes=has_nul_bytes,
                )
            )
    except HTTPException:
        for upload_file, _, _ in prevalidated_files:
            try:
                await upload_file.close()
            except Exception:
                pass
        _cleanup_request_staging_dir(request_staging_dir, staging_root)
        raise
    except Exception as exc:
        for upload_file, _, _ in prevalidated_files:
            try:
                await upload_file.close()
            except Exception:
                pass
        _cleanup_request_staging_dir(request_staging_dir, staging_root)
        raise HTTPException(
            status_code=400,
            detail="I/O error while streaming uploaded dataset files",
        ) from exc

    # Validate every Dataset-JSON member before promoting any file in the batch.
    staged_dataset_json = {}
    try:
        for item in staged_items:
            if item.ext in DATASET_JSON_EXTENSIONS:
                staged_dataset_json[item.file_id] = await run_in_threadpool(
                    FileParser.parse_file_with_labels, item.staged_path,
                )
    except DatasetJSONError as exc:
        _cleanup_request_staging_dir(request_staging_dir, staging_root)
        raise HTTPException(status_code=422, detail=f"Invalid Dataset-JSON: {exc}") from exc
    except BaseException:
        _cleanup_request_staging_dir(request_staging_dir, staging_root)
        raise

    # Step D: Under the shared per-dataset atomic lock, refresh the read snapshot, promote staged
    # files into final dataset folder, extract metadata, lock RAW, and commit DB (or safely compensate).
    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        try:
            dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
        except Exception:
            _cleanup_request_staging_dir(request_staging_dir, staging_root)
            raise

        is_raw_dataset = dataset.type == DatasetType.RAW
        existing_count = db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).count()
        dataset_folder = Path(dataset.folder_path)
        folder_existed_before = dataset_folder.exists()
        dataset_folder.mkdir(parents=True, exist_ok=True)
        if dataset_folder.exists() and not dataset_folder.is_symlink():
            os.chmod(dataset_folder, 0o755)

        moved_final_paths: List[Path] = []
        promoted_file_ids: List[str] = [item.file_id for item in staged_items]
        uploaded_files: List[DatasetFile] = []
        parsed_columns_by_file_id: Dict[str, List[str]] = {}
        db_committed = False
        commit_indeterminate = False
        rollback_executed = False
        shell_deleted = False
        recovered_persisted_responses: Optional[List[DatasetFileResponse]] = None

        def _rollback_precommit_promoted_files() -> None:
            """
            Roll back uncommitted SQLite mutations and unlink ONLY files promoted during THIS
            request strictly when non-commit is proven (`db_committed` and `commit_indeterminate`
            are both `False`). Preserves all pre-existing files in `dataset_folder` and restores
            read-only modes on any remaining `RAW` directory.
            """
            nonlocal rollback_executed
            if db_committed or commit_indeterminate or rollback_executed:
                return
            rollback_executed = True
            try:
                db.rollback()
            except Exception:
                pass
            _cleanup_request_staging_dir(request_staging_dir, staging_root)
            if (
                moved_final_paths
                and os.path.lexists(dataset_folder)
                and not os.path.islink(dataset_folder)
            ):
                try:
                    os.chmod(dataset_folder, 0o755)
                except OSError:
                    pass
            for fp in moved_final_paths:
                if os.path.lexists(fp) and not os.path.islink(fp):
                    try:
                        os.chmod(fp, 0o644)
                    except OSError:
                        pass
                try:
                    fp.unlink(missing_ok=True)
                except OSError:
                    pass
            if not folder_existed_before and existing_count == 0:
                try:
                    dataset_folder.rmdir()
                except OSError:
                    pass
            elif is_raw_dataset and dataset_folder.exists():
                _best_effort_restore_raw_modes_after_rollback(dataset_folder)

        try:
            try:
                promoted_items: List[Tuple[_StagedUploadFile, Path]] = []
                for item in staged_items:
                    final_path = dataset_folder / item.file_name
                    os.replace(item.staged_path, final_path)
                    moved_final_paths.append(final_path)
                    promoted_items.append((item, final_path))

                _cleanup_request_staging_dir(request_staging_dir, staging_root)

                for item, final_path in promoted_items:
                    dataset_file = DatasetFile(
                        id=item.file_id,
                        dataset_id=dataset_id,
                        file_name=item.file_name,
                        original_name=item.safe_original_name,
                        file_path=str(final_path),
                        file_type=item.ext.lstrip("."),
                        file_size=item.byte_size,
                        parse_status="pending",
                    )
                    db.add(dataset_file)
                    db.flush()

                    try:
                        if item.ext == ".csv" and item.has_nul_bytes:
                            raise ValueError("Malformed CSV file: binary NUL bytes detected.")

                        (
                            row_count,
                            column_count,
                            columns,
                            column_info_json,
                            column_labels,
                        ) = (
                            staged_dataset_json[item.file_id]
                            if item.file_id in staged_dataset_json
                            else FileParser.parse_file_with_labels(final_path)
                        )
                        dataset_file.row_count = row_count
                        dataset_file.column_count = column_count
                        dataset_file.column_info = column_info_json
                        dataset_file.parse_status = "parsed"
                        dataset_file.parse_error = None
                        parsed_columns_by_file_id[dataset_file.id] = [
                            col.name if hasattr(col, "name") else str(col) for col in columns
                        ]
                        if dataset.row_count is None:
                            dataset.row_count = row_count
                        if dataset.column_count is None:
                            dataset.column_count = column_count

                        CodebookService.seed_extracted_variable_labels(
                            db,
                            dataset=dataset,
                            ds_file=dataset_file,
                            columns=columns,
                            column_labels=column_labels,
                        )
                    except Exception as e:
                        if item.ext in DATASET_JSON_EXTENSIONS:
                            raise
                        dataset_file.parse_status = "error"
                        dataset_file.parse_error = str(e) or "Failed to parse dataset file"

                    uploaded_files.append(dataset_file)

                if validated_upload_pk is not None:
                    primary_header_cols: Optional[List[str]] = None
                    err_code: Optional[str] = None
                    err_detail: Optional[str] = None

                    canonical_parsed = [
                        f
                        for f in CodebookService.canonical_tabular_files(db, dataset)
                        if f.parse_status == "parsed"
                    ]
                    if canonical_parsed:
                        primary_f = canonical_parsed[0]
                        if primary_f.id in parsed_columns_by_file_id:
                            primary_header_cols = parsed_columns_by_file_id[primary_f.id]
                        else:
                            try:
                                resolved_pf = _verify_confined_disk_file_or_404(primary_f.file_path)
                                primary_header_cols = FileParser.read_header_columns(resolved_pf)
                            except Exception:
                                primary_header_cols = None

                    if not primary_header_cols:
                        err_code = "PATIENT_ID_COLUMN_UNVERIFIABLE"
                        err_detail = "Dataset has no parsed tabular file header to validate patient_id_column."
                    else:
                        header_set = set(primary_header_cols)
                        try:
                            validate_single_column_pk_input(
                                raw_key_column=validated_upload_pk,
                                known_columns=header_set,
                            )
                        except DiffValidationError as exc:
                            err_code = exc.code
                            err_detail = exc.message
                        if err_code is None and validated_upload_pk not in header_set:
                            err_code = "PATIENT_ID_COLUMN_NOT_FOUND"
                            err_detail = (
                                f"Specified patient_id_column '{validated_upload_pk}' "
                                f"does not exist in parsed dataset header."
                            )

                    if err_code is not None:
                        _rollback_precommit_promoted_files()
                        cleanup_meta: Dict[str, Union[bool, str]] = {"dataset_cleaned_up": False}
                        # Eligibility check and DeletionCoordinator execution share THIS same per-dataset lock.
                        # Token revocation occurs ONLY after `DeletionCoordinator.delete_dataset` succeeds.
                        if _is_authorized_ephemeral_upload_shell_cleanup(
                            db,
                            dataset_id=dataset_id,
                            project_id=dataset.project_id,
                            raw_token=x_icde_upload_cleanup_token,
                            existing_count=existing_count,
                        ):
                            shell_ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
                            if shell_ds is not None:
                                if (
                                    shell_ds.type == DatasetType.RAW
                                    and dataset_folder.exists()
                                    and not dataset_folder.is_symlink()
                                ):
                                    os.chmod(dataset_folder, 0o555)
                                try:
                                    DeletionCoordinator(db, upload_dir=UPLOAD_DIR).delete_dataset(
                                        shell_ds
                                    )
                                    _revoke_ephemeral_upload_shell(dataset_id)
                                    shell_deleted = True
                                    cleanup_meta = {"dataset_cleaned_up": True}
                                except DeletionError as del_exc:
                                    db.rollback()
                                    cleanup_meta = {
                                        "dataset_cleaned_up": False,
                                        "cleanup_error_code": del_exc.code,
                                        "cleanup_error": del_exc.detail,
                                    }
                                except Exception:
                                    db.rollback()
                                    cleanup_meta = {
                                        "dataset_cleaned_up": False,
                                        "cleanup_error": "Server failed to delete temporary dataset shell after primary-key validation error.",
                                    }
                        return _catalog_error_response(
                            422,
                            err_code,
                            err_detail or "Invalid patient_id_column.",
                            extra=cleanup_meta,
                        )

                    dataset.patient_id_column = validated_upload_pk

                dataset.file_count = existing_count + len(uploaded_files)
                dataset.total_size = sum(f.file_size for f in uploaded_files) + dataset.total_size

                if dataset.project_id:
                    if dataset.parent_dataset_id:
                        parent_ver = (
                            db.query(Dataset)
                            .filter(
                                Dataset.id == dataset.parent_dataset_id,
                                Dataset.project_id == dataset.project_id,
                            )
                            .first()
                        )
                        if parent_ver is not None:
                            propagate_stale_on_new_version(
                                db,
                                parent_version=parent_ver,
                                new_version=dataset,
                                bound_project_id=dataset.project_id,
                            )
                    propagate_stale_downstream_of_dataset(
                        db,
                        refreshed_dataset=dataset,
                        bound_project_id=dataset.project_id,
                    )

                db.flush()
                if is_raw_dataset:
                    _lock_and_verify_raw_upload_tree_or_raise(
                        dataset_folder,
                        required_files=moved_final_paths,
                    )
                    if dataset.project_id:
                        append_event(
                            db, project_id=dataset.project_id, event_type="raw_upload_locked",
                            asset_id=dataset.id,
                            asset_sha256=(staged_items[0].sha256 if len(staged_items) == 1 else
                                          digest_structured(sorted(item.sha256 for item in staged_items))),
                        )

                try:
                    db.commit()
                    db_committed = True
                    _revoke_ephemeral_upload_shell(dataset_id)
                except BaseException as commit_exc:
                    try:
                        db.rollback()
                    except Exception:
                        pass

                    commit_outcome, persisted_snapshots = _verify_persisted_upload_commit_state(
                        db,
                        dataset_id=dataset_id,
                        promoted_file_ids=promoted_file_ids,
                    )
                    if commit_outcome == "committed":
                        # Persistent SQLite storage confirmed all `DatasetFile` rows committed!
                        # Preserve promoted read-only files and permanently revoke cleanup eligibility.
                        db_committed = True
                        _revoke_ephemeral_upload_shell(dataset_id)
                        recovered_persisted_responses = persisted_snapshots
                        if not isinstance(commit_exc, Exception):
                            raise
                        if recovered_persisted_responses is None:
                            raise
                    elif commit_outcome == "uncommitted":
                        # Persistent SQLite storage confirmed zero `promoted_file_ids` committed.
                        _rollback_precommit_promoted_files()
                        raise
                    else:
                        # `commit_outcome == "indeterminate"`: non-commit CANNOT be proven.
                        # Never delete files that may be linked to persisted records; preserve
                        # read-only files, revoke automated shell cleanup, and return recovery guidance.
                        commit_indeterminate = True
                        _revoke_ephemeral_upload_shell(dataset_id)
                        if not isinstance(commit_exc, Exception):
                            raise
                        return _catalog_error_response(
                            500,
                            "UPLOAD_COMMIT_OUTCOME_INDETERMINATE",
                            (
                                "Database commit outcome could not be verified after a commit error; "
                                "uploaded files were preserved in read-only mode without deletion. "
                                "Refresh or query GET /api/datasets/{id} once storage recovers to "
                                "confirm dataset state before retrying or cleaning up."
                            ),
                            extra={
                                "commit_status": "indeterminate",
                                "files_preserved": True,
                                "dataset_cleaned_up": False,
                                "recovery_hint": (
                                    "Refresh dataset state via GET /api/datasets/{id} once storage "
                                    "recovers; do not delete preserved files until persistence state is verified."
                                ),
                            },
                        )
            except _RawUploadPermissionVerificationError:
                _rollback_precommit_promoted_files()
                return _catalog_error_response(
                    500,
                    "RAW_UPLOAD_PERMISSION_VERIFICATION_FAILED",
                    (
                        "Failed to enforce or verify read-only (0o444 file / 0o555 directory) "
                        "permissions on uploaded RAW dataset files prior to commit; "
                        "uncommitted upload rolled back cleanly while preserving existing files."
                    ),
                    extra={
                        "commit_status": "uncommitted",
                        "dataset_cleaned_up": False,
                    },
                )
            except Exception:
                if not db_committed and not commit_indeterminate:
                    _rollback_precommit_promoted_files()
                raise

            if recovered_persisted_responses is not None:
                return recovered_persisted_responses

            # Post-commit read/refresh phase: SQLite rows, RAW `0o444`/`0o555` disk permissions, and
            # ephemeral upload-shell revocation are now permanently finalized. Any failure during
            # post-commit refresh/read/serialization MUST NOT unlink committed files or re-enable
            # compensation deletion eligibility.
            try:
                for f in uploaded_files:
                    db.refresh(f)
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
                raise
        finally:
            _cleanup_request_staging_dir(request_staging_dir, staging_root)
            if (
                not shell_deleted
                and not db_committed
                and not commit_indeterminate
                and is_raw_dataset
                and dataset_folder.exists()
            ):
                _best_effort_restore_raw_modes_after_rollback(dataset_folder)

        return uploaded_files


@router.get("", response_model=List[DatasetResponse])
async def list_datasets(
    project_id: Optional[str] = Query(None),
    unassigned_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """
    List datasets with mandatory `project_id` workspace isolation or explicit `unassigned_only=true`.
    Omitting both fails closed with `HTTP 422 PROJECT_SCOPE_REQUIRED`.
    """
    normalized_pid = (project_id or "").strip() or None
    if unassigned_only and normalized_pid is not None:
        raise HTTPException(
            status_code=422,
            detail="Cannot specify both project_id and unassigned_only=true",
        )

    query = db.query(Dataset)
    if unassigned_only:
        query = query.filter(Dataset.project_id.is_(None))
    else:
        required_pid = _require_project_scope(normalized_pid)
        query = query.filter(Dataset.project_id == required_pid)

    datasets = query.order_by(Dataset.created_at.desc()).all()
    return datasets


@router.get("/{dataset_id}", response_model=DatasetResponse)
async def get_dataset(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get dataset details including file list."""
    return _get_scoped_dataset(db, dataset_id, project_id=project_id)


def _catalog_error_response(
    status_code: int,
    code: str,
    detail: str,
    *,
    extra: Optional[Dict[str, Union[bool, str]]] = None,
) -> JSONResponse:
    prefixed = detail if detail.startswith(f"{code}:") else f"{code}: {detail}"
    content: Dict[str, Union[bool, str]] = {
        "code": code,
        "message": prefixed,
        "detail": prefixed,
    }
    if extra:
        content.update(extra)
    return JSONResponse(
        status_code=status_code,
        content=content,
    )


def _read_primary_parsed_header_columns_or_error(
    db: Session,
    dataset: Dataset,
) -> Tuple[Optional[List[str]], Optional[JSONResponse]]:
    """
    Read live column headers from the dataset's primary parsed tabular file on disk.
    Never leaks cell values (`#17` Q2); fails closed (`HTTP 422`) when no parsed tabular header exists.
    """
    parsed_tabular_files = [
        f
        for f in CodebookService.canonical_tabular_files(db, dataset)
        if f.parse_status == "parsed"
    ]
    if not parsed_tabular_files:
        return None, _catalog_error_response(
            422,
            "PATIENT_ID_COLUMN_UNVERIFIABLE",
            "Dataset has no parsed tabular file header to validate patient_id_column.",
        )

    primary_file = parsed_tabular_files[0]
    try:
        resolved_path = _verify_confined_disk_file_or_404(primary_file.file_path)
    except HTTPException:
        return None, _catalog_error_response(
            422,
            "PATIENT_ID_COLUMN_UNVERIFIABLE",
            "Primary dataset tabular file is unavailable on disk to validate patient_id_column.",
        )

    try:
        header_cols = FileParser.read_header_columns(resolved_path)
    except Exception:
        return None, _catalog_error_response(
            422,
            "PATIENT_ID_COLUMN_UNVERIFIABLE",
            "Failed to read parsed tabular file header while validating patient_id_column.",
        )

    if not header_cols:
        return None, _catalog_error_response(
            422,
            "PATIENT_ID_COLUMN_UNVERIFIABLE",
            "Parsed tabular file header contains zero columns.",
        )
    return header_cols, None


@router.patch("/{dataset_id}", response_model=DatasetResponse)
async def update_dataset_catalog(
    dataset_id: str,
    payload: DatasetUpdate,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Partially update clinical catalog metadata (`name`, `study_name`, `version_name`,
    `crf_version`, `patient_id_column`, `description`) strictly within `project_id` scope.

    - Mutates ONLY SQLite `datasets` catalog columns (`extra="forbid"` rejects structural/lineage keys).
    - Rejects blank `name`, blank/composite `patient_id_column`, or `patient_id_column` absent from
      the parsed tabular header with structured `HTTP 422` and zero SQLite mutation.
    - Guarantees `RAW 0o444` permissions and physical file `SHA-256` digests remain 100% unchanged.
    """
    from ..harness.workspace_guard import ReadOnlyDatasetViolationError, WorkspaceGuard

    required_pid = _resolve_dual_project_scope(
        project_id,
        payload.project_id,
        "CROSS_PROJECT_CATALOG_FORBIDDEN",
    )

    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=required_pid)

        fields_set = set(payload.model_fields_set) - {"project_id"}

        validated_name: str = dataset.name
        if "name" in fields_set:
            if payload.name is None or not payload.name.strip():
                return _catalog_error_response(
                    422,
                    "EMPTY_DATASET_NAME",
                    "Dataset name must not be empty or whitespace-only.",
                )
            validated_name = payload.name.strip()
            if len(validated_name) > 255:
                return _catalog_error_response(
                    422,
                    "DATASET_NAME_TOO_LONG",
                    "Dataset name must not exceed 255 characters.",
                )

        validated_study: Optional[str] = dataset.study_name
        if "study_name" in fields_set:
            validated_study = (payload.study_name or "").strip() or None
            if validated_study is not None and len(validated_study) > 255:
                return _catalog_error_response(
                    422,
                    "CATALOG_FIELD_TOO_LONG",
                    "study_name must not exceed 255 characters.",
                )

        validated_version: Optional[str] = dataset.version_name
        if "version_name" in fields_set:
            validated_version = (payload.version_name or "").strip() or None
            if validated_version is not None and len(validated_version) > 100:
                return _catalog_error_response(
                    422,
                    "CATALOG_FIELD_TOO_LONG",
                    "version_name must not exceed 100 characters.",
                )

        validated_crf: Optional[str] = dataset.crf_version
        if "crf_version" in fields_set:
            validated_crf = (payload.crf_version or "").strip() or None
            if validated_crf is not None and len(validated_crf) > 50:
                return _catalog_error_response(
                    422,
                    "CATALOG_FIELD_TOO_LONG",
                    "crf_version must not exceed 50 characters.",
                )

        validated_desc: Optional[str] = dataset.description
        if "description" in fields_set:
            validated_desc = (payload.description or "").strip() or None

        candidate_pk_to_verify: Optional[str] = None
        validated_pk: Optional[str] = dataset.patient_id_column
        if "patient_id_column" in fields_set:
            if payload.patient_id_column is None:
                validated_pk = None
            else:
                cand_pk = payload.patient_id_column.strip()
                if not cand_pk:
                    return _catalog_error_response(
                        422,
                        "EMPTY_PATIENT_ID_COLUMN",
                        "patient_id_column must not be empty or whitespace-only; pass null to clear.",
                    )
                if len(cand_pk) > 100:
                    return _catalog_error_response(
                        422,
                        "CATALOG_FIELD_TOO_LONG",
                        "patient_id_column must not exceed 100 characters.",
                    )
                try:
                    validate_single_column_pk_input(raw_key_column=cand_pk, known_columns=None)
                except DiffValidationError as exc:
                    return _catalog_error_response(422, exc.code, exc.message)
                candidate_pk_to_verify = cand_pk

        target_project = db.query(Project).filter(Project.id == required_pid).first()
        if target_project is not None and is_verified_official_synthetic_lineage_demo_project(
            db, target_project, upload_dir=UPLOAD_DIR
        ):
            return _catalog_error_response(
                409,
                "DEMO_PROJECT_READ_ONLY",
                (
                    "SYN-LINEAGE-DEMO is a canonical verification baseline; "
                    "duplicate or use a custom project to edit catalog metadata."
                ),
            )

        raw_readonly_violation_detail = (
            "RAW dataset read-only permission (0o444 file / 0o555 directory) "
            "or physical file integrity verification failed; catalog metadata update rejected."
        )
        guard = WorkspaceGuard(db, workspace_root=UPLOAD_DIR)
        raw_snapshot = None
        if dataset.type == DatasetType.RAW:
            try:
                raw_snapshot = guard.snapshot_raw_files(
                    [dataset.id],
                    enforce_readonly_modes=True,
                )
            except ReadOnlyDatasetViolationError:
                db.rollback()
                return _catalog_error_response(
                    409,
                    "RAW_READONLY_INTEGRITY_VIOLATION",
                    raw_readonly_violation_detail,
                )

        if candidate_pk_to_verify is not None:
            header_cols, err_resp = _read_primary_parsed_header_columns_or_error(db, dataset)
            if err_resp is not None:
                return err_resp

            header_cols_set = set(header_cols or [])
            try:
                validate_single_column_pk_input(
                    raw_key_column=candidate_pk_to_verify,
                    known_columns=header_cols_set,
                )
            except DiffValidationError as exc:
                return _catalog_error_response(422, exc.code, exc.message)

            if candidate_pk_to_verify not in header_cols_set:
                return _catalog_error_response(
                    422,
                    "PATIENT_ID_COLUMN_NOT_FOUND",
                    f"Specified patient_id_column '{candidate_pk_to_verify}' does not exist in parsed dataset header.",
                )
            validated_pk = candidate_pk_to_verify

        patch_committed = False
        try:
            if fields_set:
                if "name" in fields_set:
                    dataset.name = validated_name
                if "description" in fields_set:
                    dataset.description = validated_desc
                if "study_name" in fields_set:
                    dataset.study_name = validated_study
                if "version_name" in fields_set:
                    dataset.version_name = validated_version
                if "crf_version" in fields_set:
                    dataset.crf_version = validated_crf
                if "patient_id_column" in fields_set:
                    dataset.patient_id_column = validated_pk
                dataset.updated_at = datetime.utcnow()
                db.flush()

            if raw_snapshot is not None:
                guard.verify_raw_files_unchanged(raw_snapshot)

            if fields_set:
                db.commit()
                patch_committed = True
                _revoke_ephemeral_upload_shell(dataset.id)
        except ReadOnlyDatasetViolationError:
            if not patch_committed:
                db.rollback()
            return _catalog_error_response(
                409,
                "RAW_READONLY_INTEGRITY_VIOLATION",
                raw_readonly_violation_detail,
            )
        except Exception:
            if not patch_committed:
                db.rollback()
            raise

        if fields_set:
            try:
                db.refresh(dataset)
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
                raise

        return dataset


@router.post("/{dataset_id}/assign-project", response_model=DatasetResponse)
@router.patch("/{dataset_id}/project", response_model=DatasetResponse)
async def assign_dataset_to_project(
    dataset_id: str,
    payload: AssignProjectRequest,
    db: Session = Depends(get_db),
):
    """
    Explicitly move a legacy unassigned (`project_id IS NULL`) dataset into a target project.
    Fails closed if target project does not exist (404) or if dataset already belongs to another project (409).
    """
    explicit_extra_ids = {
        cid.strip()
        for cid in (payload.explicit_linked_dataset_ids or [])
        if cid and cid.strip()
    }
    async with async_multi_dataset_mutation_guard({dataset_id} | explicit_extra_ids):
        _refresh_clean_read_snapshot(db)
        dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")

        target_pid = _require_project_scope(payload.project_id)
        target_project = db.query(Project).filter(Project.id == target_pid).first()
        if not target_project:
            raise HTTPException(status_code=404, detail="Project not found")

        if dataset.project_id is not None:
            if dataset.project_id == target_project.id:
                return dataset
            raise HTTPException(
                status_code=409,
                detail="CROSS_PROJECT_REASSIGN_FORBIDDEN: Dataset is already assigned to another project",
            )

        candidate_ids = {dataset.id} | explicit_extra_ids
        candidate_datasets: dict[str, Dataset] = {dataset.id: dataset}

        for extra_id in sorted(explicit_extra_ids):
            if extra_id == dataset.id:
                continue
            extra_ds = db.query(Dataset).filter(Dataset.id == extra_id).first()
            if not extra_ds:
                raise HTTPException(status_code=404, detail=f"Linked dataset not found: {extra_id}")
            if extra_ds.project_id is not None and extra_ds.project_id != target_project.id:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"CROSS_PROJECT_REASSIGN_FORBIDDEN: Linked dataset '{extra_id}' "
                        f"is already assigned to project '{extra_ds.project_id}'"
                    ),
                )
            candidate_datasets[extra_id] = extra_ds

        # Check BOTH upstream AND downstream linked datasets across Dataset columns and DatasetLineage.
        # Never silently pull linked children/parents into the project; reject partial assignment (422).
        blocking_ids: set[str] = set()
        blocking_details: List[str] = []

        for member_id, member_ds in candidate_datasets.items():
            neighbor_specs: List[tuple[str, str]] = []
            if member_ds.parent_dataset_id:
                neighbor_specs.append((member_ds.parent_dataset_id, "upstream_version_parent"))
            if member_ds.source_dataset_id:
                neighbor_specs.append((member_ds.source_dataset_id, "upstream_derivation_source"))

            for lin_up in db.query(DatasetLineage).filter(DatasetLineage.child_id == member_id).all():
                if lin_up.parent_id:
                    neighbor_specs.append((lin_up.parent_id, "upstream_lineage"))

            for child_ver in db.query(Dataset).filter(Dataset.parent_dataset_id == member_id).all():
                neighbor_specs.append((child_ver.id, "downstream_version_child"))
            for child_der in db.query(Dataset).filter(Dataset.source_dataset_id == member_id).all():
                neighbor_specs.append((child_der.id, "downstream_derived"))

            for lin_down in db.query(DatasetLineage).filter(DatasetLineage.parent_id == member_id).all():
                if lin_down.child_id:
                    neighbor_specs.append((lin_down.child_id, "downstream_lineage"))

            seen_neighbors: set[str] = set()
            for neighbor_id, relation_kind in neighbor_specs:
                if neighbor_id in candidate_ids or neighbor_id in seen_neighbors:
                    continue
                seen_neighbors.add(neighbor_id)
                linked = db.query(Dataset).filter(Dataset.id == neighbor_id).first()
                if linked is None:
                    continue
                if linked.project_id != target_project.id:
                    blocking_ids.add(linked.id)
                    scope_label = linked.project_id if linked.project_id is not None else "NULL"
                    blocking_details.append(f"{linked.id} ({relation_kind}, project_id={scope_label})")

        if blocking_ids:
            raise HTTPException(
                status_code=422,
                detail=(
                    "CROSS_PROJECT_LINK_FORBIDDEN (LINKED_DATASETS_SCOPE_MISMATCH): "
                    f"Cannot partially assign dataset '{dataset.id}' to project '{target_project.id}' "
                    f"because linked upstream/downstream datasets remain in another scope: "
                    f"[{', '.join(sorted(blocking_ids))}] ({'; '.join(blocking_details)})"
                ),
            )

        for member_ds in candidate_datasets.values():
            member_ds.project_id = target_project.id
        db.commit()
        db.refresh(dataset)
        for member_ds in candidate_datasets.values():
            _revoke_ephemeral_upload_shell(member_ds.id)
            _revoke_ephemeral_upload_shell(member_ds.parent_dataset_id)
            _revoke_ephemeral_upload_shell(member_ds.source_dataset_id)
        return dataset


@router.get("/{dataset_id}/preview", response_model=FilePreview)
async def get_dataset_preview(
    dataset_id: str,
    request: Request,
    response: Response,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(DEFAULT_PREVIEW_LIMIT, ge=1, le=MAX_PREVIEW_LIMIT),
    column_filter: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    projected_columns: Optional[List[str]] = Query(None),
    metadata_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """
    Server-side chunked paginated preview (`offset >= 0`, `1 <= limit <= 500`) for a dataset's
    primary tabular file (or an explicit owned `file_id`), including merged CDISC / `#17` variable labels.
    """
    _reject_preview_path_tokens(dataset_id, file_id)
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    dataset_file = _resolve_scoped_dataset_file_or_404(db, dataset, file_id=file_id)
    effective_filter = (column_filter or "").strip() or (search or "").strip() or None
    return await _build_paginated_dataset_preview(
        db,
        request=request,
        response=response,
        dataset=dataset,
        dataset_file=dataset_file,
        offset=offset,
        limit=limit,
        column_filter=effective_filter,
        projected_columns=projected_columns,
        metadata_only=metadata_only,
    )


@router.get("/{dataset_id}/files/{file_id}/preview", response_model=FilePreview)
async def get_file_preview(
    dataset_id: str,
    file_id: str,
    request: Request,
    response: Response,
    project_id: Optional[str] = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(DEFAULT_PREVIEW_LIMIT, ge=1, le=MAX_PREVIEW_LIMIT),
    column_filter: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    projected_columns: Optional[List[str]] = Query(None),
    metadata_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """Get paginated file structure preview with variable labels and windowed rows."""
    _reject_preview_path_tokens(dataset_id, file_id)
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    dataset_file = _resolve_scoped_dataset_file_or_404(db, dataset, file_id=file_id)
    effective_filter = (column_filter or "").strip() or (search or "").strip() or None
    return await _build_paginated_dataset_preview(
        db,
        request=request,
        response=response,
        dataset=dataset,
        dataset_file=dataset_file,
        offset=offset,
        limit=limit,
        column_filter=effective_filter,
        projected_columns=projected_columns,
        metadata_only=metadata_only,
    )


@router.get("/{dataset_id}/download")
async def download_dataset_raw_file(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Stream the original `0o444` dataset file byte-for-byte (`SHA-256` identical) with strict
    `#3` `project_id` isolation and RFC 5987 `Content-Disposition: attachment`.
    """
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    dataset_file = _resolve_scoped_dataset_file_or_404(db, dataset, file_id=file_id)
    resolved_file = _verify_confined_disk_file_or_404(dataset_file.file_path)

    download_name = dataset_file.original_name or dataset_file.file_name
    fmt = (dataset_file.file_type or resolved_file.suffix.lstrip(".")).strip().lower()
    media_type = _DOWNLOAD_MEDIA_TYPES.get(fmt, "application/octet-stream")

    return FileResponse(
        path=resolved_file,
        media_type=media_type,
        headers={
            "Content-Disposition": _build_rfc5987_content_disposition(download_name),
        },
    )


@router.get("/{dataset_id}/files/{file_id}/download")
async def download_specific_dataset_file(
    dataset_id: str,
    file_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Stream a specific owned `file_id` of `dataset_id` byte-for-byte with strict `HTTP 404` ownership checks."""
    return await download_dataset_raw_file(
        dataset_id=dataset_id,
        project_id=project_id,
        file_id=file_id,
        db=db,
    )


@router.post("/{dataset_id}/files/{file_id}/reparse", response_model=DatasetFileResponse)
async def reparse_file(
    dataset_id: str,
    file_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Re-parse a file that previously failed or needs updating."""
    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
        dataset_file = _resolve_scoped_dataset_file_or_404(db, dataset, file_id=file_id)
        file_path = _verify_confined_disk_file_or_404(dataset_file.file_path)

        try:
            (
                row_count,
                column_count,
                columns,
                column_info_json,
                column_labels,
            ) = FileParser.parse_file_with_labels(file_path)
            dataset_file.row_count = row_count
            dataset_file.column_count = column_count
            dataset_file.column_info = column_info_json
            dataset_file.parse_status = "parsed"
            dataset_file.parse_error = None
            if dataset.row_count is None:
                dataset.row_count = row_count
            if dataset.column_count is None:
                dataset.column_count = column_count
            CodebookService.seed_extracted_variable_labels(
                db,
                dataset=dataset,
                ds_file=dataset_file,
                columns=columns,
                column_labels=column_labels,
            )
        except Exception as e:
            dataset_file.parse_status = "error"
            dataset_file.parse_error = str(e)
            db.commit()
            _revoke_ephemeral_upload_shell(dataset_id)
            raise HTTPException(status_code=400, detail=f"File parsing failed: {str(e)}")

        db.commit()
        _revoke_ephemeral_upload_shell(dataset_id)
        db.refresh(dataset_file)

        return dataset_file


@router.post("/{dataset_id}/reparse-all", response_model=List[DatasetFileResponse])
async def reparse_all_files(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Re-parse all files in a dataset."""
    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

        files = db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).all()

        results = []
        for dataset_file in files:
            try:
                file_path = _verify_confined_disk_file_or_404(dataset_file.file_path)
            except HTTPException:
                dataset_file.parse_status = "error"
                dataset_file.parse_error = "File not found on disk"
                results.append(dataset_file)
                continue

            try:
                (
                    row_count,
                    column_count,
                    columns,
                    column_info_json,
                    column_labels,
                ) = FileParser.parse_file_with_labels(file_path)
                dataset_file.row_count = row_count
                dataset_file.column_count = column_count
                dataset_file.column_info = column_info_json
                dataset_file.parse_status = "parsed"
                dataset_file.parse_error = None
                CodebookService.seed_extracted_variable_labels(
                    db,
                    dataset=dataset,
                    ds_file=dataset_file,
                    columns=columns,
                    column_labels=column_labels,
                )
            except Exception as e:
                dataset_file.parse_status = "error"
                dataset_file.parse_error = str(e)

            results.append(dataset_file)

        db.commit()
        if results:
            _revoke_ephemeral_upload_shell(dataset_id)
        for f in results:
            db.refresh(f)

        return results


@router.delete("/{dataset_id}", status_code=204)
async def delete_dataset(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    x_icde_upload_cleanup_token: Optional[str] = Header(
        default=None,
        alias="X-ICDE-Upload-Cleanup-Token",
    ),
    db: Session = Depends(get_db),
):
    """
    Delete a dataset and all its files via unified 3-phase crash-safe deletion.
    When `X-ICDE-Upload-Cleanup-Token` is supplied (upload failure compensation cleanup),
    eligibility verification and `DeletionCoordinator.delete_dataset` execute atomically inside
    the shared per-dataset mutation lock so a dataset that just finished committing can never be
    deleted by compensation cleanup, and failed/rolled-back deletions preserve retryable tokens.
    """
    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

        if x_icde_upload_cleanup_token is not None:
            existing_file_count = (
                db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset.id).count()
            )
            if not _is_authorized_ephemeral_upload_shell_cleanup(
                db,
                dataset_id=dataset.id,
                project_id=dataset.project_id,
                raw_token=x_icde_upload_cleanup_token,
                existing_count=existing_file_count,
            ):
                return _catalog_error_response(
                    409,
                    "EPHEMERAL_UPLOAD_OWNERSHIP_REQUIRED",
                    (
                        "Upload compensation cleanup refused: target dataset is not an uncommitted "
                        "temporary shell owned by the supplied upload cleanup token."
                    ),
                )

        coordinator = DeletionCoordinator(db, upload_dir=UPLOAD_DIR)
        try:
            coordinator.delete_dataset(dataset)
        except DeletionError as exc:
            return exc.to_json_response()

        _revoke_ephemeral_upload_shell(dataset_id)
        return Response(status_code=204)


def _relationship_error_response(
    status_code: int,
    code: str,
    detail: str,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "code": code,
            "message": detail,
            "detail": detail,
        },
    )


def _dataset_has_writable_disk_paths(dataset: Dataset) -> bool:
    """
    Check whether a `RAW` dataset currently has any writable file or directory bit (`0o222`)
    on disk (e.g. a previously `DERIVED` dataset just unbound to `RAW`). When already `0o444` /
    `0o555`, returns `False` so `os.chmod` is never called on existing read-only `RAW` files.
    """
    write_bits = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    if dataset.folder_path:
        folder = Path(dataset.folder_path).expanduser()
        try:
            if folder.exists() and not folder.is_symlink():
                if (os.lstat(folder).st_mode & write_bits) != 0:
                    return True
        except OSError:
            pass
    for ds_file in dataset.files:
        if ds_file.file_path:
            fpath = Path(ds_file.file_path).expanduser()
            try:
                if fpath.exists() and not fpath.is_symlink():
                    if (os.lstat(fpath).st_mode & write_bits) != 0:
                        return True
            except OSError:
                pass
    return False


@router.put("/{dataset_id}/relationship", response_model=DatasetResponse)
async def set_dataset_relationship(
    dataset_id: str,
    request: SetRelationshipRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Set, rebind, or unbind (`relationship_type="none"`) upstream lineage for a dataset strictly
    within a single project scope, enforcing incremental DAG reachability cycle protection (`422`),
    `#5` stale propagation, `#18` `ScriptRevision` provenance locking, and `RAW 0o444` invariance.
    """
    q_pid = (project_id or "").strip() or None
    b_pid = (request.project_id or "").strip() or None
    if q_pid is not None and b_pid is not None and q_pid != b_pid:
        return _relationship_error_response(
            422,
            "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN",
            (
                "CROSS_PROJECT_LINK_FORBIDDEN (CROSS_PROJECT_RELATIONSHIP_FORBIDDEN): "
                "Conflicting project_id in query and request body"
            ),
        )

    explicit_pid = q_pid if q_pid is not None else b_pid
    norm_source_id = (request.source_dataset_id or "").strip() or None
    norm_parent_id = (request.parent_dataset_id or "").strip() or None
    norm_script_id = (request.script_id or "").strip() or None

    async with async_multi_dataset_mutation_guard([dataset_id, norm_source_id, norm_parent_id]):
        _refresh_clean_read_snapshot(db)
        dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
        if not dataset:
            raise HTTPException(status_code=404, detail="Dataset not found")

        if explicit_pid is not None:
            if dataset.project_id is None:
                return _relationship_error_response(
                    422,
                    "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN",
                    "CROSS_PROJECT_LINK_FORBIDDEN: Target dataset does not belong to requested project_id",
                )
            if dataset.project_id != explicit_pid:
                return _relationship_error_response(
                    404,
                    "CROSS_PROJECT_DATASET_ACCESS_DENIED",
                    "CROSS_PROJECT_DATASET_ACCESS_DENIED: Dataset does not belong to requested project_id",
                )
            effective_pid = explicit_pid
        else:
            if not dataset.project_id:
                return _relationship_error_response(
                    422,
                    "PROJECT_SCOPE_REQUIRED",
                    (
                        "PROJECT_SCOPE_REQUIRED: Target dataset must belong to an assigned project_id "
                        "before configuring lineage relationships"
                    ),
                )
            effective_pid = dataset.project_id

        target_project = db.query(Project).filter(Project.id == effective_pid).first()
        is_readonly_demo_project = (
            target_project is not None
            and is_verified_official_synthetic_lineage_demo_project(
                db, target_project, upload_dir=UPLOAD_DIR
            )
        )
        readonly_demo_detail = (
            "DEMO_PROJECT_READ_ONLY: SYN-LINEAGE-DEMO is a canonical verification baseline; "
            "duplicate or use a custom project to edit relationships"
        )

        was_stale = bool(dataset.is_stale)
        prev_stale_reason = dataset.stale_reason
        existing_incoming_edges = (
            db.query(DatasetLineage)
            .filter(DatasetLineage.child_id == dataset.id)
            .all()
        )
        prev_derived_provenance: set[
            tuple[str, Optional[str], Optional[int], Optional[str]]
        ] = {
            (
                edge.parent_id,
                edge.script_id,
                edge.script_revision_number,
                edge.script_code_sha256,
            )
            for edge in existing_incoming_edges
            if (edge.relationship or "").strip().upper() == "DERIVED_FROM" and edge.parent_id
        }
        prev_derived_parent_ids = {prov[0] for prov in prev_derived_provenance}
        if dataset.source_dataset_id and dataset.source_dataset_id not in prev_derived_parent_ids:
            prev_derived_parent_ids.add(dataset.source_dataset_id)
            prev_derived_provenance.add(
                (
                    dataset.source_dataset_id,
                    dataset.script_id,
                    None,
                    None,
                )
            )

        try:
            version_parent_for_stale: Optional[Dataset] = None
            if request.relationship_type == "none":
                if is_readonly_demo_project:
                    return _relationship_error_response(
                        409,
                        "DEMO_PROJECT_READ_ONLY",
                        readonly_demo_detail,
                    )
                dataset.parent_dataset_id = None
                dataset.source_dataset_id = None
                dataset.script_id = None
                dataset.is_manual = False
                dataset.is_stale = False
                dataset.stale_reason = None
                dataset.type = DatasetType.RAW
                sync_dataset_relationship_lineage(
                    db,
                    dataset_id=dataset.id,
                    relationship_type="none",
                )

            elif request.relationship_type == "version":
                if (
                    norm_source_id is not None
                    and norm_parent_id is not None
                    and norm_source_id != norm_parent_id
                ):
                    return _relationship_error_response(
                        422,
                        "CONFLICTING_UPSTREAM_DATASET_ID",
                        "Conflicting source_dataset_id and parent_dataset_id for version relationship",
                    )
                upstream_id = norm_source_id or norm_parent_id
                if not upstream_id:
                    return _relationship_error_response(
                        422,
                        "SOURCE_DATASET_REQUIRED",
                        "source_dataset_id (or parent_dataset_id) is required for version relationship",
                    )

                parent = db.query(Dataset).filter(Dataset.id == upstream_id).first()
                if not parent:
                    if upstream_id == dataset.id:
                        parent = dataset
                    else:
                        raise HTTPException(status_code=404, detail="Parent dataset not found")
                if parent.project_id != effective_pid:
                    return _relationship_error_response(
                        422,
                        "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN",
                        (
                            "CROSS_PROJECT_LINK_FORBIDDEN (CROSS_PROJECT_RELATIONSHIP_FORBIDDEN): "
                            "Parent dataset and target dataset must belong to the exact same project_id"
                        ),
                    )

                cycle_hit = find_rebind_lineage_cycle(
                    db,
                    bound_project_id=effective_pid,
                    target_dataset=dataset,
                    upstream_dataset=parent,
                )
                if cycle_hit is not None:
                    cycle_path, cycle_display, has_derived_on_path = cycle_hit
                    used_legacy_parent_only = (
                        norm_source_id is None and norm_parent_id is not None
                    )
                    err_code = (
                        "VERSION_CYCLE_DETECTED"
                        if (used_legacy_parent_only and not has_derived_on_path)
                        else "LINEAGE_CYCLE_DETECTED"
                    )
                    raise StaleRederiveError(
                        code=err_code,
                        message=f"Detected lineage cycle: {cycle_display}",
                        extra={
                            "cycle_path": cycle_path,
                            "cycle_display": cycle_display,
                        },
                    )

                if is_readonly_demo_project:
                    return _relationship_error_response(
                        409,
                        "DEMO_PROJECT_READ_ONLY",
                        readonly_demo_detail,
                    )

                dataset.parent_dataset_id = parent.id
                dataset.source_dataset_id = None
                dataset.script_id = None
                dataset.is_manual = False
                dataset.is_stale = False
                dataset.stale_reason = None
                dataset.type = DatasetType.RAW
                if request.version_name:
                    dataset.version_name = request.version_name
                sync_dataset_relationship_lineage(
                    db,
                    dataset_id=dataset.id,
                    relationship_type="version",
                    parent_id=parent.id,
                )
                version_parent_for_stale = parent

            elif request.relationship_type == "derived":
                upstream_id = norm_source_id
                if not upstream_id:
                    return _relationship_error_response(
                        422,
                        "SOURCE_DATASET_REQUIRED",
                        "source_dataset_id is required for derived relationship",
                    )

                source = db.query(Dataset).filter(Dataset.id == upstream_id).first()
                if not source:
                    if upstream_id == dataset.id:
                        source = dataset
                    else:
                        raise HTTPException(status_code=404, detail="Source dataset not found")
                if source.project_id != effective_pid:
                    return _relationship_error_response(
                        422,
                        "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN",
                        (
                            "CROSS_PROJECT_LINK_FORBIDDEN (CROSS_PROJECT_RELATIONSHIP_FORBIDDEN): "
                            "Source dataset and target dataset must belong to the exact same project_id"
                        ),
                    )

                resolved_script: Optional[Script] = None
                locked_rev_num: Optional[int] = None
                locked_code_sha: Optional[str] = None
                if norm_script_id is not None:
                    script_obj = db.query(Script).filter(Script.id == norm_script_id).first()
                    if not script_obj:
                        raise HTTPException(status_code=404, detail="Script not found")
                    if script_obj.project_id != effective_pid:
                        return _relationship_error_response(
                            422,
                            "CROSS_PROJECT_RELATIONSHIP_FORBIDDEN",
                            (
                                "CROSS_PROJECT_LINK_FORBIDDEN (CROSS_PROJECT_RELATIONSHIP_FORBIDDEN): "
                                "Script and target dataset must belong to the exact same project_id"
                            ),
                        )
                    resolved_script = script_obj

                cycle_hit = find_rebind_lineage_cycle(
                    db,
                    bound_project_id=effective_pid,
                    target_dataset=dataset,
                    upstream_dataset=source,
                )
                if cycle_hit is not None:
                    cycle_path, cycle_display, _ = cycle_hit
                    raise StaleRederiveError(
                        code="LINEAGE_CYCLE_DETECTED",
                        message=f"Detected lineage cycle: {cycle_display}",
                        extra={
                            "cycle_path": cycle_path,
                            "cycle_display": cycle_display,
                        },
                    )

                if is_readonly_demo_project:
                    return _relationship_error_response(
                        409,
                        "DEMO_PROJECT_READ_ONLY",
                        readonly_demo_detail,
                    )

                resolved_script_id = resolved_script.id if resolved_script is not None else None
                if resolved_script is not None:
                    latest_rev = ScriptRevisionService.ensure_initial_revision(db, resolved_script)
                    locked_rev_num = (
                        resolved_script.current_revision_number or latest_rev.revision_number
                    )
                    locked_code_sha = resolved_script.code_sha256 or latest_rev.code_sha256

                new_derived_provenance: set[
                    tuple[str, Optional[str], Optional[int], Optional[str]]
                ] = {
                    (
                        source.id,
                        resolved_script_id,
                        locked_rev_num if resolved_script_id else None,
                        locked_code_sha if resolved_script_id else None,
                    )
                }

                dataset.source_dataset_id = source.id
                dataset.parent_dataset_id = None
                dataset.script_id = resolved_script_id
                dataset.is_manual = bool(request.is_manual) if resolved_script is None else False
                dataset.type = DatasetType.DERIVED
                sync_dataset_relationship_lineage(
                    db,
                    dataset_id=dataset.id,
                    relationship_type="derived",
                    parent_id=source.id,
                    script_id=resolved_script_id,
                    script_revision_number=locked_rev_num,
                    script_code_sha256=locked_code_sha,
                )
                evaluate_and_propagate_stale_on_derived_bind(
                    db,
                    target_dataset=dataset,
                    source_dataset=source,
                    bound_project_id=effective_pid,
                    was_stale=was_stale,
                    prev_stale_reason=prev_stale_reason,
                    prev_derived_parent_ids=prev_derived_parent_ids,
                    prev_derived_provenance=prev_derived_provenance,
                    new_derived_provenance=new_derived_provenance,
                )

            if request.description:
                dataset.description = request.description

            if version_parent_for_stale is not None:
                propagate_stale_on_new_version(
                    db,
                    parent_version=version_parent_for_stale,
                    new_version=dataset,
                    bound_project_id=effective_pid,
                )
        except StaleRederiveError as exc:
            db.rollback()
            return exc.to_json_response()

        db.commit()
        db.refresh(dataset)
        _revoke_ephemeral_upload_shell(dataset.id)
        _revoke_ephemeral_upload_shell(dataset.parent_dataset_id)
        _revoke_ephemeral_upload_shell(dataset.source_dataset_id)

        if (
            dataset.type == DatasetType.RAW
            and dataset.files
            and _dataset_has_writable_disk_paths(dataset)
        ):
            from ..harness.workspace_guard import WorkspaceGuard

            WorkspaceGuard(db, workspace_root=UPLOAD_DIR).lock_raw_dataset_files(dataset.id)

        return dataset


@router.get("/{dataset_id}/versions", response_model=List[DatasetResponse])
async def get_dataset_versions(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get cycle-safe version history of a dataset (all versions in the same project lineage)."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

    up_visited: set[str] = {dataset.id}
    root = dataset
    while True:
        parent_id = root.parent_dataset_id
        if not parent_id:
            ver_edge = (
                db.query(DatasetLineage)
                .filter(
                    DatasetLineage.child_id == root.id,
                    DatasetLineage.relationship == "VERSION_OF",
                )
                .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
                .first()
            )
            parent_id = ver_edge.parent_id if ver_edge else None
        if not parent_id or parent_id in up_visited:
            break
        parent = db.query(Dataset).filter(Dataset.id == parent_id).first()
        if not parent or parent.project_id != dataset.project_id:
            break
        up_visited.add(parent.id)
        root = parent

    versions: List[Dataset] = []
    down_visited: set[str] = set()

    def collect_descendants(node: Dataset):
        if node.id in down_visited:
            return
        down_visited.add(node.id)
        versions.append(node)

        direct_children = (
            db.query(Dataset)
            .filter(
                Dataset.parent_dataset_id == node.id,
                Dataset.project_id == dataset.project_id
                if dataset.project_id is not None
                else Dataset.project_id.is_(None),
            )
            .order_by(Dataset.created_at.asc(), Dataset.id.asc())
            .all()
        )
        child_by_id = {c.id: c for c in direct_children}

        lin_edges = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id == node.id,
                DatasetLineage.relationship == "VERSION_OF",
            )
            .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
            .all()
        )
        for edge in lin_edges:
            if edge.child_id and edge.child_id not in child_by_id:
                extra_child = db.query(Dataset).filter(Dataset.id == edge.child_id).first()
                if extra_child and extra_child.project_id == dataset.project_id:
                    child_by_id[extra_child.id] = extra_child

        for child in child_by_id.values():
            collect_descendants(child)

    collect_descendants(root)
    return versions


def _resolve_f05_project_scope(
    query_project_id: Optional[str],
    body_project_id: Optional[str] = None,
    *,
    mismatch_code: str,
    error_cls=DiffValidationError,
) -> str:
    q_norm = (query_project_id or "").strip() or None
    b_norm = (body_project_id or "").strip() or None
    if q_norm is not None and b_norm is not None and q_norm != b_norm:
        raise error_cls(
            code=mismatch_code,
            message=f"{mismatch_code}: Conflicting project_id in query and request body.",
            status_code=422,
        )
    resolved = q_norm if q_norm is not None else b_norm
    if not resolved:
        raise error_cls(
            code="PROJECT_SCOPE_REQUIRED",
            message=(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for project-scoped "
                "dataset operations."
            ),
            status_code=422,
        )
    return resolved


def _get_f05_scoped_dataset(
    db: Session,
    dataset_id: str,
    *,
    required_project_id: str,
    cross_project_code: str = "CROSS_PROJECT_DATASET_ACCESS_DENIED",
    cross_project_status: int = 404,
    error_cls=DiffValidationError,
) -> Dataset:
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise error_cls(
            code="DATASET_NOT_FOUND",
            message="Dataset not found.",
            status_code=404,
        )
    if dataset.project_id != required_project_id:
        raise error_cls(
            code=cross_project_code,
            message=(
                f"{cross_project_code}: Dataset does not belong to requested project_id."
            ),
            status_code=cross_project_status,
        )
    return dataset


@router.get("/{dataset_id}/diff", response_model=DatasetDiffResponse)
async def get_dataset_version_diff(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    base_dataset_id: Optional[str] = Query(None),
    key_column: Optional[List[str]] = Query(None),
    key_columns: Optional[List[str]] = Query(None),
    limit: int = Query(DEFAULT_CELL_DIFF_LIMIT, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    column: Optional[str] = Query(None),
    column_filter: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Compare `base_dataset_id` (or linked parent version) against `dataset_id` using vectorized
    single-column unique PK mask comparison (`PIS-F05` v1).
    """
    try:
        required_pid = _resolve_f05_project_scope(
            project_id,
            mismatch_code="CROSS_PROJECT_DIFF_FORBIDDEN",
            error_cls=DiffValidationError,
        )
        target_dataset = _get_f05_scoped_dataset(
            db,
            dataset_id,
            required_project_id=required_pid,
            cross_project_code="CROSS_PROJECT_DATASET_ACCESS_DENIED",
            cross_project_status=404,
            error_cls=DiffValidationError,
        )
        return compare_project_datasets(
            db,
            target_dataset=target_dataset,
            bound_project_id=required_pid,
            upload_dir=UPLOAD_DIR,
            base_dataset_id=base_dataset_id,
            raw_key_column=key_column,
            raw_key_columns=key_columns,
            limit=limit,
            offset=offset,
            column=column,
            column_filter=column_filter,
            search=search,
        )
    except DiffValidationError as exc:
        return exc.to_json_response()


@router.post("/{dataset_id}/diff", response_model=DatasetDiffResponse)
async def post_dataset_version_diff(
    dataset_id: str,
    diff_request: Optional[DatasetDiffRequest] = Body(default=None),
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    POST variant of vectorized single-column unique PK version diff accepting JSON body options.
    """
    req = diff_request or DatasetDiffRequest()
    try:
        required_pid = _resolve_f05_project_scope(
            project_id,
            req.project_id,
            mismatch_code="CROSS_PROJECT_DIFF_FORBIDDEN",
            error_cls=DiffValidationError,
        )
        target_dataset = _get_f05_scoped_dataset(
            db,
            dataset_id,
            required_project_id=required_pid,
            cross_project_code="CROSS_PROJECT_DATASET_ACCESS_DENIED",
            cross_project_status=404,
            error_cls=DiffValidationError,
        )
        return compare_project_datasets(
            db,
            target_dataset=target_dataset,
            bound_project_id=required_pid,
            upload_dir=UPLOAD_DIR,
            base_dataset_id=req.base_dataset_id,
            raw_key_column=req.key_column,
            raw_key_columns=req.key_columns,
            limit=req.limit,
            offset=req.offset,
            column=req.column,
            column_filter=req.column_filter,
            search=req.search,
        )
    except DiffValidationError as exc:
        return exc.to_json_response()


@router.post("/{dataset_id}/re-derive", response_model=DatasetResponse)
async def rederive_stale_dataset(
    dataset_id: str,
    rederive_request: Optional[ReDeriveDatasetRequest] = Body(default=None),
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    One-click re-derive of a `DERIVED` dataset against its latest upstream lock version (or an
    explicit same-version-chain `source_dataset_id`) via the isolated `ScriptExecutor` subprocess.
    """
    req = rederive_request or ReDeriveDatasetRequest()
    async with async_multi_dataset_mutation_guard([dataset_id, req.source_dataset_id]):
        _refresh_clean_read_snapshot(db)
        try:
            required_pid = _resolve_f05_project_scope(
                project_id,
                req.project_id,
                mismatch_code="CROSS_PROJECT_REDERIVE_FORBIDDEN",
                error_cls=StaleRederiveError,
            )
            dataset = _get_f05_scoped_dataset(
                db,
                dataset_id,
                required_project_id=required_pid,
                cross_project_code="CROSS_PROJECT_REDERIVE_FORBIDDEN",
                cross_project_status=422,
                error_cls=StaleRederiveError,
            )
            rederived = re_derive_dataset(
                db,
                target_dataset=dataset,
                bound_project_id=required_pid,
                upload_dir=UPLOAD_DIR,
                explicit_source_dataset_id=req.source_dataset_id,
                cascade_upstream=req.cascade_upstream,
            )
            _revoke_ephemeral_upload_shell(rederived.id)
            _revoke_ephemeral_upload_shell(rederived.source_dataset_id)
            return rederived
        except StaleRederiveError as exc:
            db.rollback()
            return exc.to_json_response()


@router.post("/{dataset_id}/derive", response_model=DatasetResponse, status_code=201)
async def derive_dataset(
    dataset_id: str,
    derive_request: DeriveDatasetRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Create a derived dataset by applying a same-project script under explicit `project_id`."""
    required_pid = _resolve_dual_project_scope(
        project_id,
        derive_request.project_id,
        "CROSS_PROJECT_SCRIPT_ACCESS_DENIED",
    )
    async with async_dataset_mutation_guard(dataset_id):
        _refresh_clean_read_snapshot(db)
        source = db.query(Dataset).filter(Dataset.id == dataset_id).first()
        if not source:
            raise HTTPException(status_code=404, detail="Source dataset not found")

        if source.project_id != required_pid:
            raise HTTPException(
                status_code=422,
                detail="CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Source dataset does not belong to requested project_id",
            )

        script = db.query(Script).filter(Script.id == derive_request.script_id).first()
        if not script:
            raise HTTPException(status_code=404, detail="Script not found")

        if script.project_id != required_pid or script.project_id != source.project_id:
            raise HTTPException(
                status_code=422,
                detail=(
                    "CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Script project_id does not match "
                    "source dataset project_id"
                ),
            )

        executor = ScriptExecutor()
        result = await ScriptRevisionService.execute_and_save_locked_async(
            db,
            script=script,
            source_dataset=source,
            output_name=derive_request.output_name,
            output_dir=UPLOAD_DIR,
            executor=executor,
        )

        if not result.success:
            raise HTTPException(status_code=400, detail=result.error)

        _revoke_ephemeral_upload_shell(dataset_id)
        return result.dataset


@router.get("/{dataset_id}/derived", response_model=List[DatasetResponse])
async def get_derived_datasets(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get all datasets derived from this source within the same project."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

    derived_query = db.query(Dataset).filter(Dataset.source_dataset_id == dataset_id)
    if dataset.project_id is not None:
        derived_query = derived_query.filter(Dataset.project_id == dataset.project_id)
    else:
        derived_query = derived_query.filter(Dataset.project_id.is_(None))
    return derived_query.all()


@router.get("/{dataset_id}/lineage")
async def get_dataset_lineage(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get full lineage of a dataset (ancestors and descendants strictly confined to bound `project_id`)."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    bound_project_id = dataset.project_id
    assert bound_project_id is not None

    ancestors = []
    recorded_ancestor_ids: set[str] = {dataset.id}
    visited = set()

    def _same_scope(candidate: Optional[Dataset]) -> bool:
        return (
            candidate is not None
            and candidate.project_id is not None
            and candidate.project_id == bound_project_id
        )

    def find_ancestors(node: Dataset):
        if node.id in visited:
            return
        visited.add(node.id)

        if node.parent_dataset_id:
            parent = (
                db.query(Dataset)
                .filter(
                    Dataset.id == node.parent_dataset_id,
                    Dataset.project_id == bound_project_id,
                )
                .first()
            )
            if _same_scope(parent):
                if parent.id not in recorded_ancestor_ids:
                    recorded_ancestor_ids.add(parent.id)
                    ancestors.append({
                        "id": parent.id,
                        "name": parent.name,
                        "type": parent.type.value if parent.type else "RAW",
                        "relationship": "version_parent",
                    })
                find_ancestors(parent)

        if node.source_dataset_id:
            source = (
                db.query(Dataset)
                .filter(
                    Dataset.id == node.source_dataset_id,
                    Dataset.project_id == bound_project_id,
                )
                .first()
            )
            if _same_scope(source):
                if source.id not in recorded_ancestor_ids:
                    recorded_ancestor_ids.add(source.id)
                    ancestors.append({
                        "id": source.id,
                        "name": source.name,
                        "type": source.type.value if source.type else "RAW",
                        "relationship": "derivation_source",
                    })
                find_ancestors(source)

        for lin_up in db.query(DatasetLineage).filter(DatasetLineage.child_id == node.id).all():
            if not lin_up.parent_id:
                continue
            lin_parent = (
                db.query(Dataset)
                .filter(
                    Dataset.id == lin_up.parent_id,
                    Dataset.project_id == bound_project_id,
                )
                .first()
            )
            if _same_scope(lin_parent):
                if lin_parent.id not in recorded_ancestor_ids:
                    recorded_ancestor_ids.add(lin_parent.id)
                    rel_label = (
                        "version_parent"
                        if (lin_up.relationship or "").upper() == "VERSION_OF"
                        else "derivation_source"
                    )
                    ancestors.append({
                        "id": lin_parent.id,
                        "name": lin_parent.name,
                        "type": lin_parent.type.value if lin_parent.type else "RAW",
                        "relationship": rel_label,
                    })
                find_ancestors(lin_parent)

    find_ancestors(dataset)

    descendants = []
    recorded_descendant_ids: set[str] = {dataset.id}
    visited.clear()

    def find_descendants(node: Dataset):
        if node.id in visited:
            return
        visited.add(node.id)

        version_children = (
            db.query(Dataset)
            .filter(
                Dataset.parent_dataset_id == node.id,
                Dataset.project_id == bound_project_id,
            )
            .all()
        )
        for child in version_children:
            if _same_scope(child):
                if child.id not in recorded_descendant_ids:
                    recorded_descendant_ids.add(child.id)
                    descendants.append({
                        "id": child.id,
                        "name": child.name,
                        "type": child.type.value if child.type else "RAW",
                        "relationship": "version_child",
                    })
                find_descendants(child)

        derived = (
            db.query(Dataset)
            .filter(
                Dataset.source_dataset_id == node.id,
                Dataset.project_id == bound_project_id,
            )
            .all()
        )
        for d in derived:
            if _same_scope(d):
                if d.id not in recorded_descendant_ids:
                    recorded_descendant_ids.add(d.id)
                    descendants.append({
                        "id": d.id,
                        "name": d.name,
                        "type": d.type.value if d.type else "DERIVED",
                        "relationship": "derived",
                    })
                find_descendants(d)

        for lin_down in db.query(DatasetLineage).filter(DatasetLineage.parent_id == node.id).all():
            if not lin_down.child_id:
                continue
            lin_child = (
                db.query(Dataset)
                .filter(
                    Dataset.id == lin_down.child_id,
                    Dataset.project_id == bound_project_id,
                )
                .first()
            )
            if _same_scope(lin_child):
                if lin_child.id not in recorded_descendant_ids:
                    recorded_descendant_ids.add(lin_child.id)
                    rel_label = (
                        "version_child"
                        if (lin_down.relationship or "").upper() == "VERSION_OF"
                        else "derived"
                    )
                    descendants.append({
                        "id": lin_child.id,
                        "name": lin_child.name,
                        "type": lin_child.type.value if lin_child.type else "DERIVED",
                        "relationship": rel_label,
                    })
                find_descendants(lin_child)

    find_descendants(dataset)
    nodes, edges = build_connected_dataset_lineage_graph(
        db,
        focus_dataset=dataset,
        bound_project_id=bound_project_id,
    )

    return {
        "dataset": {
            "id": dataset.id,
            "name": dataset.name,
            "type": dataset.type.value if dataset.type else "RAW",
        },
        "ancestors": ancestors,
        "descendants": descendants,
        "nodes": nodes,
        "edges": edges,
    }
