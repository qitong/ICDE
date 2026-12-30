"""
REST API endpoints for Natural-Language / Structured Cohort Builder, Dual-Track CONSORT Waterfall,
Incomplete-Date Manual Adjudication, Multi-Draft Comparison, and Reproducible `.py` Confirmation
(`PIS-F06` / `qitong/ICDE#6`).
"""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import shutil
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

import app.config as app_config
from ..database import get_db
from ..services.governance_audit_service import append_event, digest_structured
from ..harness.workspace_guard import WorkspaceGuard
from ..models.cohort import CohortDateAdjudication, CohortDraft
from ..models.dataset import Dataset
from ..models.script import Script
from ..schemas.cohort import (
    CohortConfirmRequest,
    CohortConfirmResponse,
    CohortConsortSummaryResponse,
    CohortDateAdjudicationItemInput,
    CohortDateAdjudicationResponse,
    CohortDateAdjudicationUpdateRequest,
    CohortDraftCompareResponse,
    CohortDraftCreateRequest,
    CohortDraftDetailResponse,
    CohortDraftStepDiffItem,
    CohortDraftSummaryResponse,
    CohortDraftUpdateRequest,
    CohortNLParseRequest,
    CohortNLParseResponse,
    CohortPreviewRequest,
    CompiledCohortStepSchema,
    VALID_ADJUDICATION_DECISIONS,
)
from ..schemas.dataset import DatasetResponse
from ..schemas.script import ScriptResponse
from ..services.cohort_compiler import CohortCompiler, CohortValidationError
from ..services.cohort_engine import ActiveAdjudicationEntry, CohortEngine, LoadedCohortDatasetContext
from ..services.script_executor import ScriptExecutor
from ..services.script_revision_service import ScriptRevisionService

router = APIRouter(prefix="/api", tags=["cohorts"])


def _resolve_active_upload_dir() -> Path:
    """Resolve active upload directory, honoring test overrides on either `app.config` or `routers.datasets`."""
    from . import datasets as datasets_router_mod

    cfg_dir = Path(app_config.UPLOAD_DIR)
    ds_dir = Path(datasets_router_mod.UPLOAD_DIR)
    default_dir = app_config.BASE_DIR / "uploads"
    if ds_dir != default_dir and cfg_dir == default_dir:
        return ds_dir
    return cfg_dir


def _resolve_project_scope(
    query_project_id: Optional[str],
    body_project_id: Optional[str] = None,
) -> str:
    q_norm = (query_project_id or "").strip() or None
    b_norm = (body_project_id or "").strip() or None
    if q_norm is not None and b_norm is not None and q_norm != b_norm:
        raise CohortValidationError(
            code="PROJECT_SCOPE_REQUIRED",
            message=(
                "PROJECT_SCOPE_REQUIRED: Query project_id 与请求体 project_id 不一致，拒绝跨课题歧义调用"
            ),
            extra={"query_project_id": q_norm, "body_project_id": b_norm},
        )
    effective = q_norm if q_norm is not None else b_norm
    if not effective:
        raise CohortValidationError(
            code="PROJECT_SCOPE_REQUIRED",
            message="PROJECT_SCOPE_REQUIRED: 所有入排与 CONSORT 接口必须显式传入 project_id",
        )
    return effective


def _get_scoped_dataset(
    db: Session,
    dataset_id: str,
    required_project_id: str,
) -> Dataset:
    dataset = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
    if dataset.project_id is None or dataset.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_DATASET_ACCESS_DENIED: Dataset does not belong to requested project_id",
        )
    return dataset


def _get_scoped_draft(
    db: Session,
    draft_id: str,
    required_project_id: str,
) -> Tuple[CohortDraft, Dataset]:
    draft = db.query(CohortDraft).filter(CohortDraft.id == draft_id).first()
    if not draft:
        raise HTTPException(status_code=404, detail="Cohort draft not found")
    if draft.project_id != required_project_id:
        raise HTTPException(
            status_code=404,
            detail="CROSS_PROJECT_DRAFT_ACCESS_DENIED: Cohort draft does not belong to requested project_id",
        )
    dataset = _get_scoped_dataset(db, draft.dataset_id, required_project_id)
    return draft, dataset


def _build_draft_summary(draft: CohortDraft) -> CohortDraftSummaryResponse:
    step_count = len(draft.criteria_json) if isinstance(draft.criteria_json, list) else 0
    return CohortDraftSummaryResponse(
        id=draft.id,
        project_id=draft.project_id,
        dataset_id=draft.dataset_id,
        file_id=draft.file_id,
        name=draft.name,
        description=draft.description,
        subject_key=draft.subject_key,
        step_count=step_count,
        status=draft.status,
        confirmed_dataset_id=draft.confirmed_dataset_id,
        confirmed_script_id=draft.confirmed_script_id,
        confirmed_at=draft.confirmed_at,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
    )


