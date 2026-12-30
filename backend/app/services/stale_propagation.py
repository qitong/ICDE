"""
Version lineage cycle guard, multi-hop DAG BFS stale propagation, and atomic one-click
`Re-derive` orchestration service (`PIS-F05` / `qitong/ICDE#5` v1).

Guarantees:
1. Cycle-Free Same-Project Version & Derivation Graph:
   - Rejects self-links and multi-hop directed cycles (`VERSION_CYCLE_DETECTED` /
     `LINEAGE_CYCLE_DETECTED`, `HTTP 422`) before mutating SQLite.
   - Synchronizes `Dataset.parent_dataset_id` / `Dataset.source_dataset_id` with `DatasetLineage`.
2. Multi-Hop DAG BFS Stale Propagation:
   - Traverses both `Dataset.source_dataset_id` and `DatasetLineage` (`DERIVED_FROM`, including
     PR #27 multi-parent lineage edges) strictly within `bound_project_id` with a `visited` set.
   - Marks all `1..K` hop downstream `DERIVED` datasets `is_stale = True` with a deterministic
     `stale_reason`, while NEVER mutating `RAW` datasets or `0o444` files.
3. Safe Subprocess One-Click `Re-derive`:
   - Re-executes the derived dataset's linked `Script` via the untouched 5-layer isolated
     `ScriptExecutor` subprocess against the latest upstream lock version (or explicit same-project
     `source_dataset_id`).
   - Stages outputs before atomic `os.replace`, cleans up superseded `DERIVED_FROM` version edges,
     clears `is_stale = False` (`stale_reason = None`), marks unrefreshed downstream `DERIVED`
     children `is_stale = True`, and verifies `RAW 0o444` & SHA-256 invariance via `WorkspaceGuard`.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..harness.workspace_guard import WorkspaceGuard
from ..models.dataset import Dataset, DatasetFile, DatasetLineage, DatasetType
from ..models.script import Script
from .codebook_service import CodebookService
from .file_parser import FileParser
from .script_executor import ScriptExecutor
from .script_revision_service import ScriptRevisionService


class StaleRederiveError(Exception):
    """Structured `HTTP 422` validation/execution error for version linking and re-derivation."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 422,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extra: Dict[str, Any] = dict(extra or {})

    def to_payload(self) -> Dict[str, Any]:
        prefixed = (
            self.message
            if self.message.startswith(f"{self.code}:")
            else f"{self.code}: {self.message}"
        )
        detail_obj: Dict[str, Any] = {
            "code": self.code,
            "message": prefixed,
            **self.extra,
        }
        return {
            "code": self.code,
            "message": prefixed,
            **self.extra,
            "detail": detail_obj,
        }

    def to_json_response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.to_payload())


def _format_dataset_version_label(ds: Dataset) -> str:
    ver = (ds.version_name or ds.crf_version or "").strip()
    return f"{ds.name} ({ver})" if ver and ver not in ds.name else ds.name


def _load_scoped_lineage_maps(
    db: Session,
    bound_project_id: str,
) -> Tuple[
    Dict[str, Dataset],
    Dict[str, List[str]],
    Dict[str, List[str]],
    Dict[str, List[str]],
    Dict[str, List[str]],
]:
    """
    Build deterministic same-project adjacency maps:
    - `datasets_by_id`: `{dataset_id: Dataset}`
    - `version_children`: `{parent_ver_id: [child_ver_id, ...]}`
    - `version_parents`: `{child_ver_id: [parent_ver_id, ...]}`
    - `derived_children`: `{source_id: [derived_child_id, ...]}`
    - `derived_parents`: `{derived_child_id: [source_id, ...]}`
    """
    scoped_datasets = (
        db.query(Dataset)
        .filter(Dataset.project_id == bound_project_id)
        .order_by(Dataset.created_at.asc(), Dataset.name.asc(), Dataset.id.asc())
        .all()
    )
    datasets_by_id: Dict[str, Dataset] = {ds.id: ds for ds in scoped_datasets}

    version_children: Dict[str, List[str]] = defaultdict(list)
    version_parents: Dict[str, List[str]] = defaultdict(list)
    derived_children: Dict[str, List[str]] = defaultdict(list)
    derived_parents: Dict[str, List[str]] = defaultdict(list)

    seen_ver: Set[Tuple[str, str]] = set()
    seen_der: Set[Tuple[str, str]] = set()

    def _add_ver(src: Optional[str], dst: Optional[str]) -> None:
        if not src or not dst or src not in datasets_by_id or dst not in datasets_by_id:
            return
        if (src, dst) not in seen_ver:
            seen_ver.add((src, dst))
            version_children[src].append(dst)
            version_parents[dst].append(src)

    def _add_der(src: Optional[str], dst: Optional[str]) -> None:
        if not src or not dst or src not in datasets_by_id or dst not in datasets_by_id:
            return
        if (src, dst) not in seen_der:
            seen_der.add((src, dst))
            derived_children[src].append(dst)
            derived_parents[dst].append(src)

    for ds in scoped_datasets:
        if ds.parent_dataset_id:
            _add_ver(ds.parent_dataset_id, ds.id)
        if ds.source_dataset_id:
            _add_der(ds.source_dataset_id, ds.id)

    if datasets_by_id:
        ds_ids = list(datasets_by_id.keys())
        lin_rows = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id.in_(ds_ids),
                DatasetLineage.child_id.in_(ds_ids),
            )
            .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
            .all()
        )
        for lin in lin_rows:
            rel_upper = (lin.relationship or "").strip().upper()
            if rel_upper == "VERSION_OF":
                _add_ver(lin.parent_id, lin.child_id)
            else:
                _add_der(lin.parent_id, lin.child_id)

    return datasets_by_id, version_children, version_parents, derived_children, derived_parents


