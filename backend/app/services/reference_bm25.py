"""
Pure local deterministic Okapi BM25 retrieval engine for clinical Protocol & SAP sections
(`PIS-F15` / `qitong/ICDE#15`).

Guarantees:
1. Zero external network, cloud Embedding, vector DB, or OCR calls.
2. Hybrid English/alphanumeric clinical tokenizer (`fas`, `itt`, `exclusion`, `hba1c`, `3.1`)
   + Chinese/CJK unigrams & adjacent bigrams (`全分析集` -> `全`, `分`, `析`, `集`, `全分`, `分析`, `析集`).
3. Okapi BM25 (`k1 = 1.5`, `b = 0.75`) with positive smoothed IDF
   `log(1 + (N - df + 0.5) / (df + 0.5))` and `2x` weight boost for matches in
   `heading_title` / `section_path` / `section_number`.
4. Strict `top_k` (`1..10`, default `5`) and `max_total_chars` (default `4,000`, hard cap `8,000`)
   budget enforcement with deterministic tie-breaking.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Dict, List, Optional, Sequence, Tuple

BM25_K1: float = 1.5
BM25_B: float = 0.75
HEADING_TOKEN_WEIGHT: int = 2
DEFAULT_TOP_K: int = 5
MAX_TOP_K: int = 10
DEFAULT_MAX_TOTAL_CHARS: int = 4000
HARD_MAX_TOTAL_CHARS: int = 8000

_ASCII_CLINICAL_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[._\-][a-z0-9]+)*|[a-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_ENGLISH_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "with",
        "what",
        "which",
        "who",
        "how",
        "please",
        "show",
        "tell",
        "about",
    }
)


@dataclass(frozen=True)
class IndexableReferenceSection:
    """In-memory projection of a project-scoped `ReferenceSection` + parent document metadata."""

    section_id: str
    reference_id: str
    filename: str
    document_title: str
    section_index: int
    heading_level: int
    section_number: Optional[str]
    heading_title: str
    section_path: str
    page_start: Optional[int]
    page_end: Optional[int]
    content: str
    doc_order: int = 0


@dataclass(frozen=True)
class RankedReferenceHit:
    """Deterministic BM25 hit bounded by `top_k` and `max_total_chars`."""

    section_id: str
    reference_id: str
    filename: str
    document_title: str
    section_index: int
    heading_level: int
    section_number: Optional[str]
    heading_title: str
    section_path: str
    page_start: Optional[int]
    page_end: Optional[int]
    score: float
    excerpt: str
    char_count: int


def tokenize_clinical_hybrid(text: str, *, drop_stopwords: bool = False) -> List[str]:
    """
    Tokenize mixed English + Chinese/CJK clinical text deterministically:
    - Lowercase ASCII alphanumeric & dotted/hyphenated tokens (`3.1` -> `3.1`, `3`, `1`;
      `fas-pop` -> `fas-pop`, `fas`, `pop`; `hba1c` -> `hba1c`).
    - CJK contiguous runs emit every single character (unigram) AND every adjacent 2-char bigram.
    """
    if not text:
        return []

    lowered = text.lower()
    tokens: List[str] = []

    for m in _ASCII_CLINICAL_TOKEN_RE.finditer(lowered):
        tok = m.group(0).strip("._-")
        if not tok:
            continue
        if not (drop_stopwords and tok in _ENGLISH_STOPWORDS):
            tokens.append(tok)
        if any(sep in tok for sep in (".", "_", "-")):
            for sub in re.split(r"[._\-]+", tok):
                if sub and sub != tok and not (drop_stopwords and sub in _ENGLISH_STOPWORDS):
                    tokens.append(sub)

    for cjk_match in _CJK_RUN_RE.finditer(lowered):
        run = cjk_match.group(0)
        run_len = len(run)
        for ch in run:
            tokens.append(ch)
        for idx in range(run_len - 1):
            tokens.append(run[idx : idx + 2])

    return tokens


def build_focused_excerpt(
    content: str,
    query_tokens: Sequence[str],
    *,
    max_chars: int,
) -> str:
    """
    Return `content` verbatim when `len(content) <= max_chars`; otherwise extract a window
    centered around the earliest high-signal query token match.
    """
    cleaned = content.strip()
    if max_chars <= 0 or not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned

    lower_text = cleaned.lower()
    best_pos: Optional[int] = None
    # Prefer longer tokens (e.g., bigrams / clinical terms) when centering snippet window
    sorted_q = sorted(set(query_tokens), key=lambda t: (-len(t), t))
    for tok in sorted_q:
        pos = lower_text.find(tok)
        if pos != -1:
            best_pos = pos
            break

    if best_pos is None or best_pos < max_chars // 2:
        prefix = cleaned[: max(1, max_chars - 3)].rstrip()
        return f"{prefix}..."

    half = max(20, (max_chars - 6) // 2)
    start = max(0, best_pos - half)
    end = min(len(cleaned), start + max_chars - 6)
    if end - start < max_chars - 6:
        start = max(0, end - (max_chars - 6))

    snippet = cleaned[start:end].strip()
    if start > 0:
        snippet = "..." + snippet
    if end < len(cleaned):
        snippet = snippet + "..."
    return snippet[:max_chars]


def rank_reference_sections_bm25(
    sections: Sequence[IndexableReferenceSection],
    query: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
) -> List[RankedReferenceHit]:
    """
    Score `sections` against `query` using pure local Okapi BM25 (`k1=1.5, b=0.75`) with
    `2x` heading/path token boost, returning at most `top_k` hits within `max_total_chars`.
    """
    if not sections:
        return []

    clamped_top_k = max(1, min(MAX_TOP_K, int(top_k)))
    clamped_char_budget = max(200, min(HARD_MAX_TOTAL_CHARS, int(max_total_chars)))

    query_tokens = tokenize_clinical_hybrid(query, drop_stopwords=True)
    if not query_tokens:
        query_tokens = tokenize_clinical_hybrid(query, drop_stopwords=False)
    if not query_tokens:
        return []

    query_tf = Counter(query_tokens)
    unique_query_terms = list(query_tf.keys())

    n_docs = len(sections)
    doc_term_freqs: List[Counter[str]] = []
    doc_lengths: List[int] = []
    df_counts: Dict[str, int] = {term: 0 for term in unique_query_terms}

    for sec in sections:
        heading_header = " ".join(
            part
            for part in (sec.section_number or "", sec.heading_title, sec.section_path)
            if part
        )
        heading_tokens = tokenize_clinical_hybrid(heading_header, drop_stopwords=False)
        body_tokens = tokenize_clinical_hybrid(sec.content, drop_stopwords=False)

        tf = Counter(body_tokens)
        for h_tok in heading_tokens:
            tf[h_tok] += HEADING_TOKEN_WEIGHT

        doc_len = len(body_tokens) + HEADING_TOKEN_WEIGHT * len(heading_tokens)
        doc_term_freqs.append(tf)
        doc_lengths.append(max(1, doc_len))

        for q_term in unique_query_terms:
            if tf.get(q_term, 0) > 0:
                df_counts[q_term] += 1

    avgdl = sum(doc_lengths) / max(1, n_docs)

    idf_map: Dict[str, float] = {}
    for term, df in df_counts.items():
        if df <= 0:
            idf_map[term] = 0.0
        else:
            # Positive smoothed Okapi IDF so single-section documents still score > 0 on exact match
            idf_map[term] = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    scored: List[Tuple[float, int, int, IndexableReferenceSection]] = []
    for idx, sec in enumerate(sections):
        tf = doc_term_freqs[idx]
        dl = doc_lengths[idx]
        norm_denom_base = BM25_K1 * (1.0 - BM25_B + BM25_B * (dl / max(1.0, avgdl)))

        score = 0.0
        for q_term, q_weight in query_tf.items():
            f = tf.get(q_term, 0)
            if f <= 0:
                continue
            idf = idf_map[q_term]
            term_bm25 = idf * ((f * (BM25_K1 + 1.0)) / (f + norm_denom_base))
            # Mildly prioritize longer bigrams / multi-char clinical terms over single CJK characters
            length_boost = 1.25 if len(q_term) >= 2 else 0.65
            score += term_bm25 * length_boost * (1.0 + 0.1 * (q_weight - 1))

        if score > 0.0:
            scored.append((score, sec.doc_order, sec.section_index, sec))

    # Sort descending by BM25 score, then deterministically by (doc_order, section_index, section_id)
    scored.sort(key=lambda item: (-round(item[0], 8), item[1], item[2], item[3].section_id))

    hits: List[RankedReferenceHit] = []
    remaining_chars = clamped_char_budget

    for raw_score, _, _, sec in scored:
        if len(hits) >= clamped_top_k or remaining_chars < 60:
            break

        excerpt = build_focused_excerpt(
            sec.content,
            unique_query_terms,
            max_chars=remaining_chars,
        )
        if not excerpt:
            continue

        hits.append(
            RankedReferenceHit(
                section_id=sec.section_id,
                reference_id=sec.reference_id,
                filename=sec.filename,
                document_title=sec.document_title,
                section_index=sec.section_index,
                heading_level=sec.heading_level,
                section_number=sec.section_number,
                heading_title=sec.heading_title,
                section_path=sec.section_path,
                page_start=sec.page_start,
                page_end=sec.page_end,
                score=round(raw_score, 6),
                excerpt=excerpt,
                char_count=len(excerpt),
            )
        )
        remaining_chars -= len(excerpt)

    return hits
