"""Project-scoped, read-only Safety AE routes."""

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.harness.workspace_guard import ReadOnlyDatasetViolationError
from app.routers.datasets import _get_scoped_dataset, _resolve_scoped_dataset_file_or_404
from app.schemas.safety_ae import SafetyAeRequest, SafetyAeSummary
from app.services.codebook_service import CodebookService, CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.file_parser import FileParser
from app.services.safety_ae_statistics import summarize_safety_ae
from app.services.storage_guard import resolve_confined_dataset_file

router = APIRouter(prefix="/api/datasets", tags=["safety-ae"])


def _file_path(file):
    file_type = file.file_type.lower().lstrip(".")
    if file.parse_status != "parsed" or file_type not in CodebookService.TABULAR_FILE_TYPES:
        raise HTTPException(status_code=422, detail="请选择已解析的表格文件。")
    return resolve_confined_dataset_file(file.file_path)


@router.get("/{dataset_id}/safety-ae-columns", response_model=list[str])
def safety_ae_columns(dataset_id: str, response: Response, project_id: str = Query(min_length=1),
                      file_id: str = Query(min_length=1, pattern=r"\S"), db: Session = Depends(get_db)):
    dataset = _get_scoped_dataset(db, dataset_id, project_id)
    file = _resolve_scoped_dataset_file_or_404(db, dataset, file_id)
    path = _file_path(file)
    try:
        columns = FileParser.read_header_columns(path)
    except (ValueError, OSError):
        raise HTTPException(status_code=422, detail="无法读取所选文件的列名。")
    response.headers["Cache-Control"] = "no-store"
    return columns


@router.post("/{dataset_id}/safety-ae-summary", response_model=SafetyAeSummary)
def safety_ae_summary(dataset_id: str, payload: SafetyAeRequest, response: Response,
                      project_id: str = Query(min_length=1), db: Session = Depends(get_db)):
    adsl = _get_scoped_dataset(db, dataset_id, project_id)
    adae = _get_scoped_dataset(db, payload.adae_dataset_id, project_id)
    adsl_file = _resolve_scoped_dataset_file_or_404(db, adsl, payload.adsl_file_id)
    adae_file = _resolve_scoped_dataset_file_or_404(db, adae, payload.adae_file_id)
    if adsl_file.id == adae_file.id:
        raise HTTPException(status_code=422, detail="请选择独立的安全集和事件表文件。")
    try:
        result = summarize_safety_ae(
            db, adsl.project_id, payload,
            (adsl, adsl_file, _file_path(adsl_file)), (adae, adae_file, _file_path(adae_file)),
        )
    except CohortValidationError as exc:
        return CohortValidationError(code=exc.code, message=exc.message).to_json_response()
    except (CodebookValidationError, ReadOnlyDatasetViolationError, OSError):
        raise HTTPException(status_code=422, detail="无法核验所选文件的只读分析输入。")
    response.headers["Cache-Control"] = "no-store"
    return result
