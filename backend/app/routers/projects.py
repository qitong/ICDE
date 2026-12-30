import asyncio
from collections import defaultdict
import json
from pathlib import Path
from typing import List
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

import app.config as app_config
from ..database import get_db
from ..models.chat import Conversation
from ..models.dataset import Dataset
from ..models.project import Project
from ..models.script import Script
from ..schemas.dataset import DatasetResponse
from ..schemas.project import (
    DatasetSummary,
    ProjectCreate,
    ProjectResponse,
    ProjectTree,
    ProjectUpdate,
    SeedSyntheticDemoRequest,
    SeedSyntheticDemoResponse,
    SeedSyntheticDemoV2Response,
    Study,
    StudyVersion,
    UnassignedAssetsResponse,
)
from ..schemas.script import ScriptResponse
from ..services.dataset_concurrency import (
    async_multi_dataset_mutation_guard,
    refresh_clean_read_snapshot,
    revoke_ephemeral_upload_shell,
)
from ..services.deletion_coordinator import DeletionCoordinator, DeletionError
from ..services.synthetic_demo_seeder import (
    SYN_DEMO_BADGE,
    SyntheticSeedConflictError,
    seed_synthetic_trial_data,
)
from ..services.synthetic_demo_v2_seeder import (
    SYN_V2_SEED_KEY,
    seed_synthetic_trial_v2_data,
)

router = APIRouter(prefix="/api/projects", tags=["projects"])
_ASYNC_SEED_LOCK = asyncio.Lock()
_ASYNC_SEED_V2_LOCK = asyncio.Lock()


def _resolve_active_upload_dir() -> Path:
    """Resolve active upload directory, honoring test overrides on either config or datasets router."""
    from . import datasets as datasets_router_mod

    cfg_dir = Path(app_config.UPLOAD_DIR)
    ds_dir = Path(datasets_router_mod.UPLOAD_DIR)
    default_dir = app_config.BASE_DIR / "uploads"
    if ds_dir != default_dir and cfg_dir == default_dir:
        return ds_dir
    return cfg_dir


