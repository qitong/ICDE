"""
Zero-Free-Text Closed-Set Lineage Manifest Export Service (`qitong/ICDE#18`, `#19` hard boundary).

Security proof by construction:
1. Strict SQL column projection: never selects `Script.code`, `ScriptRevision.code`,
   `Script.created_from_prompt`, `description`, `name`, `display_name`, `file_name`,
   `original_name`, `DatasetVariable.label`, `DatasetVariable.sample_values`,
   `DatasetVariable.missing_codes`, or tabular row data into export structures.
2. Confined disk SHA-256 hashing: `DatasetFile.file_path` is inspected solely to verify strict
   confinement inside `upload_dir` (rejecting symlinks and host paths outside `upload_dir`) and
   compute a 64-hex SHA-256 digest; paths are discarded immediately and never serialized.
3. Closed-set Pydantic validation (`ConfigDict(extra="forbid", frozen=True)`): every field in
   `LineageManifestDocument` is restricted to one of 5 closed-set scalar types:
   - Controlled identifiers (`SafeIdentifier` regex: canonical 36-char lowercase hex UUID only;
     all non-UUID keys mapped deterministically via UUIDv5)
   - Strict non-negative / positive integers
   - Strict booleans
   - Closed-set `Literal[...]` enum constants
   - UTC ISO-8601 timestamps & 64-char lowercase hex SHA-256 digests (`^[0-9a-f]{64}$`)
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Annotated, Any, Dict, List, Literal, Optional, Set, Tuple
import uuid

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, inspect as sa_inspect
from sqlalchemy.orm import Session

import app.config as app_config
from ..harness.workspace_guard import WorkspaceGuard
from ..models.dataset import Dataset, DatasetFile, DatasetType
from ..models.dataset_variable import DatasetVariable
from ..models.lineage import DatasetLineage
from ..models.project import Project
from ..models.script import Script, ScriptRevision

_ICDE_MANIFEST_NS = uuid.UUID("7f3b8d10-9c42-4e71-b865-2a91c0d4e812")

SafeIdentifier = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
    ),
]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
UtcIsoTimestamp = Annotated[
    str,
    StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"),
]
NonNegativeInt = Annotated[int, Field(ge=0, strict=True)]
PositiveInt = Annotated[int, Field(ge=1, strict=True)]
StrictBool = Annotated[bool, Field(strict=True)]

ManifestDataLayer = Literal["RAW", "DERIVED", "UNKNOWN"]
ManifestFileFormat = Literal["csv", "xlsx", "xls", "sas7bdat", "xpt", "parquet", "unknown"]
ManifestParseStatus = Literal["pending", "parsed", "error", "unknown"]
ManifestScriptLanguage = Literal["python", "r", "sas", "sql", "unknown"]
ManifestChangeKind = Literal["initial", "edit", "rollback"]
ManifestRelationshipType = Literal[
    "DERIVED_FROM",
    "VERSION_OF",
    "JOINED_FROM",
    "SUBSET_OF",
    "UNKNOWN",
]


class _StrictClosedBaseModel(BaseModel):
    """Base model forbidding extra keys and enforcing strict closed-set types."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ManifestDatasetFileItem(_StrictClosedBaseModel):
    file_id: SafeIdentifier
    file_format: ManifestFileFormat
    parse_status: ManifestParseStatus
    byte_length: NonNegativeInt
    row_count: Optional[NonNegativeInt] = None
    column_count: Optional[NonNegativeInt] = None
    file_present_on_disk: StrictBool
    file_sha256: Optional[Sha256Hex] = None
    created_at: UtcIsoTimestamp


class ManifestDatasetItem(_StrictClosedBaseModel):
    dataset_id: SafeIdentifier
    data_layer: ManifestDataLayer
    is_immutable_raw: StrictBool
    is_stale: StrictBool
    is_manual: StrictBool
    file_count: NonNegativeInt
    total_size_bytes: NonNegativeInt
    row_count: Optional[NonNegativeInt] = None
    column_count: Optional[NonNegativeInt] = None
    variable_count: NonNegativeInt
    created_at: UtcIsoTimestamp
    updated_at: UtcIsoTimestamp
    files: List[ManifestDatasetFileItem]


