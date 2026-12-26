"""
REST API endpoints for CDISC Define-XML v2.1 / v2.0 read-only alignment inspection and
explicit column-checked backfill into `#17` DatasetVariable codebook (`PIS-C28` / `qitong/ICDE#56`).
"""

from __future__ import annotations

import json
from typing import Any, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.dataset import Dataset
from ..schemas.define_xml import DefineXmlApplyResponse, DefineXmlInspectResponse
from ..services.codebook_service import CodebookValidationError
from ..services.dataset_concurrency import (
    async_dataset_mutation_guard,
    refresh_clean_read_snapshot,
    revoke_ephemeral_upload_shell,
)
from ..services.define_xml_service import (
    MAX_DEFINE_XML_BYTES,
    DefineXmlService,
    DefineXmlValidationError,
)

router = APIRouter(prefix="/api/datasets", tags=["define-xml"])


def _require_project_scope(project_id: Optional[str]) -> str:
    normalized = (project_id or "").strip()
    if not normalized:
        raise HTTPException(
            status_code=422,
            detail=(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for "
                "project-scoped Define-XML operations"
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


async def _read_uploaded_file_bounded(uploaded: Any) -> Tuple[bytes, str]:
    filename = str(getattr(uploaded, "filename", None) or "define.xml")
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await uploaded.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_DEFINE_XML_BYTES:
            raise DefineXmlValidationError(
                code="DEFINE_XML_TOO_LARGE",
                message=(
                    f"DEFINE_XML_TOO_LARGE: Define-XML exceeds maximum allowed size of "
                    f"{MAX_DEFINE_XML_BYTES // (1024 * 1024)} MB."
                ),
                status_code=422,
            )
        chunks.append(chunk)
    return b"".join(chunks), filename


def _parse_bool_flag(raw: Any, default: bool = True) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    raise DefineXmlValidationError(
        code="INVALID_BOOLEAN_FLAG",
        message="INVALID_BOOLEAN_FLAG: preserve_manual_overrides must be a boolean.",
        status_code=422,
    )


async def _extract_inspect_payload(
    request: Request,
    *,
    query_item_group_oid: Optional[str],
) -> Tuple[bytes, str, Optional[str]]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        uploaded = form.get("file")
        if uploaded is None or not hasattr(uploaded, "read"):
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: Multipart upload requires a 'file' field.",
                status_code=400,
            )
        raw_bytes, filename = await _read_uploaded_file_bounded(uploaded)
        form_ig = form.get("item_group_oid")
        ig_oid = (str(form_ig).strip() if isinstance(form_ig, str) and form_ig.strip() else None) or query_item_group_oid
        return raw_bytes, filename, ig_oid

    if "application/json" in content_type:
        raw_body = await request.body()
        if len(raw_body) > MAX_DEFINE_XML_BYTES + 65536:
            raise DefineXmlValidationError(
                code="DEFINE_XML_TOO_LARGE",
                message="DEFINE_XML_TOO_LARGE: Define-XML request payload exceeds 10 MB limit.",
                status_code=422,
            )
        try:
            body = json.loads(raw_body.decode("utf-8-sig"))
        except Exception as exc:
            raise DefineXmlValidationError(
                code="INVALID_JSON_PAYLOAD",
                message="INVALID_JSON_PAYLOAD: Request body must be valid UTF-8 JSON.",
                status_code=400,
            ) from exc
        if not isinstance(body, dict) or not isinstance(body.get("define_xml"), str):
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: JSON payload must include string field 'define_xml'.",
                status_code=400,
            )
        filename = str(body.get("filename") or "define.xml")
        ig_oid = (
            str(body["item_group_oid"]).strip()
            if isinstance(body.get("item_group_oid"), str) and body["item_group_oid"].strip()
            else query_item_group_oid
        )
        return body["define_xml"].encode("utf-8"), filename, ig_oid

    raw_bytes = await request.body()
    return raw_bytes, "define.xml", query_item_group_oid


