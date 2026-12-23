"""Independent F08 Table 1 route; C26 stays descriptive and unchanged."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.dataset import Dataset
from app.schemas.table1_result import Table1Request, Table1ResultV1
from app.services.codebook_service import CodebookValidationError
from app.services.cohort_compiler import CohortValidationError
from app.services.table1_statistics import build_table1_result

router = APIRouter(prefix="/api/datasets", tags=["table1-results"])


@router.post("/{dataset_id}/table1-results", response_model=Table1ResultV1)
async def table1_results(dataset_id: str, payload: Table1Request, db: Session = Depends(get_db)):
    if not payload.project_id.strip() or payload.dataset_id != dataset_id or not payload.file_id.strip():
        raise HTTPException(status_code=422, detail="TABLE1_SCOPE_REQUIRED: project_id, matching dataset_id and file_id are required")
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if dataset is None or dataset.project_id != payload.project_id:
        raise HTTPException(status_code=404, detail="Dataset not found in project")
    try:
        return build_table1_result(db, dataset, payload)
    except CohortValidationError as exc:
        if exc.code in ("DUPLICATE_SUBJECT_KEY", "MISSING_SUBJECT_KEY_VALUES"):
            return CohortValidationError(
                code=exc.code,
                message=f"{exc.code}: 受试者键存在重复或空值；请先整理为一人一行",
            ).to_json_response()
        return exc.to_json_response()
    except CodebookValidationError as exc:
        return exc.to_json_response()
