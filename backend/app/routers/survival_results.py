"""Independent F09-R1 Survival Analysis route; strictly read-only and project-scoped."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.dataset import Dataset
from app.schemas.survival_result import SurvivalRequestV1, SurvivalResultV1
from app.services.codebook_service import CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.survival_statistics import build_survival_result

router = APIRouter(prefix="/api/datasets", tags=["survival-results"])


@router.post("/{dataset_id}/survival-results", response_model=SurvivalResultV1)
async def survival_results(
    dataset_id: str,
    payload: SurvivalRequestV1,
    db: Session = Depends(get_db),
):
    if payload.dataset_id != dataset_id:
        raise HTTPException(
            status_code=422,
            detail="SURVIVAL_SCOPE_MISMATCH: dataset_id in payload must match path parameter",
        )
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if dataset is None or dataset.project_id != payload.project_id:
        raise HTTPException(status_code=404, detail="Dataset not found in project")
    try:
        return build_survival_result(db, dataset, payload)
    except CohortValidationError as exc:
        if exc.code in ("DUPLICATE_SUBJECT_KEY", "MISSING_SUBJECT_KEY_VALUES"):
            return CohortValidationError(
                code=exc.code,
                message=f"{exc.code}: 受试者键存在重复或空值；请先整理为一人一行",
                status_code=422,
            ).to_json_response()
        # Strip any row-level subject/cell values in extra before returning
        return CohortValidationError(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
        ).to_json_response()
    except CodebookValidationError as exc:
        return CohortValidationError(
            code=exc.code,
            message=exc.message,
            status_code=422,
        ).to_json_response()