class ManifestScriptRevisionItem(_StrictClosedBaseModel):
    revision_id: SafeIdentifier
    revision_number: PositiveInt
    change_kind: ManifestChangeKind
    source_revision_number: Optional[PositiveInt] = None
    code_sha256: Sha256Hex
    line_count: NonNegativeInt
    byte_length: NonNegativeInt
    is_current: StrictBool
    created_at: UtcIsoTimestamp


class ManifestScriptItem(_StrictClosedBaseModel):
    script_id: SafeIdentifier
    language: ManifestScriptLanguage
    current_revision_number: PositiveInt
    total_revisions: PositiveInt
    current_code_sha256: Sha256Hex
    usage_count: NonNegativeInt
    created_at: UtcIsoTimestamp
    updated_at: UtcIsoTimestamp
    revisions: List[ManifestScriptRevisionItem]


class ManifestLineageEdgeItem(_StrictClosedBaseModel):
    lineage_id: SafeIdentifier
    source_dataset_id: SafeIdentifier
    target_dataset_id: SafeIdentifier
    relationship_type: ManifestRelationshipType
    script_id: Optional[SafeIdentifier] = None
    is_locked_to_script_revision: StrictBool
    locked_script_revision_number: Optional[PositiveInt] = None
    locked_script_code_sha256: Optional[Sha256Hex] = None
    created_at: UtcIsoTimestamp


class LineageManifestDocument(_StrictClosedBaseModel):
    schema_version: Literal["1.0"] = "1.0"
    manifest_kind: Literal["icde_zero_free_text_lineage_manifest"] = (
        "icde_zero_free_text_lineage_manifest"
    )
    source_code_included: Literal[False] = False
    tabular_data_included: Literal[False] = False
    free_text_included: Literal[False] = False
    project_id: SafeIdentifier
    exported_at: UtcIsoTimestamp
    project_created_at: UtcIsoTimestamp
    project_updated_at: UtcIsoTimestamp
    dataset_count: NonNegativeInt
    script_count: NonNegativeInt
    lineage_edge_count: NonNegativeInt
    datasets: List[ManifestDatasetItem]
    scripts: List[ManifestScriptItem]
    lineage_edges: List[ManifestLineageEdgeItem]
    manifest_content_sha256: Sha256Hex


def _to_opaque_manifest_uuid(entity_kind: str, raw_id: str) -> str:
    """
    Injectively map every DB primary key to a strict canonical 36-char lowercase hex UUID
    via disjoint `{UUIDv4}` vs `{UUIDv5}` codomain partitioning:
    - Exact 36-char canonical lowercase version-4 UUIDs (`parsed.version == 4` and
      `str(parsed) == raw_id`) pass through unchanged into `{UUIDv4}`.
    - Every non-UUIDv4 `raw_id` (including `SYN-*`, whitespace/uppercase variants, and any raw
      UUIDv5 string) is hashed verbatim into `{UUIDv5}` with length-prefixed domain separation:
      `uuid.uuid5(_ICDE_MANIFEST_NS, f"{len(entity_kind)}:{entity_kind}:{raw_id}")`.
    Because `{version == 4} ∩ {version == 5} == ∅`, passthrough IDs and hashed IDs never collide.
    """
    if len(raw_id) == 36 and raw_id == raw_id.lower():
        try:
            parsed = uuid.UUID(raw_id)
            if parsed.version == 4 and str(parsed) == raw_id:
                return raw_id
        except (ValueError, AttributeError):
            pass
    return str(
        uuid.uuid5(_ICDE_MANIFEST_NS, f"{len(entity_kind)}:{entity_kind}:{raw_id}")
    )


def _format_utc_iso(dt: Optional[datetime]) -> str:
    if dt is None:
        dt_utc = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt_utc = dt.replace(tzinfo=timezone.utc)
    else:
        dt_utc = dt.astimezone(timezone.utc)
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _normalize_data_layer(ds_type: Any) -> ManifestDataLayer:
    if isinstance(ds_type, DatasetType):
        val = ds_type.value.upper()
    else:
        val = str(ds_type or "").strip().upper()
    if val == "RAW":
        return "RAW"
    if val == "DERIVED":
        return "DERIVED"
    return "UNKNOWN"


