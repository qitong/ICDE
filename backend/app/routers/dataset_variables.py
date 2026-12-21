"""
REST API endpoints for Dataset Clinical Variable Codebook, manual type override,
deterministic completeness/distribution profiling, and CSV/JSON import-export (`qitong/ICDE#17` S2).
"""

from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.dataset import Dataset
from ..schemas.baseline_preview import BaselinePreviewRequest, BaselinePreviewResponse
from ..schemas.dataset_variable import (
    DatasetVariableBatchUpdateRequest,
    DatasetVariableResetRequest,
    DatasetVariablesListResponse,
)
from ..services.codebook_service import CodebookService, CodebookValidationError
from ..services.baseline_preview import build_baseline_preview
from ..services.cohort_compiler import CohortValidationError
from ..services.dataset_concurrency import (
    async_dataset_mutation_guard,
    refresh_clean_read_snapshot,
    revoke_ephemeral_upload_shell,
)

router = APIRouter(prefix="/api/datasets", tags=["dataset-variables"])


@router.post("/{dataset_id}/baseline-preview", response_model=BaselinePreviewResponse)
async def get_baseline_preview(
    dataset_id: str,
    payload: BaselinePreviewRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Aggregate a single subject table in memory; persist no report or data."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id)
    try:
        return build_baseline_preview(db, dataset, payload)
    except CohortValidationError as exc:
        if exc.code in ("DUPLICATE_SUBJECT_KEY", "MISSING_SUBJECT_KEY_VALUES"):
            # Generic cohort diagnostics may include IDs or row references; C26 does not.
            return CohortValidationError(
                code=exc.code,
                message=f"{exc.code}: 受试者键存在重复或空值；请先整理为一人一行",
            ).to_json_response()
        return exc.to_json_response()
    except CodebookValidationError as exc:
        return exc.to_json_response()


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail=(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for "
                "project-scoped dataset variable codebook operations"
            ),
        )
    return normalized


def _get_scoped_dataset(
    db: Session,
    dataset_id: str,
    project_id: Optional[str] = None,
) -> Dataset:
    required_project_id = _require_project_scope(project_id)
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.project_id is None or dataset.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_DATASET_ACCESS_DENIED: Dataset does not belong to requested project_id",
        )
    return dataset