def assert_no_lineage_cycle(
    db: Session,
    *,
    upstream_id: str,
    downstream_id: str,
    bound_project_id: str,
    relationship: str = "VERSION_OF",
) -> None:
    """
    Ensure adding directed edge `upstream_id -> downstream_id` within `bound_project_id`
    introduces neither a self-loop nor a multi-hop directed cycle.
    """
    is_version = relationship.upper() == "VERSION_OF"
    err_code = "VERSION_CYCLE_DETECTED" if is_version else "LINEAGE_CYCLE_DETECTED"

    if upstream_id == downstream_id:
        raise StaleRederiveError(
            code=err_code,
            message=(
                f"Dataset '{downstream_id}' cannot be linked as a "
                f"{'version' if is_version else 'derived child'} of itself."
            ),
            extra={
                "upstream_id": upstream_id,
                "downstream_id": downstream_id,
                "relationship": relationship,
            },
        )

    datasets_by_id, version_children, _, derived_children, _ = _load_scoped_lineage_maps(
        db, bound_project_id
    )

    visited: Set[str] = {downstream_id}
    queue: deque[str] = deque([downstream_id])

    while queue:
        curr = queue.popleft()
        neighbors = [*version_children.get(curr, ()), *derived_children.get(curr, ())]
        for nxt in neighbors:
            if nxt == upstream_id:
                up_name = datasets_by_id[upstream_id].name if upstream_id in datasets_by_id else upstream_id
                down_name = (
                    datasets_by_id[downstream_id].name
                    if downstream_id in datasets_by_id
                    else downstream_id
                )
                raise StaleRederiveError(
                    code=err_code,
                    message=(
                        f"Linking '{down_name}' as downstream of '{up_name}' would create a "
                        f"directed lineage cycle in project '{bound_project_id}'."
                    ),
                    extra={
                        "upstream_id": upstream_id,
                        "downstream_id": downstream_id,
                        "relationship": relationship,
                    },
                )
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)


def sync_dataset_relationship_lineage(
    db: Session,
    *,
    dataset_id: str,
    relationship_type: str,
    parent_id: Optional[str] = None,
    script_id: Optional[str] = None,
    script_revision_number: Optional[int] = None,
    script_code_sha256: Optional[str] = None,
) -> None:
    """
    Keep `DatasetLineage` rows in sync when setting or clearing single-parent relationship links
    via `POST /api/datasets` or `PUT /api/datasets/{id}/relationship`.
    """
    existing_incoming = (
        db.query(DatasetLineage)
        .filter(DatasetLineage.child_id == dataset_id)
        .all()
    )
    for row in existing_incoming:
        db.delete(row)
    db.flush()

    if relationship_type == "version" and parent_id:
        db.add(
            DatasetLineage(
                id=str(uuid.uuid4()),
                parent_id=parent_id,
                child_id=dataset_id,
                relationship="VERSION_OF",
                script_id=None,
                script_revision_number=None,
                script_code_sha256=None,
            )
        )
    elif relationship_type == "derived" and parent_id:
        db.add(
            DatasetLineage(
                id=str(uuid.uuid4()),
                parent_id=parent_id,
                child_id=dataset_id,
                relationship="DERIVED_FROM",
                script_id=script_id,
                script_revision_number=script_revision_number if script_id else None,
                script_code_sha256=script_code_sha256 if script_id else None,
            )
        )
    db.flush()


def _collect_new_version_subtree(
    new_version_id: str,
    version_children: Dict[str, List[str]],
) -> Set[str]:
    """Collect `new_version_id` and any `VERSION_OF` descendants of `new_version_id`."""
    excluded: Set[str] = {new_version_id}
    q: deque[str] = deque([new_version_id])
    while q:
        curr = q.popleft()
        for child_id in version_children.get(curr, ()):
            if child_id not in excluded:
                excluded.add(child_id)
                q.append(child_id)
    return excluded


def _collect_superseded_version_family_ids(
    parent_version_id: str,
    new_version_id: str,
    version_children: Dict[str, List[str]],
    version_parents: Dict[str, List[str]],
) -> Set[str]:
    """
    Collect `parent_version_id` (`V_old`) and its upstream `VERSION_OF` ancestors superseded by
    `new_version_id` (walking strictly UP `version_parents`, excluding `new_version_id` and its
    descendants, and NEVER descending into unrelated sibling version branches).
    """
    excluded = _collect_new_version_subtree(new_version_id, version_children)

    # Walk strictly UP to version roots from `parent_version_id`
    ancestors: Set[str] = set()
    up_queue: deque[str] = deque([parent_version_id])
    while up_queue:
        curr = up_queue.popleft()
        if curr in ancestors or curr in excluded:
            continue
        ancestors.add(curr)
        for p_id in version_parents.get(curr, ()):
            if p_id not in ancestors and p_id not in excluded:
                up_queue.append(p_id)

    return ancestors


