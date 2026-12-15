"""
Project-scoped Reference Document query, local BM25 search, and `@references/` citation
resolution service (`PIS-F15` / `qitong/ICDE#15`).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

import app.config as app_config
from app.models.reference import ReferenceDocument, ReferenceSection
from app.schemas.reference import (
    ReferenceDocumentDetail,
    ReferenceDocumentSummary,
    ReferenceSearchHit,
    ReferenceSearchResponse,
    ReferenceSectionResponse,
    ReferenceTocItem,
)
from app.services.reference_bm25 import (
    DEFAULT_MAX_TOTAL_CHARS,
    DEFAULT_TOP_K,
    HARD_MAX_TOTAL_CHARS,
    IndexableReferenceSection,
    MAX_TOP_K,
    build_focused_excerpt,
    rank_reference_sections_bm25,
)
from app.services.reference_parser import NO_TEXT_LAYER_PDF_WARNING
from app.services.secret_scrubber import SecretScrubber

_INLINE_REF_MENTION_RE = re.compile(
    r"(?:^|(?<=\s)|(?<=[\(\[\{<\"'“‘]))@references/([^\s,;:\)\]\}>\"'”’\?！!。]+)",
    re.IGNORECASE,
)


class ReferenceNotFoundInProjectError(LookupError):
    """Raised when a requested reference document does not exist inside the active `project_id`."""

    code = "REFERENCE_NOT_FOUND"


class CrossProjectReferenceError(PermissionError):
    """Raised when an MCP caller explicitly references a `reference_id` owned by another project."""

    code = "CROSS_PROJECT_TOOL_ACCESS_DENIED"


def resolve_active_upload_dir() -> Path:
    """Resolve active upload directory honoring runtime config, test overrides, and env vars."""
    from app.routers import datasets as datasets_router_mod

    cfg_dir = Path(app_config.UPLOAD_DIR)
    ds_dir = Path(datasets_router_mod.UPLOAD_DIR)
    default_dir = app_config.BASE_DIR / "uploads"
    if ds_dir != default_dir and cfg_dir == default_dir:
        return ds_dir
    env_dir = (os.environ.get("ICDE_UPLOAD_DIR") or "").strip()
    if env_dir and cfg_dir == default_dir:
        return Path(env_dir)
    return cfg_dir


def build_reference_summary(doc: ReferenceDocument) -> ReferenceDocumentSummary:
    return ReferenceDocumentSummary(
        id=doc.id,
        project_id=doc.project_id,
        filename=doc.filename,
        title=doc.title,
        file_type=doc.file_type,  # type: ignore[arg-type]
        file_size=max(0, int(doc.file_size or 0)),
        sha256=doc.sha256,
        page_count=doc.page_count,
        section_count=max(0, int(doc.section_count or 0)),
        char_count=max(0, int(doc.char_count or 0)),
        has_text_layer=bool(doc.has_text_layer),
        parse_status=doc.parse_status,  # type: ignore[arg-type]
        parse_warning=doc.parse_warning,
        created_at=doc.created_at,
        updated_at=doc.updated_at or doc.created_at,
    )


def build_reference_detail(
    doc: ReferenceDocument,
    sections: Sequence[ReferenceSection],
) -> ReferenceDocumentDetail:
    ordered_sections = sorted(sections, key=lambda s: s.section_index)
    toc = [
        ReferenceTocItem(
            section_id=sec.id,
            section_index=sec.section_index,
            heading_level=max(1, min(6, int(sec.heading_level or 1))),
            section_number=sec.section_number,
            heading_title=sec.heading_title,
            section_path=sec.section_path,
            page_start=sec.page_start,
            page_end=sec.page_end,
            char_count=max(0, int(sec.char_count or len(sec.content or ""))),
        )
        for sec in ordered_sections
    ]
    sec_items = [
        ReferenceSectionResponse(
            id=sec.id,
            reference_id=sec.reference_id,
            project_id=sec.project_id,
            section_index=sec.section_index,
            heading_level=max(1, min(6, int(sec.heading_level or 1))),
            section_number=sec.section_number,
            heading_title=sec.heading_title,
            section_path=sec.section_path,
            page_start=sec.page_start,
            page_end=sec.page_end,
            content=sec.content,
            char_count=max(0, int(sec.char_count or len(sec.content or ""))),
        )
        for sec in ordered_sections
    ]
    summary = build_reference_summary(doc)
    return ReferenceDocumentDetail(
        **summary.model_dump(),
        toc=toc,
        sections=sec_items,
    )


def format_page_badge(page_start: Optional[int], page_end: Optional[int]) -> Optional[str]:
    if page_start is None and page_end is None:
        return None
    if page_start is not None and (page_end is None or page_end == page_start):
        return f"p.{page_start}"
    if page_start is None and page_end is not None:
        return f"p.{page_end}"
    return f"pp.{page_start}-{page_end}"


def search_project_references_bm25(
    db: Session,
    *,
    project_id: str,
    query: str,
    reference_id: Optional[str] = None,
    filename: Optional[str] = None,
    top_k: int = DEFAULT_TOP_K,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
    strict_cross_project_error: bool = False,
    scrub_output: bool = True,
) -> ReferenceSearchResponse:
    """
    Execute pure local Okapi BM25 clause retrieval strictly confined to `project_id`.
    """
    clamped_top_k = max(1, min(MAX_TOP_K, int(top_k)))
    clamped_budget = max(200, min(HARD_MAX_TOTAL_CHARS, int(max_total_chars)))

    target_docs: List[ReferenceDocument] = []
    norm_ref_id = (reference_id or "").strip() or None
    norm_filename = (filename or "").strip() or None

    if norm_ref_id is not None:
        doc = db.query(ReferenceDocument).filter(ReferenceDocument.id == norm_ref_id).first()
        if doc is None:
            raise ReferenceNotFoundInProjectError(
                f"REFERENCE_NOT_FOUND: Reference document '{norm_ref_id}' not found in active project."
            )
        if doc.project_id != project_id:
            if strict_cross_project_error:
                raise CrossProjectReferenceError(
                    f"CROSS_PROJECT_TOOL_ACCESS_DENIED: Reference '{norm_ref_id}' does not belong "
                    f"to bound project '{project_id}'."
                )
            raise ReferenceNotFoundInProjectError(
                f"REFERENCE_NOT_FOUND: Reference document '{norm_ref_id}' not found in active project."
            )
        target_docs = [doc]
    elif norm_filename is not None:
        candidate_name = norm_filename
        if candidate_name.lower().startswith("@references/"):
            candidate_name = candidate_name[len("@references/") :].strip()
        if not is_valid_reference_basename(candidate_name):
            raise ReferenceNotFoundInProjectError(
                "REFERENCE_NOT_FOUND: Invalid reference filename."
            )
        matched_docs = (
            db.query(ReferenceDocument)
            .filter(
                ReferenceDocument.project_id == project_id,
                func.lower(ReferenceDocument.filename) == candidate_name.lower(),
            )
            .order_by(ReferenceDocument.created_at.desc(), ReferenceDocument.id.asc())
            .all()
        )
        if not matched_docs:
            raise ReferenceNotFoundInProjectError(
                f"REFERENCE_NOT_FOUND: Reference '{candidate_name}' not found in active project."
            )
        target_docs = matched_docs
    else:
        target_docs = (
            db.query(ReferenceDocument)
            .filter(ReferenceDocument.project_id == project_id)
            .order_by(ReferenceDocument.created_at.asc(), ReferenceDocument.id.asc())
            .all()
        )

    degraded_refs = [doc.filename for doc in target_docs if not doc.has_text_layer]
    searchable_doc_ids = [doc.id for doc in target_docs if doc.has_text_layer]
    docs_by_id: Dict[str, Tuple[int, ReferenceDocument]] = {
        doc.id: (order_idx, doc) for order_idx, doc in enumerate(target_docs)
    }

    indexable_sections: List[IndexableReferenceSection] = []
    if searchable_doc_ids:
        sec_rows = (
            db.query(ReferenceSection)
            .filter(
                ReferenceSection.project_id == project_id,
                ReferenceSection.reference_id.in_(searchable_doc_ids),
            )
            .order_by(ReferenceSection.reference_id.asc(), ReferenceSection.section_index.asc())
            .all()
        )
        for sec in sec_rows:
            meta = docs_by_id.get(sec.reference_id)
            if meta is None:
                continue
            doc_order, parent_doc = meta
            indexable_sections.append(
                IndexableReferenceSection(
                    section_id=sec.id,
                    reference_id=sec.reference_id,
                    filename=parent_doc.filename,
                    document_title=parent_doc.title,
                    section_index=sec.section_index,
                    heading_level=sec.heading_level,
                    section_number=sec.section_number,
                    heading_title=sec.heading_title,
                    section_path=sec.section_path,
                    page_start=sec.page_start,
                    page_end=sec.page_end,
                    content=sec.content,
                    doc_order=doc_order,
                )
            )
        indexable_sections.sort(key=lambda item: (item.doc_order, item.section_index))

    ranked = rank_reference_sections_bm25(
        indexable_sections,
        query,
        top_k=clamped_top_k,
        max_total_chars=clamped_budget,
    )

    def _maybe_scrub(val: str) -> str:
        return SecretScrubber.scrub_string(val) if scrub_output else val

    hits: List[ReferenceSearchHit] = []
    total_chars = 0
    for hit in ranked:
        safe_excerpt = _maybe_scrub(hit.excerpt)
        hits.append(
            ReferenceSearchHit(
                section_id=hit.section_id,
                reference_id=hit.reference_id,
                filename=_maybe_scrub(hit.filename),
                document_title=_maybe_scrub(hit.document_title),
                section_index=hit.section_index,
                heading_level=hit.heading_level,
                section_number=_maybe_scrub(hit.section_number) if hit.section_number else None,
                heading_title=_maybe_scrub(hit.heading_title),
                section_path=_maybe_scrub(hit.section_path),
                page_start=hit.page_start,
                page_end=hit.page_end,
                score=hit.score,
                excerpt=safe_excerpt,
                char_count=len(safe_excerpt),
            )
        )
        total_chars += len(safe_excerpt)

    warning_msg: Optional[str] = None
    if degraded_refs:
        if len(target_docs) == 1 and not target_docs[0].has_text_layer:
            warning_msg = target_docs[0].parse_warning or NO_TEXT_LAYER_PDF_WARNING
        else:
            joined_names = ", ".join(degraded_refs[:5])
            warning_msg = (
                f"Skipped {len(degraded_refs)} reference(s) without an embedded text layer "
                f"({joined_names}); external OCR is disabled."
            )

    return ReferenceSearchResponse(
        project_id=project_id,
        query=_maybe_scrub(query),
        reference_id=norm_ref_id,
        top_k=clamped_top_k,
        max_total_chars=clamped_budget,
        total_chars_returned=total_chars,
        hit_count=len(hits),
        hits=hits,
        degraded_references=[_maybe_scrub(name) for name in degraded_refs],
        warning=_maybe_scrub(warning_msg) if warning_msg else None,
    )


def is_valid_reference_basename(candidate: str) -> bool:
    """
    Return True iff `candidate` is a non-empty, separator-free single filename
    (no `/`, `\\`, or ASCII control characters, and not `.` or `..` or leading/trailing `..`).
    Allows valid internal consecutive dots such as `SYN_v1..2.md`.
    """
    if not candidate:
        return False
    if "/" in candidate or "\\" in candidate:
        return False
    if (
        candidate in {".", ".."}
        or candidate.startswith("..")
        or candidate.endswith("..")
    ):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return False
    return True


def extract_inline_reference_filenames(message: str) -> List[str]:
    """Extract unique `@references/<filename>` mentions from a chat message in appearance order."""
    if not message or "@references/" not in message.lower():
        return []
    found: List[str] = []
    seen_lower: set[str] = set()
    for match in _INLINE_REF_MENTION_RE.finditer(message):
        raw_token = match.group(1).strip()
        if not raw_token:
            continue
        trimmed_non_dot = raw_token.rstrip(",;:!?\"')]>}。，；：！？")
        if trimmed_non_dot in {".", ".."} or trimmed_non_dot.endswith(("/.", "/..", "\\.", "\\..")):
            candidate = trimmed_non_dot
        else:
            candidate = trimmed_non_dot.rstrip(".,;:!?\"')]>}。，；：！？")
        if not candidate:
            candidate = trimmed_non_dot
        if not candidate:
            continue
        key = candidate.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            found.append(candidate)
    return found


def strip_inline_reference_mentions(message: str) -> str:
    """Remove `@references/<filename>` tokens from `message` to yield the clean clinical BM25 query."""
    if not message:
        return ""
    stripped = re.sub(r"@references/[^\s,;:\)\]\}>\"'”’\?！!。]+", " ", message, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", stripped).strip()


def resolve_chat_reference_documents(
    db: Session,
    *,
    project_id: str,
    message: str,
    mentions: Optional[Sequence[object]] = None,
) -> List[ReferenceDocument]:
    """
    Validate and resolve all `@references` referenced either via structured `MentionRef(type='reference')`
    or inline `@references/<filename>` tokens in `message`.

    Fails closed (`ReferenceNotFoundInProjectError` -> HTTP 404) if ANY cited reference does not
    belong to `project_id` or does not exist.
    """
    resolved_docs: List[ReferenceDocument] = []
    seen_doc_ids: set[str] = set()

    for mention in mentions or []:
        m_type = getattr(mention, "type", None)
        m_id = (getattr(mention, "id", None) or "").strip()
        m_path = (getattr(mention, "path", None) or "").strip()
        if m_type != "reference":
            continue

        doc: Optional[ReferenceDocument] = None
        if m_id:
            doc = db.query(ReferenceDocument).filter(ReferenceDocument.id == m_id).first()
            if doc is not None and doc.project_id != project_id:
                raise ReferenceNotFoundInProjectError(
                    "REFERENCE_NOT_FOUND: Referenced document does not exist in active project."
                )
        if doc is None and m_path.lower().startswith("@references/"):
            fname = m_path[len("@references/") :].strip()
            if not is_valid_reference_basename(fname):
                raise ReferenceNotFoundInProjectError(
                    "REFERENCE_NOT_FOUND: Invalid reference path in @references mention."
                )
            doc = (
                db.query(ReferenceDocument)
                .filter(
                    ReferenceDocument.project_id == project_id,
                    func.lower(ReferenceDocument.filename) == fname.lower(),
                )
                .order_by(ReferenceDocument.created_at.desc())
                .first()
            )
        if doc is None or doc.project_id != project_id:
            raise ReferenceNotFoundInProjectError(
                "REFERENCE_NOT_FOUND: Referenced document does not exist in active project."
            )
        if doc.id not in seen_doc_ids:
            seen_doc_ids.add(doc.id)
            resolved_docs.append(doc)

    inline_filenames = extract_inline_reference_filenames(message)
    for fname in inline_filenames:
        if not is_valid_reference_basename(fname):
            raise ReferenceNotFoundInProjectError(
                "REFERENCE_NOT_FOUND: Invalid reference path in @references mention."
            )
        doc = (
            db.query(ReferenceDocument)
            .filter(
                ReferenceDocument.project_id == project_id,
                func.lower(ReferenceDocument.filename) == fname.lower(),
            )
            .order_by(ReferenceDocument.created_at.desc())
            .first()
        )
        if doc is None:
            raise ReferenceNotFoundInProjectError(
                f"REFERENCE_NOT_FOUND: Reference '@references/{fname}' not found in active project."
            )
        if doc.id not in seen_doc_ids:
            seen_doc_ids.add(doc.id)
            resolved_docs.append(doc)

    return resolved_docs


def retrieve_cited_clauses_for_chat(
    db: Session,
    *,
    project_id: str,
    message: str,
    reference_docs: Sequence[ReferenceDocument],
    top_k: int = DEFAULT_TOP_K,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
) -> Tuple[List[ReferenceSearchHit], List[str]]:
    """
    Run pure local Okapi BM25 across `reference_docs` against the user's `message`.
    Returns `(scrubbed_hits, degraded_warnings)` strictly within `max_total_chars`.
    """
    if not reference_docs:
        return [], []

    clean_query = strip_inline_reference_mentions(message) or message
    degraded_warnings: List[str] = []
    searchable_docs: List[ReferenceDocument] = []

    for doc in reference_docs:
        if doc.project_id != project_id:
            continue
        if not doc.has_text_layer:
            warn = doc.parse_warning or NO_TEXT_LAYER_PDF_WARNING
            degraded_warnings.append(
                SecretScrubber.scrub_string(f"[Reference: {doc.filename}] {warn}")
            )
        else:
            searchable_docs.append(doc)

    if not searchable_docs:
        return [], degraded_warnings

    searchable_ids = [d.id for d in searchable_docs]
    docs_by_id = {d.id: (idx, d) for idx, d in enumerate(searchable_docs)}
    sec_rows = (
        db.query(ReferenceSection)
        .filter(
            ReferenceSection.project_id == project_id,
            ReferenceSection.reference_id.in_(searchable_ids),
        )
        .order_by(ReferenceSection.reference_id.asc(), ReferenceSection.section_index.asc())
        .all()
    )
    indexable: List[IndexableReferenceSection] = []
    for sec in sec_rows:
        meta = docs_by_id.get(sec.reference_id)
        if meta is None:
            continue
        doc_order, parent_doc = meta
        indexable.append(
            IndexableReferenceSection(
                section_id=sec.id,
                reference_id=sec.reference_id,
                filename=parent_doc.filename,
                document_title=parent_doc.title,
                section_index=sec.section_index,
                heading_level=sec.heading_level,
                section_number=sec.section_number,
                heading_title=sec.heading_title,
                section_path=sec.section_path,
                page_start=sec.page_start,
                page_end=sec.page_end,
                content=sec.content,
                doc_order=doc_order,
            )
        )
    indexable.sort(key=lambda item: (item.doc_order, item.section_index))

    clamped_budget = max(200, min(HARD_MAX_TOTAL_CHARS, int(max_total_chars)))
    ranked = rank_reference_sections_bm25(
        indexable,
        clean_query,
        top_k=max(1, min(MAX_TOP_K, int(top_k))),
        max_total_chars=clamped_budget,
    )

    hits: List[ReferenceSearchHit] = []
    if ranked:
        for r in ranked:
            safe_excerpt = SecretScrubber.scrub_string(r.excerpt)
            hits.append(
                ReferenceSearchHit(
                    section_id=r.section_id,
                    reference_id=r.reference_id,
                    filename=SecretScrubber.scrub_string(r.filename),
                    document_title=SecretScrubber.scrub_string(r.document_title),
                    section_index=r.section_index,
                    heading_level=r.heading_level,
                    section_number=(
                        SecretScrubber.scrub_string(r.section_number) if r.section_number else None
                    ),
                    heading_title=SecretScrubber.scrub_string(r.heading_title),
                    section_path=SecretScrubber.scrub_string(r.section_path),
                    page_start=r.page_start,
                    page_end=r.page_end,
                    score=r.score,
                    excerpt=safe_excerpt,
                    char_count=len(safe_excerpt),
                )
            )
    else:
        # Generic overview prompt with zero lexical overlap: supply bounded opening section(s)
        remaining = clamped_budget
        for sec_item in indexable[: min(2, len(indexable))]:
            if remaining < 80:
                break
            excerpt = SecretScrubber.scrub_string(
                build_focused_excerpt(sec_item.content, [], max_chars=min(1200, remaining))
            )
            if not excerpt:
                continue
            hits.append(
                ReferenceSearchHit(
                    section_id=sec_item.section_id,
                    reference_id=sec_item.reference_id,
                    filename=SecretScrubber.scrub_string(sec_item.filename),
                    document_title=SecretScrubber.scrub_string(sec_item.document_title),
                    section_index=sec_item.section_index,
                    heading_level=sec_item.heading_level,
                    section_number=(
                        SecretScrubber.scrub_string(sec_item.section_number)
                        if sec_item.section_number
                        else None
                    ),
                    heading_title=SecretScrubber.scrub_string(sec_item.heading_title),
                    section_path=SecretScrubber.scrub_string(sec_item.section_path),
                    page_start=sec_item.page_start,
                    page_end=sec_item.page_end,
                    score=0.0,
                    excerpt=excerpt,
                    char_count=len(excerpt),
                )
            )
            remaining -= len(excerpt)

    return hits, degraded_warnings


def format_citation_header(hit: ReferenceSearchHit) -> str:
    page_badge = format_page_badge(hit.page_start, hit.page_end)
    if page_badge:
        return f"[Reference: {hit.filename} | Section: {hit.section_path} | Page: {page_badge}]"
    return f"[Reference: {hit.filename} | Section: {hit.section_path}]"


def format_grounded_degraded_reference_reply(
    hits: Sequence[ReferenceSearchHit],
    degraded_warnings: Sequence[str],
) -> str:
    """
    Build a deterministic, 100% grounded citation response when running without a configured
    cloud LLM provider key — quotes ONLY verbatim local BM25 reference clauses and never
    fabricates clinical trial statistics.
    """
    lines: List[str] = [
        "Local BM25 Reference Retrieval (Grounded Clauses — Zero Fabricated Statistics):"
    ]
    for warn in degraded_warnings:
        lines.append(f"\n- {warn}")

    if hits:
        for hit in hits:
            lines.append(f"\n{format_citation_header(hit)}\n{hit.excerpt}")
    elif not degraded_warnings:
        lines.append(
            "\nNo matching clauses were found in the cited reference document(s) for this query."
        )

    return SecretScrubber.scrub_string("\n".join(lines))
