"""Deterministic closed-metadata audit chain, sharing the caller's business transaction."""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.governance_audit import GovernanceAuditEvent

EVENT_TYPES = frozenset({
    "raw_upload_locked", "codebook_updated", "cohort_adjudication_updated",
    "cohort_confirmed", "dataset_rederived", "table1_confirmed",
    "report_verified_or_exported",
})
GENESIS_HASH = "0" * 64
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
DISCLAIMER = (
    "应用层哈希链不等同于监管认证 21 CFR Part 11 电子签名或真实患者匿名化保证。"
)


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_structured(value: object) -> str:
    return digest_bytes(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _uuid(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(uuid.UUID(value))
    if normalized != value:
        raise ValueError("Audit identifiers must be canonical UUIDs")
    return normalized


def _payload(event: GovernanceAuditEvent) -> dict:
    return {
        "asset_id": event.asset_id,
        "asset_sha256": event.asset_sha256,
        "event_type": event.event_type,
        "id": event.id,
        "occurred_at": event.occurred_at,
        "prev_hash": event.prev_hash,
        "project_id": event.project_id,
        "sequence": event.sequence,
    }


def _hash(event: GovernanceAuditEvent) -> str:
    return digest_structured(_payload(event))


def valid_event_shape(event: GovernanceAuditEvent) -> bool:
    try:
        _uuid(event.id)
        _uuid(event.project_id)
        _uuid(event.asset_id)
    except (ValueError, AttributeError):
        return False
    return (
        event.event_type in EVENT_TYPES and
        isinstance(event.sequence, int) and event.sequence > 0 and
        isinstance(event.occurred_at, str) and UTC_RE.fullmatch(event.occurred_at) is not None and
        isinstance(event.prev_hash, str) and SHA256_RE.fullmatch(event.prev_hash) is not None and
        isinstance(event.event_hash, str) and SHA256_RE.fullmatch(event.event_hash) is not None and
        (event.asset_sha256 is None or
         (isinstance(event.asset_sha256, str) and SHA256_RE.fullmatch(event.asset_sha256) is not None))
    )


def append_event(db: Session, *, project_id: str | None, event_type: str,
                 asset_id: str | None = None, asset_sha256: str | None = None) -> GovernanceAuditEvent | None:
    """Append before caller commit. A preceding business write/flush owns SQLite's writer lock."""
    if project_id is None:
        return None
    # Historic test fixtures sometimes bypass the API and use non-UUID primary keys.
    # Such rows cannot enter the strict outbound UUID-only audit contract.
    try:
        _uuid(project_id)
        _uuid(asset_id)
    except (ValueError, AttributeError):
        return None
    if event_type not in EVENT_TYPES:
        raise ValueError("Unknown governance event type")
    if asset_sha256 is not None and SHA256_RE.fullmatch(asset_sha256) is None:
        raise ValueError("asset_sha256 must be a lowercase SHA-256 digest")
    # Flush pending business changes first: SQLite serializes writers before reading the head.
    db.flush()
    db.execute(text("UPDATE projects SET updated_at = updated_at WHERE id = :id"), {"id": project_id})
    head = (db.query(GovernanceAuditEvent)
            .filter(GovernanceAuditEvent.project_id == project_id)
            .order_by(GovernanceAuditEvent.sequence.desc()).first())
    event = GovernanceAuditEvent(
        id=str(uuid.uuid4()), project_id=project_id,
        sequence=1 if head is None else head.sequence + 1,
        event_type=event_type, asset_id=asset_id, asset_sha256=asset_sha256,
        occurred_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        prev_hash=GENESIS_HASH if head is None else head.event_hash,
        event_hash="",
    )
    event.event_hash = _hash(event)
    db.add(event)
    db.flush()
    return event


def verify_rows(rows: list[GovernanceAuditEvent]) -> dict:
    """Verify one ordered snapshot, so an export and its summary describe identical rows."""
    previous = GENESIS_HASH
    for index, row in enumerate(rows, 1):
        if (row.sequence != index or not valid_event_shape(row) or
                row.prev_hash != previous or row.event_hash != _hash(row)):
            return {"chain_valid": False, "checked_events": index,
                    "first_broken_event_id": row.id if _is_uuid(row.id) else None}
        previous = row.event_hash
    return {"chain_valid": True, "checked_events": len(rows),
            "first_broken_event_id": None}


def verify_chain(db: Session, project_id: str) -> dict:
    rows = (db.query(GovernanceAuditEvent)
            .filter(GovernanceAuditEvent.project_id == project_id)
            .order_by(GovernanceAuditEvent.sequence, GovernanceAuditEvent.id).all())
    return verify_rows(rows)


def event_dict(row: GovernanceAuditEvent) -> dict:
    if not valid_event_shape(row):
        raise ValueError("AUDIT_METADATA_INVALID")
    return {**_payload(row), "event_hash": row.event_hash}


def _is_uuid(value: str) -> bool:
    try:
        _uuid(value)
        return True
    except (ValueError, AttributeError):
        return False


def scan_small_cells(cells: object, k: int) -> dict:
    """Only integer count leaves are inspected; keys and count values never leave this function."""
    if not 2 <= k <= 100:
        raise ValueError("k must be from 2 to 100")
    positions: list[list[int]] = []
    examined = 0
    visited = 0

    def walk(value: object, path: list[int], depth: int) -> None:
        nonlocal examined, visited
        visited += 1
        if depth > 8 or visited > 10000:
            raise ValueError("Scan input exceeds maximum depth or cell count")
        if isinstance(value, bool):
            raise ValueError("Scan cells must contain only nonnegative integer counts")
        if isinstance(value, int):
            if value < 0:
                raise ValueError("Scan cells must contain only nonnegative integer counts")
            examined += 1
            if 0 < value < k:
                positions.append(path)
            return
        if isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, path + [index], depth + 1)
        elif isinstance(value, dict):
            for index, key in enumerate(sorted(value)):
                walk(value[key], path + [index], depth + 1)
        else:
            raise ValueError("Scan cells must contain only nonnegative integer counts")

    walk(cells, [], 0)
    return {"enabled": True, "k": k, "small_cell_warning_count": len(positions),
            "positions": positions, "examined_count_cells": examined}
