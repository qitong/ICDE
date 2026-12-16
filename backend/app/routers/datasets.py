import os
from pathlib import Path
import stat
from typing import List, Optional
import uuid

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..config import ALLOWED_EXTENSIONS, MAX_FILE_SIZE, UPLOAD_DIR
from ..database import get_db
from ..models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from ..models.project import Project
from ..models.script import Script
from ..schemas.dataset import (
    AssignProjectRequest,
    DatasetCreate,
    DatasetDiffRequest,
    DatasetDiffResponse,
    DatasetFileResponse,
    DatasetResponse,
    FilePreview,
    ReDeriveDatasetRequest,
    SetRelationshipRequest,
)
from ..schemas.script import DeriveDatasetRequest
from ..services.deletion_coordinator import DeletionCoordinator, DeletionError
from ..services.diff_calculator import (
    DEFAULT_CELL_DIFF_LIMIT,
    DiffValidationError,
    compare_project_datasets,
)
from ..services.file_parser import FileParser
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

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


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

    db.commit()
    db.refresh(dataset)

    return dataset


@router.post("/{dataset_id}/files", response_model=List[DatasetFileResponse])
async def upload_files(
    dataset_id: str,
    files: List[UploadFile] = File(...),
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Upload files to a dataset."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

    # Temporarily restore folder write bit when appending new uploaded files to an existing RAW dataset
    dataset_folder = Path(dataset.folder_path)
    if dataset.type == DatasetType.RAW and dataset_folder.exists():
        os.chmod(dataset_folder, 0o755)

    uploaded_files: List[DatasetFile] = []

    for file in files:
        ext = Path(file.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"File type '{ext}' not allowed. Allowed types: {', '.join(ALLOWED_EXTENSIONS)}"
            )

        file_id = str(uuid.uuid4())
        file_name = f"{file_id}{ext}"
        file_path = Path(dataset.folder_path) / file_name

        content = await file.read()
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=400,
                detail=f"File '{file.filename}' exceeds maximum size of {MAX_FILE_SIZE // (1024*1024)}MB"
            )

        with open(file_path, "wb") as f:
            f.write(content)

        dataset_file = DatasetFile(
            id=file_id,
            dataset_id=dataset_id,
            file_name=file_name,
            original_name=file.filename,
            file_path=str(file_path),
            file_type=ext.lstrip("."),
            file_size=len(content),
            parse_status="pending",
        )

        try:
            row_count, column_count, columns, column_info_json = FileParser.parse_file(file_path)
            dataset_file.row_count = row_count
            dataset_file.column_count = column_count
            dataset_file.column_info = column_info_json
            dataset_file.parse_status = "parsed"
            if dataset.row_count is None:
                dataset.row_count = row_count
            if dataset.column_count is None:
                dataset.column_count = column_count
        except Exception as e:
            dataset_file.parse_status = "error"
            dataset_file.parse_error = str(e)

        db.add(dataset_file)
        uploaded_files.append(dataset_file)

    dataset.file_count = (
        db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).count()
        + len(uploaded_files)
    )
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

    db.commit()

    for f in uploaded_files:
        db.refresh(f)

    if dataset.type == DatasetType.RAW:
        from ..harness.workspace_guard import WorkspaceGuard
        WorkspaceGuard(db, workspace_root=UPLOAD_DIR).lock_raw_dataset_files(dataset.id)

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

    explicit_extra_ids = {
        cid.strip()
        for cid in (payload.explicit_linked_dataset_ids or [])
        if cid and cid.strip()
    }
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
    return dataset