def _normalize_file_format(raw_fmt: Optional[str]) -> ManifestFileFormat:
    val = (raw_fmt or "").strip().lower().lstrip(".")
    if val in ("csv", "xlsx", "xls", "sas7bdat", "xpt", "parquet"):
        return val  # type: ignore[return-value]
    return "unknown"


def _normalize_parse_status(raw_status: Optional[str]) -> ManifestParseStatus:
    val = (raw_status or "").strip().lower()
    if val in ("pending", "parsed", "error"):
        return val  # type: ignore[return-value]
    return "unknown"


def _normalize_language(raw_lang: Optional[str]) -> ManifestScriptLanguage:
    val = (raw_lang or "").strip().lower()
    if val in ("python", "r", "sas", "sql"):
        return val  # type: ignore[return-value]
    return "unknown"


def _normalize_change_kind(raw_kind: Optional[str]) -> ManifestChangeKind:
    val = (raw_kind or "").strip().lower()
    if val == "edit":
        return "edit"
    if val == "rollback":
        return "rollback"
    return "initial"


def _normalize_relationship_type(raw_rel: Optional[str]) -> ManifestRelationshipType:
    val = (raw_rel or "").strip().upper()
    if val in ("DERIVED_FROM", "VERSION_OF", "JOINED_FROM", "SUBSET_OF"):
        return val  # type: ignore[return-value]
    return "UNKNOWN"


def _is_valid_sha256_hex(candidate: Optional[str]) -> bool:
    if not candidate or len(candidate) != 64:
        return False
    return all(ch in "0123456789abcdef" for ch in candidate)


def _compute_confined_file_sha256(
    raw_file_path: Optional[str],
    upload_real: Optional[Path],
) -> Tuple[bool, Optional[str]]:
    """
    Safely compute SHA-256 of a dataset file strictly confined inside `upload_real` with zero
    symlink traversal. Never leaks or returns paths.
    """
    if upload_real is None:
        return False, None
    stripped = (raw_file_path or "").strip()
    if not stripped:
        return False, None
    expanded = os.path.expanduser(stripped)
    if not os.path.isabs(expanded) or ".." in Path(expanded).parts:
        return False, None

    try:
        candidate_real = Path(os.path.realpath(expanded))
    except OSError:
        return False, None

    if candidate_real == upload_real or not candidate_real.is_relative_to(upload_real):
        return False, None

    rel_parts = candidate_real.relative_to(upload_real).parts
    if not rel_parts or rel_parts[0] == ".deleting":
        return False, None

    probe = upload_real
    for idx, part in enumerate(rel_parts):
        probe = probe / part
        try:
            st = os.lstat(str(probe))
        except OSError:
            return False, None
        if stat.S_ISLNK(st.st_mode):
            return False, None
        is_leaf = idx == len(rel_parts) - 1
        if is_leaf:
            if not stat.S_ISREG(st.st_mode):
                return False, None
        else:
            if not stat.S_ISDIR(st.st_mode):
                return False, None

    try:
        return True, WorkspaceGuard.compute_sha256(probe)
    except OSError:
        return False, None


def _resolve_safe_upload_root(upload_dir: Optional[Path]) -> Optional[Path]:
    target = Path(upload_dir if upload_dir is not None else app_config.UPLOAD_DIR)
    raw_abs = os.path.abspath(os.path.expanduser(os.fspath(target)))
    try:
        st = os.lstat(raw_abs)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        return None
    return Path(os.path.realpath(raw_abs))