def propagate_stale_on_new_version(
    db: Session,
    *,
    parent_version: Dataset,
    new_version: Dataset,
    bound_project_id: str,
) -> List[Dataset]:
    """
    Propagate `is_stale = True` via cycle-safe multi-hop DAG BFS across all downstream `DERIVED`
    datasets (both `Dataset.source_dataset_id` and `DatasetLineage` multi-parent edges) within
    `bound_project_id` when `new_version` is linked as a new version of `parent_version`.

    Never mutates `RAW` datasets or `0o444` files on disk.
    """
    db.flush()
    datasets_by_id, version_children, version_parents, derived_children, _ = (
        _load_scoped_lineage_maps(db, bound_project_id)
    )

    superseded_ids = _collect_superseded_version_family_ids(
        parent_version.id,
        new_version.id,
        version_children,
        version_parents,
    )
    if not superseded_ids:
        return []

    new_ver_label = _format_dataset_version_label(new_version)
    visited: Set[str] = set(superseded_ids) | {new_version.id}

    # Queue entries: (current_node_id, hop_count, immediate_parent_name, root_version_name)
    bfs_queue: deque[Tuple[str, int, str, str]] = deque()
    for seed_id in sorted(
        superseded_ids,
        key=lambda did: (
            0 if did == parent_version.id else 1,
            datasets_by_id[did].name if did in datasets_by_id else did,
            did,
        ),
    ):
        seed_ds = datasets_by_id.get(seed_id)
        if seed_ds is None:
            continue
        seed_label = _format_dataset_version_label(seed_ds)
        for child_id in derived_children.get(seed_id, ()):
            if child_id not in visited:
                visited.add(child_id)
                bfs_queue.append((child_id, 1, seed_label, seed_label))

    stale_marked: List[Dataset] = []
    now = datetime.utcnow()

    while bfs_queue:
        curr_id, hop, immediate_source_label, root_source_label = bfs_queue.popleft()
        curr_ds = datasets_by_id.get(curr_id)
        if curr_ds is None:
            continue

        if curr_ds.type == DatasetType.DERIVED:
            if hop == 1:
                reason = (
                    f"Upstream source '{immediate_source_label}' has a newer lock version "
                    f"'{new_ver_label}' (hop 1)."
                )
            else:
                reason = (
                    f"Upstream ancestor '{root_source_label}' has a newer lock version "
                    f"'{new_ver_label}' via '{immediate_source_label}' (hop {hop})."
                )
            curr_ds.is_stale = True
            curr_ds.stale_reason = reason
            curr_ds.updated_at = now
            stale_marked.append(curr_ds)

        curr_label = _format_dataset_version_label(curr_ds)
        for next_child_id in derived_children.get(curr_id, ()):
            if next_child_id not in visited:
                visited.add(next_child_id)
                bfs_queue.append((next_child_id, hop + 1, curr_label, root_source_label))

    db.flush()
    return stale_marked


DerivedProvenanceTuple = Tuple[str, Optional[str], Optional[int], Optional[str]]


