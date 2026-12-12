import os
from pathlib import Path
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy.orm import Session

from ..config import ALLOWED_EXTENSIONS, MAX_FILE_SIZE, UPLOAD_DIR
from ..database import get_db
from ..models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from ..models.project import Project
from ..models.script import Script
from ..schemas.dataset import (
    AssignProjectRequest,
    DatasetCreate,
    DatasetFileResponse,
    DatasetResponse,
    FilePreview,
    SetRelationshipRequest,
)
from ..schemas.script import DeriveDatasetRequest
from ..services.deletion_coordinator import DeletionCoordinator, DeletionError
from ..services.file_parser import FileParser
from ..services.lineage_graph_service import build_connected_dataset_lineage_graph
from ..services.script_executor import ScriptExecutor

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


@router.put("/{dataset_id}/relationship", response_model=DatasetResponse)
async def set_dataset_relationship(
    dataset_id: str,
    request: SetRelationshipRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Set relationship for a dataset (version or derived), strictly within the same bound project_id."""
    required_pid = _resolve_dual_project_scope(
        project_id,
        request.project_id,
        "CROSS_PROJECT_LINK_FORBIDDEN",
    )
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.project_id != required_pid:
        raise HTTPException(
            status_code=422,
            detail="CROSS_PROJECT_LINK_FORBIDDEN: Target dataset does not belong to requested project_id",
        )

    if request.relationship_type == "none":
        dataset.parent_dataset_id = None
        dataset.source_dataset_id = None
        dataset.is_manual = False
        dataset.type = DatasetType.RAW

    elif request.relationship_type == "version":
        if not request.parent_dataset_id:
            raise HTTPException(
                status_code=400,
                detail="parent_dataset_id is required for version relationship"
            )
        parent = db.query(Dataset).filter(Dataset.id == request.parent_dataset_id).first()
        if not parent:
            raise HTTPException(status_code=404, detail="Parent dataset not found")
        if parent.project_id != dataset.project_id:
            raise HTTPException(
                status_code=422,
                detail=(
                    "CROSS_PROJECT_LINK_FORBIDDEN: Parent dataset and target dataset must "
                    "belong to the exact same project_id"
                ),
            )

        dataset.parent_dataset_id = request.parent_dataset_id
        dataset.source_dataset_id = None
        dataset.is_manual = False
        dataset.type = DatasetType.RAW
        if request.version_name:
            dataset.version_name = request.version_name

    elif request.relationship_type == "derived":
        if not request.source_dataset_id:
            raise HTTPException(
                status_code=400,
                detail="source_dataset_id is required for derived relationship"
            )
        source = db.query(Dataset).filter(Dataset.id == request.source_dataset_id).first()
        if not source:
            raise HTTPException(status_code=404, detail="Source dataset not found")
        if source.project_id != dataset.project_id:
            raise HTTPException(
                status_code=422,
                detail=(
                    "CROSS_PROJECT_LINK_FORBIDDEN: Source dataset and target dataset must "
                    "belong to the exact same project_id"
                ),
            )

        dataset.source_dataset_id = request.source_dataset_id
        dataset.parent_dataset_id = None
        dataset.is_manual = request.is_manual
        dataset.type = DatasetType.DERIVED
        dataset.script_id = None

    if request.description:
        dataset.description = request.description

    db.commit()
    db.refresh(dataset)

    return dataset


@router.get("/{dataset_id}/versions", response_model=List[DatasetResponse])
async def get_dataset_versions(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get version history of a dataset (all versions in the same project lineage)."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)

    versions = []
    root = dataset
    while root.parent_dataset_id:
        parent = db.query(Dataset).filter(Dataset.id == root.parent_dataset_id).first()
        if not parent or parent.project_id != dataset.project_id:
            break
        root = parent

    def collect_descendants(node: Dataset):
        versions.append(node)
        children = (
            db.query(Dataset)
            .filter(
                Dataset.parent_dataset_id == node.id,
                Dataset.project_id == dataset.project_id
                if dataset.project_id is not None
                else Dataset.project_id.is_(None),
            )
            .all()
        )
        for child in children:
            collect_descendants(child)

    collect_descendants(root)
    return versions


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
