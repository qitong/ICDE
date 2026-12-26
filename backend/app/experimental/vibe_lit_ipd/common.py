"""Small canonical JSON and diagnostic layer shared by the isolated PoC."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone

from . import WATERMARKS


def _jcs_number(value: int | float) -> str:
    if isinstance(value, int):
        return str(value)
    if not math.isfinite(value):
        raise ValueError("JCS rejects NaN and Infinity")
    if value == 0:
        return "0"
    # ECMAScript/JCS uses the shortest round-trippable binary64 representation.
    spelling = repr(value).lower()
    sign = "-" if spelling.startswith("-") else ""
    if sign:
        spelling = spelling[1:]
    mantissa, _, exponent_text = spelling.partition("e")
    exponent = int(exponent_text) if exponent_text else 0
    before, _, after = mantissa.partition(".")
    digits = (before + after).rstrip("0")
    decimal_position = len(before) + exponent
    if -6 < decimal_position <= 21:
        if decimal_position <= 0:
            rendered = "0." + "0" * -decimal_position + digits
        elif decimal_position >= len(digits):
            rendered = digits + "0" * (decimal_position - len(digits))
        else:
            rendered = digits[:decimal_position] + "." + digits[decimal_position:]
        return sign + rendered
    digits = digits.rstrip("0")
    scientific_exponent = decimal_position - 1
    coefficient = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
    return sign + coefficient + "e" + ("+" if scientific_exponent >= 0 else "") + str(scientific_exponent)


def canonical_json(value: object) -> bytes:
    """RFC 8785 style JCS for the JSON-compatible, finite binary64 PoC domain."""
    def encode(item: object) -> str:
        if item is None:
            return "null"
        if item is True:
            return "true"
        if item is False:
            return "false"
        if isinstance(item, (int, float)):
            return _jcs_number(item)
        if isinstance(item, str):
            if any(0xD800 <= ord(char) <= 0xDFFF for char in item):
                raise ValueError("JCS rejects unpaired surrogate code points")
            return json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        if isinstance(item, list):
            return "[" + ",".join(encode(element) for element in item) + "]"
        if isinstance(item, dict):
            if any(not isinstance(key, str) for key in item):
                raise ValueError("JCS object keys must be strings")
            keys = sorted(item, key=lambda key: key.encode("utf-16-be"))
            return "{" + ",".join(encode(key) + ":" + encode(item[key]) for key in keys) + "}"
        raise TypeError(f"Not JSON compatible: {type(item).__name__}")

    return encode(value).encode("utf-8")


def json_file_bytes(value: object) -> bytes:
    return canonical_json(value) + b"\n"


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_hash(value: dict, seal_key: str) -> str:
    return sha256_bytes(canonical_json({key: item for key, item in value.items() if key != seal_key}))


class GateError(Exception):
    def __init__(
        self,
        code: str,
        module: str,
        rule: str,
        field_path: str,
        expected: object,
        actual: object,
        action: str,
        *,
        tolerance: object = None,
        affected_refs: list[str] | None = None,
        message: str | None = None,
    ) -> None:
        self.diagnostic = {
            "error_code": code,
            "severity": "HALT",
            "module": module,
            "rule_id": rule,
            "field_path": field_path,
            "detail": f"expected={expected!r}; actual={actual!r}; tolerance={tolerance!r}",
            "message": message or f"Gate {rule} failed at {field_path}",
            "affected_refs": affected_refs or [],
            "evidence": {"field_path": field_path, "expected": expected, "actual": actual, "tolerance": tolerance},
            "recommended_human_action": action,
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        super().__init__(self.diagnostic["detail"])


def output_envelope(**values: object) -> dict:
    return {"SYNTHETIC_FIXTURE": True, "watermarks": WATERMARKS, **values}