def evaluate_and_propagate_stale_on_derived_bind(
    db: Session,
    *,
    target_dataset: Dataset,
    source_dataset: Dataset,
    bound_project_id: str,
    was_stale: bool,
    prev_stale_reason: Optional[str],
    prev_derived_parent_ids: Set[str],
    prev_derived_provenance: Optional[Set[DerivedProvenanceTuple]] = None,
    new_derived_provenance: Optional[Set[DerivedProvenanceTuple]] = None,
) -> List[Dataset]:
    """
    Evaluate and propagate `#5` staleness after a metadata-only `PUT /api/datasets/{id}/relationship`
    (`relationship_type="derived"`) bind or rebind (which does NOT recompute disk CSV/Parquet bytes):

    1. Version-family supersession: if `source_dataset` has one or more downstream `VERSION_OF`
       descendants (`_resolve_latest_version_leaves(source_dataset.id) != [source_dataset.id]`),
       `target_dataset` is immediately marked `is_stale = True` naming the newer lock version(s).
    2. Upstream staleness inheritance: if `source_dataset.is_stale` is `True`, `target_dataset`
       inherits `is_stale = True`.
    3. Full provenance tuple rebind staleness (`(parent_id, script_id, script_revision_number,
       script_code_sha256)`): if `target_dataset` was already stale (`was_stale == True`) OR already
       had prior `DERIVED_FROM` provenance differing from `new_derived_provenance` (including
       parent switch, multi-parent collapse, `script_id` switch, `None <-> script_id` toggle, or
       edited/rolled-back script revision/SHA lock change on the same source), metadata-only
       rebinding marks/preserves `is_stale = True` until `POST /api/datasets/{id}/re-derive`
       recomputes bytes on disk.
    4. Multi-hop downstream propagation: whenever `target_dataset.is_stale` is `True`, propagates
       `is_stale = True` via cycle-safe same-project BFS across all downstream `DERIVED` descendants.
    """
    db.flush()
    datasets_by_id, version_children, _, derived_children, _ = _load_scoped_lineage_maps(
        db, bound_project_id
    )

    forward_leaf_ids = _resolve_latest_version_leaves(source_dataset.id, version_children)
    newer_tip_ids = [
        lid for lid in forward_leaf_ids if lid != source_dataset.id and lid in datasets_by_id
    ]
    source_is_superseded = len(newer_tip_ids) > 0
    source_itself_stale = bool(source_dataset.is_stale)
    repointed_existing_derived = (
        bool(prev_derived_parent_ids) and prev_derived_parent_ids != {source_dataset.id}
    )
    provenance_mutated = (
        prev_derived_provenance is not None
        and new_derived_provenance is not None
        and bool(prev_derived_provenance)
        and prev_derived_provenance != new_derived_provenance
    )
    transform_provenance_mutated = provenance_mutated and not repointed_existing_derived

    target_is_stale = (
        source_is_superseded
        or source_itself_stale
        or repointed_existing_derived
        or provenance_mutated
        or bool(was_stale)
    )
    if not target_is_stale:
        target_dataset.is_stale = False
        target_dataset.stale_reason = None
        db.flush()
        return []

    source_label = _format_dataset_version_label(source_dataset)
    newer_ver_summary = ""
    if source_is_superseded:
        newer_tips = [datasets_by_id[lid] for lid in newer_tip_ids]
        if len(newer_tips) == 1:
            newer_ver_summary = _format_dataset_version_label(newer_tips[0])
            target_reason = (
                f"Upstream source '{source_label}' has a newer lock version "
                f"'{newer_ver_summary}' (hop 1)."
            )
        else:
            newer_ver_summary = ", ".join(
                _format_dataset_version_label(tip) for tip in newer_tips
            )
            target_reason = (
                f"Upstream source '{source_label}' has newer branched lock versions "
                f"({newer_ver_summary}) (hop 1)."
            )
    elif source_itself_stale:
        target_reason = (
            f"Upstream dataset '{source_label}' is stale "
            f"({source_dataset.stale_reason or 'upstream updated'}) (hop 1); "
            f"re-derive upstream first."
        )
    elif repointed_existing_derived:
        target_reason = (
            f"Upstream lineage rebound to '{source_label}' without recomputing derived data; "
            f"run Re-derive to refresh."
        )
    elif transform_provenance_mutated:
        target_reason = (
            f"Transform script provenance changed on '{target_dataset.name}' without recomputing "
            f"derived data; run Re-derive to refresh."
        )
    else:
        target_reason = (
            prev_stale_reason
            or f"Upstream lineage updated on '{source_label}' without recomputing derived data; "
            f"run Re-derive to refresh."
        )

    now = datetime.utcnow()
    target_dataset.is_stale = True
    target_dataset.stale_reason = target_reason
    target_dataset.updated_at = now
    stale_marked: List[Dataset] = [target_dataset]

    target_label = _format_dataset_version_label(target_dataset)
    visited: Set[str] = {source_dataset.id, target_dataset.id}
    bfs_queue: deque[Tuple[str, int, str]] = deque()

    for child_id in derived_children.get(target_dataset.id, ()):
        if child_id not in visited:
            visited.add(child_id)
            bfs_queue.append((child_id, 1, target_label))

    while bfs_queue:
        curr_id, hop_from_target, immediate_parent_label = bfs_queue.popleft()
        curr_ds = datasets_by_id.get(curr_id)
        if curr_ds is None:
            continue

        if curr_ds.type == DatasetType.DERIVED:
            if source_is_superseded:
                total_hop = hop_from_target + 1
                if len(newer_tip_ids) == 1:
                    desc_reason = (
                        f"Upstream ancestor '{source_label}' has a newer lock version "
                        f"'{newer_ver_summary}' via '{immediate_parent_label}' (hop {total_hop})."
                    )
                else:
                    desc_reason = (
                        f"Upstream ancestor '{source_label}' has newer branched lock versions "
                        f"({newer_ver_summary}) via '{immediate_parent_label}' (hop {total_hop})."
                    )
            elif hop_from_target == 1:
                desc_reason = (
                    f"Upstream dataset '{target_label}' is stale ({target_reason}) "
                    f"(hop 1); re-derive upstream first."
                )
            else:
                desc_reason = (
                    f"Upstream ancestor '{target_label}' is stale via "
                    f"'{immediate_parent_label}' (hop {hop_from_target}); "
                    f"re-derive upstream first."
                )
            curr_ds.is_stale = True
            curr_ds.stale_reason = desc_reason
            curr_ds.updated_at = now
            stale_marked.append(curr_ds)

        curr_label = _format_dataset_version_label(curr_ds)
        for next_child_id in derived_children.get(curr_id, ()):
            if next_child_id not in visited:
                visited.add(next_child_id)
                bfs_queue.append((next_child_id, hop_from_target + 1, curr_label))

    db.flush()
    return stale_marked