def _evaluate_draft_detail(
    db: Session,
    draft: CohortDraft,
    dataset: Dataset,
    *,
    ctx_override: Optional[LoadedCohortDatasetContext] = None,
) -> CohortDraftDetailResponse:
    ctx = ctx_override or CohortEngine.load_context(
        db,
        dataset,
        file_id=draft.file_id,
        explicit_subject_key=draft.subject_key,
    )
    stored_adjs = (
        db.query(CohortDateAdjudication)
        .filter(
            CohortDateAdjudication.draft_id == draft.id,
            CohortDateAdjudication.project_id == draft.project_id,
        )
        .order_by(CohortDateAdjudication.step_id.asc(), CohortDateAdjudication.subject_id.asc())
        .all()
    )
    consort, used_adj_keys = CohortEngine.evaluate_consort(
        ctx,
        draft.criteria_json or [],
        adjudications=stored_adjs,
    )

    adj_responses: List[CohortDateAdjudicationResponse] = [
        CohortDateAdjudicationResponse(
            id=adj.id,
            draft_id=adj.draft_id,
            project_id=adj.project_id,
            step_id=adj.step_id,
            step_signature_sha256=adj.step_signature_sha256,
            subject_id=adj.subject_id,
            column_name=adj.column_name,
            raw_date_value=adj.raw_date_value,
            decision=adj.decision,  # type: ignore[arg-type]
            note=adj.note,
            is_active=((adj.step_id, adj.subject_id) in used_adj_keys),
            adjudicated_at=adj.adjudicated_at or adj.updated_at,
            updated_at=adj.updated_at,
        )
        for adj in stored_adjs
    ]

    return CohortDraftDetailResponse(
        id=draft.id,
        project_id=draft.project_id,
        dataset_id=draft.dataset_id,
        file_id=draft.file_id,
        name=draft.name,
        description=draft.description,
        subject_key=draft.subject_key,
        nl_prompt=draft.nl_prompt,
        criteria=consort.normalized_criteria,
        status=draft.status,
        confirmed_dataset_id=draft.confirmed_dataset_id,
        confirmed_script_id=draft.confirmed_script_id,
        confirmed_at=draft.confirmed_at,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
        adjudications=adj_responses,
        consort=consort,
    )


def _slugify_script_identifier(raw_text: str, fallback: str) -> str:
    ascii_slug = re.sub(r"[^a-zA-Z0-9_]+", "_", raw_text.strip().lower()).strip("_")
    if not ascii_slug or not ascii_slug[0].isalpha():
        ascii_slug = f"cohort_{ascii_slug}" if ascii_slug else fallback
    return ascii_slug[:64]


# ============== 1. Natural Language -> Structured Criteria Draft ==============


@router.post(
    "/datasets/{dataset_id}/cohorts/nl-parse",
    response_model=CohortNLParseResponse,
)
async def parse_natural_language_cohort(
    dataset_id: str,
    payload: CohortNLParseRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Deterministically compile natural-language inclusion/exclusion clauses into closed-set
    structured JSON criteria grounded in `#17` variable labels, types, and `value_labels`.
    Fails closed (`HTTP 422`) when referencing `#17` free-text columns or unmapped unstructured text.
    """
    try:
        required_pid = _resolve_project_scope(project_id, payload.project_id)
        dataset = _get_scoped_dataset(db, dataset_id, required_pid)
        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=payload.file_id,
            explicit_subject_key=payload.subject_key,
        )
        compiled_steps = CohortCompiler.parse_natural_language_prompt(
            payload.prompt,
            ctx.column_specs,
            subject_key=ctx.subject_key,
        )
        return CohortNLParseResponse(
            dataset_id=dataset.id,
            project_id=required_pid,
            file_id=ctx.ds_file.id,
            subject_key=ctx.subject_key,
            prompt=payload.prompt,
            criteria=compiled_steps,
            parser_mode="deterministic_codebook_rule_parser",
            llm_used=False,
            degraded_notice=(
                "已基于 #17 临床变量字典（列名、中文标签与值码表）完成确定性闭集规则解析；"
                "您可在下方结构化条件构建器中核对或微调每一条纳入与排除条件。"
            ),
        )
    except CohortValidationError as exc:
        return exc.to_json_response()


# ============== 2. Read-Only Dual-Track CONSORT Preview ==============


@router.post(
    "/datasets/{dataset_id}/cohorts/preview",
    response_model=CohortConsortSummaryResponse,
)
async def preview_dataset_cohort_consort(
    dataset_id: str,
    payload: CohortPreviewRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Pure read-only CONSORT waterfall preview (zero SQLite or filesystem mutations)."""
    try:
        required_pid = _resolve_project_scope(project_id, payload.project_id)
        dataset = _get_scoped_dataset(db, dataset_id, required_pid)
        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=payload.file_id,
            explicit_subject_key=payload.subject_key,
        )
        consort, _ = CohortEngine.evaluate_consort(
            ctx,
            payload.criteria,
            adjudications=payload.adjudications,
        )
        return consort
    except CohortValidationError as exc:
        return exc.to_json_response()


# ============== 3. Cohort Draft CRUD ==============


