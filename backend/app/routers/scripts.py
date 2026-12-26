"""
API routes for Script management, immutable content-addressed ScriptRevisions,
Myers line-level diffs, and append-only rollbacks (`qitong/ICDE#18`).
"""
import json
from pathlib import Path
from typing import Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import inspect as sa_inspect, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.config as app_config
from ..database import get_db
from ..models.cohort import CohortDraft
from ..models.dataset import Dataset, DatasetType
from ..models.lineage import DatasetLineage
from ..models.project import Project
from ..models.script import Script, ScriptRevision, compute_code_sha256
from ..schemas.dataset import DatasetResponse
from ..schemas.script import (
    AssignScriptProjectRequest,
    RunScriptRequest,
    ScriptContractInspectionResponse,
    ScriptCreate,
    ScriptResponse,
    ScriptRevisionDetailResponse,
    ScriptRevisionDiffResponse,
    ScriptRevisionSummaryResponse,
    ScriptRollbackResponse,
    ScriptUpdate,
)
from ..services.script_ast_inspector import inspect_script_source, sanitize_json_payload
from ..services.script_executor import ScriptExecutor
from ..services.script_revision_service import (
    ScriptRevisionNotFoundError,
    ScriptRevisionService,
)

router = APIRouter(prefix="/api/scripts", tags=["scripts"])


def _resolve_active_upload_dir() -> Path:
    from . import datasets as datasets_router_mod

    cfg_dir = Path(app_config.UPLOAD_DIR)
    ds_dir = Path(datasets_router_mod.UPLOAD_DIR)
    default_dir = app_config.BASE_DIR / "uploads"
    if ds_dir != default_dir and cfg_dir == default_dir:
        return ds_dir
    return cfg_dir


def _serialize_json_field(value) -> Optional[str]:
    """Serialize Pydantic models, lists, or dicts into UTF-8 JSON strings."""
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return json.dumps(value.model_dump(), ensure_ascii=False)
    if isinstance(value, list):
        serialized = [
            item.model_dump() if hasattr(item, "model_dump") else item
            for item in value
        ]
        return json.dumps(serialized, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def _reject_stale_script_revision(script: Script, script_data: ScriptUpdate) -> None:
    expected_revision = script_data.expected_revision_number
    expected_sha = (script_data.expected_code_sha256 or "").strip() or None
    if expected_revision is None and expected_sha is None:
        return
    current_revision = int(script.current_revision_number or 1)
    current_sha = (script.code_sha256 or "").strip() or compute_code_sha256(script.code or "")
    revision_mismatch = expected_revision is not None and expected_revision != current_revision
    sha_mismatch = expected_sha is not None and expected_sha != current_sha
    if revision_mismatch or sha_mismatch:
        raise HTTPException(
            status_code=409,
            detail=(
                "SCRIPT_REVISION_MISMATCH: inspected revision or SHA-256 no longer "
                "matches the current script; re-inspect before saving the contract"
            ),
        )


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail="PROJECT_SCOPE_REQUIRED: Explicit project_id is required for project-scoped script operations",
        )
    return normalized


def _get_scoped_script(
    db: Session,
    script_id: str,
    project_id: Optional[str] = None,
) -> Script:
    required_project_id = _require_project_scope(project_id)
    script = db.query(Script).filter(Script.id == script_id).first()
    if not script:
        raise HTTPException(status_code=404, detail="Script not found")
    if script.project_id != required_project_id:
        raise HTTPException(
            status_code=422,
            detail="CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Script does not belong to requested project_id",
        )
    return script


def _get_scoped_script_fail_closed_404(
    db: Session,
    script_id: str,
    project_id: Optional[str] = None,
) -> Script:
    """
    Fail-closed project scope resolver for `/revisions`, `/diff`, and `/rollback` endpoints:
    - Missing/blank `project_id` -> `HTTP 422 PROJECT_SCOPE_REQUIRED`
    - Missing script, `project_id IS NULL`, or cross-project `project_id` -> `HTTP 404`
    """
    required_project_id = _require_project_scope(project_id)
    script = db.query(Script).filter(Script.id == script_id).first()
    if not script or script.project_id is None or script.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Script not found in requested project_id",
        )
    return script