@router.get("/{dataset_id}/files/{file_id}/preview", response_model=FilePreview)
async def get_file_preview(
    dataset_id: str,
    file_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get file structure preview with sample rows."""
    _get_scoped_dataset(db, dataset_id, project_id=project_id)

    dataset_file = (
        db.query(DatasetFile)
        .filter(DatasetFile.id == file_id, DatasetFile.dataset_id == dataset_id)
        .first()
    )

    if not dataset_file:
        raise HTTPException(status_code=404, detail="File not found")

    if dataset_file.parse_status == "error":
        raise HTTPException(
            status_code=400,
            detail=f"File parsing failed: {dataset_file.parse_error}"
        )

    file_path = Path(dataset_file.file_path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    try:
        preview = FileParser.get_preview(file_path, file_id, dataset_file.original_name)
        return preview
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading file: {str(e)}")


@router.post("/{dataset_id}/files/{file_id}/reparse", response_model=DatasetFileResponse)
async def reparse_file(
    dataset_id: str,
    file_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Re-parse a file that previously failed or needs updating."""
    _get_scoped_dataset(db, dataset_id, project_id=project_id)

    dataset_file = (
        db.query(DatasetFile)
        .filter(DatasetFile.id == file_id, DatasetFile.dataset_id == dataset_id)
        .first()
    )

    if not dataset_file:
        raise HTTPException(status_code=404, detail="File not found")

    file_path = Path(dataset_file.file_path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    try:
        row_count, column_count, columns, column_info_json = FileParser.parse_file(file_path)
        dataset_file.row_count = row_count
        dataset_file.column_count = column_count
        dataset_file.column_info = column_info_json
        dataset_file.parse_status = "parsed"
        dataset_file.parse_error = None
    except Exception as e:
        dataset_file.parse_status = "error"
        dataset_file.parse_error = str(e)
        db.commit()
        raise HTTPException(status_code=400, detail=f"File parsing failed: {str(e)}")

    db.commit()
    db.refresh(dataset_file)

    return dataset_file


@router.post("/{dataset_id}/reparse-all", response_model=List[DatasetFileResponse])
async def reparse_all_files(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Re-parse all files in a dataset."""
    _get_scoped_dataset(db, dataset_id, project_id=project_id)

    files = db.query(DatasetFile).filter(DatasetFile.dataset_id == dataset_id).all()

    results = []
    for dataset_file in files:
        file_path = Path(dataset_file.file_path)
        if not file_path.exists():
            dataset_file.parse_status = "error"
            dataset_file.parse_error = "File not found on disk"
            results.append(dataset_file)
            continue

        try:
            row_count, column_count, columns, column_info_json = FileParser.parse_file(file_path)
            dataset_file.row_count = row_count
            dataset_file.column_count = column_count
            dataset_file.column_info = column_info_json
            dataset_file.parse_status = "parsed"
            dataset_file.parse_error = None
        except Exception as e:
            dataset_file.parse_status = "error"
            dataset_file.parse_error = str(e)

        results.append(dataset_file)

    db.commit()
    for f in results:
        db.refresh(f)

    return results


@router.delete("/{dataset_id}", status_code=204)
async def delete_dataset(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Delete a dataset and all its files via unified 3-phase crash-safe deletion."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

    coordinator = DeletionCoordinator(db, upload_dir=UPLOAD_DIR)
    try:
        coordinator.delete_dataset(dataset)
    except DeletionError as exc:
        return exc.to_json_response()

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

    norm_source_id = (request.source_dataset_id or "").strip() or None
    norm_parent_id = (request.parent_dataset_id or "").strip() or None
    norm_script_id = (request.script_id or "").strip() or None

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
        return re_derive_dataset(
            db,
            target_dataset=dataset,
            bound_project_id=required_pid,
            upload_dir=UPLOAD_DIR,
            explicit_source_dataset_id=req.source_dataset_id,
            cascade_upstream=req.cascade_upstream,
        )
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
    result = executor.execute_and_save(
        script=script,
        source_dataset=source,
        output_name=derive_request.output_name,
        output_dir=UPLOAD_DIR,
        db=db,
    )

    if not result.success:
        raise HTTPException(status_code=400, detail=result.error)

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