def propagate_stale_downstream_of_dataset(
    db: Session,
    *,
    refreshed_dataset: Dataset,
    bound_project_id: str,
    upstream_version_label: Optional[str] = None,
) -> List[Dataset]:
    """
    Mark downstream `DERIVED` descendants (`hop >= 1`) of `refreshed_dataset` as `is_stale = True`
    when `refreshed_dataset` itself is recomputed or has newly uploaded files, leaving
    `refreshed_dataset` itself untouched (`is_stale = False`).
    """
    db.flush()
    datasets_by_id, _, _, derived_children, _ = _load_scoped_lineage_maps(db, bound_project_id)

    refreshed_label = _format_dataset_version_label(refreshed_dataset)
    visited: Set[str] = {refreshed_dataset.id}
    bfs_queue: deque[Tuple[str, int, str]] = deque()

    for child_id in derived_children.get(refreshed_dataset.id, ()):
        if child_id not in visited:
            visited.add(child_id)
            bfs_queue.append((child_id, 1, refreshed_label))

    stale_marked: List[Dataset] = []
    now = datetime.utcnow()

    while bfs_queue:
        curr_id, hop, immediate_parent_label = bfs_queue.popleft()
        curr_ds = datasets_by_id.get(curr_id)
        if curr_ds is None:
            continue

        if curr_ds.type == DatasetType.DERIVED:
            via_clause = (
                f" from '{upstream_version_label}'" if upstream_version_label else ""
            )
            if hop == 1:
                reason = (
                    f"Upstream dataset '{refreshed_label}' was refreshed{via_clause} "
                    f"(hop 1); re-derive to synchronize."
                )
            else:
                reason = (
                    f"Upstream dataset '{refreshed_label}' was refreshed{via_clause} "
                    f"via '{immediate_parent_label}' (hop {hop}); re-derive to synchronize."
                )
            curr_ds.is_stale = True
            curr_ds.stale_reason = reason
            curr_ds.updated_at = now
            stale_marked.append(curr_ds)

        curr_label = _format_dataset_version_label(curr_ds)
        for next_child_id in derived_children.get(curr_id, ()):
            if next_child_id not in visited:
                visited.add(next_child_id)
                bfs_queue.append((next_child_id, hop + 1, curr_label))

    db.flush()
    return stale_marked


def _find_version_family_roots(
    dataset_id: str,
    version_parents: Dict[str, List[str]],
) -> Set[str]:
    """Find root version ancestor IDs for `dataset_id` within the `VERSION_OF` subgraph."""
    roots: Set[str] = set()
    visited: Set[str] = set()
    q: deque[str] = deque([dataset_id])
    while q:
        curr = q.popleft()
        if curr in visited:
            continue
        visited.add(curr)
        parents = [p for p in version_parents.get(curr, ()) if p not in visited]
        if not parents:
            roots.add(curr)
        else:
            q.extend(parents)
    return roots or {dataset_id}


def _resolve_latest_version_leaves(
    start_dataset_id: str,
    version_children: Dict[str, List[str]],
) -> List[str]:
    """
    Traverse forward along `VERSION_OF` edges from `start_dataset_id` to true branch-tip leaf
    version IDs (out-degree 0 in `version_children`).
    """
    leaves: List[str] = []
    visited: Set[str] = set()
    q: deque[str] = deque([start_dataset_id])
    while q:
        curr = q.popleft()
        if curr in visited:
            continue
        visited.add(curr)
        raw_children = version_children.get(curr, ())
        if not raw_children:
            if curr not in leaves:
                leaves.append(curr)
        else:
            for child_id in raw_children:
                if child_id not in visited:
                    q.append(child_id)
    return leaves or [start_dataset_id]


def _collect_connected_version_family_ids(
    start_dataset_id: str,
    version_parents: Dict[str, List[str]],
    version_children: Dict[str, List[str]],
) -> Set[str]:
    """
    Collect all dataset IDs connected to `start_dataset_id` via `VERSION_OF` edges in either
    direction within the same project (including `start_dataset_id` itself).
    """
    family: Set[str] = {start_dataset_id}
    q: deque[str] = deque([start_dataset_id])
    while q:
        curr = q.popleft()
        for neighbor_id in (*version_parents.get(curr, ()), *version_children.get(curr, ())):
            if neighbor_id not in family:
                family.add(neighbor_id)
                q.append(neighbor_id)
    return family