async def _extract_apply_payload(
    request: Request,
    *,
    query_item_group_oid: Optional[str],
) -> Tuple[bytes, str, List[str], bool, Optional[str]]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        uploaded = form.get("file")
        if uploaded is None or not hasattr(uploaded, "read"):
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: Multipart apply requires a 'file' field.",
                status_code=400,
            )
        raw_bytes, filename = await _read_uploaded_file_bounded(uploaded)
        raw_sel = form.get("selected_columns")
        if isinstance(raw_sel, str):
            try:
                parsed_sel = json.loads(raw_sel)
            except json.JSONDecodeError as exc:
                raise DefineXmlValidationError(
                    code="INVALID_SELECTED_COLUMNS",
                    message="INVALID_SELECTED_COLUMNS: 'selected_columns' must be a JSON array of column names.",
                    status_code=422,
                ) from exc
        else:
            parsed_sel = None
        if not isinstance(parsed_sel, list):
            raise DefineXmlValidationError(
                code="INVALID_SELECTED_COLUMNS",
                message="INVALID_SELECTED_COLUMNS: 'selected_columns' must be a JSON array of column names.",
                status_code=422,
            )
        preserve = _parse_bool_flag(form.get("preserve_manual_overrides"), default=True)
        form_ig = form.get("item_group_oid")
        ig_oid = (str(form_ig).strip() if isinstance(form_ig, str) and form_ig.strip() else None) or query_item_group_oid
        return raw_bytes, filename, parsed_sel, preserve, ig_oid

    if "application/json" in content_type:
        raw_body = await request.body()
        if len(raw_body) > MAX_DEFINE_XML_BYTES + 65536:
            raise DefineXmlValidationError(
                code="DEFINE_XML_TOO_LARGE",
                message="DEFINE_XML_TOO_LARGE: Define-XML request payload exceeds 10 MB limit.",
                status_code=422,
            )
        try:
            body = json.loads(raw_body.decode("utf-8-sig"))
        except Exception as exc:
            raise DefineXmlValidationError(
                code="INVALID_JSON_PAYLOAD",
                message="INVALID_JSON_PAYLOAD: Request body must be valid UTF-8 JSON.",
                status_code=400,
            ) from exc
        if not isinstance(body, dict) or not isinstance(body.get("define_xml"), str):
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: JSON payload must include string field 'define_xml'.",
                status_code=400,
            )
        selected = body.get("selected_columns")
        if not isinstance(selected, list):
            raise DefineXmlValidationError(
                code="INVALID_SELECTED_COLUMNS",
                message="INVALID_SELECTED_COLUMNS: 'selected_columns' must be a list of column names.",
                status_code=422,
            )
        preserve = _parse_bool_flag(body.get("preserve_manual_overrides"), default=True)
        filename = str(body.get("filename") or "define.xml")
        ig_oid = (
            str(body["item_group_oid"]).strip()
            if isinstance(body.get("item_group_oid"), str) and body["item_group_oid"].strip()
            else query_item_group_oid
        )
        return body["define_xml"].encode("utf-8"), filename, selected, preserve, ig_oid

    raise DefineXmlValidationError(
        code="UNSUPPORTED_CONTENT_TYPE",
        message="UNSUPPORTED_CONTENT_TYPE: Use multipart/form-data or application/json.",
        status_code=400,
    )


@router.post("/{dataset_id}/define-xml/inspect", response_model=DefineXmlInspectResponse)
async def inspect_dataset_define_xml(
    dataset_id: str,
    request: Request,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    item_group_oid: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Read-only alignment audit between an uploaded CDISC Define-XML v2.1/v2.0 file and the target dataset."""
    dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
    try:
        xml_bytes, filename, resolved_ig = await _extract_inspect_payload(
            request,
            query_item_group_oid=item_group_oid,
        )
        return DefineXmlService.inspect_define_xml(
            db,
            dataset,
            xml_bytes=xml_bytes,
            define_filename=filename,
            file_id=file_id,
            item_group_oid=resolved_ig,
        )
    except DefineXmlValidationError as exc:
        return exc.to_json_response()
    except CodebookValidationError as exc:
        return exc.to_json_response()


@router.post("/{dataset_id}/define-xml/apply", response_model=DefineXmlApplyResponse)
async def apply_dataset_define_xml(
    dataset_id: str,
    request: Request,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    item_group_oid: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Explicitly backfill checked Define-XML columns into `#17` DatasetVariable codebook."""
    # Pre-check project scope before reading payload so cross-project always returns 404
    _get_scoped_dataset(db, dataset_id, project_id=project_id)
    try:
        xml_bytes, filename, selected_columns, preserve_manual, resolved_ig = (
            await _extract_apply_payload(
                request,
                query_item_group_oid=item_group_oid,
            )
        )
        async with async_dataset_mutation_guard(dataset_id):
            refresh_clean_read_snapshot(db)
            dataset = _get_scoped_dataset(db, dataset_id, project_id=project_id)
            result = DefineXmlService.apply_define_xml(
                db,
                dataset,
                xml_bytes=xml_bytes,
                selected_columns=selected_columns,
                preserve_manual_overrides=preserve_manual,
                define_filename=filename,
                file_id=file_id,
                item_group_oid=resolved_ig,
            )
            revoke_ephemeral_upload_shell(dataset_id)
            return result
    except DefineXmlValidationError as exc:
        return exc.to_json_response()
    except CodebookValidationError as exc:
        return exc.to_json_response()