def _build_project_response(db: Session, project: Project) -> ProjectResponse:
    from ..services.synthetic_lineage_demo_seeder import (
        SYN_LINEAGE_DEMO_PROJECT_NAME,
        is_verified_official_synthetic_lineage_demo_project,
    )

    dataset_count = db.query(Dataset).filter(Dataset.project_id == project.id).count()
    script_count = db.query(Script).filter(Script.project_id == project.id).count()
    conversation_count = (
        db.query(Conversation).filter(Conversation.project_id == project.id).count()
    )
    is_verified_demo = (
        is_verified_official_synthetic_lineage_demo_project(
            db,
            project,
            upload_dir=_resolve_active_upload_dir(),
        )
        if project.name == SYN_LINEAGE_DEMO_PROJECT_NAME
        else False
    )
    return ProjectResponse(
        id=project.id,
        name=project.name,
        description=project.description,
        is_verified_synthetic_lineage_demo=is_verified_demo,
        dataset_count=dataset_count,
        script_count=script_count,
        conversation_count=conversation_count,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


@router.post("", response_model=ProjectResponse, status_code=201)
async def create_project(
    project_in: ProjectCreate,
    db: Session = Depends(get_db),
):
    """Create a new project workspace."""
    project = Project(
        id=str(uuid.uuid4()),
        name=project_in.name,
        description=project_in.description,
    )

    db.add(project)
    db.commit()
    db.refresh(project)

    return _build_project_response(db, project)


@router.get("", response_model=List[ProjectResponse])
async def list_projects(db: Session = Depends(get_db)):
    """List all project workspaces with accurate asset counts."""
    projects = db.query(Project).order_by(Project.updated_at.desc()).all()
    return [_build_project_response(db, p) for p in projects]


@router.post("/seed-synthetic-demo", response_model=SeedSyntheticDemoResponse)
async def seed_synthetic_demo_project(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Idempotently seed or return the 100% synthetic `[SYNTHETIC DEMO]` `SYN-ONCO-2026` project.

    - Strictly fails closed (`HTTP 422`) on any `reset` query parameter or unknown body fields.
    - Fails closed (`HTTP 409`) without mutating user data if a non-synthetic project named
      `SYN-ONCO-2026` already exists.
    - Re-asserts `0o444` file and `0o555` directory locks on all `RAW` datasets.
    - Concurrency-safe across rapid double-clicks, parallel threads, and multiple worker processes.
    """
    if request.query_params:
        if "reset" in request.query_params:
            raise HTTPException(
                status_code=422,
                detail=(
                    "DESTRUCTIVE_RESET_FORBIDDEN: Parameter 'reset' is forbidden on "
                    "POST /api/projects/seed-synthetic-demo"
                ),
            )
        unexpected_params = ", ".join(sorted(request.query_params.keys()))
        raise HTTPException(
            status_code=422,
            detail=f"UNEXPECTED_QUERY_PARAMS: Unsupported query parameters: {unexpected_params}",
        )

    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            parsed_body = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail="INVALID_JSON_BODY: Request body must be empty or a valid JSON object",
            ) from exc
        if not isinstance(parsed_body, dict):
            raise HTTPException(
                status_code=422,
                detail="INVALID_JSON_BODY: Request body must be a JSON object",
            )
        try:
            SeedSyntheticDemoRequest.model_validate(parsed_body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=(
                    "DESTRUCTIVE_RESET_FORBIDDEN: Unknown or forbidden fields in request body "
                    "(e.g. 'reset' is not permitted)"
                ),
            ) from exc

    async with _ASYNC_SEED_LOCK:
        upload_dir = _resolve_active_upload_dir()
        try:
            summary = seed_synthetic_trial_data(
                db=db,
                upload_dir=upload_dir,
                reset=False,
            )
        except SyntheticSeedConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "code": exc.code,
                },
            )
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"SYNTHETIC_SEED_FAILED: {exc}",
            ) from exc

        project = db.query(Project).filter(Project.id == summary["project_id"]).first()
        if not project:
            raise HTTPException(
                status_code=500,
                detail="SYNTHETIC_SEED_FAILED: Seeded project record could not be loaded",
            )

        return SeedSyntheticDemoResponse(
            status=summary["status"],
            synthetic_badge=summary.get("synthetic_badge", SYN_DEMO_BADGE),
            project=_build_project_response(db, project),
            raw_datasets=list(summary.get("raw_datasets", [])),
            derived_datasets=list(summary.get("derived_datasets", [])),
            scripts=list(summary.get("scripts", [])),
            locked_paths_count=int(summary.get("locked_paths_count", 0)),
        )


@router.post("/seed-synthetic-demo-v2", response_model=SeedSyntheticDemoV2Response)
async def seed_synthetic_demo_v2_project(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Idempotently seed or return the 100% synthetic `SYN-ONCO-2026-V2` extended demo workspace
    (`SYN_ADSL_v2` with v1-identical SHA-256 + `SYN_EVENTS_V2` + `SYN_NOTES_V2` + legal F06
    confirmed demo cohort `SYN_ADSL_V2_FAS_CONFIRMED` ready for F07-R2, F08, and F10-R1a).

    - Preserves `SYN-ONCO-2026-v1` bytes, SHA-256, and dataset counts 100% untouched.
    - Strictly fails closed (`HTTP 422`) on any `reset` query parameter or unknown body fields.
    - Fails closed (`HTTP 409`) without mutating user data if a non-synthetic project named
      `SYN-ONCO-2026-V2` already exists.
    """
    if request.query_params:
        if "reset" in request.query_params:
            raise HTTPException(
                status_code=422,
                detail=(
                    "DESTRUCTIVE_RESET_FORBIDDEN: Parameter 'reset' is forbidden on "
                    "POST /api/projects/seed-synthetic-demo-v2"
                ),
            )
        unexpected_params = ", ".join(sorted(request.query_params.keys()))
        raise HTTPException(
            status_code=422,
            detail=f"UNEXPECTED_QUERY_PARAMS: Unsupported query parameters: {unexpected_params}",
        )

    raw_body = await request.body()
    if raw_body and raw_body.strip():
        try:
            parsed_body = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=422,
                detail="INVALID_JSON_BODY: Request body must be empty or a valid JSON object",
            ) from exc
        if not isinstance(parsed_body, dict):
            raise HTTPException(
                status_code=422,
                detail="INVALID_JSON_BODY: Request body must be a JSON object",
            )
        try:
            SeedSyntheticDemoRequest.model_validate(parsed_body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=(
                    "DESTRUCTIVE_RESET_FORBIDDEN: Unknown or forbidden fields in request body "
                    "(e.g. 'reset' is not permitted)"
                ),
            ) from exc

    async with _ASYNC_SEED_V2_LOCK:
        upload_dir = _resolve_active_upload_dir()
        try:
            summary = seed_synthetic_trial_v2_data(
                db=db,
                upload_dir=upload_dir,
                reset=False,
            )
        except SyntheticSeedConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "code": exc.code,
                },
            )
        except Exception as exc:
            raise HTTPException(
                status_code=500,
                detail=f"SYNTHETIC_V2_SEED_FAILED: {exc}",
            ) from exc

        project = db.query(Project).filter(Project.id == summary["project_id"]).first()
        if not project:
            raise HTTPException(
                status_code=500,
                detail="SYNTHETIC_V2_SEED_FAILED: Seeded v2 project record could not be loaded",
            )

        return SeedSyntheticDemoV2Response(
            status=summary["status"],
            synthetic_badge=summary.get("synthetic_badge", SYN_DEMO_BADGE),
            seed_key=summary.get("seed_key", SYN_V2_SEED_KEY),
            project=_build_project_response(db, project),
            raw_datasets=list(summary.get("raw_datasets", [])),
            derived_datasets=list(summary.get("derived_datasets", [])),
            scripts=list(summary.get("scripts", [])),
            baseline_dataset_id=summary["baseline_dataset_id"],
            baseline_file_id=summary["baseline_file_id"],
            events_dataset_id=summary["events_dataset_id"],
            events_file_id=summary["events_file_id"],
            notes_dataset_id=summary["notes_dataset_id"],
            notes_file_id=summary["notes_file_id"],
            confirmed_cohort_draft_id=summary["confirmed_cohort_draft_id"],
            confirmed_cohort_script_id=summary["confirmed_cohort_script_id"],
            confirmed_dataset_id=summary["confirmed_dataset_id"],
            confirmed_file_id=summary["confirmed_file_id"],
            locked_paths_count=int(summary.get("locked_paths_count", 0)),
            v1_adsl_v2_sha256=summary["v1_adsl_v2_sha256"],
        )


