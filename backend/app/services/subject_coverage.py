"""Read-only count-level subject key set comparison within one lock version."""

from collections import Counter
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetFile, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.subject_coverage import (
    CoverageTableCounts,
    CoverageTableSelection,
    SubjectCoverageRequest,
    SubjectCoverageResponse,
)
from app.services.codebook_service import CodebookService
from app.services.cohort_compiler import CohortValidationError, is_standard_null_cell
from app.services.cohort_engine import CohortEngine


def _reject(code: str, message: str) -> None:
    raise CohortValidationError(code=code, message=f"{code}: {message}")


def _load_keys(
    db: Session,
    project_id: str,
    study_name: str,
    version_name: str,
    selection: CoverageTableSelection,
) -> tuple[CoverageTableCounts, set[str]]:
    dataset = db.query(Dataset).filter(Dataset.id == selection.dataset_id).first()
    if dataset is None or dataset.project_id != project_id:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.study_name != study_name or dataset.version_name != version_name:
        _reject("LOCK_SCOPE_MISMATCH", "所选表不属于同一研究与锁库分期")

    ds_file = (
        db.query(DatasetFile)
        .filter(DatasetFile.id == selection.file_id, DatasetFile.dataset_id == dataset.id)
        .first()
    )
    if ds_file is None:
        raise HTTPException(status_code=404, detail="Dataset file not found")
    if (
        ds_file.parse_status != "parsed"
        or ds_file.file_type.lower().lstrip(".") not in CodebookService.TABULAR_FILE_TYPES
    ):
        _reject("UNPARSED_TABLE", "所选文件不是已解析的表格")

    guard = WorkspaceGuard(db)
    try:
        raw_snapshot = (
            guard.snapshot_raw_files([dataset.id])
            if dataset.type == DatasetType.RAW
            else None
        )
        frame = CohortEngine.read_tabular_lexical(Path(ds_file.file_path))
        if raw_snapshot is not None:
            guard.verify_raw_files_unchanged(raw_snapshot)
    except (CohortValidationError, HTTPException, OSError, ValueError):
        _reject("READ_FAILED", "读取所选表格失败，请核对文件后重试")
    columns = [str(column) for column in frame.columns]
    if not selection.key_column or columns.count(selection.key_column) != 1:
        _reject("INVALID_KEY_COLUMN", "所选受试者键列不存在或表头重复")

    overlay = (
        db.query(DatasetVariable)
        .filter(
            DatasetVariable.dataset_id == dataset.id,
            DatasetVariable.file_id == ds_file.id,
            DatasetVariable.column_name == selection.key_column,
        )
        .first()
    )
    # Subject identifiers are lexical: a declared code matches only after trimming,
    # never by numeric equivalence ("001" and "1" stay distinct).
    missing_codes = (
        {code.strip() for code in (overlay.missing_codes or []) if isinstance(code, str)}
        if overlay
        else set()
    )
    counts: Counter[str] = Counter()
    empty_count = 0
    for value in frame[selection.key_column].tolist():
        key = str(value).strip() if value is not None else ""
        if is_standard_null_cell(value) or is_standard_null_cell(key) or key in missing_codes:
            empty_count += 1
        else:
            counts[key] += 1
    unique_keys = set(counts)
    result = CoverageTableCounts(
        dataset_id=dataset.id,
        dataset_name=dataset.name,
        file_id=ds_file.id,
        file_name=ds_file.original_name,
        key_column=selection.key_column,
        is_stale=bool(dataset.is_stale),
        row_count=len(frame.index),
        unique_key_count=len(unique_keys),
        matched_count=0,
        anchor_missing_count=0,
        table_only_count=0,
        empty_key_row_count=empty_count,
        duplicate_extra_row_count=sum(count - 1 for count in counts.values()),
        coverage_numerator=0,
        coverage_denominator=0,
    )
    return result, unique_keys


def build_subject_coverage(
    db: Session, project_id: str, payload: SubjectCoverageRequest
) -> SubjectCoverageResponse:
    if (
        not payload.study_name.strip()
        or not payload.version_name.strip()
        or payload.study_name.strip() == "Uncategorized"
        or payload.version_name.strip() == "Default"
    ):
        _reject("LOCK_SCOPE_REQUIRED", "必须选择有明确研究与锁库分期的表格")
    selections = [payload.anchor, *payload.tables]
    identities = [(item.dataset_id, item.file_id) for item in selections]
    if len(set(identities)) != len(identities):
        _reject("DUPLICATE_TABLE", "同一文件不能重复选择")

    anchor_loaded = _load_keys(
        db, project_id, payload.study_name, payload.version_name, payload.anchor
    )
    anchor, anchor_keys = anchor_loaded
    if not anchor_keys:
        _reject("ZERO_VALID_ANCHOR_KEYS", "锚表没有有效受试者键")
    if anchor.empty_key_row_count:
        _reject("EMPTY_ANCHOR_KEY", "锚表受试者键存在空值或声明缺失码")
    if anchor.duplicate_extra_row_count:
        _reject("DUPLICATE_ANCHOR_KEY", "锚表受试者键必须一人一行且唯一")

    loaded = [
        _load_keys(db, project_id, payload.study_name, payload.version_name, item)
        for item in payload.tables
    ]

    denominator = len(anchor_keys)
    anchor.matched_count = denominator
    anchor.coverage_numerator = denominator
    anchor.coverage_denominator = denominator
    common = set(anchor_keys)
    tables: list[CoverageTableCounts] = []
    for counts, keys in loaded:
        matched = len(anchor_keys & keys)
        counts.matched_count = matched
        counts.anchor_missing_count = denominator - matched
        counts.table_only_count = len(keys - anchor_keys)
        counts.coverage_numerator = matched
        counts.coverage_denominator = denominator
        common &= keys
        tables.append(counts)
    return SubjectCoverageResponse(
        project_id=project_id,
        study_name=payload.study_name,
        version_name=payload.version_name,
        anchor=anchor,
        tables=tables,
        common_coverage_count=len(common),
        common_coverage_denominator=denominator,
    )
