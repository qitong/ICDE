"""
Read-only project-scoped multi-hop lineage graph builder (`qitong/ICDE#22` minimal sub-scope).

Guarantees:
- Strictly confines all nodes, edges, and script metadata to a single non-null `project_id`.
- Never fabricates transitive shortcut edges: every edge represents a direct hop-by-hop
  `version_of` or `derived_from` relationship from `Dataset` columns or `DatasetLineage`.
- Deduplicates edges across `Dataset.parent_dataset_id` / `Dataset.source_dataset_id` and
  `DatasetLineage` rows so dual-recorded links emit each directed edge at most once.
- Terminates deterministically in `O(V + E)` even if legacy/injected cycles (self-loops or
  multi-hop cycles) exist in SQLite.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.models.dataset import Dataset, DatasetLineage
from app.models.script import Script

_KNOWN_SCRIPT_SUFFIXES = (".py", ".r", ".sas", ".sql")
_LANGUAGE_TO_EXT = {
    "python": ".py",
    "r": ".R",
    "sas": ".sas",
    "sql": ".sql",
}


def format_script_display_filename(script: Script) -> str:
    """Return script filename with canonical extension (e.g. `syn_build_fas.py`)."""
    raw_name = (script.name or "").strip()
    if not raw_name:
        return "script.py"
    lower_name = raw_name.lower()
    if any(lower_name.endswith(ext) for ext in _KNOWN_SCRIPT_SUFFIXES):
        return raw_name
    ext = _LANGUAGE_TO_EXT.get((script.language or "python").strip().lower(), ".py")
    return f"{raw_name}{ext}"


def _collect_scoped_project_assets(
    db: Session,
    bound_project_id: str,
) -> Tuple[
    Dict[str, Dataset],
    Dict[str, Script],
    List[Dict[str, Any]],
]:
    """
    Collect all datasets, scripts, and deduplicated hop-by-hop directed edges strictly
    belonging to `bound_project_id`.
    """
    scoped_datasets = (
        db.query(Dataset)
        .filter(Dataset.project_id == bound_project_id)
        .order_by(Dataset.created_at.asc(), Dataset.name.asc(), Dataset.id.asc())
        .all()
    )
    datasets_by_id: Dict[str, Dataset] = {ds.id: ds for ds in scoped_datasets}

    scoped_scripts = (
        db.query(Script)
        .filter(Script.project_id == bound_project_id)
        .all()
    )
    scripts_by_id: Dict[str, Script] = {sc.id: sc for sc in scoped_scripts}

    # Key: (source_id, target_id, relationship) -> Optional[script_id]
    edge_map: Dict[Tuple[str, str, str], Optional[str]] = {}
    edge_lock_map: Dict[Tuple[str, str, str], Tuple[Optional[int], Optional[str]]] = {}
    edge_order: List[Tuple[str, str, str]] = []

    def _upsert_edge(
        source_id: Optional[str],
        target_id: Optional[str],
        relationship: str,
        raw_script_id: Optional[str],
        locked_rev_num: Optional[int] = None,
        locked_code_sha: Optional[str] = None,
    ) -> None:
        if not source_id or not target_id:
            return
        if source_id not in datasets_by_id or target_id not in datasets_by_id:
            return
        is_cross_project_script = bool(raw_script_id and raw_script_id not in scripts_by_id)
        safe_script_id = (
            raw_script_id
            if (raw_script_id and raw_script_id in scripts_by_id)
            else None
        )
        safe_rev_num = None if is_cross_project_script else locked_rev_num
        safe_code_sha = None if is_cross_project_script else locked_code_sha
        key = (source_id, target_id, relationship)
        if key not in edge_map:
            edge_map[key] = safe_script_id
            edge_lock_map[key] = (safe_rev_num, safe_code_sha)
            edge_order.append(key)
        else:
            if edge_map[key] is None and safe_script_id is not None:
                edge_map[key] = safe_script_id
            prev_rev, prev_sha = edge_lock_map.get(key, (None, None))
            if prev_rev is None and safe_rev_num is not None:
                prev_rev = safe_rev_num
            if not prev_sha and safe_code_sha:
                prev_sha = safe_code_sha
            edge_lock_map[key] = (prev_rev, prev_sha)

    for ds in scoped_datasets:
        if ds.parent_dataset_id:
            _upsert_edge(
                source_id=ds.parent_dataset_id,
                target_id=ds.id,
                relationship="version_of",
                raw_script_id=None,
            )
        if ds.source_dataset_id:
            _upsert_edge(
                source_id=ds.source_dataset_id,
                target_id=ds.id,
                relationship="derived_from",
                raw_script_id=ds.script_id,
            )

    if datasets_by_id:
        dataset_ids = list(datasets_by_id.keys())
        lineage_rows = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id.in_(dataset_ids),
                DatasetLineage.child_id.in_(dataset_ids),
            )
            .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
            .all()
        )
        for lin in lineage_rows:
            rel_norm = (
                "version_of"
                if (lin.relationship or "").strip().upper() == "VERSION_OF"
                else "derived_from"
            )
            candidate_script_id = lin.script_id
            if candidate_script_id is None and rel_norm == "derived_from":
                child_ds = datasets_by_id.get(lin.child_id)
                if child_ds is not None:
                    candidate_script_id = child_ds.script_id
            _upsert_edge(
                source_id=lin.parent_id,
                target_id=lin.child_id,
                relationship=rel_norm,
                raw_script_id=candidate_script_id,
                locked_rev_num=getattr(lin, "script_revision_number", None),
                locked_code_sha=getattr(lin, "script_code_sha256", None),
            )

    edges: List[Dict[str, Any]] = []
    for source_id, target_id, relationship in edge_order:
        script_id = edge_map[(source_id, target_id, relationship)]
        locked_rev_num, locked_code_sha = edge_lock_map.get(
            (source_id, target_id, relationship), (None, None)
        )
        script_obj = scripts_by_id.get(script_id) if script_id else None
        script_filename = (
            format_script_display_filename(script_obj)
            if script_obj is not None
            else None
        )
        edges.append(
            {
                "id": f"edge:{source_id}:{target_id}:{relationship}",
                "source_id": source_id,
                "target_id": target_id,
                "parent_name": datasets_by_id[source_id].name,
                "child_name": datasets_by_id[target_id].name,
                "relationship": relationship,
                "script_id": script_id,
                "script_name": script_filename,
                "script_display_name": (
                    (script_obj.display_name or script_filename)
                    if script_obj is not None
                    else None
                ),
                "script_revision_number": locked_rev_num,
                "script_code_sha256": locked_code_sha,
            }
        )

    return datasets_by_id, scripts_by_id, edges


def _serialize_graph_node(
    ds: Dataset,
    *,
    scripts_by_id: Dict[str, Script],
    is_focused: bool,
    hop_distance: Optional[int],
) -> Dict[str, Any]:
    safe_script_id = (
        ds.script_id if (ds.script_id and ds.script_id in scripts_by_id) else None
    )
    script_obj = scripts_by_id.get(safe_script_id) if safe_script_id else None
    script_filename = (
        format_script_display_filename(script_obj)
        if script_obj is not None
        else None
    )
    return {
        "id": ds.id,
        "name": ds.name,
        "type": ds.type.value if ds.type else "RAW",
        "version": ds.version_name or ds.crf_version,
        "is_focused": is_focused,
        "is_stale": bool(ds.is_stale),
        "stale_reason": ds.stale_reason if ds.is_stale else None,
        "script_id": safe_script_id,
        "script_name": script_filename,
        "script_display_name": (
            (script_obj.display_name or script_filename)
            if script_obj is not None
            else None
        ),
        "row_count": ds.row_count,
        "column_count": ds.column_count,
        "hop_distance": hop_distance,
    }


def build_connected_dataset_lineage_graph(
    db: Session,
    *,
    focus_dataset: Dataset,
    bound_project_id: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Build the connected multi-hop lineage subgraph (`nodes[]`, `edges[]`) containing
    `focus_dataset` strictly within `bound_project_id`.
    """
    datasets_by_id, scripts_by_id, all_project_edges = _collect_scoped_project_assets(
        db, bound_project_id
    )
    if focus_dataset.id not in datasets_by_id:
        datasets_by_id[focus_dataset.id] = focus_dataset

    adjacency: Dict[str, List[str]] = defaultdict(list)
    for edge in all_project_edges:
        src = edge["source_id"]
        dst = edge["target_id"]
        adjacency[src].append(dst)
        if dst != src:
            adjacency[dst].append(src)

    visited_distances: Dict[str, int] = {focus_dataset.id: 0}
    bfs_queue: deque[str] = deque([focus_dataset.id])

    while bfs_queue:
        current_id = bfs_queue.popleft()
        current_dist = visited_distances[current_id]
        for neighbor_id in adjacency.get(current_id, ()):
            if neighbor_id not in visited_distances and neighbor_id in datasets_by_id:
                visited_distances[neighbor_id] = current_dist + 1
                bfs_queue.append(neighbor_id)

    component_ids: Set[str] = set(visited_distances.keys())

    # Preserve deterministic dataset ordering while annotating focus + shortest hop_distance
    nodes: List[Dict[str, Any]] = [
        _serialize_graph_node(
            ds,
            scripts_by_id=scripts_by_id,
            is_focused=(ds_id == focus_dataset.id),
            hop_distance=visited_distances[ds_id],
        )
        for ds_id, ds in datasets_by_id.items()
        if ds_id in component_ids
    ]

    edges: List[Dict[str, Any]] = [
        edge
        for edge in all_project_edges
        if edge["source_id"] in component_ids and edge["target_id"] in component_ids
    ]

    return nodes, edges