@router.post(
    "/datasets/{dataset_id}/cohorts/drafts",
    response_model=CohortDraftDetailResponse,
    status_code=201,
)
async def create_cohort_draft(
    dataset_id: str,
    payload: CohortDraftCreateRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Create and persist a project-scoped structured cohort draft."""
    try:
        required_pid = _resolve_project_scope(project_id, payload.project_id)
        dataset = _get_scoped_dataset(db, dataset_id, required_pid)

        clean_name = (payload.name or "").strip()
        if not clean_name:
            raise CohortValidationError(
                code="INVALID_DRAFT_NAME",
                message="INVALID_DRAFT_NAME: 草案名称不能为空",
            )

        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=payload.file_id,
            explicit_subject_key=payload.subject_key,
        )
        consort, _ = CohortEngine.evaluate_consort(ctx, payload.criteria)

        draft = CohortDraft(
            id=str(uuid.uuid4()),
            project_id=required_pid,
            dataset_id=dataset.id,
            file_id=ctx.ds_file.id,
            name=clean_name,
            description=(payload.description or "").strip() or None,
            subject_key=ctx.subject_key,
            criteria_json=[step.model_dump() for step in consort.normalized_criteria],
            nl_prompt=(payload.nl_prompt or "").strip() or None,
            status="draft",
        )
        db.add(draft)
        db.commit()
        db.refresh(draft)

        return _evaluate_draft_detail(db, draft, dataset, ctx_override=ctx)
    except CohortValidationError as exc:
        db.rollback()
        return exc.to_json_response()


@router.get(
    "/datasets/{dataset_id}/cohorts/drafts",
    response_model=List[CohortDraftSummaryResponse],
)
async def list_dataset_cohort_drafts(
    dataset_id: str,
    project_id: Optional[str] = Query(None),
    file_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """List saved cohort drafts for a dataset within the bound `project_id`."""
    try:
        required_pid = _resolve_project_scope(project_id)
    except CohortValidationError as exc:
        return exc.to_json_response()

    dataset = _get_scoped_dataset(db, dataset_id, required_pid)
    query = db.query(CohortDraft).filter(
        CohortDraft.project_id == required_pid,
        CohortDraft.dataset_id == dataset.id,
    )
    if file_id and file_id.strip():
        query = query.filter(CohortDraft.file_id == file_id.strip())

    drafts = query.order_by(CohortDraft.updated_at.desc(), CohortDraft.created_at.desc()).all()
    return [_build_draft_summary(d) for d in drafts]


@router.get(
    "/cohorts/drafts/{draft_id}",
    response_model=CohortDraftDetailResponse,
)
async def get_cohort_draft(
    draft_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Retrieve a saved cohort draft with live CONSORT waterfall evaluation and adjudication status."""
    try:
        required_pid = _resolve_project_scope(project_id)
        draft, dataset = _get_scoped_draft(db, draft_id, required_pid)
        return _evaluate_draft_detail(db, draft, dataset)
    except CohortValidationError as exc:
        return exc.to_json_response()


@router.patch(
    "/cohorts/drafts/{draft_id}",
    response_model=CohortDraftDetailResponse,
)
async def update_cohort_draft(
    draft_id: str,
    payload: CohortDraftUpdateRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Update a cohort draft.
    Whenever a step's `(criterion_type, logic, conditions)` changes (`step_signature_sha256` mismatch)
    or `file_id` / `subject_key` changes, affected `CohortDateAdjudication` rows are automatically
    purged so affected subjects immediately return to `待评估组`.
    """
    try:
        required_pid = _resolve_project_scope(project_id, payload.project_id)
        draft, dataset = _get_scoped_draft(db, draft_id, required_pid)

        target_file_id = payload.file_id.strip() if payload.file_id and payload.file_id.strip() else draft.file_id
        target_subject_key = (
            payload.subject_key.strip()
            if payload.subject_key and payload.subject_key.strip()
            else draft.subject_key
        )

        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=target_file_id,
            explicit_subject_key=target_subject_key,
        )

        raw_criteria = payload.criteria if payload.criteria is not None else (draft.criteria_json or [])
        compiled_steps = CohortCompiler.compile_criteria(
            raw_criteria,
            ctx.column_specs,
            require_non_empty=False,
        )
        # Validate referenced columns before mutating DB
        CohortEngine._precheck_referenced_columns(ctx, compiled_steps)

        if payload.name is not None:
            clean_name = payload.name.strip()
            if not clean_name:
                raise CohortValidationError(
                    code="INVALID_DRAFT_NAME",
                    message="INVALID_DRAFT_NAME: 草案名称不能为空",
                )
            draft.name = clean_name

        if payload.description is not None:
            draft.description = payload.description.strip() or None
        if payload.nl_prompt is not None:
            draft.nl_prompt = payload.nl_prompt.strip() or None

        source_anchor_changed = (ctx.ds_file.id != draft.file_id) or (ctx.subject_key != draft.subject_key)
        old_sig_by_step: Dict[str, str] = {
            str(s.get("step_id")): str(s.get("step_signature_sha256"))
            for s in (draft.criteria_json or [])
            if isinstance(s, dict) and s.get("step_id")
        }
        new_sig_by_step: Dict[str, str] = {
            s.step_id: s.step_signature_sha256 for s in compiled_steps
        }

        draft.file_id = ctx.ds_file.id
        draft.subject_key = ctx.subject_key
        draft.criteria_json = [s.model_dump() for s in compiled_steps]
        draft.updated_at = datetime.utcnow()

        if source_anchor_changed or old_sig_by_step != new_sig_by_step:
            if draft.status == "confirmed":
                draft.status = "draft"

        existing_adjs = (
            db.query(CohortDateAdjudication)
            .filter(
                CohortDateAdjudication.draft_id == draft.id,
                CohortDateAdjudication.project_id == draft.project_id,
            )
            .all()
        )
        for adj in existing_adjs:
            if source_anchor_changed:
                db.delete(adj)
                continue
            expected_sig = new_sig_by_step.get(adj.step_id)
            if expected_sig is None or adj.step_signature_sha256 != expected_sig:
                db.delete(adj)

        db.commit()
        db.refresh(draft)
        return _evaluate_draft_detail(db, draft, dataset, ctx_override=ctx)
    except CohortValidationError as exc:
        db.rollback()
        return exc.to_json_response()


@router.delete(
    "/cohorts/drafts/{draft_id}",
    status_code=204,
)
async def delete_cohort_draft(
    draft_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Delete a saved cohort draft and cascade its manual partial-date adjudications."""
    try:
        required_pid = _resolve_project_scope(project_id)
    except CohortValidationError as exc:
        return exc.to_json_response()

    draft, _ = _get_scoped_draft(db, draft_id, required_pid)
    db.query(CohortDateAdjudication).filter(
        CohortDateAdjudication.draft_id == draft.id
    ).delete(synchronize_session="fetch")
    db.delete(draft)
    db.commit()
    return Response(status_code=204)


# ============== 4. Partial-Date Manual Adjudications ==============


@router.put(
    "/cohorts/drafts/{draft_id}/adjudications",
    response_model=CohortDraftDetailResponse,
)
async def upsert_cohort_date_adjudications(
    draft_id: str,
    payload: CohortDateAdjudicationUpdateRequest,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Submit or update single/batch per-subject manual adjudications for incomplete clinical dates.
    Validates that every `(step_id, subject_id, raw_date_value)` is genuinely an incomplete-date
    candidate reaching that step in the sequential CONSORT trunk; otherwise fails closed (`HTTP 422`).
    """
    try:
        required_pid = _resolve_project_scope(project_id, payload.project_id)
        draft, dataset = _get_scoped_draft(db, draft_id, required_pid)

        items: List[CohortDateAdjudicationItemInput] = []
        if payload.items is not None:
            items = list(payload.items)
        elif payload.step_id is not None or payload.subject_id is not None or payload.decision is not None:
            items = [
                CohortDateAdjudicationItemInput(
                    step_id=payload.step_id,
                    subject_id=payload.subject_id,
                    raw_date_value=payload.raw_date_value,
                    column_name=payload.column_name,
                    decision=payload.decision,
                    note=payload.note,
                )
            ]

        if not items:
            raise CohortValidationError(
                code="EMPTY_ADJUDICATIONS",
                message="EMPTY_ADJUDICATIONS: 人工裁定请求不能为空",
            )

        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=draft.file_id,
            explicit_subject_key=draft.subject_key,
        )
        compiled_steps = CohortCompiler.compile_criteria(
            draft.criteria_json or [],
            ctx.column_specs,
            require_non_empty=False,
        )
        step_by_id: Dict[str, CompiledCohortStepSchema] = {s.step_id: s for s in compiled_steps}

        existing_rows = (
            db.query(CohortDateAdjudication)
            .filter(
                CohortDateAdjudication.draft_id == draft.id,
                CohortDateAdjudication.project_id == draft.project_id,
            )
            .all()
        )
        row_by_key: Dict[Tuple[str, str], CohortDateAdjudication] = {
            (r.step_id, r.subject_id): r for r in existing_rows
        }

        # Sort items by `step_order` so upstream `pass_step` in the same batch naturally unlocks downstream date steps!
        normalized_inputs: List[Tuple[int, str, str, Optional[str], Optional[str], str, Optional[str]]] = []
        for idx, raw_item in enumerate(items):
            if not isinstance(raw_item.step_id, str) or not raw_item.step_id.strip():
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=f"INVALID_ADJUDICATION_TARGET: 第 {idx + 1} 条裁定缺少有效的 step_id",
                )
            s_id = raw_item.step_id.strip()
            if s_id not in step_by_id:
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=f"INVALID_ADJUDICATION_TARGET: 草案中不存在步骤 step_id='{s_id}'",
                    extra={"step_id": s_id},
                )

            if not isinstance(raw_item.subject_id, str) or not raw_item.subject_id.strip():
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=f"INVALID_ADJUDICATION_TARGET: 第 {idx + 1} 条裁定缺少有效的受试者编号 subject_id",
                )
            subj_id = raw_item.subject_id.strip()

            if (
                not isinstance(raw_item.decision, str)
                or raw_item.decision.strip() not in VALID_ADJUDICATION_DECISIONS
            ):
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_DECISION",
                    message=(
                        f"INVALID_ADJUDICATION_DECISION: 非法裁定结论 '{raw_item.decision}'；"
                        f"仅允许 {list(VALID_ADJUDICATION_DECISIONS)}"
                    ),
                    extra={"decision": raw_item.decision},
                )
            dec = raw_item.decision.strip()

            opt_raw_dt: Optional[str] = None
            if raw_item.raw_date_value is not None:
                if not isinstance(raw_item.raw_date_value, str):
                    raise CohortValidationError(
                        code="INVALID_ADJUDICATION_TARGET",
                        message="INVALID_ADJUDICATION_TARGET: raw_date_value 必须为字符串",
                    )
                opt_raw_dt = raw_item.raw_date_value.strip()

            opt_col: Optional[str] = None
            if raw_item.column_name is not None:
                if not isinstance(raw_item.column_name, str):
                    raise CohortValidationError(
                        code="INVALID_ADJUDICATION_TARGET",
                        message="INVALID_ADJUDICATION_TARGET: column_name 必须为字符串",
                    )
                opt_col = raw_item.column_name.strip() or None

            clean_note = (raw_item.note or "").strip() or None
            normalized_inputs.append(
                (
                    step_by_id[s_id].step_order,
                    s_id,
                    subj_id,
                    opt_raw_dt,
                    opt_col,
                    dec,
                    clean_note,
                )
            )

        normalized_inputs.sort(key=lambda t: t[0])

        working_adjs: Dict[Tuple[str, str], Dict[str, Any]] = {
            (r.step_id, r.subject_id): {
                "step_id": r.step_id,
                "step_signature_sha256": r.step_signature_sha256,
                "subject_id": r.subject_id,
                "column_name": r.column_name,
                "raw_date_value": r.raw_date_value,
                "decision": r.decision,
                "note": r.note,
            }
            for r in existing_rows
        }

        staged_upserts: List[Tuple[str, str, str, str, str, str, Optional[str]]] = []

        for _, s_id, subj_id, req_raw_dt, req_col, dec, clean_note in normalized_inputs:
            # Evaluate CONSORT with `(s_id, subj_id)` temporarily removed so it lands in `partial_date_pending_subjects`
            probe_list = [v for k, v in working_adjs.items() if k != (s_id, subj_id)]
            probe_consort, _ = CohortEngine.evaluate_consort(
                ctx,
                compiled_steps,
                adjudications=probe_list,
            )
            step_res = next((st for st in probe_consort.steps if st.step_id == s_id), None)
            pending_match = (
                next(
                    (p for p in step_res.partial_date_pending_subjects if p.subject_id == subj_id),
                    None,
                )
                if step_res is not None
                else None
            )
            if pending_match is None:
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=(
                        f"INVALID_ADJUDICATION_TARGET: 受试者 '{subj_id}' 在步骤 '{s_id}' "
                        "中不属于「日期不完整·待评估组」（可能已被前序步骤筛除、属于空值缺失或日期完整合法）"
                    ),
                    extra={"step_id": s_id, "subject_id": subj_id},
                )

            live_raw_dt = pending_match.raw_value or ""
            live_col = pending_match.column_name or ""

            if req_raw_dt is not None and req_raw_dt != live_raw_dt:
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=(
                        f"INVALID_ADJUDICATION_TARGET: 受试者 '{subj_id}' 在步骤 '{s_id}' 的实际原始部分日期为 "
                        f"'{live_raw_dt}'，与提交的 '{req_raw_dt}' 不一致"
                    ),
                    extra={
                        "step_id": s_id,
                        "subject_id": subj_id,
                        "expected_raw_date_value": live_raw_dt,
                        "provided_raw_date_value": req_raw_dt,
                    },
                )

            if req_col is not None and req_col != live_col:
                raise CohortValidationError(
                    code="INVALID_ADJUDICATION_TARGET",
                    message=(
                        f"INVALID_ADJUDICATION_TARGET: 受试者 '{subj_id}' 在步骤 '{s_id}' 触发待评估的列为 "
                        f"'{live_col}'，与提交的 '{req_col}' 不一致"
                    ),
                    extra={
                        "step_id": s_id,
                        "subject_id": subj_id,
                        "expected_column_name": live_col,
                        "provided_column_name": req_col,
                    },
                )

            step_sig = step_by_id[s_id].step_signature_sha256
            working_adjs[(s_id, subj_id)] = {
                "step_id": s_id,
                "step_signature_sha256": step_sig,
                "subject_id": subj_id,
                "column_name": live_col,
                "raw_date_value": live_raw_dt,
                "decision": dec,
                "note": clean_note,
            }
            staged_upserts.append((s_id, step_sig, subj_id, live_col, live_raw_dt, dec, clean_note))

        now_utc = datetime.utcnow()
        for s_id, step_sig, subj_id, live_col, live_raw_dt, dec, clean_note in staged_upserts:
            existing_row = row_by_key.get((s_id, subj_id))
            if existing_row is not None:
                existing_row.step_signature_sha256 = step_sig
                existing_row.column_name = live_col
                existing_row.raw_date_value = live_raw_dt
                existing_row.decision = dec
                existing_row.note = clean_note
                existing_row.adjudicated_at = now_utc
                existing_row.updated_at = now_utc
            else:
                new_row = CohortDateAdjudication(
                    id=str(uuid.uuid4()),
                    draft_id=draft.id,
                    project_id=draft.project_id,
                    step_id=s_id,
                    step_signature_sha256=step_sig,
                    subject_id=subj_id,
                    column_name=live_col,
                    raw_date_value=live_raw_dt,
                    decision=dec,
                    note=clean_note,
                    adjudicated_at=now_utc,
                    updated_at=now_utc,
                )
                db.add(new_row)
                row_by_key[(s_id, subj_id)] = new_row

        draft.updated_at = now_utc
        if draft.status == "confirmed":
            draft.status = "draft"

        append_event(db, project_id=draft.project_id, event_type="cohort_adjudication_updated",
                     asset_id=draft.id, asset_sha256=digest_structured({
                         "draft_id": draft.id, "decision_count": len(staged_upserts),
                     }))
        db.commit()
        db.refresh(draft)
        return _evaluate_draft_detail(db, draft, dataset, ctx_override=ctx)
    except CohortValidationError as exc:
        db.rollback()
        return exc.to_json_response()


# ============== 5. Multi-Draft Side-by-Side Comparison (`v1 <-> v2`) ==============


@router.get(
    "/cohorts/drafts/{v1_id}/compare/{v2_id}",
    response_model=CohortDraftCompareResponse,
)
async def compare_cohort_drafts(
    v1_id: str,
    v2_id: str,
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """Compare two same-project, same-dataset cohort drafts (`v1` vs `v2`) side by side."""
    try:
        required_pid = _resolve_project_scope(project_id)
        v1_draft, v1_dataset = _get_scoped_draft(db, v1_id, required_pid)
        v2_draft, _ = _get_scoped_draft(db, v2_id, required_pid)

        if (
            v1_draft.dataset_id != v2_draft.dataset_id
            or v1_draft.file_id != v2_draft.file_id
            or v1_draft.subject_key != v2_draft.subject_key
        ):
            raise CohortValidationError(
                code="INCOMPATIBLE_DRAFT_COMPARISON",
                message=(
                    "INCOMPATIBLE_DRAFT_COMPARISON: 仅支持对比同一源数据集、同一数据文件与同一受试者主键的入排草案"
                ),
                extra={
                    "v1_dataset_id": v1_draft.dataset_id,
                    "v2_dataset_id": v2_draft.dataset_id,
                    "v1_file_id": v1_draft.file_id,
                    "v2_file_id": v2_draft.file_id,
                },
            )

        ctx = CohortEngine.load_context(
            db,
            v1_dataset,
            file_id=v1_draft.file_id,
            explicit_subject_key=v1_draft.subject_key,
        )
        v1_detail = _evaluate_draft_detail(db, v1_draft, v1_dataset, ctx_override=ctx)
        v2_detail = _evaluate_draft_detail(db, v2_draft, v1_dataset, ctx_override=ctx)

        v1_set: Set[str] = set(v1_detail.consort.final_subject_ids)
        v2_set: Set[str] = set(v2_detail.consort.final_subject_ids)

        added_subjects = [sid for sid in ctx.subject_ids if sid in v2_set and sid not in v1_set]
        removed_subjects = [sid for sid in ctx.subject_ids if sid in v1_set and sid not in v2_set]
        common_subjects = [sid for sid in ctx.subject_ids if sid in v1_set and sid in v2_set]

        max_steps = max(len(v1_detail.consort.steps), len(v2_detail.consort.steps))
        step_diffs: List[CohortDraftStepDiffItem] = []
        for idx in range(max_steps):
            s1 = v1_detail.consort.steps[idx] if idx < len(v1_detail.consort.steps) else None
            s2 = v2_detail.consort.steps[idx] if idx < len(v2_detail.consort.steps) else None
            step_diffs.append(
                CohortDraftStepDiffItem(
                    step_index=idx + 1,
                    v1_step=s1,
                    v2_step=s2,
                    delta_n_out=(s2.n_out - s1.n_out) if (s1 and s2) else None,
                    delta_rule_excluded=(
                        s2.rule_excluded_count - s1.rule_excluded_count if (s1 and s2) else None
                    ),
                    delta_missing_excluded=(
                        s2.missing_excluded_count - s1.missing_excluded_count if (s1 and s2) else None
                    ),
                    delta_partial_pending=(
                        s2.partial_date_pending_count - s1.partial_date_pending_count
                        if (s1 and s2)
                        else None
                    ),
                    delta_partial_excluded=(
                        s2.partial_date_excluded_count - s1.partial_date_excluded_count
                        if (s1 and s2)
                        else None
                    ),
                    signature_changed=(
                        s1 is None
                        or s2 is None
                        or s1.step_signature_sha256 != s2.step_signature_sha256
                    ),
                )
            )

        return CohortDraftCompareResponse(
            project_id=required_pid,
            dataset_id=v1_dataset.id,
            file_id=v1_draft.file_id,
            subject_key=ctx.subject_key,
            n0=ctx.df.shape[0],
            v1_draft=_build_draft_summary(v1_draft),
            v2_draft=_build_draft_summary(v2_draft),
            v1_consort=v1_detail.consort,
            v2_consort=v2_detail.consort,
            delta_final_count=v2_detail.consort.n_final - v1_detail.consort.n_final,
            delta_pending_count=(
                v2_detail.consort.total_pending_adjudication_count
                - v1_detail.consort.total_pending_adjudication_count
            ),
            delta_rule_excluded_count=(
                v2_detail.consort.total_rule_excluded_count
                - v1_detail.consort.total_rule_excluded_count
            ),
            delta_missing_excluded_count=(
                v2_detail.consort.total_missing_excluded_count
                - v1_detail.consort.total_missing_excluded_count
            ),
            delta_partial_date_excluded_count=(
                v2_detail.consort.total_partial_date_excluded_count
                - v1_detail.consort.total_partial_date_excluded_count
            ),
            added_subject_ids=added_subjects,
            removed_subject_ids=removed_subjects,
            common_subject_ids=common_subjects,
            step_diffs=step_diffs,
        )
    except CohortValidationError as exc:
        return exc.to_json_response()


# ============== 6. Confirm Cohort -> `.py` Script + `DERIVED` Dataset + Lineage ==============


@router.post(
    "/cohorts/drafts/{draft_id}/confirm",
    response_model=CohortConfirmResponse,
    status_code=201,
)
async def confirm_cohort_draft(
    draft_id: str,
    payload: Optional[CohortConfirmRequest] = Body(default=None),
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Confirm and materialize a `CohortDraft` into a reproducible Python `Script`, a `DERIVED`
    `Dataset`, and a `DatasetLineage(relationship="DERIVED_FROM")` edge.

    Hard Guard (12/14 Q2):
    - Fails closed with `HTTP 422 UNRESOLVED_PARTIAL_DATE_ADJUDICATION` and zero DB/disk writes
      whenever `total_pending_adjudication_count > 0`.
    """
    req = payload or CohortConfirmRequest()
    upload_dir = _resolve_active_upload_dir()
    derived_dataset_id: Optional[str] = None
    newly_created_upload_dirs: List[Path] = []
    committed = False

    def _cleanup_uncommitted_confirm_artifacts() -> None:
        if derived_dataset_id:
            staged_dir = upload_dir / derived_dataset_id
            if os.path.lexists(str(staged_dir)):
                WorkspaceGuard.unlock_for_deletion(staged_dir)
                shutil.rmtree(staged_dir, ignore_errors=True)
        for created_dir in newly_created_upload_dirs:
            try:
                if created_dir.is_dir() and not any(created_dir.iterdir()):
                    created_dir.rmdir()
            except OSError:
                pass

    try:
        required_pid = _resolve_project_scope(project_id, req.project_id)
        draft, dataset = _get_scoped_draft(db, draft_id, required_pid)

        ctx = CohortEngine.load_context(
            db,
            dataset,
            file_id=draft.file_id,
            explicit_subject_key=draft.subject_key,
        )
        compiled_steps = CohortCompiler.compile_criteria(
            draft.criteria_json or [],
            ctx.column_specs,
            require_non_empty=True,
        )

        stored_adjs = (
            db.query(CohortDateAdjudication)
            .filter(
                CohortDateAdjudication.draft_id == draft.id,
                CohortDateAdjudication.project_id == draft.project_id,
            )
            .all()
        )
        consort, used_adj_keys = CohortEngine.evaluate_consort(
            ctx,
            compiled_steps,
            adjudications=stored_adjs,
        )

        # Rule 6: Hard 422 block if ANY partial clinical date remains pending adjudication
        if consort.total_pending_adjudication_count > 0:
            pending_items: List[Dict[str, Any]] = []
            pending_subject_ids: List[str] = []
            seen_pending_sids: Set[str] = set()
            for step_res in consort.steps:
                for p_subj in step_res.partial_date_pending_subjects:
                    pending_items.append(
                        {
                            "step_id": step_res.step_id,
                            "step_order": step_res.step_order,
                            "subject_id": p_subj.subject_id,
                            "column_name": p_subj.column_name,
                            "raw_date_value": p_subj.raw_value,
                        }
                    )
                    if p_subj.subject_id not in seen_pending_sids:
                        seen_pending_sids.add(p_subj.subject_id)
                        pending_subject_ids.append(p_subj.subject_id)

            raise CohortValidationError(
                code="UNRESOLVED_PARTIAL_DATE_ADJUDICATION",
                message=(
                    f"UNRESOLVED_PARTIAL_DATE_ADJUDICATION: 草案仍存在 {consort.total_pending_adjudication_count} 例"
                    "「日期不完整·待评估组」受试者未完成人工裁定，禁止固化残缺分析集；请先逐例手动确定后再固化"
                ),
                extra={
                    "pending_count": consort.total_pending_adjudication_count,
                    "pending_subject_ids": pending_subject_ids,
                    "pending_items": pending_items,
                },
            )

        raw_out_name = (req.output_dataset_name or "").strip() or f"{dataset.name}_{draft.name}"
        if "/" in raw_out_name or "\\" in raw_out_name or ".." in raw_out_name:
            raise CohortValidationError(
                code="INVALID_OUTPUT_DATASET_NAME",
                message="INVALID_OUTPUT_DATASET_NAME: 派生数据集名称禁止包含路径分隔符或 '..'",
            )

        # P2-1 / R2 P2-1: Create upload root strictly AFTER all preflight & pending-adjudication 422
        # checks pass, and record any non-existent ancestor directories (deepest -> shallowest) so
        # any pre-commit failure removes 100% of newly created directories on disk.
        probe_dir = Path(os.path.abspath(str(upload_dir)))
        while not os.path.lexists(str(probe_dir)):
            newly_created_upload_dirs.append(probe_dir)
            parent_dir = probe_dir.parent
            if parent_dir == probe_dir:
                break
            probe_dir = parent_dir
        upload_dir.mkdir(parents=True, exist_ok=True)
        guard = WorkspaceGuard(db, workspace_root=upload_dir)
        raw_snapshot = guard.snapshot_raw_files()
        guard.lock_raw_dataset_files()

        active_adj_map = CohortEngine.build_active_adjudication_map(stored_adjs, compiled_steps)
        used_adj_map: Dict[Tuple[str, str], ActiveAdjudicationEntry] = {
            k: v for k, v in active_adj_map.items() if k in used_adj_keys
        }

        python_code = CohortEngine.generate_cohort_python_script(
            ctx=ctx,
            compiled_steps=compiled_steps,
            active_adjudications=used_adj_map,
            draft_name=draft.name,
        )

        short_token = uuid.uuid4().hex[:8]
        base_script_name = _slugify_script_identifier(
            req.script_name or f"cohort_{draft.name}",
            fallback=f"cohort_{short_token}",
        )
        candidate_script_name = base_script_name
        suffix_idx = 1
        while (
            db.query(Script.id)
            .filter(Script.project_id == required_pid, Script.name == candidate_script_name)
            .first()
            is not None
        ):
            if suffix_idx == 1:
                candidate_script_name = f"{base_script_name[:54]}_{short_token}"
            else:
                candidate_script_name = f"{base_script_name[:50]}_{short_token}_{suffix_idx}"
            suffix_idx += 1

        script_display = (req.script_display_name or "").strip() or f"Cohort: {draft.name}"
        script_desc = (
            (req.description or "").strip()
            or draft.description
            or (
                f"CONSORT cohort derivation from '{dataset.name}' "
                f"(N0={consort.n0} -> N_final={consort.n_final})"
            )
        )

        script = Script(
            id=str(uuid.uuid4()),
            project_id=required_pid,
            name=candidate_script_name,
            display_name=script_display,
            description=script_desc,
            language="python",
            code=python_code,
            input_requirements=f"Source dataset '{dataset.name}' with primary key '{ctx.subject_key}'",
            output_description=(
                f"Derived analysis cohort '{raw_out_name}' ({consort.n_final}/{consort.n0} subjects)"
            ),
            created_by="user",
            created_from_prompt=draft.nl_prompt,
            version=1,
        )
        db.add(script)
        db.flush()

        derived_dataset_id = str(uuid.uuid4())
        executor = ScriptExecutor()
        exec_res = await ScriptRevisionService.execute_and_save_locked_async(
            db,
            script=script,
            source_dataset=dataset,
            output_name=raw_out_name,
            output_dir=upload_dir,
            executor=executor,
            dataset_id=derived_dataset_id,
            input_path_override=Path(ctx.ds_file.file_path),
            commit=False,
        )
        if not exec_res.success or exec_res.dataset is None or exec_res.output_df is None:
            raise CohortValidationError(
                code="COHORT_SCRIPT_EXECUTION_FAILED",
                message=f"COHORT_SCRIPT_EXECUTION_FAILED: 受控脚本执行失败 ({exec_res.error})",
            )

        actual_subjids = [
            str(x).strip() for x in exec_res.output_df[ctx.subject_key].tolist()
        ]
        if actual_subjids != consort.final_subject_ids:
            raise CohortValidationError(
                code="COHORT_REPRODUCIBILITY_MISMATCH",
                message=(
                    "COHORT_REPRODUCIBILITY_MISMATCH: 脚本独立执行所得受试者集合与预览结果不一致，已中止落库"
                ),
            )

        if req.description and req.description.strip():
            exec_res.dataset.description = req.description.strip()

        now_utc = datetime.utcnow()
        draft.status = "confirmed"
        draft.confirmed_dataset_id = exec_res.dataset.id
        draft.confirmed_script_id = script.id
        draft.confirmed_at = now_utc
        draft.updated_at = now_utc

        guard.verify_raw_files_unchanged(raw_snapshot)

        append_event(db, project_id=required_pid, event_type="cohort_confirmed",
                     asset_id=draft.id, asset_sha256=digest_structured({
                         "dataset_id": exec_res.dataset.id, "script_id": script.id,
                         "criteria": draft.criteria_json,
                     }))
        db.commit()
        committed = True
        db.refresh(draft)
        db.refresh(script)
        db.refresh(exec_res.dataset)

        guard.verify_raw_files_unchanged(raw_snapshot)

        detail_resp = _evaluate_draft_detail(db, draft, dataset, ctx_override=ctx)
        return CohortConfirmResponse(
            draft=detail_resp,
            derived_dataset=DatasetResponse.model_validate(exec_res.dataset),
            script=ScriptResponse.from_orm(script),
            lineage_relationship="DERIVED_FROM",
            reproducible_python_code=python_code,
        )
    except CohortValidationError as exc:
        if not committed:
            db.rollback()
            _cleanup_uncommitted_confirm_artifacts()
        return exc.to_json_response()
    except Exception:
        if not committed:
            db.rollback()
            _cleanup_uncommitted_confirm_artifacts()
        raise