def re_derive_dataset(
    db: Session,
    *,
    target_dataset: Dataset,
    bound_project_id: str,
    upload_dir: Path,
    explicit_source_dataset_id: Optional[str] = None,
    cascade_upstream: bool = False,
    _visiting_chain: Optional[Set[str]] = None,
) -> Dataset:
    """
    Re-execute `target_dataset`'s recorded transformation script against the latest upstream
    version (or `explicit_source_dataset_id` within the current upstream's `VERSION_OF` chain)
    via the untouched `ScriptExecutor` subprocess, atomically swapping file pointers across
    storage and `db.commit()`, updating lineage, clearing `is_stale = False`, propagating
    `is_stale = True` to unrefreshed downstream `DERIVED` children, and verifying `RAW 0o444`
    & SHA-256 invariance.
    """
    active_chain: Set[str] = set(_visiting_chain or set())
    if target_dataset.id in active_chain:
        raise StaleRederiveError(
            code="LINEAGE_CYCLE_DETECTED",
            message=f"Cycle detected while re-deriving dataset '{target_dataset.name}'.",
            extra={"dataset_id": target_dataset.id},
        )
    active_chain.add(target_dataset.id)

    if target_dataset.type != DatasetType.DERIVED:
        raise StaleRederiveError(
            code="REDERIVE_NON_DERIVED_DATASET",
            message=(
                f"Dataset '{target_dataset.name}' is of type '{target_dataset.type.value}'; "
                f"only DERIVED datasets can be re-derived (RAW datasets are immutable)."
            ),
            extra={"dataset_id": target_dataset.id},
        )

    datasets_by_id, version_children, version_parents, _, derived_parents = (
        _load_scoped_lineage_maps(db, bound_project_id)
    )

    resolved_script_id = target_dataset.script_id
    if not resolved_script_id:
        lin_with_script = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == target_dataset.id,
                DatasetLineage.relationship == "DERIVED_FROM",
                DatasetLineage.script_id.isnot(None),
            )
            .order_by(DatasetLineage.created_at.desc(), DatasetLineage.id.desc())
            .first()
        )
        if lin_with_script:
            resolved_script_id = lin_with_script.script_id

    if not resolved_script_id:
        raise StaleRederiveError(
            code="REDERIVE_SCRIPT_REQUIRED",
            message=(
                f"Derived dataset '{target_dataset.name}' has no linked executable transformation "
                f"script (e.g. manually uploaded or script was deleted)."
            ),
            extra={
                "dataset_id": target_dataset.id,
                "is_manual": bool(target_dataset.is_manual),
            },
        )

    script = db.query(Script).filter(Script.id == resolved_script_id).first()
    if not script or script.project_id != bound_project_id:
        raise StaleRederiveError(
            code="REDERIVE_SCRIPT_REQUIRED",
            message=(
                f"Linked transformation script '{resolved_script_id}' was not found in project "
                f"'{bound_project_id}'."
            ),
            extra={"dataset_id": target_dataset.id, "script_id": resolved_script_id},
        )

    current_parent_ids = list(derived_parents.get(target_dataset.id, ()))
    if not current_parent_ids:
        raise StaleRederiveError(
            code="REDERIVE_SOURCE_MISSING",
            message=(
                f"Derived dataset '{target_dataset.name}' has no upstream source dataset in "
                f"project '{bound_project_id}'."
            ),
            extra={"dataset_id": target_dataset.id},
        )

    distinct_families = {
        tuple(sorted(_find_version_family_roots(pid, version_parents)))
        for pid in current_parent_ids
    }
    if len(distinct_families) > 1:
        upstream_names = [
            datasets_by_id[pid].name for pid in current_parent_ids if pid in datasets_by_id
        ]
        raise StaleRederiveError(
            code="MULTI_INPUT_REDERIVE_UNSUPPORTED",
            message=(
                f"Derived dataset '{target_dataset.name}' depends on multiple independent "
                f"upstream tables ({', '.join(upstream_names)}); single-input ScriptExecutor "
                f"v1 re-derive supports single-parent derived datasets only."
            ),
            extra={
                "dataset_id": target_dataset.id,
                "upstream_source_ids": current_parent_ids,
                "upstream_source_names": upstream_names,
            },
        )

    primary_current_source_id = (
        target_dataset.source_dataset_id
        if (target_dataset.source_dataset_id and target_dataset.source_dataset_id in datasets_by_id)
        else current_parent_ids[0]
    )
    allowed_version_family_ids = _collect_connected_version_family_ids(
        primary_current_source_id,
        version_parents,
        version_children,
    )

    norm_explicit_src = (explicit_source_dataset_id or "").strip() or None

    if norm_explicit_src is not None:
        explicit_src = db.query(Dataset).filter(Dataset.id == norm_explicit_src).first()
        if not explicit_src:
            raise StaleRederiveError(
                code="DATASET_NOT_FOUND",
                message="Specified source dataset not found.",
                status_code=404,
                extra={"source_dataset_id": norm_explicit_src},
            )
        if explicit_src.project_id != bound_project_id:
            raise StaleRederiveError(
                code="CROSS_PROJECT_REDERIVE_FORBIDDEN",
                message=(
                    "CROSS_PROJECT_REDERIVE_FORBIDDEN: Source dataset must belong to the exact "
                    "same project_id."
                ),
            )
        assert_no_lineage_cycle(
            db,
            upstream_id=explicit_src.id,
            downstream_id=target_dataset.id,
            bound_project_id=bound_project_id,
            relationship="DERIVED_FROM",
        )
        if explicit_src.id not in allowed_version_family_ids:
            current_src_name = (
                datasets_by_id[primary_current_source_id].name
                if primary_current_source_id in datasets_by_id
                else primary_current_source_id
            )
            raise StaleRederiveError(
                code="UNRELATED_REDERIVE_SOURCE_DATASET",
                message=(
                    f"Explicit source dataset '{explicit_src.name}' does not belong to the "
                    f"version chain of current upstream source '{current_src_name}'. Re-derive "
                    f"can only rebind within the upstream dataset's VERSION_OF family."
                ),
                extra={
                    "dataset_id": target_dataset.id,
                    "requested_source_dataset_id": explicit_src.id,
                    "current_source_dataset_id": primary_current_source_id,
                    "allowed_version_family_ids": sorted(allowed_version_family_ids),
                },
            )
        target_source = explicit_src
    else:
        leaf_ids = _resolve_latest_version_leaves(primary_current_source_id, version_children)
        if len(leaf_ids) > 1:
            candidate_names = [
                datasets_by_id[lid].name for lid in leaf_ids if lid in datasets_by_id
            ]
            raise StaleRederiveError(
                code="AMBIGUOUS_UPSTREAM_VERSION",
                message=(
                    f"Upstream dataset has multiple branched latest versions "
                    f"({', '.join(candidate_names)}); specify an explicit 'source_dataset_id' "
                    f"to re-derive."
                ),
                extra={
                    "dataset_id": target_dataset.id,
                    "candidate_version_ids": leaf_ids,
                    "candidate_version_names": candidate_names,
                },
            )

        target_source = datasets_by_id[leaf_ids[0]]

    # Handle multi-hop ordering when immediate upstream parent is itself a stale DERIVED dataset
    if target_source.type == DatasetType.DERIVED and target_source.is_stale:
        if not cascade_upstream:
            raise StaleRederiveError(
                code="UPSTREAM_DATASET_STALE",
                message=(
                    f"Immediate upstream dataset '{target_source.name}' is still stale "
                    f"({target_source.stale_reason or 'upstream updated'}). Re-derive "
                    f"'{target_source.name}' first, or pass 'cascade_upstream=true'."
                ),
                extra={
                    "dataset_id": target_dataset.id,
                    "upstream_dataset_id": target_source.id,
                    "upstream_dataset_name": target_source.name,
                    "upstream_stale_reason": target_source.stale_reason,
                },
            )
        target_source = re_derive_dataset(
            db,
            target_dataset=target_source,
            bound_project_id=bound_project_id,
            upload_dir=upload_dir,
            explicit_source_dataset_id=None,
            cascade_upstream=True,
            _visiting_chain=active_chain,
        )

    try:
        source_file, _ = CodebookService.resolve_target_file(db, target_source)
    except HTTPException as exc:
        raise StaleRederiveError(
            code="TABULAR_FILE_NOT_FOUND",
            message=str(exc.detail),
            status_code=exc.status_code,
        ) from exc

    source_file_path = Path(source_file.file_path)
    if not source_file_path.is_file():
        raise StaleRederiveError(
            code="TABULAR_FILE_NOT_FOUND",
            message="Upstream source dataset file not found on disk.",
            status_code=404,
        )

    guard = WorkspaceGuard(db, workspace_root=upload_dir)
    project_raw_ids = [
        ds.id for ds in guard.list_raw_datasets(project_id=bound_project_id)
    ]
    raw_snapshot = (
        guard.snapshot_raw_files(dataset_ids=project_raw_ids) if project_raw_ids else None
    )

    executor = ScriptExecutor()
    exec_result = executor.execute(script.code, source_file_path)

    if raw_snapshot is not None:
        guard.verify_raw_files_unchanged(raw_snapshot)

    if not exec_result.success or exec_result.output_df is None:
        raise StaleRederiveError(
            code="REDERIVE_EXECUTION_FAILED",
            message=f"Transformation script execution failed during re-derive: {exec_result.error}",
            extra={
                "dataset_id": target_dataset.id,
                "script_id": script.id,
                "source_dataset_id": target_source.id,
            },
        )

    target_dir = (
        Path(target_dataset.folder_path)
        if target_dataset.folder_path
        else (Path(upload_dir) / target_dataset.id)
    )
    # Guard against touching any RAW dataset path
    guard.assert_writable(target_dir)
    if target_dir.exists():
        WorkspaceGuard.unlock_for_deletion(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    # Snapshot superseded live files BEFORE writing new unique revision files (never overwrite live files pre-commit)
    superseded_files: Set[Path] = set()
    for ds_f in target_dataset.files:
        if ds_f.file_path:
            p = Path(ds_f.file_path)
            if p.is_file():
                superseded_files.add(p.resolve())
    for child_p in target_dir.iterdir():
        if child_p.is_file() and child_p.suffix.lower() in {".csv", ".parquet"}:
            superseded_files.add(child_p.resolve())

    rev_token = uuid.uuid4().hex[:12]
    new_csv_filename = f"{target_dataset.id}_r{rev_token}.csv"
    new_parquet_filename = f"{target_dataset.id}_r{rev_token}.parquet"
    new_csv_path = target_dir / new_csv_filename
    new_parquet_path = target_dir / new_parquet_filename

    guard.assert_writable(new_csv_path)
    guard.assert_writable(new_parquet_path)

    created_new_paths: List[Path] = []
    try:
        with tempfile.TemporaryDirectory(prefix="icde_rederive_stage_") as stage_dir_str:
            stage_dir = Path(stage_dir_str)
            staged_csv = stage_dir / new_csv_filename
            staged_parquet = stage_dir / new_parquet_filename

            exec_result.output_df.to_parquet(staged_parquet, index=False)
            exec_result.output_df.to_csv(staged_csv, index=False)

            row_count, column_count, _, column_info_json = FileParser.parse_file(staged_csv)
            csv_size = staged_csv.stat().st_size

            tmp_parquet = target_dir / f".{new_parquet_filename}.tmp"
            tmp_csv = target_dir / f".{new_csv_filename}.tmp"
            created_new_paths.extend([tmp_parquet, tmp_csv, new_parquet_path, new_csv_path])

            shutil.copy2(staged_parquet, tmp_parquet)
            shutil.copy2(staged_csv, tmp_csv)
            os.replace(tmp_parquet, new_parquet_path)
            os.replace(tmp_csv, new_csv_path)

        existing_primary_file: Optional[DatasetFile] = (
            target_dataset.files[0] if target_dataset.files else None
        )

        now = datetime.utcnow()
        target_dataset.source_dataset_id = target_source.id
        target_dataset.script_id = script.id
        target_dataset.patient_id_column = (
            target_dataset.patient_id_column or target_source.patient_id_column or "SUBJID"
        )
        target_dataset.study_name = target_source.study_name or target_dataset.study_name
        target_dataset.version_name = (
            target_source.version_name or target_source.crf_version or target_dataset.version_name
        )
        target_dataset.description = (
            f"Derived from {target_source.name} via script {script.display_name or script.name}"
        )
        target_dataset.row_count = row_count
        target_dataset.column_count = column_count
        target_dataset.folder_path = str(target_dir)
        target_dataset.file_count = 1
        target_dataset.total_size = csv_size
        target_dataset.is_stale = False
        target_dataset.stale_reason = None
        target_dataset.is_manual = False
        target_dataset.updated_at = now

        if existing_primary_file is not None:
            existing_primary_file.file_name = new_csv_filename
            existing_primary_file.original_name = (
                existing_primary_file.original_name or f"{target_dataset.name}.csv"
            )
            existing_primary_file.file_path = str(new_csv_path)
            existing_primary_file.file_type = "csv"
            existing_primary_file.file_size = csv_size
            existing_primary_file.row_count = row_count
            existing_primary_file.column_count = column_count
            existing_primary_file.column_info = column_info_json
            existing_primary_file.parse_status = "parsed"
            existing_primary_file.parse_error = None
            for extra_file in list(target_dataset.files[1:]):
                db.delete(extra_file)
        else:
            db.add(
                DatasetFile(
                    id=str(uuid.uuid4()),
                    dataset_id=target_dataset.id,
                    file_name=new_csv_filename,
                    original_name=f"{target_dataset.name}.csv",
                    file_path=str(new_csv_path),
                    file_type="csv",
                    file_size=csv_size,
                    row_count=row_count,
                    column_count=column_count,
                    column_info=column_info_json,
                    parse_status="parsed",
                )
            )

        latest_rev = ScriptRevisionService.ensure_initial_revision(db, script)
        executed_rev_num = script.current_revision_number or latest_rev.revision_number

        # Replace superseded DERIVED_FROM lineage edges cleanly so old version ghost edges never linger
        prior_derived_edges = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.child_id == target_dataset.id,
                DatasetLineage.relationship == "DERIVED_FROM",
            )
            .all()
        )
        kept_target_edge: Optional[DatasetLineage] = None
        for edge in prior_derived_edges:
            if edge.parent_id == target_source.id and kept_target_edge is None:
                edge.script_id = script.id
                edge.script_revision_number = executed_rev_num
                edge.script_code_sha256 = script.code_sha256 or latest_rev.code_sha256
                kept_target_edge = edge
            else:
                db.delete(edge)

        if kept_target_edge is None:
            db.add(
                DatasetLineage(
                    id=str(uuid.uuid4()),
                    parent_id=target_source.id,
                    child_id=target_dataset.id,
                    relationship="DERIVED_FROM",
                    script_id=script.id,
                    script_revision_number=executed_rev_num,
                    script_code_sha256=script.code_sha256 or latest_rev.code_sha256,
                )
            )

        db.flush()
        locked_edges = ScriptRevisionService.lock_dataset_lineage_to_script(
            db,
            child_dataset_id=target_dataset.id,
            script=script,
            commit=False,
        )
        if locked_edges != 1:
            raise RuntimeError(f"Expected one re-derived lineage lock, got {locked_edges}")

        script.usage_count = (script.usage_count or 0) + 1
        script.last_used_at = now

        # Any downstream DERIVED children of `target_dataset` must now be marked stale until refreshed
        propagate_stale_downstream_of_dataset(
            db,
            refreshed_dataset=target_dataset,
            bound_project_id=bound_project_id,
            upstream_version_label=_format_dataset_version_label(target_source),
        )

        if raw_snapshot is not None:
            guard.verify_raw_files_unchanged(raw_snapshot)

        from app.services.governance_audit_service import append_event, digest_structured
        audit_code_sha = script.code_sha256 or ScriptRevisionService.ensure_initial_revision(
            db, script
        ).code_sha256
        append_event(db, project_id=bound_project_id, event_type="dataset_rederived",
                     asset_id=target_dataset.id, asset_sha256=digest_structured({
                         "dataset_id": target_dataset.id, "source_id": target_source.id,
                         "script_sha256": audit_code_sha,
                     }))
        db.commit()
    except Exception as exc:
        db.rollback()
        for created_p in created_new_paths:
            try:
                created_p.unlink(missing_ok=True)
            except OSError:
                pass
        if isinstance(exc, StaleRederiveError):
            raise
        raise StaleRederiveError(
            code="REDERIVE_COMMIT_FAILED",
            message=f"Failed to commit re-derived dataset atomically: {exc}",
            status_code=500,
            extra={"dataset_id": target_dataset.id},
        ) from exc

    # ONLY AFTER `db.commit()` succeeds: best-effort cleanup of superseded old CSV/Parquet files
    resolved_new_csv = new_csv_path.resolve()
    resolved_new_parquet = new_parquet_path.resolve()
    for old_p in superseded_files:
        if old_p != resolved_new_csv and old_p != resolved_new_parquet:
            try:
                old_p.unlink(missing_ok=True)
            except OSError:
                pass

    db.refresh(target_dataset)
    return target_dataset
