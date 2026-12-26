"""PIS-C29 project-scoped, read-only quality gate API."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.dataset import Dataset
from app.schemas.data_quality import DataQualityGateRequest, DataQualityGateResponse
from app.services.data_quality_gate import build_data_quality_gate

router = APIRouter(prefix="/api/datasets", tags=["data-quality"])


@router.post("/{dataset_id}/quality-gate", response_model=DataQualityGateResponse)
def quality_gate(
    dataset_id: str,
    payload: DataQualityGateRequest,
    project_id: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    scoped_project_id = project_id.strip()
    if not scoped_project_id:
        raise HTTPException(status_code=422, detail="PROJECT_SCOPE_REQUIRED: project_id must be nonblank")
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id, Dataset.project_id == scoped_project_id).first()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return build_data_quality_gate(db, dataset, payload)
