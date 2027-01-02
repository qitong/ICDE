"""Offline CDISC Dataset-JSON v1.1 validation and bounded NDJSON reads."""

import json
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from jsonschema import Draft201909Validator

from ..config import MAX_FILE_SIZE

NUMERIC_TYPES = frozenset({"integer", "decimal", "float", "double"})
TEMPORAL_TYPES = {"date": date, "datetime": datetime, "time": time}
VERSION = re.compile(r"1\.1(?:\.(?:0|[1-9][0-9]*))?")
DECIMAL_LITERAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
VENDOR = Path(__file__).resolve().parents[1] / "schemas" / "vendor" / "dataset_json_v1_1"


class DatasetJSONError(ValueError):
    """Invalid Dataset-JSON input. Messages omit values from submitted data."""


@lru_cache
def _validator(ndjson: bool) -> Draft201909Validator:
    schema = json.loads((VENDOR / "dataset.schema.json").read_text(encoding="utf-8"))
    if ndjson:
        nd_schema = json.loads((VENDOR / "dataset-ndjson-schema.json").read_text(encoding="utf-8-sig"))
        # The v1.1 NDJSON schema references Column and SourceSystem as top-level
        # definitions but nests their declarations. Resolve to the matching v1.1
        # JSON definitions and apply the same closed metadata contract.
        nd_schema["$defs"] = schema["$defs"]
        nd_schema["additionalProperties"] = False
        schema = nd_schema
    return Draft201909Validator(schema)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise DatasetJSONError("Duplicate JSON object key")
        obj[key] = value
    return obj


def _reject_constant(_: str) -> None:
    raise DatasetJSONError("Non-finite JSON number")


def _check_depth(value: Any, level: int = 1) -> None:
    if isinstance(value, str):
        value.encode("utf-8")  # Reject lone surrogate escapes.
    elif isinstance(value, (dict, list)):
        if level > 16:
            raise DatasetJSONError("JSON nesting exceeds 16 levels")
        if isinstance(value, dict):
            for key, child in value.items():
                key.encode("utf-8")
                _check_depth(child, level + 1)
        else:
            for child in value:
                _check_depth(child, level + 1)


def _decode(text: str) -> Any:
    try:
        value = json.loads(text, object_pairs_hook=_unique_keys, parse_float=Decimal, parse_constant=_reject_constant)
        _check_depth(value)
        return value
    except DatasetJSONError:
        raise
    except (ValueError, RecursionError, InvalidOperation) as exc:
        raise DatasetJSONError("Malformed UTF-8 JSON or unsupported number") from exc


def _validate_metadata(metadata: Any, *, ndjson: bool) -> None:
    if not _validator(ndjson).is_valid(metadata):
        raise DatasetJSONError("Metadata does not satisfy the CDISC Dataset-JSON v1.1 schema")
    if not VERSION.fullmatch(metadata["datasetJSONVersion"]):
        raise DatasetJSONError("Unsupported Dataset-JSON version")
    if type(metadata["records"]) is not int:
        raise DatasetJSONError("records must be a JSON integer")
    columns = metadata["columns"]
    names = [column["name"] for column in columns]
    if not names or not all(name.strip() for name in names) or len(set(names)) != len(names):
        raise DatasetJSONError("Dataset-JSON requires non-empty, unique column names")
    try:
        for field in ("datasetJSONCreationDateTime", "dbLastModifiedDateTime"):
            if field in metadata:
                datetime.fromisoformat(metadata[field])
    except ValueError as exc:
        raise DatasetJSONError("Invalid metadata timestamp") from exc


def _validate_row(row: Any, columns: list[dict[str, Any]]) -> None:
    if not isinstance(row, list) or len(row) != len(columns):
        raise DatasetJSONError("Row width does not match Dataset-JSON columns")
    for value, column in zip(row, columns):
        if value is None:
            continue
        physical = column["dataType"]
        target = column.get("targetDataType")
        if physical == "boolean":
            matches = type(value) is bool
        elif physical == "integer":
            matches = type(value) is int
        elif physical == "decimal" and isinstance(value, str):
            matches = DECIMAL_LITERAL.fullmatch(value) is not None
        elif physical in NUMERIC_TYPES:
            matches = type(value) in (int, Decimal)
        else:
            matches = isinstance(value, str)
        if not matches:
            raise DatasetJSONError("Row value does not match its declared dataType")
        if isinstance(value, Decimal) and not value.is_finite():
            raise DatasetJSONError("Non-finite JSON number")
        if physical in TEMPORAL_TYPES and target == "integer":
            # ADaM requests an integer representation on export, while its JSON
            # cell carries an ISO date/time. Keep the ISO value for ICDE analysis.
            try:
                TEMPORAL_TYPES[physical].fromisoformat(value)
            except ValueError as exc:
                raise DatasetJSONError("Invalid ISO date/time for integer targetDataType") from exc
        elif target is not None:
            if type(value) is bool or (isinstance(value, str) and not DECIMAL_LITERAL.fullmatch(value)):
                raise DatasetJSONError("Invalid numeric targetDataType value")
            try:
                number = Decimal(value)
            except InvalidOperation as exc:
                raise DatasetJSONError("Invalid numeric targetDataType value") from exc
            if not number.is_finite() or (target == "integer" and number != number.to_integral_value()):
                raise DatasetJSONError("Value does not match its declared targetDataType")


def read_dataset_json(
    path: Path,
    *,
    offset: int = 0,
    limit: int | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any], list[list[Any]]]:
    """Validate all records and retain only the requested window, or all rows when unbounded."""
    if path.stat().st_size > MAX_FILE_SIZE:
        raise DatasetJSONError("Dataset-JSON file exceeds 50 MB")
    ndjson = path.suffix.lower() == ".ndjson"
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            metadata = _decode(stream.readline() if ndjson else stream.read())
            _validate_metadata(metadata, ndjson=ndjson)
            input_rows = (_decode(line) for line in stream) if ndjson else metadata.pop("rows", [])
            rows: list[list[Any]] = []
            count = 0
            for row in input_rows:
                if should_cancel and should_cancel():
                    raise InterruptedError("Dataset-JSON preview cancelled")
                _validate_row(row, metadata["columns"])
                if count >= offset and (limit is None or len(rows) < limit):
                    rows.append(row)
                count += 1
                if count > metadata["records"]:
                    break
    except UnicodeError as exc:
        raise DatasetJSONError("Dataset-JSON requires valid UTF-8") from exc
    if count != metadata["records"]:
        raise DatasetJSONError("Actual row count does not match records")
    return metadata, rows


def column_data_type(column: dict[str, Any]) -> str:
    physical = column["dataType"]
    if physical in TEMPORAL_TYPES:
        return "date"
    kind = column.get("targetDataType", physical)
    if kind in NUMERIC_TYPES:
        return "numeric"
    return "categorical" if kind == "boolean" else "text"