@router.post("", response_model=ScriptResponse, status_code=201)
async def create_script(
    script_data: ScriptCreate,
    db: Session = Depends(get_db),
):
    """Create a new script and its immutable `v1` (`change_kind="initial"`) revision in one transaction."""
    required_project_id = _require_project_scope(script_data.project_id)
    project = db.query(Project).filter(Project.id == required_project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    existing = (
        db.query(Script)
        .filter(
            Script.project_id == required_project_id,
            Script.name == script_data.name,
        )
        .first()
    )

    if existing:
        raise HTTPException(
            status_code=409,
            detail="Script with this name already exists in this project scope",
        )

    script_id = str(uuid.uuid4())
    initial_sha = compute_code_sha256(script_data.code)
    script = Script(
        id=script_id,
        project_id=required_project_id,
        name=script_data.name,
        display_name=script_data.display_name,
        description=script_data.description,
        code=script_data.code,
        current_revision_number=1,
        code_sha256=initial_sha,
        keywords=_serialize_json_field(script_data.keywords) if script_data.keywords else None,
        language=script_data.language,
        input_requirements=script_data.input_requirements,
        output_description=script_data.output_description,
        parameters_schema=_serialize_json_field(script_data.parameters_schema),
        returns_schema=_serialize_json_field(script_data.returns_schema),
        functions=_serialize_json_field(script_data.functions),
        use_cases=_serialize_json_field(script_data.use_cases),
        example_calls=_serialize_json_field(script_data.example_calls),
        created_by=script_data.created_by,
        created_from_prompt=script_data.created_from_prompt,
    )
    initial_revision = ScriptRevisionService.build_revision_entity(
        script_id=script_id,
        project_id=required_project_id,
        revision_number=1,
        code=script_data.code,
        change_kind="initial",
        source_revision_number=None,
    )

    db.add(script)
    db.add(initial_revision)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Script with this name already exists in this project scope",
        ) from exc
    db.refresh(script)

    return ScriptResponse.from_orm(script)


