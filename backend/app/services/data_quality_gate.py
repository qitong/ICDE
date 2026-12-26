"""Pure-local deterministic, read-only quality counts for one scoped tabular file."""

from __future__ import annotations

import datetime
import math
from pathlib import Path
import re

from fastapi import HTTPException
import numpy as np
from sqlalchemy.orm import Session

from app.harness.workspace_guard import WorkspaceGuard
from app.models.dataset import Dataset, DatasetType
from app.models.dataset_variable import DatasetVariable
from app.schemas.data_quality import (
    DataQualityGateRequest,
    DataQualityGateResponse,
    QualityCheck,
    QualityColumn,
)
from app.services.codebook_service import CodebookService, CodebookValidationError
from app.services.cohort_compiler import (
    ResolvedColumnSpec,
    classify_clinical_date_cell,
    is_column_missing_cell,
    is_standard_null_cell,
)


ISO_COMPLETE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$")


def _invalid(message: str) -> None:
    # Never include observed cell contents in errors.
    raise HTTPException(status_code=422, detail=message)


def _status(count: int, severity: str = "warning") -> str:
    return severity if count else "passed"


def _numeric(value: object) -> float | None:
    if isinstance(value, (bool, np.bool_)):
        return None
    try:
        parsed = float(value)  # accepts decimal/scientific notation, never locale commas
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _is_iso_complete(value: object) -> bool:
    if isinstance(value, (datetime.date, datetime.datetime)):
        return True
    return isinstance(value, str) and ISO_COMPLETE.fullmatch(value.strip()) is not None


def _spec(column: str, inferred_type: str, overlay: DatasetVariable | None) -> ResolvedColumnSpec:
    codes = tuple(c for c in (overlay.missing_codes or []) if isinstance(c, str) and c.strip()) if overlay else ()
    exact, stripped, finite = CodebookService._compile_sentinels(list(codes))
    labels = overlay.value_labels if overlay and isinstance(overlay.value_labels, dict) else None
    return ResolvedColumnSpec(
        column_name=column,
        effective_data_type=(overlay.effective_data_type if overlay else inferred_type).lower(),
        clinical_role=(overlay.clinical_role if overlay else "general").lower(),
        label=overlay.label if overlay else None,
        unit=overlay.unit if overlay else None,
        value_labels=labels,
        missing_codes=codes,
        exact_sentinels=frozenset(exact),
        stripped_sentinels=frozenset(stripped),
        finite_num_sentinels=tuple(finite),
    )