def compute_canonical_manifest_sha256(payload_without_self_hash: Dict[str, Any]) -> str:
    """Compute canonical UTF-8 SHA-256 over deterministic sorted-key JSON payload."""
    canonical_bytes = json.dumps(
        payload_without_self_hash,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


class LineageManifestService:
    """Builds type-verified zero-free-text `LineageManifestDocument` for a single `project_id`."""

    @staticmethod
    def build_project_lineage_manifest(
        db: Session,
        *,
        project_id: str,
        upload_dir: Optional[Path] = None,
    ) -> Optional[LineageManifestDocument]:
        """
        Build and validate the closed-set zero-free-text lineage manifest for `project_id`.
        Returns `None` if `project_id` does not exist.
        """
        project_row = (
            db.query(Project.id, Project.created_at, Project.updated_at)
            .filter(Project.id == project_id)
            .first()
        )
        if project_row is None:
            return None

        safe_project_id = _to_opaque_manifest_uuid("project", project_row.id)
        upload_real = _resolve_safe_upload_root(upload_dir)

        # 1. Project-scoped datasets (strict scalar column projection — zero names/descriptions/paths!)
        dataset_rows = (
            db.query(
                Dataset.id,
                Dataset.type,
                Dataset.is_stale,
                Dataset.is_manual,
                Dataset.file_count,
                Dataset.total_size,
                Dataset.row_count,
                Dataset.column_count,
                Dataset.parent_dataset_id,
                Dataset.source_dataset_id,
                Dataset.script_id,
                Dataset.created_at,
                Dataset.updated_at,
            )
            .filter(Dataset.project_id == project_id)
            .order_by(Dataset.created_at.asc(), Dataset.id.asc())
            .all()
        )
        raw_dataset_ids: List[str] = [row.id for row in dataset_rows]
        raw_dataset_id_set: Set[str] = set(raw_dataset_ids)
        safe_ds_id_map: Dict[str, str] = {
            ds_id: _to_opaque_manifest_uuid("dataset", ds_id) for ds_id in raw_dataset_ids
        }

        files_by_dataset: Dict[str, List[ManifestDatasetFileItem]] = defaultdict(list)
        if raw_dataset_ids:
            file_rows = (
                db.query(
                    DatasetFile.id,
                    DatasetFile.dataset_id,
                    DatasetFile.file_path,
                    DatasetFile.file_type,
                    DatasetFile.file_size,
                    DatasetFile.row_count,
                    DatasetFile.column_count,
                    DatasetFile.parse_status,
                    DatasetFile.created_at,
                )
                .filter(DatasetFile.dataset_id.in_(raw_dataset_ids))
                .order_by(DatasetFile.created_at.asc(), DatasetFile.id.asc())
                .all()
            )
            for frow in file_rows:
                present_on_disk, disk_sha = _compute_confined_file_sha256(
                    frow.file_path,
                    upload_real,
                )
                files_by_dataset[frow.dataset_id].append(
                    ManifestDatasetFileItem(
                        file_id=_to_opaque_manifest_uuid("file", frow.id),
                        file_format=_normalize_file_format(frow.file_type),
                        parse_status=_normalize_parse_status(frow.parse_status),
                        byte_length=max(0, int(frow.file_size or 0)),
                        row_count=max(0, int(frow.row_count)) if frow.row_count is not None else None,
                        column_count=(
                            max(0, int(frow.column_count))
                            if frow.column_count is not None
                            else None
                        ),
                        file_present_on_disk=bool(present_on_disk),
                        file_sha256=disk_sha,
                        created_at=_format_utc_iso(frow.created_at),
                    )
                )

        variable_counts_by_dataset: Dict[str, int] = {}
        active_conn = db.connection()
        if raw_dataset_ids and sa_inspect(active_conn).has_table(
            DatasetVariable.__tablename__
        ):
            var_count_rows = (
                db.query(
                    DatasetVariable.dataset_id,
                    func.count(DatasetVariable.id),
                )
                .filter(DatasetVariable.dataset_id.in_(raw_dataset_ids))
                .group_by(DatasetVariable.dataset_id)
                .all()
            )
            for ds_id_val, cnt_val in var_count_rows:
                variable_counts_by_dataset[ds_id_val] = max(0, int(cnt_val or 0))

        manifest_datasets: List[ManifestDatasetItem] = []
        for drow in dataset_rows:
            layer = _normalize_data_layer(drow.type)
            ds_files = files_by_dataset.get(drow.id, [])
            inferred_var_count = variable_counts_by_dataset.get(drow.id)
            if inferred_var_count is None:
                inferred_var_count = (
                    max(0, int(drow.column_count)) if drow.column_count is not None else 0
                )
            manifest_datasets.append(
                ManifestDatasetItem(
                    dataset_id=safe_ds_id_map[drow.id],
                    data_layer=layer,
                    is_immutable_raw=(layer == "RAW"),
                    is_stale=bool(drow.is_stale),
                    is_manual=bool(drow.is_manual),
                    file_count=max(len(ds_files), int(drow.file_count or 0)),
                    total_size_bytes=max(0, int(drow.total_size or 0)),
                    row_count=max(0, int(drow.row_count)) if drow.row_count is not None else None,
                    column_count=(
                        max(0, int(drow.column_count)) if drow.column_count is not None else None
                    ),
                    variable_count=max(0, int(inferred_var_count)),
                    created_at=_format_utc_iso(drow.created_at),
                    updated_at=_format_utc_iso(drow.updated_at or drow.created_at),
                    files=ds_files,
                )
            )

        # 2. Project-scoped scripts & revisions (strict projection — NEVER selects `code` or `prompt`!)
        script_rows = (
            db.query(
                Script.id,
                Script.language,
                Script.current_revision_number,
                Script.code_sha256,
                Script.usage_count,
                Script.created_at,
                Script.updated_at,
            )
            .filter(Script.project_id == project_id)
            .order_by(Script.created_at.asc(), Script.id.asc())
            .all()
        )
        raw_script_ids: List[str] = [srow.id for srow in script_rows]
        raw_script_id_set: Set[str] = set(raw_script_ids)
        safe_script_id_map: Dict[str, str] = {
            sc_id: _to_opaque_manifest_uuid("script", sc_id) for sc_id in raw_script_ids
        }

        revisions_by_script: Dict[str, List[Any]] = defaultdict(list)
        if raw_script_ids and sa_inspect(active_conn).has_table(
            ScriptRevision.__tablename__
        ):
            rev_rows = (
                db.query(
                    ScriptRevision.id,
                    ScriptRevision.script_id,
                    ScriptRevision.revision_number,
                    ScriptRevision.code_sha256,
                    ScriptRevision.line_count,
                    ScriptRevision.byte_length,
                    ScriptRevision.change_kind,
                    ScriptRevision.source_revision_number,
                    ScriptRevision.created_at,
                )
                .filter(ScriptRevision.script_id.in_(raw_script_ids))
                .order_by(
                    ScriptRevision.script_id.asc(),
                    ScriptRevision.revision_number.asc(),
                )
                .all()
            )
            for rrow in rev_rows:
                revisions_by_script[rrow.script_id].append(rrow)

        empty_sha = hashlib.sha256(b"").hexdigest()
        manifest_scripts: List[ManifestScriptItem] = []
        for srow in script_rows:
            raw_cur_rev = int(srow.current_revision_number or 1)
            cur_rev = raw_cur_rev if raw_cur_rev >= 1 else 1
            cur_sha = (srow.code_sha256 or "").strip().lower()

            raw_revs = revisions_by_script.get(srow.id, [])
            rev_items: List[ManifestScriptRevisionItem] = []
            if raw_revs:
                max_rev_in_list = max(int(r.revision_number or 1) for r in raw_revs)
                if cur_rev < 1 or not any(int(r.revision_number) == cur_rev for r in raw_revs):
                    cur_rev = max_rev_in_list
                for rrow in raw_revs:
                    r_num = max(1, int(rrow.revision_number or 1))
                    r_sha = (rrow.code_sha256 or "").strip().lower()
                    if not _is_valid_sha256_hex(r_sha):
                        r_sha = cur_sha if _is_valid_sha256_hex(cur_sha) else empty_sha
                    src_rev = (
                        int(rrow.source_revision_number)
                        if (rrow.source_revision_number is not None and int(rrow.source_revision_number) >= 1)
                        else None
                    )
                    rev_items.append(
                        ManifestScriptRevisionItem(
                            revision_id=_to_opaque_manifest_uuid("revision", rrow.id),
                            revision_number=r_num,
                            change_kind=_normalize_change_kind(rrow.change_kind),
                            source_revision_number=src_rev,
                            code_sha256=r_sha,
                            line_count=max(0, int(rrow.line_count or 0)),
                            byte_length=max(0, int(rrow.byte_length or 0)),
                            is_current=(r_num == cur_rev),
                            created_at=_format_utc_iso(rrow.created_at),
                        )
                    )
                if not _is_valid_sha256_hex(cur_sha):
                    current_match = next((ri for ri in rev_items if ri.is_current), rev_items[-1])
                    cur_sha = current_match.code_sha256
            else:
                if not _is_valid_sha256_hex(cur_sha):
                    cur_sha = empty_sha
                cur_rev = 1
                rev_items.append(
                    ManifestScriptRevisionItem(
                        revision_id=_to_opaque_manifest_uuid(
                            "revision_fallback", srow.id
                        ),
                        revision_number=1,
                        change_kind="initial",
                        source_revision_number=None,
                        code_sha256=cur_sha,
                        line_count=0,
                        byte_length=0,
                        is_current=True,
                        created_at=_format_utc_iso(srow.created_at),
                    )
                )

            manifest_scripts.append(
                ManifestScriptItem(
                    script_id=safe_script_id_map[srow.id],
                    language=_normalize_language(srow.language),
                    current_revision_number=cur_rev,
                    total_revisions=len(rev_items),
                    current_code_sha256=cur_sha,
                    usage_count=max(0, int(srow.usage_count or 0)),
                    created_at=_format_utc_iso(srow.created_at),
                    updated_at=_format_utc_iso(srow.updated_at or srow.created_at),
                    revisions=rev_items,
                )
            )

        # 3. Project-scoped lineage edges (including locked historical script revision & SHA-256)
        manifest_edges: List[ManifestLineageEdgeItem] = []
        recorded_edge_keys: Set[Tuple[str, str, str]] = set()

        if raw_dataset_ids:
            lineage_rows = (
                db.query(
                    DatasetLineage.id,
                    DatasetLineage.parent_id,
                    DatasetLineage.child_id,
                    DatasetLineage.relationship,
                    DatasetLineage.script_id,
                    DatasetLineage.script_revision_number,
                    DatasetLineage.script_code_sha256,
                    DatasetLineage.created_at,
                )
                .filter(
                    DatasetLineage.parent_id.in_(raw_dataset_ids),
                    DatasetLineage.child_id.in_(raw_dataset_ids),
                )
                .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
                .all()
            )
            for lrow in lineage_rows:
                rel_type = _normalize_relationship_type(lrow.relationship)
                is_cross_project_script = bool(
                    lrow.script_id and lrow.script_id not in raw_script_id_set
                )
                safe_sc_id = (
                    safe_script_id_map[lrow.script_id]
                    if (lrow.script_id and lrow.script_id in raw_script_id_set)
                    else None
                )
                raw_lock_rev = None if is_cross_project_script else lrow.script_revision_number
                raw_lock_sha = (
                    None
                    if is_cross_project_script
                    else (lrow.script_code_sha256 or "").strip().lower()
                )
                valid_lock_rev = (
                    int(raw_lock_rev)
                    if (raw_lock_rev is not None and int(raw_lock_rev) >= 1)
                    else None
                )
                valid_lock_sha = (
                    raw_lock_sha if _is_valid_sha256_hex(raw_lock_sha) else None
                )
                is_locked = bool(valid_lock_rev is not None and valid_lock_sha is not None)
                if not is_locked:
                    valid_lock_rev = None
                    valid_lock_sha = None

                edge_key = (lrow.parent_id, lrow.child_id, rel_type)
                recorded_edge_keys.add(edge_key)
                manifest_edges.append(
                    ManifestLineageEdgeItem(
                        lineage_id=_to_opaque_manifest_uuid("lineage", lrow.id),
                        source_dataset_id=safe_ds_id_map[lrow.parent_id],
                        target_dataset_id=safe_ds_id_map[lrow.child_id],
                        relationship_type=rel_type,
                        script_id=safe_sc_id,
                        is_locked_to_script_revision=is_locked,
                        locked_script_revision_number=valid_lock_rev,
                        locked_script_code_sha256=valid_lock_sha,
                        created_at=_format_utc_iso(lrow.created_at),
                    )
                )

        # Synthesize deterministic fallback edges for column-only links without DatasetLineage rows
        for drow in dataset_rows:
            if (
                drow.parent_dataset_id
                and drow.parent_dataset_id in raw_dataset_id_set
                and (drow.parent_dataset_id, drow.id, "VERSION_OF") not in recorded_edge_keys
            ):
                recorded_edge_keys.add((drow.parent_dataset_id, drow.id, "VERSION_OF"))
                manifest_edges.append(
                    ManifestLineageEdgeItem(
                        lineage_id=_to_opaque_manifest_uuid(
                            "lineage_fallback",
                            (
                                f"{len(project_id)}:{project_id}:"
                                f"{len(drow.parent_dataset_id)}:{drow.parent_dataset_id}:"
                                f"{len(drow.id)}:{drow.id}:VERSION_OF"
                            ),
                        ),
                        source_dataset_id=safe_ds_id_map[drow.parent_dataset_id],
                        target_dataset_id=safe_ds_id_map[drow.id],
                        relationship_type="VERSION_OF",
                        script_id=None,
                        is_locked_to_script_revision=False,
                        locked_script_revision_number=None,
                        locked_script_code_sha256=None,
                        created_at=_format_utc_iso(drow.created_at),
                    )
                )
            if (
                drow.source_dataset_id
                and drow.source_dataset_id in raw_dataset_id_set
                and (drow.source_dataset_id, drow.id, "DERIVED_FROM") not in recorded_edge_keys
            ):
                recorded_edge_keys.add((drow.source_dataset_id, drow.id, "DERIVED_FROM"))
                safe_sc_id = (
                    safe_script_id_map[drow.script_id]
                    if (drow.script_id and drow.script_id in raw_script_id_set)
                    else None
                )
                manifest_edges.append(
                    ManifestLineageEdgeItem(
                        lineage_id=_to_opaque_manifest_uuid(
                            "lineage_fallback",
                            (
                                f"{len(project_id)}:{project_id}:"
                                f"{len(drow.source_dataset_id)}:{drow.source_dataset_id}:"
                                f"{len(drow.id)}:{drow.id}:DERIVED_FROM"
                            ),
                        ),
                        source_dataset_id=safe_ds_id_map[drow.source_dataset_id],
                        target_dataset_id=safe_ds_id_map[drow.id],
                        relationship_type="DERIVED_FROM",
                        script_id=safe_sc_id,
                        is_locked_to_script_revision=False,
                        locked_script_revision_number=None,
                        locked_script_code_sha256=None,
                        created_at=_format_utc_iso(drow.created_at),
                    )
                )

        exported_at = _format_utc_iso(datetime.now(timezone.utc))
        base_payload: Dict[str, Any] = {
            "schema_version": "1.0",
            "manifest_kind": "icde_zero_free_text_lineage_manifest",
            "source_code_included": False,
            "tabular_data_included": False,
            "free_text_included": False,
            "project_id": safe_project_id,
            "exported_at": exported_at,
            "project_created_at": _format_utc_iso(project_row.created_at),
            "project_updated_at": _format_utc_iso(
                project_row.updated_at or project_row.created_at
            ),
            "dataset_count": len(manifest_datasets),
            "script_count": len(manifest_scripts),
            "lineage_edge_count": len(manifest_edges),
            "datasets": [item.model_dump(mode="json") for item in manifest_datasets],
            "scripts": [item.model_dump(mode="json") for item in manifest_scripts],
            "lineage_edges": [item.model_dump(mode="json") for item in manifest_edges],
        }
        content_sha = compute_canonical_manifest_sha256(base_payload)
        return LineageManifestDocument.model_validate(
            {
                **base_payload,
                "manifest_content_sha256": content_sha,
            }
        )
