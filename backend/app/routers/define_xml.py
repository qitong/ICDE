"""
REST API endpoints for CDISC Define-XML v2.1 / v2.0 read-only alignment inspection and
explicit column-checked backfill into `#17` DatasetVariable codebook (`PIS-C28` / `qitong/ICDE#56`).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

try:
    from python_multipart.multipart import MultipartParser, parse_options_header
except ImportError:  # pragma: no cover - python-multipart < 0.0.13
    from multipart.multipart import MultipartParser, parse_options_header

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

# Strict request envelope headroom above 10 MB XML limit (for multipart headers / JSON wrapper)
MAX_MULTIPART_OVERHEAD_BYTES: int = 256 * 1024  # 256 KB
MAX_REQUEST_BODY_BYTES: int = MAX_DEFINE_XML_BYTES + MAX_MULTIPART_OVERHEAD_BYTES
MAX_MULTIPART_PARTS: int = 32
MAX_MULTIPART_HEADER_BYTES: int = 16 * 1024
MAX_MULTIPART_FIELD_BYTES: int = 128 * 1024
MAX_CONTENT_LENGTH_DIGITS: int = 18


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


def _assert_content_length_within_limit(request: Request) -> None:
    """Reject oversized requests immediately via Content-Length BEFORE reading any body bytes."""
    raw_cl = (request.headers.get("content-length") or "").strip()
    if not raw_cl:
        return
    if len(raw_cl) > MAX_CONTENT_LENGTH_DIGITS or not (raw_cl.isascii() and raw_cl.isdigit()):
        raise DefineXmlValidationError(
            code="INVALID_CONTENT_LENGTH",
            message="INVALID_CONTENT_LENGTH: Request Content-Length header must be a valid non-negative integer.",
            status_code=400,
        )
    try:
        declared_len = int(raw_cl)
    except ValueError as exc:
        raise DefineXmlValidationError(
            code="INVALID_CONTENT_LENGTH",
            message="INVALID_CONTENT_LENGTH: Request Content-Length header is invalid.",
            status_code=400,
        ) from exc
    if declared_len > MAX_REQUEST_BODY_BYTES:
        raise DefineXmlValidationError(
            code="DEFINE_XML_TOO_LARGE",
            message=(
                f"DEFINE_XML_TOO_LARGE: Request payload ({declared_len} bytes) exceeds maximum "
                f"allowed envelope size ({MAX_REQUEST_BODY_BYTES} bytes)."
            ),
            status_code=413,
        )


async def _read_request_body_bounded(
    request: Request,
    *,
    max_bytes: int = MAX_REQUEST_BODY_BYTES,
    too_large_status: int = 413,
) -> bytes:
    """Stream request body into pure RAM with hard byte cap and zero disk spooling."""
    _assert_content_length_within_limit(request)
    buf = bytearray()
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            if len(buf) + len(chunk) > max_bytes:
                raise DefineXmlValidationError(
                    code="DEFINE_XML_TOO_LARGE",
                    message=(
                        f"DEFINE_XML_TOO_LARGE: Define-XML payload exceeds maximum allowed size "
                        f"({MAX_DEFINE_XML_BYTES // (1024 * 1024)} MB)."
                    ),
                    status_code=too_large_status,
                )
            buf.extend(chunk)
        return bytes(buf)
    finally:
        buf.clear()


def _decode_disposition_filename(params: Dict[bytes, bytes]) -> str:
    raw_ext = params.get(b"filename*")
    if raw_ext:
        try:
            text = raw_ext.decode("latin-1")
            if "''" in text:
                charset, encoded = text.split("''", 1)
                return unquote(encoded, encoding=charset or "utf-8", errors="replace")
        except Exception:
            pass
    raw_name = params.get(b"filename")
    if raw_name is not None:
        return raw_name.decode("utf-8", errors="replace")
    return "define.xml"


async def _parse_multipart_in_memory(
    request: Request,
) -> Tuple[Optional[bytes], str, Dict[str, str]]:
    """
    Pure in-memory bounded streaming parser for `multipart/form-data`.
    Never calls `request.form()` and never allocates `SpooledTemporaryFile`, guaranteeing
    ZERO disk writes even for >1 MB uploads (up to 10 MB) and instant pre-spool rejection.
    """
    _assert_content_length_within_limit(request)

    content_type_raw = request.headers.get("content-type") or ""
    _, ct_params = parse_options_header(content_type_raw.encode("latin-1", errors="ignore"))
    boundary = ct_params.get(b"boundary")
    if not boundary:
        raise DefineXmlValidationError(
            code="INVALID_MULTIPART_PAYLOAD",
            message="INVALID_MULTIPART_PAYLOAD: Multipart Content-Type is missing a boundary parameter.",
            status_code=400,
        )

    part_count = 0
    header_bytes = 0
    cur_header_name = bytearray()
    cur_header_val = bytearray()
    cur_headers: Dict[str, str] = {}
    cur_field_name: Optional[str] = None
    cur_is_file = False
    cur_filename = "define.xml"
    cur_data = bytearray()

    file_bytes_result: Optional[bytes] = None
    file_name_result = "define.xml"
    text_fields: Dict[str, str] = {}

    def on_part_begin() -> None:
        nonlocal part_count, header_bytes, cur_field_name, cur_is_file, cur_filename
        part_count += 1
        if part_count > MAX_MULTIPART_PARTS:
            raise DefineXmlValidationError(
                code="INVALID_MULTIPART_PAYLOAD",
                message="INVALID_MULTIPART_PAYLOAD: Too many multipart form parts.",
                status_code=400,
            )
        header_bytes = 0
        cur_header_name.clear()
        cur_header_val.clear()
        cur_headers.clear()
        cur_field_name = None
        cur_is_file = False
        cur_filename = "define.xml"
        cur_data.clear()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        nonlocal header_bytes
        header_bytes += end - start
        if header_bytes > MAX_MULTIPART_HEADER_BYTES:
            raise DefineXmlValidationError(
                code="INVALID_MULTIPART_PAYLOAD",
                message="INVALID_MULTIPART_PAYLOAD: Multipart part headers exceed size limit.",
                status_code=400,
            )
        cur_header_name.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        nonlocal header_bytes
        header_bytes += end - start
        if header_bytes > MAX_MULTIPART_HEADER_BYTES:
            raise DefineXmlValidationError(
                code="INVALID_MULTIPART_PAYLOAD",
                message="INVALID_MULTIPART_PAYLOAD: Multipart part headers exceed size limit.",
                status_code=400,
            )
        cur_header_val.extend(data[start:end])

    def on_header_end() -> None:
        key = bytes(cur_header_name).decode("latin-1").strip().lower()
        val = bytes(cur_header_val).decode("latin-1").strip()
        if key:
            cur_headers[key] = val
        cur_header_name.clear()
        cur_header_val.clear()

    def on_headers_finished() -> None:
        nonlocal cur_field_name, cur_is_file, cur_filename
        disp_raw = cur_headers.get("content-disposition", "")
        _, disp_params = parse_options_header(disp_raw.encode("latin-1", errors="ignore"))
        raw_name = disp_params.get(b"name")
        cur_field_name = raw_name.decode("utf-8", errors="replace") if raw_name else None
        if cur_field_name == "file" and (b"filename" in disp_params or b"filename*" in disp_params):
            cur_is_file = True
            cur_filename = _decode_disposition_filename(disp_params)
        elif cur_field_name == "file":
            cur_is_file = True
            cur_filename = "define.xml"

    def on_part_data(data: bytes, start: int, end: int) -> None:
        chunk_len = end - start
        if cur_is_file:
            if len(cur_data) + chunk_len > MAX_DEFINE_XML_BYTES:
                raise DefineXmlValidationError(
                    code="DEFINE_XML_TOO_LARGE",
                    message=(
                        f"DEFINE_XML_TOO_LARGE: Define-XML exceeds maximum allowed size of "
                        f"{MAX_DEFINE_XML_BYTES // (1024 * 1024)} MB."
                    ),
                    status_code=422,
                )
            cur_data.extend(data[start:end])
        elif cur_field_name is not None:
            if len(cur_data) + chunk_len > MAX_MULTIPART_FIELD_BYTES:
                raise DefineXmlValidationError(
                    code="INVALID_MULTIPART_PAYLOAD",
                    message=f"INVALID_MULTIPART_PAYLOAD: Form field '{cur_field_name}' exceeds size limit.",
                    status_code=422,
                )
            cur_data.extend(data[start:end])

    def on_part_end() -> None:
        nonlocal file_bytes_result, file_name_result
        if cur_is_file and file_bytes_result is None:
            file_bytes_result = bytes(cur_data)
            file_name_result = cur_filename
        elif cur_field_name is not None and not cur_is_file:
            text_fields[cur_field_name] = bytes(cur_data).decode("utf-8", errors="replace")
        cur_data.clear()

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )

    total_streamed = 0
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            total_streamed += len(chunk)
            if total_streamed > MAX_REQUEST_BODY_BYTES:
                raise DefineXmlValidationError(
                    code="DEFINE_XML_TOO_LARGE",
                    message=(
                        f"DEFINE_XML_TOO_LARGE: Multipart request payload exceeds maximum "
                        f"allowed size ({MAX_REQUEST_BODY_BYTES} bytes)."
                    ),
                    status_code=413,
                )
            parser.write(chunk)
        parser.finalize()
    except DefineXmlValidationError:
        raise
    except Exception as exc:
        raise DefineXmlValidationError(
            code="INVALID_MULTIPART_PAYLOAD",
            message=f"INVALID_MULTIPART_PAYLOAD: Failed to parse multipart form upload ({exc}).",
            status_code=400,
        ) from exc
    finally:
        cur_header_name.clear()
        cur_header_val.clear()
        cur_data.clear()

    return file_bytes_result, file_name_result, text_fields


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
        raw_bytes, filename, fields = await _parse_multipart_in_memory(request)
        if raw_bytes is None:
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: Multipart upload requires a 'file' field.",
                status_code=400,
            )
        form_ig = fields.get("item_group_oid")
        ig_oid = (form_ig.strip() if isinstance(form_ig, str) and form_ig.strip() else None) or query_item_group_oid
        return raw_bytes, filename, ig_oid

    if "application/json" in content_type:
        raw_body = await _read_request_body_bounded(request)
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

    raw_bytes = await _read_request_body_bounded(
        request,
        max_bytes=MAX_DEFINE_XML_BYTES,
        too_large_status=422,
    )
    return raw_bytes, "define.xml", query_item_group_oid


async def _extract_apply_payload(
    request: Request,
    *,
    query_item_group_oid: Optional[str],
) -> Tuple[bytes, str, List[str], bool, Optional[str]]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        raw_bytes, filename, fields = await _parse_multipart_in_memory(request)
        if raw_bytes is None:
            raise DefineXmlValidationError(
                code="MISSING_DEFINE_XML_FILE",
                message="MISSING_DEFINE_XML_FILE: Multipart apply requires a 'file' field.",
                status_code=400,
            )
        raw_sel = fields.get("selected_columns")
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
        preserve = _parse_bool_flag(fields.get("preserve_manual_overrides"), default=True)
        form_ig = fields.get("item_group_oid")
        ig_oid = (form_ig.strip() if isinstance(form_ig, str) and form_ig.strip() else None) or query_item_group_oid
        return raw_bytes, filename, parsed_sel, preserve, ig_oid

    if "application/json" in content_type:
        raw_body = await _read_request_body_bounded(request)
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