def build_data_quality_gate(
    db: Session, dataset: Dataset, payload: DataQualityGateRequest
) -> DataQualityGateResponse:
    """Inspect values once in memory and return only aggregate rule counts and metadata."""
    try:
        ds_file, _ = CodebookService.resolve_target_file(db, dataset, payload.file_id)
        if ds_file.parse_status != "parsed":
            _invalid("Selected tabular file has not been parsed")
        guard = WorkspaceGuard(db)
        snapshot = guard.snapshot_raw_files([dataset.id]) if dataset.type == DatasetType.RAW else None
        path = Path(ds_file.file_path)
        frame = CodebookService.read_tabular_for_profiling(path)
        if snapshot is not None:
            guard.verify_raw_files_unchanged(snapshot)
        inferred = CodebookService.extract_inferred_types(path, ds_file, frame)
    except CodebookValidationError as exc:
        _invalid(exc.code)
    except (OSError, ValueError):
        _invalid("Unable to read tabular file")

    columns = [str(c) for c in frame.columns]
    if len(columns) != len(set(columns)):
        _invalid("Duplicate column headers are not supported")
    overlays = db.query(DatasetVariable).filter(
        DatasetVariable.dataset_id == dataset.id,
        DatasetVariable.file_id == ds_file.id,
    ).all()
    overlay_by_col = {item.column_name: item for item in overlays}
    specs = {c: _spec(c, inferred.get(c, "text"), overlay_by_col.get(c)) for c in columns}
    for col in payload.key_columns:
        if col not in specs:
            _invalid("Declared key column does not exist")
    for rule in payload.date_order_rules:
        if rule.start_col not in specs or rule.end_col not in specs:
            _invalid("Declared date-order column does not exist")
        if specs[rule.start_col].effective_data_type != "date" or specs[rule.end_col].effective_data_type != "date":
            _invalid("Date-order rules require date columns")
    for rule in payload.numeric_range_rules:
        if rule.column not in specs:
            _invalid("Declared numeric-range column does not exist")
        if specs[rule.column].effective_data_type != "numeric":
            _invalid("Numeric-range rules require numeric columns")

    values = {c: frame[c].tolist() for c in columns}
    n = len(frame)
    checks: list[QualityCheck] = []
    date_categories: dict[str, list[tuple[str, str | None]]] = {}
    numeric_values: dict[str, list[float | None]] = {}
    for col in columns:
        spec = specs[col]
        present = [v for v in values[col] if not is_column_missing_cell(v, spec)]
        if spec.value_labels:
            allowed = set(spec.value_labels)
            outsiders = sum(CodebookService.normalize_cell_key(v) not in allowed for v in present)
            checks.append(QualityCheck(rule_id="declared_code_list", dimension="conformance", column=col,
                                       status=_status(outsiders, "failed"), checked_count=len(present), violation_count=outsiders))
        if spec.effective_data_type == "date":
            classified: list[tuple[str, str | None]] = []
            valid = partial = invalid = missing = 0
            for v in values[col]:
                category, _, iso = classify_clinical_date_cell(v, spec)
                if category == "VALID_DATE" and not _is_iso_complete(v):
                    category, iso = "INVALID_DATE", None
                classified.append((category, iso))
                if category == "VALID_DATE":
                    valid += 1
                elif category == "PARTIAL_DATE":
                    partial += 1
                elif category == "INVALID_DATE":
                    invalid += 1
                else:
                    missing += 1
            date_categories[col] = classified
            checks.append(QualityCheck(rule_id="iso_date_distribution", dimension="conformance", column=col,
                                       status="failed" if invalid else _status(partial), checked_count=n - missing,
                                       violation_count=partial + invalid, missing_count=missing,
                                       valid_date_count=valid, partial_date_count=partial,
                                       invalid_date_count=invalid))
        if spec.effective_data_type == "numeric":
            parsed = [_numeric(v) if not is_column_missing_cell(v, spec) else None for v in values[col]]
            numeric_values[col] = parsed
            dirty = sum(not is_column_missing_cell(v, spec) and num is None for v, num in zip(values[col], parsed))
            checks.append(QualityCheck(rule_id="numeric_parse", dimension="conformance", column=col,
                                       status=_status(dirty, "failed"), checked_count=len(present), violation_count=dirty))

    keys = set(payload.key_columns)
    keys.update(c for c, spec in specs.items() if spec.clinical_role in {"primary_key", "treatment_arm", "endpoint"})
    if dataset.patient_id_column in specs:
        keys.add(dataset.patient_id_column)
    for col in columns:
        if col not in keys:
            continue
        spec = specs[col]
        null = sum(is_standard_null_cell(v) for v in values[col])
        declared = sum(not is_standard_null_cell(v) and is_column_missing_cell(v, spec) for v in values[col])
        missing = null + declared
        checks.append(QualityCheck(rule_id="key_completeness", dimension="completeness", column=col,
                                   status=_status(missing), checked_count=n, violation_count=missing,
                                   missing_count=missing, missing_rate=round(missing / n, 6) if n else 0.0,
                                   null_count=null, declared_missing_count=declared))

    if not payload.date_order_rules:
        checks.append(QualityCheck(rule_id="date_order", dimension="plausibility", status="not_configured"))
    for rule in payload.date_order_rules:
        pairs = zip(date_categories[rule.start_col], date_categories[rule.end_col])
        comparable = [(a[1], b[1]) for a, b in pairs if a[0] == b[0] == "VALID_DATE"]
        violations = sum(start > end for start, end in comparable if start and end)
        checks.append(QualityCheck(rule_id="date_order", dimension="plausibility", column=rule.start_col,
                                   related_column=rule.end_col, status=_status(violations, "failed"),
                                   checked_count=len(comparable), violation_count=violations,
                                   skipped_count=n - len(comparable)))
    if not payload.numeric_range_rules:
        checks.append(QualityCheck(rule_id="numeric_range", dimension="plausibility", status="not_configured"))
    for rule in payload.numeric_range_rules:
        comparable = [v for v in numeric_values[rule.column] if v is not None]
        violations = sum((rule.min is not None and v < rule.min) or
                         (rule.max is not None and v > rule.max) for v in comparable)
        checks.append(QualityCheck(rule_id="numeric_range", dimension="plausibility", column=rule.column,
                                   status=_status(violations, "failed"), checked_count=len(comparable),
                                   violation_count=violations, skipped_count=n - len(comparable)))
    return DataQualityGateResponse(
        dataset_id=dataset.id, project_id=dataset.project_id or "", file_id=ds_file.id,
        row_count=n,
        columns=[QualityColumn(name=c, data_type=specs[c].effective_data_type,
                               clinical_role=specs[c].clinical_role) for c in columns],
        checks=checks,
    )