@router.get("", response_model=List[ScriptResponse])
async def list_scripts(
    project_id: Optional[str] = Query(None),
    unassigned_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """
    List scripts with mandatory `project_id` workspace isolation or explicit `unassigned_only=true`.
    Omitting both fails closed with `HTTP 422 PROJECT_SCOPE_REQUIRED`.
    """
    normalized_pid = (project_id or "").strip() or None
    if unassigned_only and normalized_pid is not None:
        raise HTTPException(
            status_code=422,
            detail="Cannot specify both project_id and unassigned_only=true",
        )

    query = db.query(Script)
    if unassigned_only:
        query = query.filter(Script.project_id.is_(None))
    else:
        required_pid = _require_project_scope(normalized_pid)
        query = query.filter(Script.project_id == required_pid)

    scripts = query.order_by(Script.usage_count.desc()).all()
    return [ScriptResponse.from_orm(s) for s in scripts]


@router.get("/search", response_model=List[ScriptResponse])
async def search_scripts(
    q: str = Query(..., min_length=1),
    project_id: Optional[str] = Query(None),
    unassigned_only: bool = Query(False),
    db: Session = Depends(get_db),
):
    """Search scripts by name, description, or keywords within mandatory project scope."""
    normalized_pid = (project_id or "").strip() or None
    if unassigned_only and normalized_pid is not None:
        raise HTTPException(
            status_code=422,
            detail="Cannot specify both project_id and unassigned_only=true",
        )

    search_term = f"%{q}%"
    query = db.query(Script).filter(
        or_(
            Script.name.ilike(search_term),
            Script.display_name.ilike(search_term),
            Script.description.ilike(search_term),
            Script.keywords.ilike(search_term),
        )
    )
    if unassigned_only:
        query = query.filter(Script.project_id.is_(None))
    else:
        required_pid = _require_project_scope(normalized_pid)
        query = query.filter(Script.project_id == required_pid)

    scripts = query.order_by(Script.usage_count.desc()).all()
    return [ScriptResponse.from_orm(s) for s in scripts]


@router.get("/{script_id}", response_model=ScriptResponse)
async def get_script(
    script_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get a script by ID with mandatory `project_id` guard."""
    script = _get_scoped_script(db, script_id, project_id=project_id)
    return ScriptResponse.from_orm(script)


@router.put("/{script_id}", response_model=ScriptResponse)
async def update_script(
    script_id: str,
    script_data: ScriptUpdate,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Update a script with `project_id` guard.
    Appends an immutable `v_{N+1}` (`change_kind="edit"`) strictly when `code` changes.
    """
    script = _get_scoped_script(db, script_id, project_id=project_id)
    _reject_stale_script_revision(script, script_data)

    if script_data.display_name is not None:
        script.display_name = script_data.display_name
    if script_data.description is not None:
        script.description = script_data.description
    if script_data.keywords is not None:
        script.keywords = _serialize_json_field(script_data.keywords)
    if script_data.input_requirements is not None:
        script.input_requirements = script_data.input_requirements
    if script_data.output_description is not None:
        script.output_description = script_data.output_description
    if script_data.parameters_schema is not None:
        script.parameters_schema = _serialize_json_field(script_data.parameters_schema)
    if script_data.returns_schema is not None:
        script.returns_schema = _serialize_json_field(script_data.returns_schema)
    if script_data.functions is not None:
        script.functions = _serialize_json_field(script_data.functions)
    if script_data.use_cases is not None:
        script.use_cases = _serialize_json_field(script_data.use_cases)
    if script_data.example_calls is not None:
        script.example_calls = _serialize_json_field(script_data.example_calls)

    ScriptRevisionService.record_edit_if_changed(db, script, script_data.code)

    db.commit()
    db.refresh(script)

    return ScriptResponse.from_orm(script)


@router.delete("/{script_id}", status_code=204)
async def delete_script(
    script_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Delete a script and cascade-clean all its `ScriptRevision` records."""
    script = _get_scoped_script(db, script_id, project_id=project_id)

    if sa_inspect(db.get_bind()).has_table(CohortDraft.__tablename__):
        db.query(CohortDraft).filter(CohortDraft.confirmed_script_id == script.id).update(
            {CohortDraft.confirmed_script_id: None}, synchronize_session="fetch"
        )
    db.query(Dataset).filter(Dataset.script_id == script.id).update(
        {Dataset.script_id: None}, synchronize_session="fetch"
    )
    db.query(DatasetLineage).filter(DatasetLineage.script_id == script.id).update(
        {DatasetLineage.script_id: None}, synchronize_session="fetch"
    )
    db.query(Script).filter(Script.parent_script_id == script.id).update(
        {Script.parent_script_id: None}, synchronize_session="fetch"
    )
    db.query(ScriptRevision).filter(ScriptRevision.script_id == script.id).delete(
        synchronize_session="fetch"
    )
    db.delete(script)
    db.commit()

    return None


def _revision_belongs_to_scope(
    revision: ScriptRevision,
    script: Script,
    required_project_id: str,
) -> bool:
    if revision.script_id != script.id:
        return False
    if revision.project_id is None:
        return script.project_id == required_project_id
    return revision.project_id == required_project_id


def _classify_downstream_alignment(
    *,
    is_stale: bool,
    locked_revision_number: Optional[int],
    locked_code_sha256: Optional[str],
    current_revision_number: int,
    current_code_sha256: str,
) -> str:
    if is_stale:
        return "stale"
    locked_sha = (locked_code_sha256 or "").strip()
    if (
        locked_revision_number is not None
        and locked_revision_number == current_revision_number
        and (not locked_sha or locked_sha == current_code_sha256)
    ):
        return "aligned_latest"
    return "locked_older_revision"


def _collect_downstream_derived_datasets(
    db: Session,
    script: Script,
    required_project_id: str,
    current_revision_number: int,
    current_code_sha256: str,
) -> List[dict]:
    lineage_rows = (
        db.query(DatasetLineage)
        .filter(DatasetLineage.script_id == script.id)
        .all()
    )
    lineage_by_dataset_id: Dict[str, DatasetLineage] = {}
    for row in lineage_rows:
        lineage_by_dataset_id.setdefault(row.child_id, row)

    candidate_ids = set(lineage_by_dataset_id.keys())
    legacy_rows = (
        db.query(Dataset)
        .filter(
            Dataset.project_id == required_project_id,
            Dataset.type == DatasetType.DERIVED,
            Dataset.script_id == script.id,
        )
        .all()
    )
    for dataset in legacy_rows:
        candidate_ids.add(dataset.id)

    items: List[dict] = []
    if not candidate_ids:
        return items

    datasets = (
        db.query(Dataset)
        .filter(
            Dataset.id.in_(list(candidate_ids)),
            Dataset.project_id == required_project_id,
            Dataset.type == DatasetType.DERIVED,
        )
        .all()
    )
    for dataset in datasets:
        lineage = lineage_by_dataset_id.get(dataset.id)
        locked_revision_number = (
            lineage.script_revision_number if lineage is not None else None
        )
        locked_code_sha256 = lineage.script_code_sha256 if lineage is not None else None
        alignment_status = _classify_downstream_alignment(
            is_stale=bool(dataset.is_stale),
            locked_revision_number=locked_revision_number,
            locked_code_sha256=locked_code_sha256,
            current_revision_number=current_revision_number,
            current_code_sha256=current_code_sha256,
        )
        items.append(
            {
                "dataset_id": dataset.id,
                "dataset_name": dataset.name,
                "version": dataset.version_name,
                "version_name": dataset.version_name,
                "study_name": dataset.study_name,
                "parent_dataset_id": dataset.parent_dataset_id,
                "source_dataset_id": dataset.source_dataset_id,
                "locked_revision_number": locked_revision_number,
                "locked_code_sha256": locked_code_sha256,
                "is_stale": bool(dataset.is_stale),
                "stale_reason": dataset.stale_reason,
                "alignment_status": alignment_status,
            }
        )

    status_rank = {"stale": 0, "locked_older_revision": 1, "aligned_latest": 2}
    items.sort(
        key=lambda item: (
            status_rank.get(str(item["alignment_status"]), 9),
            str(item["dataset_name"] or "").lower(),
            str(item["dataset_id"]),
        )
    )
    return items


@router.get(
    "/{script_id}/contract-inspection",
    response_model=ScriptContractInspectionResponse,
)
async def inspect_script_contract(
    script_id: str,
    project_id: Optional[str] = Query(None),
    revision_number: Optional[int] = Query(None, ge=1),
    db: Session = Depends(get_db),
):
    """
    Read-only zero-execution AST contract inspection plus downstream DERIVED impact.

    Never writes SQLite, never mutates ScriptRevision, and never executes script code.
    """
    script = _get_scoped_script_fail_closed_404(db, script_id, project_id=project_id)
    required_project_id = _require_project_scope(project_id)

    revisions = (
        db.query(ScriptRevision)
        .filter(ScriptRevision.script_id == script.id)
        .order_by(ScriptRevision.revision_number.desc())
        .all()
    )
    scoped_revisions = [
        rev for rev in revisions if _revision_belongs_to_scope(rev, script, required_project_id)
    ]
    latest_revision = scoped_revisions[0] if scoped_revisions else None
    current_revision_number = int(
        script.current_revision_number
        or (latest_revision.revision_number if latest_revision is not None else 1)
    )
    current_code_sha256 = (
        (script.code_sha256 or "").strip()
        or (latest_revision.code_sha256 if latest_revision is not None else "")
        or compute_code_sha256(script.code)
    )

    if revision_number is None:
        inspected_revision_number = current_revision_number
        inspected_code = script.code or ""
        inspected_sha = current_code_sha256 or compute_code_sha256(inspected_code)
    else:
        target = next(
            (rev for rev in scoped_revisions if rev.revision_number == revision_number),
            None,
        )
        if target is None:
            raise HTTPException(status_code=404, detail="Script revision not found")
        inspected_revision_number = target.revision_number
        inspected_code = target.code or ""
        inspected_sha = target.code_sha256 or compute_code_sha256(inspected_code)

    inspection = inspect_script_source(inspected_code, script.name)
    downstream = _collect_downstream_derived_datasets(
        db,
        script,
        required_project_id,
        current_revision_number,
        current_code_sha256,
    )
    available_revisions = [
        {
            "revision_number": rev.revision_number,
            "code_sha256": rev.code_sha256,
            "change_kind": rev.change_kind if rev.change_kind in {"initial", "edit", "rollback"} else "initial",
            "created_at": rev.created_at,
        }
        for rev in scoped_revisions
    ]
    stale_count = sum(1 for item in downstream if item["alignment_status"] == "stale")
    locked_count = sum(
        1 for item in downstream if item["alignment_status"] == "locked_older_revision"
    )
    aligned_count = sum(
        1 for item in downstream if item["alignment_status"] == "aligned_latest"
    )

    payload = {
        "script_id": script.id,
        "project_id": required_project_id,
        "script_name": script.name,
        "inspected_revision_number": inspected_revision_number,
        "inspected_code_sha256": inspected_sha,
        "current_revision_number": current_revision_number,
        "current_code_sha256": current_code_sha256,
        "is_current_revision": inspected_revision_number == current_revision_number,
        **inspection,
        "available_revisions": available_revisions,
        "downstream_datasets": downstream,
        "downstream_total": len(downstream),
        "downstream_aligned_latest": aligned_count,
        "downstream_locked_older_revision": locked_count,
        "downstream_stale": stale_count,
    }
    return ScriptContractInspectionResponse.model_validate(sanitize_json_payload(payload))


@router.get(
    "/{script_id}/revisions",
    response_model=List[ScriptRevisionSummaryResponse],
)
async def list_script_revisions(
    script_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """List immutable revisions (`revision_number DESC`) and locked derived datasets within `project_id`."""
    script = _get_scoped_script_fail_closed_404(db, script_id, project_id=project_id)
    return ScriptRevisionService.list_revisions(db, script)


@router.get(
    "/{script_id}/revisions/diff",
    response_model=ScriptRevisionDiffResponse,
)
async def diff_script_revisions(
    script_id: str,
    from_revision: int = Query(...),
    to_revision: int = Query(...),
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Compute deterministic Myers line-level diff between two revisions of the same script."""
    script = _get_scoped_script_fail_closed_404(db, script_id, project_id=project_id)
    try:
        return ScriptRevisionService.diff_revisions(
            db,
            script,
            from_revision=from_revision,
            to_revision=to_revision,
        )
    except ScriptRevisionNotFoundError as exc:
        return exc.to_json_response()


@router.get(
    "/{script_id}/revisions/{revision_number}",
    response_model=ScriptRevisionDetailResponse,
)
async def get_script_revision_detail(
    script_id: str,
    revision_number: int,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get a single local script revision snapshot by `revision_number` within `project_id`."""
    script = _get_scoped_script_fail_closed_404(db, script_id, project_id=project_id)
    try:
        return ScriptRevisionService.get_revision_detail(db, script, revision_number)
    except ScriptRevisionNotFoundError as exc:
        return exc.to_json_response()


@router.post(
    "/{script_id}/revisions/{target_revision}/rollback",
    response_model=ScriptRollbackResponse,
)
async def rollback_script_to_revision(
    script_id: str,
    target_revision: int,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Append-only rollback: create new revision `v_{max+1}` (`change_kind="rollback"`,
    `source_revision_number=target_revision`) while preserving `v1..v_{max}` intact.
    """
    script = _get_scoped_script_fail_closed_404(db, script_id, project_id=project_id)
    try:
        return ScriptRevisionService.rollback_to_revision(db, script, target_revision)
    except ScriptRevisionNotFoundError as exc:
        return exc.to_json_response()


@router.post("/{script_id}/run", response_model=DatasetResponse, status_code=201)
@router.post("/{script_id}/execute", response_model=DatasetResponse, status_code=201)
async def run_script_on_dataset(
    script_id: str,
    run_request: RunScriptRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Execute a script against a source dataset, strictly enforcing same-project ownership
    and permanently locking `(script.current_revision_number, script.code_sha256)` on the
    resulting derived `DatasetLineage` edge.
    """
    q_norm = (project_id or "").strip() or None
    b_norm = (run_request.project_id or "").strip() or None
    if q_norm is not None and b_norm is not None and q_norm != b_norm:
        raise HTTPException(
            status_code=422,
            detail="CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Conflicting project_id in query and request body",
        )
    guard_project_id = _require_project_scope(q_norm if q_norm is not None else b_norm)
    script = _get_scoped_script(db, script_id, project_id=guard_project_id)

    source = db.query(Dataset).filter(Dataset.id == run_request.source_dataset_id).first()
    if not source:
        raise HTTPException(status_code=404, detail="Source dataset not found")

    if source.project_id != guard_project_id:
        raise HTTPException(
            status_code=422,
            detail="CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Source dataset does not belong to requested project_id",
        )

    if script.project_id != source.project_id:
        raise HTTPException(
            status_code=422,
            detail=(
                "CROSS_PROJECT_SCRIPT_ACCESS_DENIED: Script project_id does not match "
                "source dataset project_id"
            ),
        )

    ScriptRevisionService.ensure_initial_revision(db, script)
    executor = ScriptExecutor()
    result = await executor.execute_and_save_async(
        script=script,
        source_dataset=source,
        output_name=run_request.output_name,
        output_dir=_resolve_active_upload_dir(),
        db=db,
    )
    if not result.success or result.dataset is None:
        raise HTTPException(status_code=400, detail=result.error)

    ScriptRevisionService.lock_dataset_lineage_to_script(
        db,
        child_dataset_id=result.dataset.id,
        script=script,
        commit=True,
    )
    db.refresh(result.dataset)
    return result.dataset


@router.post("/{script_id}/assign-project", response_model=ScriptResponse)
@router.patch("/{script_id}/project", response_model=ScriptResponse)
async def assign_script_to_project(
    script_id: str,
    payload: AssignScriptProjectRequest,
    db: Session = Depends(get_db),
):
    """
    Explicitly move a legacy unassigned (`project_id IS NULL`) script into a target project.
    Validates target project exists (404), forbids cross-project hijacking (409), and checks
    per-project name uniqueness (409 on collision).
    """
    script = db.query(Script).filter(Script.id == script_id).first()
    if not script:
        raise HTTPException(status_code=404, detail="Script not found")

    target_project = db.query(Project).filter(Project.id == payload.project_id).first()
    if not target_project:
        raise HTTPException(status_code=404, detail="Project not found")

    if script.project_id is not None:
        if script.project_id == target_project.id:
            return ScriptResponse.from_orm(script)
        raise HTTPException(
            status_code=409,
            detail="CROSS_PROJECT_REASSIGN_FORBIDDEN: Script is already assigned to another project",
        )

    collision = (
        db.query(Script)
        .filter(
            Script.project_id == target_project.id,
            Script.name == script.name,
        )
        .first()
    )
    if collision:
        raise HTTPException(
            status_code=409,
            detail=f"Script with name '{script.name}' already exists in target project",
        )

    script.project_id = target_project.id
    db.query(ScriptRevision).filter(ScriptRevision.script_id == script.id).update(
        {ScriptRevision.project_id: target_project.id}, synchronize_session="fetch"
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"Script with name '{script.name}' already exists in target project",
        ) from exc
    db.refresh(script)
    return ScriptResponse.from_orm(script)