@router.get("/unassigned", response_model=UnassignedAssetsResponse)
async def list_unassigned_assets(db: Session = Depends(get_db)):
    """
    List legacy unassigned (`project_id IS NULL`) datasets and scripts separately.
    These assets are never silently mixed into any active project tree.
    """
    unassigned_datasets = (
        db.query(Dataset)
        .filter(Dataset.project_id.is_(None))
        .order_by(Dataset.created_at.desc())
        .all()
    )
    unassigned_scripts = (
        db.query(Script)
        .filter(Script.project_id.is_(None))
        .order_by(Script.usage_count.desc(), Script.created_at.desc())
        .all()
    )
    return UnassignedAssetsResponse(
        dataset_count=len(unassigned_datasets),
        script_count=len(unassigned_scripts),
        datasets=[DatasetResponse.from_orm_with_type(d) for d in unassigned_datasets],
        scripts=[ScriptResponse.from_orm(s) for s in unassigned_scripts],
    )


@router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(project_id: str, db: Session = Depends(get_db)):
    """Get project details with asset counts."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return _build_project_response(db, project)


@router.put("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: str,
    project_in: ProjectUpdate,
    db: Session = Depends(get_db),
):
    """Update/rename a project workspace."""
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    if project_in.name is not None:
        project.name = project_in.name
    if project_in.description is not None:
        project.description = project_in.description

    db.commit()
    db.refresh(project)

    return _build_project_response(db, project)


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str, db: Session = Depends(get_db)):
    """Delete a project and all its scoped assets via unified 3-phase crash-safe deletion."""
    while True:
        project = db.query(Project).filter(Project.id == project_id).first()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

        scoped_dataset_ids = sorted(
            {
                row[0]
                for row in db.query(Dataset.id).filter(Dataset.project_id == project_id).all()
                if row and row[0]
            }
        )
        async with async_multi_dataset_mutation_guard(scoped_dataset_ids):
            refresh_clean_read_snapshot(db)
            project = db.query(Project).filter(Project.id == project_id).first()
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")

            current_dataset_ids = sorted(
                {
                    row[0]
                    for row in db.query(Dataset.id).filter(Dataset.project_id == project_id).all()
                    if row and row[0]
                }
            )
            if set(current_dataset_ids) - set(scoped_dataset_ids):
                continue

            coordinator = DeletionCoordinator(db, upload_dir=_resolve_active_upload_dir())
            try:
                coordinator.delete_project(project)
            except DeletionError as exc:
                return exc.to_json_response()

            for did in current_dataset_ids:
                revoke_ephemeral_upload_shell(did)
            return Response(status_code=204)


@router.get("/{project_id}/tree", response_model=ProjectTree)
async def get_project_tree(
    project_id: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """Get hierarchical tree structure of a project (Study > Lock Version > Datasets)."""
    for qp_key in ("project_id", "scope_project_id"):
        qp_val = request.query_params.get(qp_key)
        if qp_val is not None and qp_val.strip() != project_id:
            raise HTTPException(
                status_code=404,
                detail="CROSS_PROJECT_TREE_ACCESS_DENIED: Project not found in requested scope",
            )

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    # Get strictly datasets belonging to this project_id (never NULL)
    datasets = (
        db.query(Dataset)
        .filter(Dataset.project_id == project_id)
        .order_by(Dataset.created_at.asc(), Dataset.id.asc())
        .all()
    )

    study_map = defaultdict(lambda: defaultdict(list))

    for dataset in datasets:
        clean_study = (dataset.study_name or "").strip() or None
        clean_version = (dataset.version_name or "").strip() or None
        study_label = clean_study or "Uncategorized"
        version_label = clean_version or "Default"

        dataset_summary = DatasetSummary(
            id=dataset.id,
            name=dataset.name,
            type=dataset.type.value if dataset.type else "RAW",
            file_count=dataset.file_count,
            created_at=dataset.created_at,
            study_name=clean_study,
            version_name=clean_version,
            crf_version=(dataset.crf_version or "").strip() or None,
            patient_id_column=(dataset.patient_id_column or "").strip() or None,
            is_stale=bool(dataset.is_stale),
            stale_reason=dataset.stale_reason,
            is_manual=bool(dataset.is_manual),
        )
        study_map[study_label][version_label].append(dataset_summary)

    studies = []
    ordered_studies = sorted(
        study_map.keys(),
        key=lambda s: (1 if s == "Uncategorized" else 0, s.casefold(), s),
    )
    for study_name in ordered_studies:
        versions = []
        ordered_versions = sorted(
            study_map[study_name].keys(),
            key=lambda v: (1 if v == "Default" else 0, v.casefold(), v),
        )
        for version_name in ordered_versions:
            ordered_datasets = sorted(
                study_map[study_name][version_name],
                key=lambda d: (d.name.casefold(), d.created_at, d.id),
            )
            versions.append(
                StudyVersion(
                    name=version_name,
                    datasets=ordered_datasets,
                )
            )
        studies.append(Study(name=study_name, versions=versions))

    return ProjectTree(
        project_id=project.id,
        project_name=project.name,
        studies=studies,
    )


@router.post("/seed-lineage-demo")
def seed_lineage_demo_project(db: Session = Depends(get_db)):
    """
    Idempotently seed or verify the 100% synthetic `SYN-LINEAGE-DEMO` project and its
    multi-hop clinical dataset lineage graph (zero real patient data, fail-closed 409 on conflict).
    """
    from ..services.synthetic_lineage_demo_seeder import (
        LineageDemoConflictError,
        seed_synthetic_lineage_demo,
    )

    try:
        return seed_synthetic_lineage_demo(
            db=db,
            upload_dir=_resolve_active_upload_dir(),
        )
    except LineageDemoConflictError as exc:
        return exc.to_json_response()


@router.get("/{project_id}/lineage")
async def get_project_lineage(
    project_id: str,
    focus_dataset_id: str | None = None,
    db: Session = Depends(get_db),
):
    """Return read-only full project dataset lineage nodes and hop-by-hop directed edges."""
    from ..services.lineage_graph_service import build_full_project_lineage_graph

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    nodes, edges = build_full_project_lineage_graph(
        db,
        bound_project_id=project.id,
        focus_dataset_id=focus_dataset_id,
    )
    return {
        "project_id": project.id,
        "project_name": project.name,
        "dataset_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
    }


@router.get("/{project_id}/lineage-manifest")
async def export_project_lineage_manifest(
    project_id: str,
    request: Request,
    download: bool = False,
    db: Session = Depends(get_db),
):
    """
    Export the project's closed-set zero-free-text `manifest.json` (`qitong/ICDE#18`, `#19` safe).

    - Fails closed (`HTTP 404`) when `project_id` does not exist or when an explicit query scope
      (`?project_id=...` / `?scope_project_id=...`) conflicts with `{project_id}`.
    - Never reads or serializes `.py` source code, prompts, descriptions, host paths, variable
      sample values, or free-text names.
    """
    from ..services.lineage_manifest_service import LineageManifestService

    for qp_key in ("project_id", "scope_project_id"):
        qp_val = request.query_params.get(qp_key)
        if qp_val is not None and qp_val != project_id:
            raise HTTPException(
                status_code=404,
                detail="CROSS_PROJECT_MANIFEST_ACCESS_DENIED: Project not found in requested scope",
            )

    manifest_doc = LineageManifestService.build_project_lineage_manifest(
        db,
        project_id=project_id,
        upload_dir=_resolve_active_upload_dir(),
    )
    if manifest_doc is None:
        raise HTTPException(status_code=404, detail="Project not found")

    serialized = json.dumps(manifest_doc.model_dump(mode="json"), indent=2, ensure_ascii=True)
    headers = {"Cache-Control": "no-store"}
    if download:
        filename = f"icde-lineage-manifest-{manifest_doc.project_id}.json"
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'

    return Response(
        content=serialized,
        media_type="application/json; charset=utf-8",
        headers=headers,
    )
