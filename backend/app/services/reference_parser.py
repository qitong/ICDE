"""
Hardened multi-format validator, heading-aware clinical parser, and `0o444` immutable disk
persistence service for project-scoped `references/` documents (`PIS-F15` / `qitong/ICDE#15`).

Supported formats: `.md`, `.txt`, `.pdf` (embedded text layer via pure-Python `pypdf`), `.docx`
(stdlib `zipfile` + XXE/macro/ZIP-bomb hardened OOXML parser), and `.json` (strictly validated
CDISC USDM v4.0 digital protocol JSON via `usdm_parser.py`).
Zero external network, cloud Embedding, or vision/OCR calls.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Dict, List, Optional, Sequence, Tuple
import uuid
import xml.etree.ElementTree as ET
import zipfile

from pypdf import PdfReader

from app.services.usdm_parser import (
    UsdmValidationError,
    parse_usdm_v4_bytes,
    render_usdm_searchable_sections,
)

ALLOWED_REFERENCE_EXTENSIONS = frozenset({".md", ".txt", ".pdf", ".docx", ".json"})
FORBIDDEN_EXECUTABLE_EXTENSIONS = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".com",
        ".msi",
        ".scr",
        ".bat",
        ".cmd",
        ".ps1",
        ".psm1",
        ".vbs",
        ".vbe",
        ".js",
        ".cjs",
        ".mjs",
        ".jse",
        ".wsf",
        ".wsh",
        ".sh",
        ".bash",
        ".zsh",
        ".dash",
        ".ksh",
        ".csh",
        ".fish",
        ".py",
        ".pyc",
        ".pyo",
        ".pyw",
        ".pl",
        ".pm",
        ".rb",
        ".php",
        ".lua",
        ".jar",
        ".war",
        ".class",
        ".apk",
        ".app",
        ".dmg",
        ".pkg",
        ".deb",
        ".rpm",
        ".elf",
        ".run",
        ".out",
        ".html",
        ".htm",
        ".xhtml",
        ".svg",
        ".hta",
        ".chm",
        ".lnk",
        ".reg",
        ".inf",
        ".cpl",
        ".docm",
        ".dotm",
        ".xlsm",
        ".pptm",
        ".ts",
        ".vba",
        ".ocx",
    }
)
FORBIDDEN_INNER_EXECUTABLE_EXTENSIONS = FORBIDDEN_EXECUTABLE_EXTENSIONS

MAX_REFERENCE_UPLOAD_BYTES: int = 20 * 1024 * 1024  # 20 MB
MAX_PDF_PAGES: int = 500
MAX_DOCX_ZIP_ENTRIES: int = 500
MAX_DOCX_UNCOMPRESSED_BYTES: int = 25 * 1024 * 1024  # 25 MB
MAX_DOCX_EXPANSION_RATIO: float = 100.0
DOCX_RATIO_CHECK_THRESHOLD_BYTES: int = 512 * 1024  # 512 KB
MAX_SECTION_CHARS: int = 1500

REFERENCE_FILE_LOCK_MODE = stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH  # 0o444
REFERENCE_DIR_LOCK_MODE = (
    stat.S_IRUSR
    | stat.S_IXUSR
    | stat.S_IRGRP
    | stat.S_IXGRP
    | stat.S_IROTH
    | stat.S_IXOTH
)  # 0o555

NO_TEXT_LAYER_PDF_WARNING = (
    "No embedded text layer detected in this PDF (likely a scanned or image-only document). "
    "External/cloud OCR is disabled by ICDE local data governance; please upload a text-layer "
    "PDF, DOCX, or Markdown version for clause search and @references citation."
)
EMPTY_TEXT_REFERENCE_WARNING = (
    "No extractable clause text was found in this reference document. "
    "Upload a populated Protocol or SAP document to enable TOC navigation and BM25 citation."
)

_MACH_O_MAGICS = frozenset(
    {
        b"\xfe\xed\xfa\xce",
        b"\xce\xfa\xed\xfe",
        b"\xfe\xed\xfa\xcf",
        b"\xcf\xfa\xed\xfe",
        b"\xca\xfe\xba\xbe",
        b"\xbe\xba\xfe\xca",
    }
)

_SCRIPT_SHEBANG_TOKENS = (
    b"sh",
    b"bash",
    b"zsh",
    b"dash",
    b"ksh",
    b"python",
    b"perl",
    b"ruby",
    b"node",
    b"deno",
    b"bun",
    b"php",
    b"lua",
    b"awk",
    b"pwsh",
    b"powershell",
    b"/bin/",
    b"/usr/",
    b"env ",
)

_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_UNSAFE_FILENAME_CHARS_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff ]+")
_MD_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*#*\s*$")
_DOTTED_HEADING_RE = re.compile(
    r"^\s*(\d{1,2}(?:\.\d{1,3}){1,4})[\.\)]?\s+([A-Za-z\u4e00-\u9fff(\[][^\n]{1,120}?)\s*$"
)
_TOP_NUMBERED_HEADING_RE = re.compile(
    r"^\s*(\d{1,2})[\.\)]\s+([A-Z\u4e00-\u9fff][^\n]{1,100}?)\s*$"
)
_SECTION_KEYWORD_HEADING_RE = re.compile(
    r"^\s*((?:Section|Chapter|Appendix)\s+[A-Z0-9]+(?:\.\d+)*)[:\.\-\s]+([^\n]{2,110}?)\s*$",
    re.IGNORECASE,
)
_CJK_CHAPTER_HEADING_RE = re.compile(
    r"^\s*(第[一二三四五六七八九十百零\d]+[章节部分篇条]|[一二三四五六七八九十]+[、\.])\s*([^\n]{1,100}?)\s*$"
)
_LEADING_SECTION_NUM_RE = re.compile(
    r"^(?:Section\s+)?(\d{1,2}(?:\.\d{1,3}){0,4}|第[一二三四五六七八九十百零\d]+[章节部分篇条])[\.\):：\s\-]+(.+)$",
    re.IGNORECASE,
)


class ReferenceValidationError(ValueError):
    """Structured fail-closed error raised BEFORE persisting invalid or malicious uploads."""

    def __init__(self, detail: str, *, code: str = "INVALID_REFERENCE_UPLOAD", status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class ParsedSectionDraft:
    """Intermediate extracted chapter/clause section prior to ORM creation."""

    section_index: int
    heading_level: int
    section_number: Optional[str]
    heading_title: str
    section_path: str
    page_start: Optional[int]
    page_end: Optional[int]
    content: str
    char_count: int


@dataclass(frozen=True)
class ParsedReferenceResult:
    """Validated and parsed reference document metadata + structured bounded sections."""

    safe_filename: str
    title: str
    file_type: str
    file_size: int
    sha256: str
    page_count: Optional[int]
    section_count: int
    char_count: int
    has_text_layer: bool
    parse_status: str
    parse_warning: Optional[str]
    sections: List[ParsedSectionDraft]


@dataclass
class _RawBlock:
    """Line or paragraph unit tagged with optional explicit heading level and 1-based page."""

    text: str
    page_no: Optional[int] = None
    explicit_heading_level: Optional[int] = None


def sanitize_reference_filename(raw_filename: Optional[str]) -> Tuple[str, str]:
    """
    Validate and sanitize an uploaded reference filename.
    Returns `(safe_filename, normalized_file_type)` where `normalized_file_type` is in
    `{"md", "txt", "pdf", "docx", "json"}`, or raises `ReferenceValidationError(400)`.
    """
    if raw_filename is None:
        raise ReferenceValidationError(
            "INVALID_REFERENCE_FILENAME: Reference filename is required.",
            code="INVALID_REFERENCE_FILENAME",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_filename):
        raise ReferenceValidationError(
            "INVALID_REFERENCE_FILENAME: NUL or ASCII control character in filename is forbidden.",
            code="INVALID_REFERENCE_FILENAME",
        )
    if "/" in raw_filename or "\\" in raw_filename:
        raise ReferenceValidationError(
            "INVALID_REFERENCE_FILENAME: Path separators or traversal segments in filename are forbidden.",
            code="INVALID_REFERENCE_FILENAME",
        )

    basename = raw_filename.strip()
    if (
        not basename
        or basename in (".", "..")
        or basename.startswith("..")
        or basename.endswith("..")
    ):
        raise ReferenceValidationError(
            "INVALID_REFERENCE_FILENAME: Empty or directory-traversal reference filename.",
            code="INVALID_REFERENCE_FILENAME",
        )

    dot_idx = basename.rfind(".")
    if dot_idx <= 0:
        raise ReferenceValidationError(
            f"UNSUPPORTED_REFERENCE_EXTENSION: Filename '{basename}' must end with "
            f".md, .txt, .pdf, .docx, or .json (CDISC USDM v4.0).",
            code="UNSUPPORTED_REFERENCE_EXTENSION",
        )

    raw_stem = basename[:dot_idx].strip()
    ext = basename[dot_idx:].lower()
    if ext not in ALLOWED_REFERENCE_EXTENSIONS:
        if ext in FORBIDDEN_EXECUTABLE_EXTENSIONS:
            raise ReferenceValidationError(
                f"EXECUTABLE_REFERENCE_FORBIDDEN: Disallowed executable, script, or active format '{ext}'.",
                code="EXECUTABLE_REFERENCE_FORBIDDEN",
            )
        raise ReferenceValidationError(
            f"UNSUPPORTED_REFERENCE_EXTENSION: Unsupported extension '{ext}'. "
            f"Allowed formats: .md, .txt, .pdf, .docx, .json (CDISC USDM v4.0).",
            code="UNSUPPORTED_REFERENCE_EXTENSION",
        )

    # Inspect EVERY inner dot-separated suffix segment between first dot and final extension
    # (blocks e.g. SYN_script.py.md, evil.sh.pdf, macro.exe.docx, archive.docm.docx while
    # allowing benign versioned names like SYNTH_SAP_v1.2.md and SYN_v1..2.md).
    dot_segments = basename.split(".")
    for inner_seg in dot_segments[1:-1]:
        norm_seg = inner_seg.strip().lower()
        if norm_seg and f".{norm_seg}" in FORBIDDEN_EXECUTABLE_EXTENSIONS:
            raise ReferenceValidationError(
                f"EXECUTABLE_REFERENCE_FORBIDDEN: Double-extension executable/script filename '{basename}' is forbidden.",
                code="EXECUTABLE_REFERENCE_FORBIDDEN",
            )

    cleaned_stem = _UNSAFE_FILENAME_CHARS_RE.sub("_", raw_stem).strip(" ._")
    if not cleaned_stem:
        cleaned_stem = "reference_doc"
    cleaned_stem = re.sub(r"\s+", "_", cleaned_stem)[:180]
    safe_filename = f"{cleaned_stem}{ext}"
    return safe_filename, ext.lstrip(".")


def _assert_not_binary_executable_magic(raw_bytes: bytes) -> None:
    """Reject PE/MZ, ELF, and Mach-O binary headers regardless of filename extension."""
    if len(raw_bytes) >= 2 and raw_bytes[:2] == b"MZ":
        raise ReferenceValidationError(
            "EXECUTABLE_REFERENCE_FORBIDDEN: Windows PE/MZ executable binary detected.",
            code="EXECUTABLE_REFERENCE_FORBIDDEN",
        )
    if len(raw_bytes) >= 4 and raw_bytes[:4] == b"\x7fELF":
        raise ReferenceValidationError(
            "EXECUTABLE_REFERENCE_FORBIDDEN: Linux ELF executable binary detected.",
            code="EXECUTABLE_REFERENCE_FORBIDDEN",
        )
    if len(raw_bytes) >= 4 and raw_bytes[:4] in _MACH_O_MAGICS:
        # Note: 0xCAFEBABE is shared by Mach-O universal fat binary and Java .class bytecode; both are forbidden executables!
        raise ReferenceValidationError(
            "EXECUTABLE_REFERENCE_FORBIDDEN: Mach-O / bytecode executable binary detected.",
            code="EXECUTABLE_REFERENCE_FORBIDDEN",
        )


def _assert_no_script_shebang(raw_bytes: bytes) -> None:
    """Reject `#!` script interpreter shebang payloads (including leading BOM/whitespace) disguised as references."""
    probe = raw_bytes[3:] if raw_bytes.startswith(b"\xef\xbb\xbf") else raw_bytes
    stripped_probe = probe.lstrip(b" \t\r\n\x0b\x0c")
    if not stripped_probe.startswith(b"#!"):
        return
    first_line = stripped_probe.split(b"\n", 1)[0].split(b"\r", 1)[0].lower()
    if (
        any(tok in first_line for tok in _SCRIPT_SHEBANG_TOKENS)
        or b"/" in first_line
        or b"\\" in first_line
    ):
        raise ReferenceValidationError(
            "EXECUTABLE_REFERENCE_FORBIDDEN: Script shebang interpreter header detected.",
            code="EXECUTABLE_REFERENCE_FORBIDDEN",
        )
    raise ReferenceValidationError(
        "EXECUTABLE_REFERENCE_FORBIDDEN: Executable shebang header '#!' is forbidden.",
        code="EXECUTABLE_REFERENCE_FORBIDDEN",
    )


def _decode_and_validate_plain_text(raw_bytes: bytes) -> str:
    """
    Validate `.md` / `.txt` raw bytes:
    - Reject NUL bytes (`\\x00`), binary executables, and `#!` script shebangs (even after leading whitespace).
    - Require clean UTF-8 (or valid clinical GB18030 text free of binary control bytes).
    """
    if b"\x00" in raw_bytes:
        raise ReferenceValidationError(
            "BINARY_DISGUISE_FORBIDDEN: Binary NUL byte detected in text reference document.",
            code="BINARY_DISGUISE_FORBIDDEN",
        )
    _assert_no_script_shebang(raw_bytes)

    if not raw_bytes:
        return ""

    decoded: Optional[str] = None
    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            candidate = raw_bytes.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ReferenceValidationError(
                "INVALID_REFERENCE_ENCODING: Text reference must be valid UTF-8 or GB18030 clinical text.",
                code="INVALID_REFERENCE_ENCODING",
            ) from exc
        if "\ufffd" in candidate:
            raise ReferenceValidationError(
                "INVALID_REFERENCE_ENCODING: Text reference contains undecodable binary sequences.",
                code="INVALID_REFERENCE_ENCODING",
            )
        decoded = candidate

    if decoded.lstrip().startswith("#!"):
        raise ReferenceValidationError(
            "EXECUTABLE_REFERENCE_FORBIDDEN: Executable shebang header '#!' is forbidden.",
            code="EXECUTABLE_REFERENCE_FORBIDDEN",
        )

    # Reject unexpected C0/C1 binary control characters
    for ch in decoded:
        code_pt = ord(ch)
        if code_pt < 32 and ch not in ("\n", "\r", "\t", "\f"):
            raise ReferenceValidationError(
                "BINARY_DISGUISE_FORBIDDEN: Binary control characters detected in text reference.",
                code="BINARY_DISGUISE_FORBIDDEN",
            )
        if 0x7F <= code_pt <= 0x9F:
            raise ReferenceValidationError(
                "BINARY_DISGUISE_FORBIDDEN: Non-printable binary control bytes detected in text reference.",
                code="BINARY_DISGUISE_FORBIDDEN",
            )

    return decoded.replace("\r\n", "\n").replace("\r", "\n")


def _assert_safe_xml_bytes(xml_bytes: bytes, entry_name: str) -> ET.Element:
    """
    Inspect raw OOXML bytes BEFORE `ET.fromstring` to reject `<!DOCTYPE` and `<!ENTITY`
    declarations (100% immune to XXE and billion-laughs entity expansion).
    """
    if len(xml_bytes) > MAX_DOCX_UNCOMPRESSED_BYTES:
        raise ReferenceValidationError(
            f"DOCX_ARCHIVE_LIMIT_EXCEEDED: XML part '{entry_name}' exceeds uncompressed byte budget.",
            code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
        )

    upper_raw = xml_bytes.upper()
    if b"<!DOCTYPE" in upper_raw or b"<!ENTITY" in upper_raw:
        raise ReferenceValidationError(
            f"XML_ENTITY_FORBIDDEN: DTD / XML entity declarations are forbidden in '{entry_name}'.",
            code="XML_ENTITY_FORBIDDEN",
        )

    try:
        decoded_xml = xml_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            decoded_xml = xml_bytes.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ReferenceValidationError(
                f"INVALID_DOCX_STRUCTURE: Malformed XML encoding in '{entry_name}'.",
                code="INVALID_DOCX_STRUCTURE",
            ) from exc

    upper_decoded = decoded_xml.upper()
    if "<!DOCTYPE" in upper_decoded or "<!ENTITY" in upper_decoded:
        raise ReferenceValidationError(
            f"XML_ENTITY_FORBIDDEN: DTD / XML entity declarations are forbidden in '{entry_name}'.",
            code="XML_ENTITY_FORBIDDEN",
        )

    try:
        return ET.fromstring(decoded_xml.encode("utf-8"))
    except ET.ParseError as exc:
        raise ReferenceValidationError(
            f"INVALID_DOCX_STRUCTURE: Malformed XML in '{entry_name}': {exc}",
            code="INVALID_DOCX_STRUCTURE",
        ) from exc


def _read_zip_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    remaining_budget: int,
) -> Tuple[bytes, int]:
    """Stream-read a ZIP entry enforcing actual decompressed byte ceiling (defeats spoofed ZipInfo headers)."""
    chunks: List[bytes] = []
    read_total = 0
    with zf.open(info, "r") as fp:
        while True:
            buf = fp.read(65536)
            if not buf:
                break
            read_total += len(buf)
            if read_total > remaining_budget:
                raise ReferenceValidationError(
                    "DOCX_ARCHIVE_LIMIT_EXCEEDED: DOCX decompressed payload exceeds 25 MB safety budget.",
                    code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
                )
            if (
                read_total >= DOCX_RATIO_CHECK_THRESHOLD_BYTES
                and info.compress_size > 0
                and (read_total / max(1, info.compress_size)) > MAX_DOCX_EXPANSION_RATIO
            ):
                raise ReferenceValidationError(
                    "DOCX_ARCHIVE_LIMIT_EXCEEDED: Suspicious ZIP compression ratio detected in DOCX upload.",
                    code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
                )
            chunks.append(buf)
    return b"".join(chunks), remaining_budget - read_total


def _extract_docx_style_heading_levels(styles_root: Optional[ET.Element]) -> Dict[str, int]:
    """Map Word `styleId` -> heading level `1..6` from `word/styles.xml`."""
    mapping: Dict[str, int] = {}
    for lvl in range(1, 7):
        mapping[f"heading{lvl}"] = lvl
        mapping[f"heading {lvl}"] = lvl
        mapping[f"heading_{lvl}"] = lvl
        mapping[f"标题{lvl}"] = lvl
        mapping[f"标题 {lvl}"] = lvl

    if styles_root is None:
        return mapping

    for style_el in styles_root.findall(f".//{_WORD_NS}style"):
        style_id = (style_el.attrib.get(f"{_WORD_NS}styleId") or style_el.attrib.get("styleId") or "").strip()
        if not style_id:
            continue
        name_el = style_el.find(f"{_WORD_NS}name")
        style_name = ""
        if name_el is not None:
            style_name = (name_el.attrib.get(f"{_WORD_NS}val") or name_el.attrib.get("val") or "").strip()

        detected_level: Optional[int] = None
        for candidate in (style_id.lower(), style_name.lower()):
            m = re.match(r"^(?:heading|标题)[\s_\-]*([1-6])$", candidate)
            if m:
                detected_level = int(m.group(1))
                break
            if candidate in ("title", "标题"):
                detected_level = 1
                break

        if detected_level is None:
            outline_el = style_el.find(f".//{_WORD_NS}outlineLvl")
            if outline_el is not None:
                raw_lvl = outline_el.attrib.get(f"{_WORD_NS}val") or outline_el.attrib.get("val")
                if raw_lvl is not None and raw_lvl.isdigit():
                    lvl_num = int(raw_lvl) + 1
                    if 1 <= lvl_num <= 6:
                        detected_level = lvl_num

        if detected_level is not None:
            mapping[style_id.lower()] = detected_level

    return mapping


def _extract_docx_paragraph_text(p_el: ET.Element) -> str:
    parts: List[str] = []
    for elem in p_el.iter():
        tag = elem.tag
        if tag == f"{_WORD_NS}t" and elem.text:
            parts.append(elem.text)
        elif tag == f"{_WORD_NS}tab":
            parts.append("\t")
        elif tag in (f"{_WORD_NS}br", f"{_WORD_NS}cr"):
            parts.append("\n")
    return "".join(parts).strip()


_FORBIDDEN_DOCX_ENTRY_EXTENSIONS = FORBIDDEN_EXECUTABLE_EXTENSIONS | frozenset(
    {".bin", ".vba", ".ocx", ".mso", ".xla", ".xlam", ".ppa", ".ppam"}
)
_FORBIDDEN_DOCX_ENTRY_SUBSTRINGS = (
    "vbaproject",
    "vbadata",
    "vbadatas",
    "activex",
    "macrosheet",
    "macrosheets",
    "oleobject",
    "editdata.mso",
)
_FORBIDDEN_DOCX_CONTENT_TYPE_SUBSTRINGS = (
    "macroenabled",
    "vbaproject",
    "vbadata",
    "vbadatas",
    "activex",
    "oleobject",
    "macrosheet",
)
_FORBIDDEN_DOCX_REL_SUBSTRINGS = (
    "vbaproject",
    "vbadata",
    "vbadatas",
    "macro",
    "activex",
    "oleobject",
    "subdocument",
    "afchunk",
)
_FORBIDDEN_DOCX_URI_PREFIXES = (
    "file:",
    "javascript:",
    "vbscript:",
    "data:",
    "mhtml:",
    "jar:",
    "smb:",
    "ms-msdt:",
    "ms-officecmd:",
)


def _assert_safe_docx_entry_name(raw_entry_name: str) -> str:
    """
    Validate a ZIP entry path inside a `.docx` archive:
    - Reject traversal (`..`, leading `/`, NUL).
    - Reject archive-wide `.bin`, macro, ActiveX, OLE, or executable/script entries anywhere in the archive.
    Returns normalized lowercase forward-slash entry path.
    """
    entry_name = raw_entry_name.replace("\\", "/")
    lower_name = entry_name.lower()
    if "\x00" in entry_name or ".." in Path(entry_name).parts or entry_name.startswith("/"):
        raise ReferenceValidationError(
            "INVALID_DOCX_STRUCTURE: Unsafe path traversal entry inside DOCX archive.",
            code="INVALID_DOCX_STRUCTURE",
        )
    if any(tok in lower_name for tok in _FORBIDDEN_DOCX_ENTRY_SUBSTRINGS):
        raise ReferenceValidationError(
            f"MACRO_DOCX_FORBIDDEN: Active content or macro archive entry '{raw_entry_name}' is forbidden.",
            code="MACRO_DOCX_FORBIDDEN",
        )

    entry_base = lower_name.rstrip("/").split("/")[-1]
    if "." in entry_base:
        for seg in entry_base.split(".")[1:]:
            clean_seg = seg.strip()
            if clean_seg and f".{clean_seg}" in _FORBIDDEN_DOCX_ENTRY_EXTENSIONS:
                raise ReferenceValidationError(
                    f"MACRO_DOCX_FORBIDDEN: Binary or active archive entry '{raw_entry_name}' is forbidden.",
                    code="MACRO_DOCX_FORBIDDEN",
                )
    return lower_name


def _assert_safe_docx_content_types(ct_root: ET.Element, ct_bytes: bytes) -> None:
    """Reject macro-enabled, VBA, ActiveX, or OLE content types and part declarations in `[Content_Types].xml`."""
    ct_lower = ct_bytes.lower()
    if any(tok.encode("ascii") in ct_lower for tok in _FORBIDDEN_DOCX_CONTENT_TYPE_SUBSTRINGS):
        raise ReferenceValidationError(
            "MACRO_DOCX_FORBIDDEN: Macro-enabled or active OOXML content type is forbidden.",
            code="MACRO_DOCX_FORBIDDEN",
        )

    for elem in ct_root.iter():
        for attr_key, attr_val in elem.attrib.items():
            key_low = attr_key.split("}", 1)[-1].lower()
            val_low = (attr_val or "").strip().lower()
            if key_low == "contenttype" and any(
                tok in val_low for tok in _FORBIDDEN_DOCX_CONTENT_TYPE_SUBSTRINGS
            ):
                raise ReferenceValidationError(
                    "MACRO_DOCX_FORBIDDEN: Macro-enabled or active OOXML content type is forbidden.",
                    code="MACRO_DOCX_FORBIDDEN",
                )
            if key_low == "partname":
                norm_part = val_low.replace("\\", "/")
                if any(tok in norm_part for tok in _FORBIDDEN_DOCX_ENTRY_SUBSTRINGS):
                    raise ReferenceValidationError(
                        "MACRO_DOCX_FORBIDDEN: Forbidden macro/active part declared in [Content_Types].xml.",
                        code="MACRO_DOCX_FORBIDDEN",
                    )
                part_base = norm_part.rstrip("/").split("/")[-1]
                if "." in part_base:
                    for seg in part_base.split(".")[1:]:
                        clean_seg = seg.strip()
                        if clean_seg and f".{clean_seg}" in _FORBIDDEN_DOCX_ENTRY_EXTENSIONS:
                            raise ReferenceValidationError(
                                "MACRO_DOCX_FORBIDDEN: Forbidden binary/active part declared in [Content_Types].xml.",
                                code="MACRO_DOCX_FORBIDDEN",
                            )


def _assert_safe_docx_relationships(
    rels_root: ET.Element,
    entry_name: str,
    archive_names_lower: Sequence[str] | set[str],
) -> None:
    """
    Inspect every `<Relationship>` element in an OOXML `.rels` file and reject VBA macros,
    ActiveX, OLE objects, subdocuments, external/macro attached templates, `.bin`/executable
    targets, and dangerous external URI schemes (`file:`, `javascript:`, `vbscript:`, `data:`, UNC).
    """
    archive_set = set(archive_names_lower)
    for elem in rels_root.iter():
        local_tag = elem.tag.split("}", 1)[-1].lower()
        if local_tag != "relationship":
            continue
        attrs = {
            k.split("}", 1)[-1].lower(): (v or "").strip()
            for k, v in elem.attrib.items()
        }
        rel_type = attrs.get("type", "").lower()
        rel_target_raw = attrs.get("target", "").strip()
        rel_target_lower = rel_target_raw.lower()
        rel_target_mode = attrs.get("targetmode", "").lower()

        if any(tok in rel_type or tok in rel_target_lower for tok in _FORBIDDEN_DOCX_REL_SUBSTRINGS):
            raise ReferenceValidationError(
                f"MACRO_DOCX_FORBIDDEN: Forbidden active/macro relationship in '{entry_name}'.",
                code="MACRO_DOCX_FORBIDDEN",
            )

        compact_target = re.sub(r"[\s\x00-\x1f\x7f]+", "", rel_target_lower)
        if (
            compact_target.startswith(_FORBIDDEN_DOCX_URI_PREFIXES)
            or rel_target_raw.startswith("\\\\")
            or rel_target_raw.startswith("//")
        ):
            raise ReferenceValidationError(
                f"MACRO_DOCX_FORBIDDEN: Dangerous URI scheme or UNC target in '{entry_name}'.",
                code="MACRO_DOCX_FORBIDDEN",
            )

        if "attachedtemplate" in rel_type or "attachedtemplate" in rel_target_lower:
            internal_key = rel_target_lower.replace("\\", "/").lstrip("/")
            if (
                rel_target_mode == "external"
                or "://" in compact_target
                or compact_target.startswith(("http:", "https:", "ftp:"))
                or internal_key not in archive_set
            ):
                raise ReferenceValidationError(
                    f"MACRO_DOCX_FORBIDDEN: External or macro attachedTemplate relationship in '{entry_name}' is forbidden.",
                    code="MACRO_DOCX_FORBIDDEN",
                )

        target_path = (
            rel_target_lower.split("?", 1)[0]
            .split("#", 1)[0]
            .replace("\\", "/")
            .rstrip("/")
        )
        target_base = target_path.split("/")[-1]
        if "." in target_base:
            for seg in target_base.split(".")[1:]:
                clean_seg = seg.strip()
                if clean_seg and f".{clean_seg}" in _FORBIDDEN_DOCX_ENTRY_EXTENSIONS:
                    raise ReferenceValidationError(
                        f"MACRO_DOCX_FORBIDDEN: Forbidden relationship target '{rel_target_raw}' in '{entry_name}'.",
                        code="MACRO_DOCX_FORBIDDEN",
                    )


def _parse_docx_blocks(raw_bytes: bytes) -> List[_RawBlock]:
    """Validate and extract ordered heading/paragraph/table blocks from a `.docx` byte buffer."""
    if not raw_bytes:
        raise ReferenceValidationError(
            "EMPTY_BINARY_REFERENCE: Uploaded DOCX file is empty (0 bytes).",
            code="EMPTY_BINARY_REFERENCE",
        )
    _assert_no_script_shebang(raw_bytes)
    if not raw_bytes.startswith(b"PK\x03\x04"):
        raise ReferenceValidationError(
            "INVALID_DOCX_SIGNATURE: File does not start with a valid OOXML PK ZIP signature.",
            code="INVALID_DOCX_SIGNATURE",
        )

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ReferenceValidationError(
            f"INVALID_DOCX_STRUCTURE: Corrupted or invalid DOCX archive: {exc}",
            code="INVALID_DOCX_STRUCTURE",
        ) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) == 0 or len(infos) > MAX_DOCX_ZIP_ENTRIES:
            raise ReferenceValidationError(
                f"DOCX_ARCHIVE_LIMIT_EXCEEDED: DOCX archive entry count ({len(infos)}) exceeds safety bounds.",
                code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
            )

        declared_uncompressed = 0
        names_by_lower: Dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            lower_name = _assert_safe_docx_entry_name(info.filename)
            declared_uncompressed += max(0, int(info.file_size))
            if declared_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise ReferenceValidationError(
                    "DOCX_ARCHIVE_LIMIT_EXCEEDED: DOCX declared uncompressed size exceeds 25 MB limit.",
                    code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
                )
            if (
                info.file_size >= DOCX_RATIO_CHECK_THRESHOLD_BYTES
                and info.compress_size > 0
                and (info.file_size / max(1, info.compress_size)) > MAX_DOCX_EXPANSION_RATIO
            ):
                raise ReferenceValidationError(
                    "DOCX_ARCHIVE_LIMIT_EXCEEDED: DOCX entry exceeds maximum allowed compression ratio.",
                    code="DOCX_ARCHIVE_LIMIT_EXCEEDED",
                )
            names_by_lower[lower_name] = info

        if "word/document.xml" not in names_by_lower:
            raise ReferenceValidationError(
                "INVALID_DOCX_STRUCTURE: Archive is missing required 'word/document.xml' part.",
                code="INVALID_DOCX_STRUCTURE",
            )

        archive_names_set = set(names_by_lower.keys())

        # Verify actual decompressed byte budget, XXE safety, Content_Types, and .rels across ALL entries
        remaining_budget = MAX_DOCX_UNCOMPRESSED_BYTES
        cached_parts: Dict[str, bytes] = {}
        parsed_roots: Dict[str, ET.Element] = {}
        for info in infos:
            if info.is_dir():
                continue
            lower_name = info.filename.replace("\\", "/").lower()
            entry_bytes, remaining_budget = _read_zip_entry_bounded(zf, info, remaining_budget)
            if lower_name in ("[content_types].xml", "word/document.xml", "word/styles.xml"):
                cached_parts[lower_name] = entry_bytes
                parsed_roots[lower_name] = _assert_safe_xml_bytes(entry_bytes, info.filename)
            elif lower_name.endswith(".xml") or lower_name.endswith(".rels"):
                xml_root = _assert_safe_xml_bytes(entry_bytes, info.filename)
                if (
                    lower_name.endswith(".rels")
                    or xml_root.tag.split("}", 1)[-1].lower() == "relationships"
                ):
                    _assert_safe_docx_relationships(xml_root, info.filename, archive_names_set)

        if "[content_types].xml" in cached_parts:
            _assert_safe_docx_content_types(
                parsed_roots["[content_types].xml"],
                cached_parts["[content_types].xml"],
            )

        styles_root: Optional[ET.Element] = parsed_roots.get("word/styles.xml")
        style_levels = _extract_docx_style_heading_levels(styles_root)

        doc_root = parsed_roots["word/document.xml"]

    body_el = doc_root.find(f"{_WORD_NS}body")
    container = body_el if body_el is not None else doc_root

    blocks: List[_RawBlock] = []
    for child in list(container):
        if child.tag == f"{_WORD_NS}p":
            text = _extract_docx_paragraph_text(child)
            if not text:
                continue
            heading_lvl: Optional[int] = None
            ppr = child.find(f"{_WORD_NS}pPr")
            if ppr is not None:
                pstyle = ppr.find(f"{_WORD_NS}pStyle")
                if pstyle is not None:
                    style_val = (
                        pstyle.attrib.get(f"{_WORD_NS}val") or pstyle.attrib.get("val") or ""
                    ).strip().lower()
                    if style_val in style_levels:
                        heading_lvl = style_levels[style_val]
                    else:
                        m = re.match(r"^(?:heading|标题)[\s_\-]*([1-6])$", style_val)
                        if m:
                            heading_lvl = int(m.group(1))
                if heading_lvl is None:
                    outline = ppr.find(f"{_WORD_NS}outlineLvl")
                    if outline is not None:
                        raw_lvl = outline.attrib.get(f"{_WORD_NS}val") or outline.attrib.get("val")
                        if raw_lvl is not None and raw_lvl.isdigit():
                            cand_lvl = int(raw_lvl) + 1
                            if 1 <= cand_lvl <= 6:
                                heading_lvl = cand_lvl
            blocks.append(_RawBlock(text=text, explicit_heading_level=heading_lvl))
        elif child.tag == f"{_WORD_NS}tbl":
            table_rows: List[str] = []
            for tr in child.findall(f"{_WORD_NS}tr"):
                cells: List[str] = []
                for tc in tr.findall(f"{_WORD_NS}tc"):
                    cell_paras = [
                        _extract_docx_paragraph_text(p)
                        for p in tc.findall(f".//{_WORD_NS}p")
                    ]
                    cell_txt = " ".join(x for x in cell_paras if x).strip()
                    cells.append(cell_txt)
                if any(cells):
                    table_rows.append("| " + " | ".join(cells) + " |")
            if table_rows:
                blocks.append(_RawBlock(text="\n".join(table_rows)))

    return blocks


def _parse_pdf_blocks(raw_bytes: bytes) -> Tuple[List[_RawBlock], int]:
    """Validate `%PDF-` signature, decrypt status, page cap, and extract per-page text blocks."""
    if not raw_bytes:
        raise ReferenceValidationError(
            "EMPTY_BINARY_REFERENCE: Uploaded PDF file is empty (0 bytes).",
            code="EMPTY_BINARY_REFERENCE",
        )
    _assert_no_script_shebang(raw_bytes)
    if b"%PDF-" not in raw_bytes[:8]:
        raise ReferenceValidationError(
            "INVALID_PDF_SIGNATURE: File does not begin with a valid '%PDF-' header.",
            code="INVALID_PDF_SIGNATURE",
        )

    try:
        reader = PdfReader(io.BytesIO(raw_bytes), strict=False)
    except Exception as exc:
        raise ReferenceValidationError(
            f"CORRUPTED_OR_ENCRYPTED_REFERENCE: Unable to parse PDF structure: {exc}",
            code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
        ) from exc

    try:
        is_encrypted = bool(reader.is_encrypted)
    except Exception as exc:
        raise ReferenceValidationError(
            f"CORRUPTED_OR_ENCRYPTED_REFERENCE: Invalid PDF encryption dictionary: {exc}",
            code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
        ) from exc

    if is_encrypted:
        raise ReferenceValidationError(
            "CORRUPTED_OR_ENCRYPTED_REFERENCE: Encrypted or password-protected PDFs are not supported.",
            code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
        )

    try:
        page_count = len(reader.pages)
    except Exception as exc:
        raise ReferenceValidationError(
            f"CORRUPTED_OR_ENCRYPTED_REFERENCE: Corrupted PDF page tree: {exc}",
            code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
        ) from exc

    if page_count <= 0:
        raise ReferenceValidationError(
            "CORRUPTED_OR_ENCRYPTED_REFERENCE: PDF contains zero pages.",
            code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
        )
    if page_count > MAX_PDF_PAGES:
        raise ReferenceValidationError(
            f"PDF_PAGE_LIMIT_EXCEEDED: PDF has {page_count} pages (maximum allowed is {MAX_PDF_PAGES}).",
            code="PDF_PAGE_LIMIT_EXCEEDED",
        )

    blocks: List[_RawBlock] = []
    for idx in range(page_count):
        page_no = idx + 1
        try:
            page_text = reader.pages[idx].extract_text() or ""
        except Exception as exc:
            raise ReferenceValidationError(
                f"CORRUPTED_OR_ENCRYPTED_REFERENCE: Failed extracting PDF stream on page {page_no}: {exc}",
                code="CORRUPTED_OR_ENCRYPTED_REFERENCE",
            ) from exc

        normalized = page_text.replace("\r\n", "\n").replace("\r", "\n")
        for line in normalized.split("\n"):
            stripped = line.strip()
            if stripped:
                blocks.append(_RawBlock(text=stripped, page_no=page_no))

    return blocks, page_count


def _detect_heading_from_block(
    block: _RawBlock,
    *,
    allow_markdown_atx: bool,
) -> Optional[Tuple[int, Optional[str], str]]:
    """
    Detect whether `block` represents a chapter/clause heading.
    Returns `(heading_level 1..6, section_number | None, clean_heading_title)` or `None`.
    """
    text = block.text.strip()
    if not text or "\n" in text:
        if block.explicit_heading_level is not None and text:
            first_line = text.splitlines()[0].strip()
            sec_num, title_rest = _split_leading_section_number(first_line)
            return (max(1, min(6, block.explicit_heading_level)), sec_num, title_rest or first_line)
        return None

    if block.explicit_heading_level is not None:
        lvl = max(1, min(6, block.explicit_heading_level))
        sec_num, title_rest = _split_leading_section_number(text)
        return (lvl, sec_num, title_rest or text)

    if allow_markdown_atx:
        md_m = _MD_HEADING_RE.match(text)
        if md_m:
            lvl = max(1, min(6, len(md_m.group(1))))
            raw_heading = md_m.group(2).strip()
            sec_num, title_rest = _split_leading_section_number(raw_heading)
            return (lvl, sec_num, title_rest or raw_heading)

    # Heuristic headings for clinical protocols & SAPs (`.txt`, `.pdf`, unstyled `.docx`, `.md`)
    if len(text) > 130:
        return None

    dotted_m = _DOTTED_HEADING_RE.match(text)
    if dotted_m:
        sec_num = dotted_m.group(1)
        title_body = dotted_m.group(2).strip()
        if not title_body.endswith("."):
            depth = min(6, sec_num.count(".") + 1)
            return (depth, sec_num, title_body)

    sec_kw_m = _SECTION_KEYWORD_HEADING_RE.match(text)
    if sec_kw_m:
        sec_label = sec_kw_m.group(1).strip()
        title_body = sec_kw_m.group(2).strip()
        if not title_body.endswith("."):
            lvl = min(6, max(1, sec_label.count(".") + 1))
            return (lvl, sec_label, title_body)

    cjk_m = _CJK_CHAPTER_HEADING_RE.match(text)
    if cjk_m:
        sec_num = cjk_m.group(1).rstrip("、.").strip()
        title_body = cjk_m.group(2).strip()
        lvl = 1 if ("章" in sec_num or "篇" in sec_num or "部分" in sec_num) else 2
        return (lvl, sec_num, title_body or sec_num)

    top_m = _TOP_NUMBERED_HEADING_RE.match(text)
    if top_m:
        num_val = int(top_m.group(1))
        title_body = top_m.group(2).strip()
        if 1 <= num_val <= 30 and not title_body.endswith("."):
            return (1, str(num_val), title_body)

    return None


def _split_leading_section_number(heading_text: str) -> Tuple[Optional[str], str]:
    m = _LEADING_SECTION_NUM_RE.match(heading_text.strip())
    if not m:
        return None, heading_text.strip()
    sec_num = m.group(1).strip()
    rest = m.group(2).strip()
    return (sec_num, rest) if rest else (None, heading_text.strip())


def _format_display_heading(section_number: Optional[str], heading_title: str) -> str:
    if section_number:
        if heading_title.lower().startswith(section_number.lower()):
            return heading_title
        return f"{section_number} {heading_title}".strip()
    return heading_title.strip()


def _split_text_into_bounded_chunks(text: str, max_chars: int = MAX_SECTION_CHARS) -> List[str]:
    """
    Split section content cleanly along paragraph / line / sentence boundaries so every
    stored `ReferenceSection.content` is strictly `<= max_chars` characters.
    """
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", cleaned) if p.strip()]
    chunks: List[str] = []
    current_parts: List[str] = []
    current_len = 0

    def _flush_current() -> None:
        nonlocal current_parts, current_len
        if current_parts:
            chunks.append("\n\n".join(current_parts))
            current_parts = []
            current_len = 0

    for para in paragraphs:
        sep_len = 2 if current_parts else 0
        if current_len + sep_len + len(para) <= max_chars:
            current_parts.append(para)
            current_len += sep_len + len(para)
            continue

        _flush_current()
        if len(para) <= max_chars:
            current_parts.append(para)
            current_len = len(para)
            continue

        # Paragraph itself exceeds `max_chars`: split on lines/sentences, then hard slice
        sentences = [s.strip() for s in re.split(r"(?<=[。！？.!?;；\n])\s*", para) if s.strip()]
        buf = ""
        for sent in sentences:
            if len(sent) > max_chars:
                if buf:
                    chunks.append(buf)
                    buf = ""
                for start in range(0, len(sent), max_chars):
                    chunks.append(sent[start : start + max_chars])
            elif not buf:
                buf = sent
            elif len(buf) + 1 + len(sent) <= max_chars:
                buf = f"{buf} {sent}"
            else:
                chunks.append(buf)
                buf = sent
        if buf:
            chunks.append(buf)

    _flush_current()
    return chunks


def _build_sections_from_blocks(
    blocks: Sequence[_RawBlock],
    *,
    fallback_title: str,
    allow_markdown_atx: bool,
) -> Tuple[str, List[ParsedSectionDraft]]:
    """Convert ordered blocks into hierarchical, `<= 1,500`-char `ParsedSectionDraft` items."""
    raw_sections: List[Dict[str, object]] = []
    heading_stack: Dict[int, str] = {}
    inferred_doc_title: Optional[str] = None

    current: Optional[Dict[str, object]] = None
    in_fenced_code = False

    def _finalize_open_section() -> None:
        nonlocal current
        if current is None:
            return
        lines_list: List[str] = current["lines"]  # type: ignore[assignment]
        body = "\n".join(lines_list).strip()
        display_hdr = str(current["display_heading"])
        if not body:
            # Keep heading-only sections navigable in TOC with their heading text
            body = display_hdr
        current["body"] = body
        raw_sections.append(current)
        current = None

    for block in blocks:
        stripped_line = block.text.strip()
        if allow_markdown_atx and stripped_line.startswith("```"):
            in_fenced_code = not in_fenced_code

        heading_info = (
            None
            if in_fenced_code
            else _detect_heading_from_block(block, allow_markdown_atx=allow_markdown_atx)
        )

        if heading_info is not None:
            _finalize_open_section()
            lvl, sec_num, h_title = heading_info
            display_heading = _format_display_heading(sec_num, h_title)
            if inferred_doc_title is None and lvl == 1:
                inferred_doc_title = display_heading

            for existing_lvl in [k for k in heading_stack.keys() if k >= lvl]:
                del heading_stack[existing_lvl]
            heading_stack[lvl] = display_heading
            sec_path = " > ".join(heading_stack[k] for k in sorted(heading_stack.keys()))

            current = {
                "heading_level": lvl,
                "section_number": sec_num,
                "heading_title": h_title,
                "display_heading": display_heading,
                "section_path": sec_path,
                "page_start": block.page_no,
                "page_end": block.page_no,
                "lines": [],
            }
        else:
            if current is None:
                if not stripped_line:
                    continue
                current = {
                    "heading_level": 1,
                    "section_number": None,
                    "heading_title": fallback_title,
                    "display_heading": fallback_title,
                    "section_path": fallback_title,
                    "page_start": block.page_no,
                    "page_end": block.page_no,
                    "lines": [block.text],
                }
            else:
                lines_list = current["lines"]  # type: ignore[assignment]
                lines_list.append(block.text)
                if block.page_no is not None:
                    if current["page_start"] is None:
                        current["page_start"] = block.page_no
                    current["page_end"] = block.page_no

    _finalize_open_section()

    doc_title = inferred_doc_title or (
        str(raw_sections[0]["display_heading"]) if raw_sections else fallback_title
    )

    drafts: List[ParsedSectionDraft] = []
    sec_idx = 0
    for item in raw_sections:
        body_text = str(item.get("body") or "").strip()
        sub_chunks = _split_text_into_bounded_chunks(body_text, max_chars=MAX_SECTION_CHARS)
        if not sub_chunks:
            continue
        total_parts = len(sub_chunks)
        base_title = str(item["heading_title"])
        base_path = str(item["section_path"])
        lvl = int(item["heading_level"])  # type: ignore[arg-type]
        sec_num = item["section_number"]  # type: ignore[assignment]
        p_start = item["page_start"]  # type: ignore[assignment]
        p_end = item["page_end"]  # type: ignore[assignment]

        for part_no, chunk_text in enumerate(sub_chunks, start=1):
            if total_parts > 1 and part_no > 1:
                part_title = f"{base_title} (Part {part_no}/{total_parts})"
                part_path = f"{base_path} (Part {part_no}/{total_parts})"
            else:
                part_title = base_title
                part_path = base_path

            drafts.append(
                ParsedSectionDraft(
                    section_index=sec_idx,
                    heading_level=lvl,
                    section_number=sec_num,  # type: ignore[arg-type]
                    heading_title=part_title[:512],
                    section_path=part_path,
                    page_start=p_start,  # type: ignore[arg-type]
                    page_end=p_end,  # type: ignore[arg-type]
                    content=chunk_text,
                    char_count=len(chunk_text),
                )
            )
            sec_idx += 1

    return doc_title[:255], drafts


def validate_and_parse_reference_bytes(
    *,
    filename: Optional[str],
    raw_bytes: bytes,
) -> ParsedReferenceResult:
    """
    Validate raw uploaded bytes strictly BEFORE writing to disk, then parse into
    heading-aware bounded `ParsedSectionDraft` sections.
    """
    safe_filename, file_type = sanitize_reference_filename(filename)

    file_size = len(raw_bytes)
    if file_size > MAX_REFERENCE_UPLOAD_BYTES:
        raise ReferenceValidationError(
            f"REFERENCE_FILE_TOO_LARGE: Reference upload ({file_size} bytes) exceeds 20 MB limit.",
            code="REFERENCE_FILE_TOO_LARGE",
        )

    # Global binary executable header check across all extensions
    _assert_not_binary_executable_magic(raw_bytes)

    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    fallback_title = Path(safe_filename).stem.replace("_", " ").strip() or safe_filename

    if file_type in ("md", "txt"):
        decoded_text = _decode_and_validate_plain_text(raw_bytes)
        if not decoded_text.strip():
            return ParsedReferenceResult(
                safe_filename=safe_filename,
                title=fallback_title[:255],
                file_type=file_type,
                file_size=file_size,
                sha256=sha256_hex,
                page_count=None,
                section_count=0,
                char_count=0,
                has_text_layer=False,
                parse_status="no_text_layer",
                parse_warning=EMPTY_TEXT_REFERENCE_WARNING,
                sections=[],
            )

        blocks = [_RawBlock(text=line) for line in decoded_text.split("\n")]
        doc_title, sections = _build_sections_from_blocks(
            blocks,
            fallback_title=fallback_title,
            allow_markdown_atx=(file_type == "md"),
        )
        total_chars = sum(s.char_count for s in sections)
        return ParsedReferenceResult(
            safe_filename=safe_filename,
            title=doc_title,
            file_type=file_type,
            file_size=file_size,
            sha256=sha256_hex,
            page_count=None,
            section_count=len(sections),
            char_count=total_chars,
            has_text_layer=len(sections) > 0 and total_chars > 0,
            parse_status="parsed" if sections else "no_text_layer",
            parse_warning=None if sections else EMPTY_TEXT_REFERENCE_WARNING,
            sections=sections,
        )

    if file_type == "pdf":
        pdf_blocks, page_count = _parse_pdf_blocks(raw_bytes)
        if not pdf_blocks:
            return ParsedReferenceResult(
                safe_filename=safe_filename,
                title=fallback_title[:255],
                file_type="pdf",
                file_size=file_size,
                sha256=sha256_hex,
                page_count=page_count,
                section_count=0,
                char_count=0,
                has_text_layer=False,
                parse_status="no_text_layer",
                parse_warning=NO_TEXT_LAYER_PDF_WARNING,
                sections=[],
            )

        doc_title, sections = _build_sections_from_blocks(
            pdf_blocks,
            fallback_title=fallback_title,
            allow_markdown_atx=False,
        )
        total_chars = sum(s.char_count for s in sections)
        if not sections or total_chars == 0:
            return ParsedReferenceResult(
                safe_filename=safe_filename,
                title=fallback_title[:255],
                file_type="pdf",
                file_size=file_size,
                sha256=sha256_hex,
                page_count=page_count,
                section_count=0,
                char_count=0,
                has_text_layer=False,
                parse_status="no_text_layer",
                parse_warning=NO_TEXT_LAYER_PDF_WARNING,
                sections=[],
            )

        return ParsedReferenceResult(
            safe_filename=safe_filename,
            title=doc_title,
            file_type="pdf",
            file_size=file_size,
            sha256=sha256_hex,
            page_count=page_count,
            section_count=len(sections),
            char_count=total_chars,
            has_text_layer=True,
            parse_status="parsed",
            parse_warning=None,
            sections=sections,
        )

    if file_type == "docx":
        docx_blocks = _parse_docx_blocks(raw_bytes)
        if not docx_blocks:
            return ParsedReferenceResult(
                safe_filename=safe_filename,
                title=fallback_title[:255],
                file_type="docx",
                file_size=file_size,
                sha256=sha256_hex,
                page_count=None,
                section_count=0,
                char_count=0,
                has_text_layer=False,
                parse_status="no_text_layer",
                parse_warning=EMPTY_TEXT_REFERENCE_WARNING,
                sections=[],
            )

        doc_title, sections = _build_sections_from_blocks(
            docx_blocks,
            fallback_title=fallback_title,
            allow_markdown_atx=True,
        )
        total_chars = sum(s.char_count for s in sections)
        return ParsedReferenceResult(
            safe_filename=safe_filename,
            title=doc_title,
            file_type="docx",
            file_size=file_size,
            sha256=sha256_hex,
            page_count=None,
            section_count=len(sections),
            char_count=total_chars,
            has_text_layer=len(sections) > 0 and total_chars > 0,
            parse_status="parsed" if sections else "no_text_layer",
            parse_warning=None if sections else EMPTY_TEXT_REFERENCE_WARNING,
            sections=sections,
        )

    if file_type == "json":
        _assert_no_script_shebang(raw_bytes)
        try:
            usdm_doc = parse_usdm_v4_bytes(raw_bytes, fallback_title=fallback_title)
        except UsdmValidationError as exc:
            raise ReferenceValidationError(
                exc.detail,
                code=exc.code,
                status_code=exc.status_code,
            ) from exc

        rendered_blocks = render_usdm_searchable_sections(usdm_doc)
        drafts: List[ParsedSectionDraft] = []
        sec_idx = 0
        for lvl, sec_num, h_title, sec_path, body_text in rendered_blocks:
            sub_chunks = _split_text_into_bounded_chunks(body_text, max_chars=MAX_SECTION_CHARS)
            total_parts = len(sub_chunks)
            for part_no, chunk_text in enumerate(sub_chunks, start=1):
                part_title = (
                    f"{h_title} (Part {part_no}/{total_parts})"
                    if total_parts > 1 and part_no > 1
                    else h_title
                )
                part_path = (
                    f"{sec_path} (Part {part_no}/{total_parts})"
                    if total_parts > 1 and part_no > 1
                    else sec_path
                )
                drafts.append(
                    ParsedSectionDraft(
                        section_index=sec_idx,
                        heading_level=lvl,
                        section_number=sec_num,
                        heading_title=part_title[:512],
                        section_path=part_path,
                        page_start=None,
                        page_end=None,
                        content=chunk_text,
                        char_count=len(chunk_text),
                    )
                )
                sec_idx += 1

        total_chars = sum(s.char_count for s in drafts)
        return ParsedReferenceResult(
            safe_filename=safe_filename,
            title=usdm_doc.title,
            file_type="json",
            file_size=file_size,
            sha256=sha256_hex,
            page_count=None,
            section_count=len(drafts),
            char_count=total_chars,
            has_text_layer=len(drafts) > 0 and total_chars > 0,
            parse_status="parsed",
            parse_warning=usdm_doc.parse_warning,
            sections=drafts,
        )

    raise ReferenceValidationError(
        f"UNSUPPORTED_REFERENCE_EXTENSION: Unsupported reference format '{file_type}'.",
        code="UNSUPPORTED_REFERENCE_EXTENSION",
    )


def _validate_path_segment_id(raw_id: str, label: str) -> str:
    cleaned = (raw_id or "").strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or cleaned in (".", "..")
        or ".." in cleaned
    ):
        raise ReferenceValidationError(
            f"INVALID_REFERENCE_SCOPE: Unsafe {label} identifier.",
            code="INVALID_REFERENCE_SCOPE",
        )
    return cleaned


def persist_locked_reference_file(
    *,
    upload_dir: Path,
    project_id: str,
    reference_id: str,
    safe_filename: str,
    raw_bytes: bytes,
) -> Path:
    """
    Persist validated reference bytes under `<upload_dir>/references/<project_id>/<reference_id>/<safe_filename>`,
    enforcing `0o444` file read-only lock and `0o555` reference directory read-only lock.
    """
    safe_pid = _validate_path_segment_id(project_id, "project_id")
    safe_rid = _validate_path_segment_id(reference_id, "reference_id")
    upload_root = Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(upload_dir)))))
    ref_dir = (upload_root / "references" / safe_pid / safe_rid).resolve()
    if not ref_dir.is_relative_to(upload_root):
        raise ReferenceValidationError(
            "INVALID_REFERENCE_SCOPE: Reference storage path escapes upload root.",
            code="INVALID_REFERENCE_SCOPE",
        )

    ref_dir.mkdir(parents=True, exist_ok=False)
    target_file = ref_dir / safe_filename
    tmp_file = ref_dir / f".tmp.{uuid.uuid4().hex}"

    try:
        fd = os.open(str(tmp_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        closed = False
        try:
            view = memoryview(raw_bytes)
            offset = 0
            while offset < len(view):
                written = os.write(fd, view[offset:])
                if written <= 0:
                    raise OSError("Short write while saving reference document")
                offset += written
            os.fsync(fd)
            os.close(fd)
            closed = True
            os.replace(str(tmp_file), str(target_file))
        finally:
            if not closed:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if os.path.lexists(str(tmp_file)):
                try:
                    os.unlink(str(tmp_file))
                except OSError:
                    pass

        os.chmod(str(target_file), REFERENCE_FILE_LOCK_MODE)
        os.chmod(str(ref_dir), REFERENCE_DIR_LOCK_MODE)
        return target_file
    except Exception:
        unlock_and_remove_reference_directory(ref_dir, upload_dir=upload_root)
        raise


def unlock_and_remove_reference_directory(
    ref_dir_or_file: Path,
    *,
    upload_dir: Path,
) -> None:
    """
    Safely unlock `0o555`/`0o444` modes on a confined reference directory under `upload_dir`
    and remove it plus any empty `references/<project_id>` / `references` ancestor folders.
    """
    upload_root = Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(upload_dir)))))
    candidate = Path(os.path.abspath(os.path.expanduser(os.fspath(ref_dir_or_file))))
    if candidate.is_file() or (not candidate.is_dir() and candidate.parent.name != safe_root_name(upload_root)):
        # `ReferenceDocument.file_path` points to `<ref_id>/<filename>`; its parent is `<ref_id>/`
        if candidate.parent != upload_root and (upload_root / "references") in candidate.parents:
            if candidate.is_file() or not candidate.exists():
                if candidate.parent != (upload_root / "references") and candidate.parent.parent != (
                    upload_root / "references"
                ):
                    candidate = candidate.parent

    if not os.path.lexists(str(candidate)):
        cleanup_empty_reference_ancestors(upload_root)
        return

    resolved = Path(os.path.realpath(str(candidate)))
    refs_root = upload_root / "references"
    if resolved == upload_root or resolved == refs_root or not resolved.is_relative_to(refs_root):
        return

    if os.path.islink(str(candidate)):
        return

    if resolved.is_dir():
        os.chmod(str(resolved), 0o700)
        for root, dirs, files in os.walk(str(resolved)):
            for dname in dirs:
                dp = os.path.join(root, dname)
                if not os.path.islink(dp):
                    try:
                        os.chmod(dp, 0o700)
                    except OSError:
                        pass
            for fname in files:
                fp = os.path.join(root, fname)
                if not os.path.islink(fp):
                    try:
                        os.chmod(fp, 0o600)
                    except OSError:
                        pass
        shutil.rmtree(str(resolved))
    elif resolved.is_file():
        parent = resolved.parent
        try:
            os.chmod(str(parent), 0o700)
            os.chmod(str(resolved), 0o600)
        except OSError:
            pass
        resolved.unlink(missing_ok=True)

    cleanup_empty_reference_ancestors(upload_root)


def safe_root_name(upload_root: Path) -> str:
    return upload_root.name


def cleanup_empty_reference_ancestors(upload_dir: Path) -> None:
    """Remove empty `<upload_dir>/references/<project_id>` and `<upload_dir>/references` folders."""
    upload_root = Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(upload_dir)))))
    refs_root = upload_root / "references"
    if not refs_root.exists() or os.path.islink(str(refs_root)) or not refs_root.is_dir():
        return

    try:
        for proj_dir in list(refs_root.iterdir()):
            if not os.path.islink(str(proj_dir)) and proj_dir.is_dir():
                try:
                    if not any(proj_dir.iterdir()):
                        proj_dir.rmdir()
                except OSError:
                    pass
        if not any(refs_root.iterdir()):
            refs_root.rmdir()
    except OSError:
        pass