def build_full_project_lineage_graph(
    db: Session,
    *,
    bound_project_id: str,
    focus_dataset_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Build the complete read-only lineage graph (`nodes[]`, `edges[]`) across all datasets
    strictly belonging to `bound_project_id`.
    """
    datasets_by_id, scripts_by_id, all_project_edges = _collect_scoped_project_assets(
        db, bound_project_id
    )

    hop_distances: Dict[str, int] = {}
    normalized_focus = (focus_dataset_id or "").strip() or None
    if normalized_focus and normalized_focus in datasets_by_id:
        adjacency: Dict[str, List[str]] = defaultdict(list)
        for edge in all_project_edges:
            src = edge["source_id"]
            dst = edge["target_id"]
            adjacency[src].append(dst)
            if dst != src:
                adjacency[dst].append(src)

        hop_distances[normalized_focus] = 0
        bfs_queue: deque[str] = deque([normalized_focus])
        while bfs_queue:
            current_id = bfs_queue.popleft()
            current_dist = hop_distances[current_id]
            for neighbor_id in adjacency.get(current_id, ()):
                if neighbor_id not in hop_distances and neighbor_id in datasets_by_id:
                    hop_distances[neighbor_id] = current_dist + 1
                    bfs_queue.append(neighbor_id)

    nodes: List[Dict[str, Any]] = [
        _serialize_graph_node(
            ds,
            scripts_by_id=scripts_by_id,
            is_focused=(normalized_focus is not None and ds_id == normalized_focus),
            hop_distance=hop_distances.get(ds_id),
        )
        for ds_id, ds in datasets_by_id.items()
    ]

    return nodes, all_project_edges


def find_rebind_lineage_cycle(
    db: Session,
    *,
    bound_project_id: str,
    target_dataset: Dataset,
    upstream_dataset: Dataset,
) -> Optional[Tuple[List[Dict[str, str]], str, bool]]:
    """
    Incremental DAG reachability cycle guard for `PUT /api/datasets/{id}/relationship`.

    Collects all active directed edges `parent_id -> child_id` within `bound_project_id` across
    both `DatasetLineage` (`VERSION_OF` and `DERIVED_FROM`) and `Dataset` FK columns
    (`parent_dataset_id`, `source_dataset_id`), excluding ONLY the existing incoming edges into
    `target_dataset.id` that the pending `PUT` request is replacing.

    If `upstream_dataset.id == target_dataset.id` (self-loop) or `upstream_dataset.id` is
    reachable from `target_dataset.id` along outgoing directed edges (`target -> ... -> upstream`),
    adding `upstream -> target` closes cycle `[upstream, target, ..., upstream]`.

    Returns `(cycle_path, cycle_display, has_derived_edge_on_path)` if a cycle would be formed,
    or `None` if the resulting project lineage remains acyclic.
    """
    if upstream_dataset.id == target_dataset.id:
        self_step = {
            "dataset_id": target_dataset.id,
            "dataset_name": target_dataset.name,
        }
        cycle_path = [self_step, dict(self_step)]
        cycle_display = f"{target_dataset.name} -> {target_dataset.name}"
        return cycle_path, cycle_display, False

    scoped_datasets = (
        db.query(Dataset)
        .filter(Dataset.project_id == bound_project_id)
        .order_by(Dataset.created_at.asc(), Dataset.name.asc(), Dataset.id.asc())
        .all()
    )
    datasets_by_id: Dict[str, Dataset] = {ds.id: ds for ds in scoped_datasets}
    datasets_by_id.setdefault(target_dataset.id, target_dataset)
    datasets_by_id.setdefault(upstream_dataset.id, upstream_dataset)

    # Track directed outgoing edges (parent_id -> ordered neighbor child_ids) and whether any
    # parallel edge between (parent_id, child_id) is a DERIVED_FROM relationship.
    outgoing_order: Dict[str, List[str]] = defaultdict(list)
    pair_seen: Set[Tuple[str, str]] = set()
    pair_has_derived: Dict[Tuple[str, str], bool] = {}

    def _record_active_edge(
        parent_id: Optional[str],
        child_id: Optional[str],
        is_derived: bool,
    ) -> None:
        if not parent_id or not child_id:
            return
        if parent_id not in datasets_by_id or child_id not in datasets_by_id:
            return
        # Exclude ONLY existing incoming edges into `target_dataset.id` being replaced by this PUT
        if child_id == target_dataset.id:
            return
        if parent_id == child_id:
            return
        pair = (parent_id, child_id)
        if pair not in pair_seen:
            pair_seen.add(pair)
            outgoing_order[parent_id].append(child_id)
            pair_has_derived[pair] = is_derived
        elif is_derived:
            pair_has_derived[pair] = True

    for ds in scoped_datasets:
        if ds.parent_dataset_id:
            _record_active_edge(ds.parent_dataset_id, ds.id, is_derived=False)
        if ds.source_dataset_id:
            _record_active_edge(ds.source_dataset_id, ds.id, is_derived=True)

    dataset_ids = list(datasets_by_id.keys())
    if dataset_ids:
        lineage_rows = (
            db.query(DatasetLineage)
            .filter(
                DatasetLineage.parent_id.in_(dataset_ids),
                DatasetLineage.child_id.in_(dataset_ids),
            )
            .order_by(DatasetLineage.created_at.asc(), DatasetLineage.id.asc())
            .all()
        )
        for lin in lineage_rows:
            is_derived = (lin.relationship or "").strip().upper() != "VERSION_OF"
            _record_active_edge(lin.parent_id, lin.child_id, is_derived=is_derived)

    visited: Set[str] = {target_dataset.id}
    parent_trace: Dict[str, Tuple[str, bool]] = {}
    bfs_queue: deque[str] = deque([target_dataset.id])

    found = False
    while bfs_queue:
        curr_id = bfs_queue.popleft()
        for child_id in outgoing_order.get(curr_id, ()):
            if child_id in visited:
                continue
            visited.add(child_id)
            parent_trace[child_id] = (
                curr_id,
                bool(pair_has_derived.get((curr_id, child_id), False)),
            )
            if child_id == upstream_dataset.id:
                found = True
                break
            bfs_queue.append(child_id)
        if found:
            break

    if not found:
        return None

    # Reconstruct path `[target_dataset.id, ..., upstream_dataset.id]`
    rev_path: List[str] = [upstream_dataset.id]
    has_derived_on_path = False
    cursor = upstream_dataset.id
    while cursor != target_dataset.id:
        prev_id, edge_derived = parent_trace[cursor]
        if edge_derived:
            has_derived_on_path = True
        rev_path.append(prev_id)
        cursor = prev_id
    rev_path.reverse()

    # Closing edge `upstream_dataset -> target_dataset` yields `[upstream, target, ..., upstream]`
    cycle_ids: List[str] = [upstream_dataset.id, *rev_path]
    cycle_path: List[Dict[str, str]] = [
        {
            "dataset_id": did,
            "dataset_name": datasets_by_id[did].name,
        }
        for did in cycle_ids
    ]
    cycle_display = " -> ".join(item["dataset_name"] for item in cycle_path)
    return cycle_path, cycle_display, has_derived_on_path
