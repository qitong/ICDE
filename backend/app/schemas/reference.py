"""Pydantic schemas for clinical Protocol & SAP `references/` documents and local BM25 search."""

from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

ReferenceFileType = Literal["md", "txt", "pdf", "docx", "json"]
ReferenceParseStatus = Literal["parsed", "no_text_layer", "error"]


class ReferenceDocumentSummary(BaseModel):
    """Lightweight metadata summary for a project-scoped reference document (excludes host paths & body text)."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    project_id: str
    filename: str
    title: str
    file_type: ReferenceFileType
    file_size: int = Field(..., ge=0)
    sha256: str
    page_count: Optional[int] = Field(default=None, ge=0)
    section_count: int = Field(..., ge=0)
    char_count: int = Field(..., ge=0)
    has_text_layer: bool
    parse_status: ReferenceParseStatus
    parse_warning: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ReferenceTocItem(BaseModel):
    """Chapter / clause outline entry for `ReferenceReaderView` left TOC navigation."""

    model_config = ConfigDict(extra="forbid")

    section_id: str
    section_index: int = Field(..., ge=0)
    heading_level: int = Field(..., ge=1, le=6)
    section_number: Optional[str] = None
    heading_title: str
    section_path: str
    page_start: Optional[int] = Field(default=None, ge=1)
    page_end: Optional[int] = Field(default=None, ge=1)
    char_count: int = Field(..., ge=0)


class ReferenceSectionResponse(BaseModel):
    """Full structured chapter/clause section returned for reading in `ReferenceReaderView`."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: str
    reference_id: str
    project_id: str
    section_index: int = Field(..., ge=0)
    heading_level: int = Field(..., ge=1, le=6)
    section_number: Optional[str] = None
    heading_title: str
    section_path: str
    page_start: Optional[int] = Field(default=None, ge=1)
    page_end: Optional[int] = Field(default=None, ge=1)
    content: str
    char_count: int = Field(..., ge=0)


class ReferenceDocumentDetail(ReferenceDocumentSummary):
    """Detailed reference document response including ordered TOC and structured sections."""

    toc: List[ReferenceTocItem] = Field(default_factory=list)
    sections: List[ReferenceSectionResponse] = Field(default_factory=list)


class ReferenceSearchRequest(BaseModel):
    """Request payload for pure local deterministic Okapi BM25 clause search."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(..., min_length=1)
    query: str = Field(..., min_length=1, max_length=1000)
    reference_id: Optional[str] = None
    top_k: int = Field(default=5, ge=1, le=10)
    max_total_chars: int = Field(default=4000, ge=200, le=8000)


class ReferenceSearchHit(BaseModel):
    """Ranked BM25 clause match with bounded excerpt and chapter/page citation."""

    model_config = ConfigDict(extra="forbid")

    section_id: str
    reference_id: str
    filename: str
    document_title: str
    section_index: int = Field(..., ge=0)
    heading_level: int = Field(..., ge=1, le=6)
    section_number: Optional[str] = None
    heading_title: str
    section_path: str
    page_start: Optional[int] = Field(default=None, ge=1)
    page_end: Optional[int] = Field(default=None, ge=1)
    score: float = Field(..., ge=0.0)
    excerpt: str
    char_count: int = Field(..., ge=0)


class ReferenceSearchResponse(BaseModel):
    """Bounded local BM25 search response across one or all references in a project."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    query: str
    reference_id: Optional[str] = None
    top_k: int
    max_total_chars: int
    total_chars_returned: int = Field(..., ge=0)
    hit_count: int = Field(..., ge=0)
    hits: List[ReferenceSearchHit] = Field(default_factory=list)
    degraded_references: List[str] = Field(default_factory=list)
    warning: Optional[str] = None