@router.get("/{dataset_id}/variables", response_model=DatasetVariablesListResponse)
async def get_dataset_variables(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Get clinical variable codebook and deterministic completeness/distribution profiles."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    try:
        return CodebookService.get_variables_profile(db, dataset, file_id=file_id)
    except CodebookValidationError as exc:
        return exc.to_json_response()


@router.patch("/{dataset_id}/variables", response_model=DatasetVariablesListResponse)
async def update_dataset_variables(
    dataset_id: str,
    payload: DatasetVariableBatchUpdateRequest,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Atomically validate and apply batch/single variable codebook updates (all-or-nothing HTTP 422)."""
    async with async_dataset_mutation_guard(dataset_id):
        refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
        try:
            result = CodebookService.apply_batch_updates(
                db,
                dataset,
                payload.variables,
                file_id=file_id,
            )
            revoke_ephemeral_upload_shell(dataset_id)
            return result
        except CodebookValidationError as exc:
            return exc.to_json_response()


@router.post("/{dataset_id}/variables/reset", response_model=DatasetVariablesListResponse)
async def reset_dataset_variables(
    dataset_id: str,
    payload: Optional[DatasetVariableResetRequest] = Body(default=None),
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Reset specified columns (or all columns) back to initial `inferred_data_type`."""
    async with async_dataset_mutation_guard(dataset_id):
        refresh_clean_read_snapshot(db)
        dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
        req = payload or DatasetVariableResetRequest()
        try:
            result = CodebookService.reset_variables(
                db,
                dataset,
                column_names=req.column_names,
                reset_type_only=req.reset_type_only,
                file_id=file_id,
            )
            revoke_ephemeral_upload_shell(dataset_id)
            return result
        except CodebookValidationError as exc:
            return exc.to_json_response()


@router.post("/{dataset_id}/variables/import", response_model=DatasetVariablesListResponse)
async def import_dataset_variables(
    dataset_id: str,
    request: Request,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    format: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Import a clinical codebook in JSON or CSV format (via multipart file upload, raw CSV text,
    or JSON body) using all-or-nothing `HTTP 422` atomic validation.
    """
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    content_type = (request.headers.get("content-type") or "").lower()
    detected_fmt = (format or "").strip().lower() or None
    raw_text = ""

    try:
        if "multipart/form-data" in content_type:
            form = await request.form()
            uploaded = form.get("file")
            if uploaded is None or not hasattr(uploaded, "read"):
                raise CodebookValidationError(
                    code="INVALID_IMPORT_FORMAT",
                    message="INVALID_IMPORT_FORMAT: Multipart codebook import requires a 'file' upload field",
                )
            raw_bytes = await uploaded.read()
            try:
                raw_text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise CodebookValidationError(
                    code="INVALID_CSV_ENCODING",
                    message=(
                        "INVALID_CSV_ENCODING: Imported codebook file is not valid UTF-8; "
                        "please save as UTF-8 encoded text"
                    ),
                ) from exc
            filename = (getattr(uploaded, "filename", "") or "").lower()
            if not detected_fmt:
                if filename.endswith(".csv"):
                    detected_fmt = "csv"
                elif filename.endswith(".json"):
                    detected_fmt = "json"
        else:
            raw_bytes = await request.body()
            try:
                raw_text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise CodebookValidationError(
                    code="INVALID_CSV_ENCODING",
                    message=(
                        "INVALID_CSV_ENCODING: Imported codebook body is not valid UTF-8; "
                        "please encode request body as UTF-8"
                    ),
                ) from exc

            if not detected_fmt and "text/csv" in content_type:
                detected_fmt = "csv"

            # Support JSON wrapper `{"format": "csv"|"json", "content": "..."}` as well
            if "application/json" in content_type and raw_text.strip().startswith("{"):
                try:
                    probe = json.loads(raw_text)
                    if (
                        isinstance(probe, dict)
                        and "content" in probe
                        and isinstance(probe["content"], str)
                        and "variables" not in probe
                    ):
                        detected_fmt = str(probe.get("format") or detected_fmt or "json").lower()
                        raw_text = probe["content"]
                except json.JSONDecodeError:
                    pass

        stripped = raw_text.lstrip()
        if not stripped:
            raise CodebookValidationError(
                code="EMPTY_VARIABLE_UPDATES",
                message="EMPTY_VARIABLE_UPDATES: Imported codebook payload is empty",
            )

        if not detected_fmt:
            if stripped.startswith("{") or stripped.startswith("["):
                detected_fmt = "json"
            else:
                detected_fmt = "csv"

        items = CodebookService.parse_import_payload(raw_text, fmt=detected_fmt)
        async with async_dataset_mutation_guard(dataset_id):
            refresh_clean_read_snapshot(db)
            dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
            result = CodebookService.apply_batch_updates(
                db,
                dataset,
                items,
                file_id=file_id,
            )
            revoke_ephemeral_upload_shell(dataset_id)
            return result
    except CodebookValidationError as exc:
        return exc.to_json_response()


@router.get("/{dataset_id}/variables/export")
async def export_dataset_variables(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    format: str = Query("json"),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Export Q2-redacted clinical variable codebook as `.json` or `.csv` (strictly omitting
    individual-row `sample_values`, unlabelled raw cell frequencies, and `min/max` extrema).
    """
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    try:
        content, media_type, download_name = CodebookService.export_codebook(
            db,
            dataset,
            fmt=format,
            file_id=file_id,
        )
    except CodebookValidationError as exc:
        return exc.to_json_response()

    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
        },
    )
