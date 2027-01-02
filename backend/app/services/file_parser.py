import codecs
import csv
from collections import OrderedDict
from datetime import date, datetime, time
from decimal import Decimal
import io
import itertools
import json
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple
import warnings

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat

from ..config import DATASET_JSON_EXTENSIONS, DEFAULT_PREVIEW_LIMIT, MAX_SAMPLE_VALUES
from ..schemas.dataset import ColumnInfo
from .dataset_json_parser import column_data_type, read_dataset_json

DIFF_EMPTY_CELL_NA_VALUES = [""]

PARQUET_FIELD_LABEL_KEYS = (
    "label",
    "sas:label",
    "cdisc_label",
    "variable_label",
    "description",
    "comment",
)


class PreviewValidationError(ValueError):
    """Invalid exact-column preview request."""


class PreviewCancelled(Exception):
    """The client disconnected during a preview read."""


def _normalize_label_text(raw_val: Any) -> Optional[str]:
    """Normalize a raw metadata label value into a trimmed string (<= 255 chars) or None."""
    if raw_val is None:
        return None
    if isinstance(raw_val, bytes):
        text = raw_val.decode("utf-8", errors="replace").strip()
    elif isinstance(raw_val, str):
        text = raw_val.strip()
    else:
        text = str(raw_val).strip()
    if not text:
        return None
    return text[:255]


CSV_STREAM_CHUNK_BYTES = 65536
# Preview windows stop at `offset + limit` rows. Keep each disk read small so a
# cold encoding probe cannot prefetch the rest of a multi-megabyte CSV.
CSV_WINDOW_STREAM_BYTES = 8192
CSV_ENCODING_FALLBACK_ORDER: Tuple[str, ...] = ("utf-8-sig", "gb18030", "latin-1")
_CSV_ENCODING_CACHE_MAX = 256
_CSV_ENCODING_CACHE: "OrderedDict[Tuple[str, int, int], str]" = OrderedDict()

_FORBIDDEN_CSV_CONTROL_BYTES = bytes(
    [0x00, *range(0x01, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F]
)
_ALLOWED_CSV_RAW_BYTES = bytes(
    b for b in range(256) if b not in _FORBIDDEN_CSV_CONTROL_BYTES
)
_CSV_BINARY_MAGIC_PREFIXES: Tuple[bytes, ...] = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",
    b"%PDF-",
    b"\x7fELF",
    b"\x89PNG",
    b"\xd0\xcf\x11\xe0",
)
_MZ_ALLOWED_THIRD_BYTES = (
    b",;\t\r\n_0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz -\"'"
)
_C1_CONTROL_RE = re.compile(r"[\x80-\x9f]")
# C0 controls and DEL are the same single byte in UTF-8, GB18030, and Latin-1, so
# `_validate_csv_binary_chunk` rejects them before decode. C1 (`U+0080..U+009F`) is
# multi-byte in UTF-8 and 4-byte in GB18030, so every decoded candidate is checked.
# A UTF-8 document that fully decodes and still contains C1 is terminal: those bytes
# must not be re-read as GB18030 (for example `C2 81` is both U+0081 and U+805B).
_CSV_UTF8_C1_HARD_FAIL = "CSV file contains C1 control characters"
# After UTF-8 has already decoded a C1 control inside the requested window, validate
# at most this many following bytes. The bound stays O(1) and never walks a large
# file to EOF. Valid UTF-8 in the lookahead is a terminal C1 rejection; a decode
# error means the candidate is not UTF-8 and the next encoding may be tried.
_CSV_UTF8_C1_LOOKAHEAD_BYTES = 65536
_LEADING_ZERO_TOKEN_RE = re.compile(r"^0[0-9]+$")
_FLOAT_TOKEN_RE = re.compile(
    r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+|[0-9]+(?:\.[0-9]*)?[eE][+-]?[0-9]+)$"
)


def _validate_csv_binary_chunk(chunk: bytes, *, is_first_chunk: bool = False) -> None:
    """
    Fail-closed binary & control-byte guard executed BEFORE any `gb18030` / `latin-1` decoding:
    - Rejects empty 0-byte payloads;
    - Rejects binary archive / document / executable / image magic headers (`PK\\x03\\x04`,
      `%PDF-`, `MZ`, `\\x7fELF`, `\\x89PNG`, OLE2 `\\xd0\\xcf\\x11\\xe0`);
    - Rejects NUL bytes (`0x00`) and ASCII control bytes outside `\\t` (`0x09`), `\\n` (`0x0A`),
      `\\r` (`0x0D`) — i.e., `0x01..0x08`, `0x0B..0x0C`, `0x0E..0x1F`, and `0x7F` (DEL).
    """
    if is_first_chunk:
        if not chunk:
            raise ValueError("Uploaded CSV file is empty (0 bytes).")
        for magic in _CSV_BINARY_MAGIC_PREFIXES:
            if chunk.startswith(magic):
                raise ValueError("Malformed CSV file: binary file signature detected.")
        if chunk.startswith(b"MZ"):
            if (
                len(chunk) < 4
                or chunk[2] >= 0x80
                or bytes([chunk[2]]) not in _MZ_ALLOWED_THIRD_BYTES
            ):
                raise ValueError("Malformed CSV file: binary MZ executable signature detected.")

    bad = chunk.translate(None, _ALLOWED_CSV_RAW_BYTES)
    if bad:
        if 0x00 in bad:
            raise ValueError("Malformed CSV file: binary NUL bytes detected.")
        raise ValueError(
            f"Malformed CSV file: binary control byte 0x{bad[0]:02x} detected."
        )


def _csv_encoding_cache_key(file_path: Path) -> Optional[Tuple[str, int, int]]:
    """Identity for a CSV on disk: resolved path, size, and mtime."""
    try:
        resolved = file_path.resolve()
        st = resolved.stat()
    except OSError:
        return None
    return (str(resolved), int(st.st_size), int(st.st_mtime_ns))


def _remember_csv_file_encoding(file_path: Path, encoding: str) -> None:
    """Remember a full-file encoding resolution. Window probes must not call this."""
    key = _csv_encoding_cache_key(file_path)
    if key is None or encoding not in CSV_ENCODING_FALLBACK_ORDER:
        return
    _CSV_ENCODING_CACHE[key] = encoding
    _CSV_ENCODING_CACHE.move_to_end(key)
    while len(_CSV_ENCODING_CACHE) > _CSV_ENCODING_CACHE_MAX:
        _CSV_ENCODING_CACHE.popitem(last=False)


def _lookup_csv_file_encoding(file_path: Path) -> Optional[str]:
    """Return the cached full-file encoding, or None after a restart / file change."""
    key = _csv_encoding_cache_key(file_path)
    if key is None:
        return None
    encoding = _CSV_ENCODING_CACHE.get(key)
    if encoding is None:
        return None
    _CSV_ENCODING_CACHE.move_to_end(key)
    return encoding


def clear_csv_file_encoding_cache() -> None:
    """Drop every cached CSV encoding (cold-start stand-in for tests)."""
    _CSV_ENCODING_CACHE.clear()


def _csv_window_encoding_candidates(file_path: Path) -> List[str]:
    """Cached encoding first, then `utf-8-sig` / `gb18030` / `latin-1`, deduped."""
    cached = _lookup_csv_file_encoding(file_path)
    ordered: List[str] = []
    if cached:
        ordered.append(cached)
    for encoding in CSV_ENCODING_FALLBACK_ORDER:
        if encoding not in ordered:
            ordered.append(encoding)
    return ordered


def _detect_csv_file_encoding(file_path: Path) -> str:
    """
    Stream `file_path` in 64 KB chunks to enforce `_validate_csv_binary_chunk` across the full
    file and deterministically detect the first valid encoding in `("utf-8-sig", "gb18030", "latin-1")`.
    Never calls `Path.read_bytes()`; rejects C1 control codepoints (`\\u0080..\\u009f`) in
    every candidate, including `utf-8-sig`. A fully valid UTF-8 payload that still contains
    C1 is rejected instead of reinterpreted as GB18030. UTF-16 BOM markers are rejected so
    binary/CP1252/UTF-16 garbage never masquerades as Latin-1 clinical text.
    """
    if not file_path.exists() or not file_path.is_file():
        raise FileNotFoundError(f"Dataset file not found on disk: {file_path.name}")
    if file_path.stat().st_size <= 0:
        raise ValueError(f"Uploaded dataset file '{file_path.name}' is empty (0 bytes).")

    utf8_dec = codecs.getincrementaldecoder("utf-8-sig")("strict")
    gb_dec = codecs.getincrementaldecoder("gb18030")("strict")
    latin1_dec = codecs.getincrementaldecoder("latin-1")("strict")

    utf8_ok = True
    gb_ok = True
    latin1_ok = True

    utf8_non_ws = False
    utf8_has_c1 = False
    gb_non_ws = False
    latin1_non_ws = False

    first_decode_err: Optional[UnicodeDecodeError] = None
    prev_tail = b""
    chunk_index = 0
    total_bytes = 0

    with open(file_path, "rb") as bf:
        while True:
            chunk = bf.read(CSV_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            _validate_csv_binary_chunk(chunk, is_first_chunk=(chunk_index == 0))
            total_bytes += len(chunk)
            chunk_index += 1

            if utf8_ok:
                try:
                    u_txt = utf8_dec.decode(chunk, final=False)
                    if _C1_CONTROL_RE.search(u_txt):
                        utf8_has_c1 = True
                    if not utf8_non_ws and u_txt.strip():
                        utf8_non_ws = True
                except UnicodeDecodeError as exc:
                    utf8_ok = False
                    if first_decode_err is None:
                        first_decode_err = exc

            if gb_ok:
                try:
                    g_txt = gb_dec.decode(chunk, final=False)
                    if _C1_CONTROL_RE.search(g_txt):
                        gb_ok = False
                    elif not gb_non_ws and g_txt.strip():
                        gb_non_ws = True
                except UnicodeDecodeError as exc:
                    gb_ok = False
                    if first_decode_err is None:
                        first_decode_err = exc

            if latin1_ok:
                boundary = prev_tail + chunk
                if b"\xff\xfe" in boundary or b"\xfe\xff" in boundary:
                    latin1_ok = False
                else:
                    l_txt = latin1_dec.decode(chunk, final=False)
                    if _C1_CONTROL_RE.search(l_txt):
                        latin1_ok = False
                    elif not latin1_non_ws and l_txt.strip():
                        latin1_non_ws = True

            prev_tail = chunk[-1:]

    if total_bytes <= 0:
        raise ValueError("Uploaded CSV file is empty (0 bytes).")

    if utf8_ok:
        try:
            u_tail = utf8_dec.decode(b"", final=True)
            if _C1_CONTROL_RE.search(u_tail):
                utf8_has_c1 = True
            if not utf8_non_ws and u_tail.strip():
                utf8_non_ws = True
        except UnicodeDecodeError as exc:
            utf8_ok = False
            if first_decode_err is None:
                first_decode_err = exc

    if gb_ok:
        try:
            g_tail = gb_dec.decode(b"", final=True)
            if _C1_CONTROL_RE.search(g_tail):
                gb_ok = False
            elif not gb_non_ws and g_tail.strip():
                gb_non_ws = True
        except UnicodeDecodeError as exc:
            gb_ok = False
            if first_decode_err is None:
                first_decode_err = exc

    if latin1_ok:
        l_tail = latin1_dec.decode(b"", final=True)
        if _C1_CONTROL_RE.search(l_tail):
            latin1_ok = False
        elif not latin1_non_ws and l_tail.strip():
            latin1_non_ws = True

    if utf8_ok and utf8_has_c1:
        raise UnicodeDecodeError(
            "utf-8",
            b"\xc2\x81",
            0,
            1,
            _CSV_UTF8_C1_HARD_FAIL,
        )

    if utf8_ok:
        if not utf8_non_ws:
            raise ValueError("Uploaded CSV file contains no tabular header or data.")
        _remember_csv_file_encoding(file_path, "utf-8-sig")
        return "utf-8-sig"

    if gb_ok:
        if not gb_non_ws:
            raise ValueError("Uploaded CSV file contains no tabular header or data.")
        _remember_csv_file_encoding(file_path, "gb18030")
        return "gb18030"

    if latin1_ok:
        if not latin1_non_ws:
            raise ValueError("Uploaded CSV file contains no tabular header or data.")
        _remember_csv_file_encoding(file_path, "latin-1")
        return "latin-1"

    if first_decode_err is not None:
        raise first_decode_err
    raise UnicodeDecodeError(
        "latin-1",
        b"\x80",
        0,
        1,
        "CSV file contains invalid character encoding or C1 control bytes",
    )


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """
    Validate non-empty CSV bytes against `_validate_csv_binary_chunk` and decode using
    the unified `("utf-8-sig", "gb18030", "latin-1")` fallback chain. C1 controls are
    rejected for every candidate. Valid UTF-8 that still contains C1 does not fall through.
    """
    if not raw_bytes:
        raise ValueError("Uploaded CSV file is empty (0 bytes).")
    _validate_csv_binary_chunk(raw_bytes, is_first_chunk=True)

    first_err: Optional[UnicodeDecodeError] = None

    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        first_err = exc
    else:
        if _C1_CONTROL_RE.search(decoded):
            raise UnicodeDecodeError(
                "utf-8",
                raw_bytes,
                0,
                min(len(raw_bytes), 1),
                _CSV_UTF8_C1_HARD_FAIL,
            )
        if not decoded.strip():
            raise ValueError("Uploaded CSV file contains no tabular header or data.")
        return decoded

    try:
        decoded = raw_bytes.decode("gb18030")
        if not _C1_CONTROL_RE.search(decoded):
            if not decoded.strip():
                raise ValueError("Uploaded CSV file contains no tabular header or data.")
            return decoded
    except UnicodeDecodeError as exc:
        if first_err is None:
            first_err = exc

    if b"\xff\xfe" not in raw_bytes and b"\xfe\xff" not in raw_bytes:
        decoded = raw_bytes.decode("latin-1")
        if not _C1_CONTROL_RE.search(decoded):
            if not decoded.strip():
                raise ValueError("Uploaded CSV file contains no tabular header or data.")
            return decoded

    if first_err is not None:
        raise first_err
    raise UnicodeDecodeError(
        "latin-1",
        raw_bytes,
        0,
        min(len(raw_bytes), 1),
        "CSV payload contains invalid character encoding or C1 control bytes",
    )


class _ValidatedBinaryFileReader(io.RawIOBase):
    """Streaming binary reader wrapper enforcing `_validate_csv_binary_chunk` on every read."""

    def __init__(self, raw_fh: Any, *, reject_utf16_bom: bool = False):
        self._fh = raw_fh
        self._first_chunk = True
        self._reject_utf16_bom = reject_utf16_bom
        self._prev_tail = b""

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        data = self._fh.read(len(b))
        if not data:
            if self._first_chunk:
                raise ValueError("Uploaded CSV file is empty (0 bytes).")
            return 0
        _validate_csv_binary_chunk(data, is_first_chunk=self._first_chunk)
        if self._reject_utf16_bom:
            boundary = self._prev_tail + data
            if b"\xff\xfe" in boundary or b"\xfe\xff" in boundary:
                raise ValueError("Malformed CSV file: UTF-16 BOM detected.")
            self._prev_tail = data[-1:]
        self._first_chunk = False
        n = len(data)
        b[:n] = data
        return n


def _detect_csv_leading_zero_columns(
    file_path: Path,
    *,
    encoding: str,
    wanted_string_columns: Optional[Set[str]] = None,
    sample_nrows: int = 2000,
) -> Optional[Dict[Any, Any]]:
    """
    Build `dtype` map for `pd.read_csv` preserving explicit `wanted_string_columns` as well as
    columns containing zero-padded lexical identifiers (e.g., `'001'`, `'0002'`).
    """
    wanted = wanted_string_columns or set()
    sample_df = pd.read_csv(
        file_path,
        encoding=encoding,
        nrows=sample_nrows,
        dtype=str,
        keep_default_na=False,
    )
    matched: Dict[Any, Any] = {}
    for raw_c in sample_df.columns:
        col_str = str(raw_c)
        if col_str in wanted:
            matched[raw_c] = str
            continue
        non_empty = [v.strip() for v in sample_df[raw_c].tolist() if isinstance(v, str) and v.strip()]
        if non_empty and any(_LEADING_ZERO_TOKEN_RE.match(v) for v in non_empty):
            if not any(_FLOAT_TOKEN_RE.match(v) for v in non_empty):
                matched[raw_c] = str
    return matched or None


def _apply_string_columns_cast(
    df: pd.DataFrame,
    string_columns: Optional[Sequence[str]],
) -> pd.DataFrame:
    """Preserve exact string representation on requested `string_columns` while keeping nulls as NaN."""
    if not string_columns:
        return df
    wanted = {str(c) for c in string_columns if c is not None and str(c) != ""}
    if not wanted:
        return df

    out = df.copy()
    for raw_col in out.columns:
        if str(raw_col) in wanted:
            series = out[raw_col]
            converted: List[Any] = []
            for val in series.tolist():
                if val is None or (not isinstance(val, (str, bytes)) and pd.isna(val)):
                    converted.append(np.nan)
                elif isinstance(val, bytes):
                    converted.append(val.decode("utf-8", errors="replace"))
                elif isinstance(val, (float, np.floating)):
                    fv = float(val)
                    if np.isfinite(fv) and fv.is_integer():
                        converted.append(str(int(fv)))
                    else:
                        converted.append(str(fv))
                else:
                    converted.append(str(val))
            out[raw_col] = pd.Series(converted, index=out.index, dtype="object")
    return out


class FileParser:
    """Service for parsing CSV, Excel (.xlsx/.xls), CDISC SAS (.sas7bdat/.xpt), and Parquet files."""

    @staticmethod
    def _ensure_non_empty_file(file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            raise FileNotFoundError(f"Dataset file not found on disk: {file_path.name}")
        if file_path.stat().st_size <= 0:
            raise ValueError(f"Uploaded dataset file '{file_path.name}' is empty (0 bytes).")

    @staticmethod
    def _clean_labels_dict(raw_map: Optional[Mapping[Any, Any]]) -> Dict[str, Optional[str]]:
        if not raw_map:
            return {}
        cleaned: Dict[str, Optional[str]] = {}
        for k, v in raw_map.items():
            col_name = str(k)
            cleaned[col_name] = _normalize_label_text(v)
        return cleaned

    @classmethod
    def _read_pyreadstat_sas7bdat(cls, file_path: Path, **kwargs: Any) -> Tuple[pd.DataFrame, Any]:
        cls._ensure_non_empty_file(file_path)
        for enc in (None, "utf-8", "gb18030", "latin1"):
            try:
                call_kwargs = dict(kwargs)
                if enc is not None:
                    call_kwargs["encoding"] = enc
                return pyreadstat.read_sas7bdat(str(file_path), **call_kwargs)
            except UnicodeDecodeError:
                continue
            except pyreadstat.ReadstatError as exc:
                if enc is None and "convert string" in str(exc).lower():
                    continue
                raise ValueError(f"Failed to parse SAS7BDAT file: {exc}") from exc
        raise ValueError("Failed to decode character encoding in SAS7BDAT file.")

    @classmethod
    def _read_pyreadstat_xport(cls, file_path: Path, **kwargs: Any) -> Tuple[pd.DataFrame, Any]:
        cls._ensure_non_empty_file(file_path)
        for enc in (None, "utf-8", "gb18030", "latin1"):
            try:
                call_kwargs = dict(kwargs)
                if enc is not None:
                    call_kwargs["encoding"] = enc
                return pyreadstat.read_xport(str(file_path), **call_kwargs)
            except UnicodeDecodeError:
                continue
            except pyreadstat.ReadstatError as exc:
                if enc is None and "convert string" in str(exc).lower():
                    continue
                raise ValueError(f"Failed to parse CDISC XPT file: {exc}") from exc
        raise ValueError("Failed to decode character encoding in CDISC XPT file.")

    @classmethod
    def extract_parquet_column_labels(cls, schema: pa.Schema) -> Dict[str, Optional[str]]:
        """
        Inspect Arrow field-level metadata (`label`, `SAS:label`, `description`, etc.) and
        Parquet schema-level metadata (`column_labels`, `pandas`, `huggingface`) for CDISC variable labels.
        Columns without labels cleanly map to `None`.
        """
        labels: Dict[str, Optional[str]] = {str(name): None for name in schema.names}

        # 1. Schema-level metadata (lower precedence than explicit per-field metadata)
        schema_meta = schema.metadata or {}
        if b"column_labels" in schema_meta:
            try:
                parsed_map = json.loads(schema_meta[b"column_labels"].decode("utf-8", errors="replace"))
                if isinstance(parsed_map, dict):
                    for k, v in parsed_map.items():
                        k_str = str(k)
                        if k_str in labels:
                            norm = _normalize_label_text(v)
                            if norm:
                                labels[k_str] = norm
            except Exception:
                pass

        if b"huggingface" in schema_meta:
            try:
                hf_obj = json.loads(schema_meta[b"huggingface"].decode("utf-8", errors="replace"))
                features = (
                    hf_obj.get("info", {}).get("features", {})
                    if isinstance(hf_obj, dict)
                    else {}
                )
                if isinstance(features, dict):
                    for col_name, feat_meta in features.items():
                        if str(col_name) in labels and isinstance(feat_meta, dict):
                            cand = (
                                feat_meta.get("label")
                                or feat_meta.get("description")
                            )
                            norm = _normalize_label_text(cand)
                            if norm and labels[str(col_name)] is None:
                                labels[str(col_name)] = norm
            except Exception:
                pass

        if b"pandas" in schema_meta:
            try:
                pd_obj = json.loads(schema_meta[b"pandas"].decode("utf-8", errors="replace"))
                pd_cols = pd_obj.get("columns", []) if isinstance(pd_obj, dict) else []
                if isinstance(pd_cols, list):
                    for col_entry in pd_cols:
                        if not isinstance(col_entry, dict):
                            continue
                        col_key = str(
                            col_entry.get("name") or col_entry.get("field_name") or ""
                        )
                        if col_key in labels:
                            cmeta = col_entry.get("metadata")
                            cand = None
                            if isinstance(cmeta, dict):
                                cand = (
                                    cmeta.get("label")
                                    or cmeta.get("SAS:label")
                                    or cmeta.get("description")
                                )
                            elif isinstance(col_entry.get("label"), str):
                                cand = col_entry.get("label")
                            norm = _normalize_label_text(cand)
                            if norm and labels[col_key] is None:
                                labels[col_key] = norm
            except Exception:
                pass

        # 2. Arrow Field-level metadata (highest precedence)
        for field in schema:
            col_name = str(field.name)
            fmeta = field.metadata
            if not fmeta:
                continue
            decoded_meta: Dict[str, bytes] = {
                k.decode("utf-8", errors="replace").strip().lower(): v
                for k, v in fmeta.items()
            }
            for wanted_key in PARQUET_FIELD_LABEL_KEYS:
                if wanted_key in decoded_meta:
                    norm = _normalize_label_text(decoded_meta[wanted_key])
                    if norm:
                        labels[col_name] = norm
                        break

        return labels

    @classmethod
    def extract_column_labels(cls, file_path: Path) -> Dict[str, Optional[str]]:
        """Extract intrinsic variable labels from `.sas7bdat`, `.xpt`, or `.parquet` headers."""
        cls._ensure_non_empty_file(file_path)
        suffix = file_path.suffix.lower()

        if suffix in DATASET_JSON_EXTENSIONS:
            header, _ = read_dataset_json(file_path, limit=0)
            return {col["name"]: col["label"] for col in header["columns"]}

        if suffix == ".sas7bdat":
            _, meta = cls._read_pyreadstat_sas7bdat(file_path, metadataonly=True)
            base = {str(c): None for c in (meta.column_names or [])}
            base.update(cls._clean_labels_dict(meta.column_names_to_labels))
            return base

        if suffix == ".xpt":
            _, meta = cls._read_pyreadstat_xport(file_path, metadataonly=True)
            base = {str(c): None for c in (meta.column_names or [])}
            base.update(cls._clean_labels_dict(meta.column_names_to_labels))
            return base

        if suffix == ".parquet":
            try:
                pq_file = pq.ParquetFile(file_path)
                return cls.extract_parquet_column_labels(pq_file.schema_arrow)
            except Exception as exc:
                raise ValueError(f"Failed to parse Parquet schema metadata: {exc}") from exc

        cols = cls.read_header_columns(file_path)
        return {c: None for c in cols}

    @classmethod
    def read_header_columns(cls, file_path: Path) -> List[str]:
        """Read only column header names without parsing full table rows."""
        cls._ensure_non_empty_file(file_path)
        suffix = file_path.suffix.lower()

        if suffix in DATASET_JSON_EXTENSIONS:
            header, _ = read_dataset_json(file_path, limit=0)
            return [col["name"] for col in header["columns"]]

        if suffix == ".csv":
            enc = _detect_csv_file_encoding(file_path)
            df_head = pd.read_csv(
                file_path,
                encoding=enc,
                nrows=0,
                keep_default_na=False,
            )
            return [str(c) for c in df_head.columns]
        elif suffix == ".xlsx":
            df_head = pd.read_excel(
                file_path,
                sheet_name=0,
                nrows=0,
                engine="openpyxl",
                keep_default_na=False,
            )
            return [str(c) for c in df_head.columns]
        elif suffix == ".xls":
            df_head = pd.read_excel(
                file_path,
                sheet_name=0,
                nrows=0,
                engine="xlrd",
                keep_default_na=False,
            )
            return [str(c) for c in df_head.columns]
        elif suffix == ".sas7bdat":
            _, meta = cls._read_pyreadstat_sas7bdat(file_path, metadataonly=True)
            return [str(c) for c in (meta.column_names or [])]
        elif suffix == ".xpt":
            _, meta = cls._read_pyreadstat_xport(file_path, metadataonly=True)
            return [str(c) for c in (meta.column_names or [])]
        elif suffix == ".parquet":
            try:
                pq_file = pq.ParquetFile(file_path)
                return [str(c) for c in pq_file.schema_arrow.names]
            except Exception as exc:
                raise ValueError(f"Failed to parse Parquet file header: {exc}") from exc
        else:
            raise ValueError(f"Unsupported file type: {suffix}")

    @classmethod
    def read_file_with_labels(
        cls,
        file_path: Path,
        *,
        string_columns: Optional[Sequence[str]] = None,
    ) -> Tuple[pd.DataFrame, Dict[str, Optional[str]]]:
        """Read a tabular file into a pandas DataFrame along with extracted CDISC column labels."""
        cls._ensure_non_empty_file(file_path)
        suffix = file_path.suffix.lower()

        if suffix in DATASET_JSON_EXTENSIONS:
            header, rows = read_dataset_json(file_path)
            labels = {col["name"]: col["label"] for col in header["columns"]}
            df = pd.DataFrame(rows, columns=list(labels), dtype=object)
            return _apply_string_columns_cast(df, string_columns), labels

        if suffix == ".sas7bdat":
            df, meta = cls._read_pyreadstat_sas7bdat(file_path)
            labels = {str(c): None for c in df.columns}
            labels.update(cls._clean_labels_dict(meta.column_names_to_labels))
            return _apply_string_columns_cast(df, string_columns), labels

        if suffix == ".xpt":
            df, meta = cls._read_pyreadstat_xport(file_path)
            labels = {str(c): None for c in df.columns}
            labels.update(cls._clean_labels_dict(meta.column_names_to_labels))
            return _apply_string_columns_cast(df, string_columns), labels

        if suffix == ".parquet":
            try:
                pq_file = pq.ParquetFile(file_path)
                labels = cls.extract_parquet_column_labels(pq_file.schema_arrow)
                table = pq_file.read()
                df = table.to_pandas()
            except Exception as exc:
                raise ValueError(f"Failed to parse Parquet file: {exc}") from exc
            return _apply_string_columns_cast(df, string_columns), labels

        dtype_map = None
        wanted = (
            {str(c) for c in string_columns if c is not None and str(c) != ""}
            if string_columns
            else set()
        )

        if suffix == ".csv":
            enc = _detect_csv_file_encoding(file_path)
            dtype_map = _detect_csv_leading_zero_columns(
                file_path,
                encoding=enc,
                wanted_string_columns=wanted,
            )
            df = pd.read_csv(file_path, encoding=enc, dtype=dtype_map)
            return df, {str(c): None for c in df.columns}

        if suffix == ".xlsx":
            if wanted:
                raw_cols = pd.read_excel(file_path, nrows=0, engine="openpyxl").columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched
            df = pd.read_excel(file_path, dtype=dtype_map, engine="openpyxl")
            return df, {str(c): None for c in df.columns}

        if suffix == ".xls":
            if wanted:
                raw_cols = pd.read_excel(file_path, nrows=0, engine="xlrd").columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched
            df = pd.read_excel(file_path, dtype=dtype_map, engine="xlrd")
            return df, {str(c): None for c in df.columns}

        raise ValueError(f"Unsupported file type: {suffix}")

    @classmethod
    def read_file(
        cls,
        file_path: Path,
        *,
        string_columns: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """
        Read a file into a pandas DataFrame.

        When `string_columns` is supplied, preserves exact lexical string values (e.g. `"001"` vs
        `"1"`, `" A "` vs `"A"`) on matching columns while retaining `NaN` detection on empty cells.
        """
        df, _ = cls.read_file_with_labels(file_path, string_columns=string_columns)
        return df

    @classmethod
    def read_file_for_diff(
        cls,
        file_path: Path,
        *,
        string_columns: Optional[Sequence[str]] = None,
    ) -> pd.DataFrame:
        """
        Read a CSV / Excel / SAS / XPT / Parquet file for version diff under the strict empty-cell-only
        missing policy:
        - Disables pandas heuristic NA token guessing (`keep_default_na=False`, `na_values=[""]`),
          treating ONLY true empty/null cells as missing (`NaN`).
        - Preserves literal non-empty strings (`"NA"`, `"UNK"`, `"N/A"`, `"null"`, `"NULL"`, etc.).
        """
        suffix = file_path.suffix.lower()
        wanted = (
            {str(c) for c in string_columns if c is not None and str(c) != ""}
            if string_columns
            else set()
        )

        if suffix in {".sas7bdat", ".xpt", ".parquet"} | DATASET_JSON_EXTENSIONS:
            df, _ = cls.read_file_with_labels(file_path, string_columns=string_columns)
            # In SAS/XPT character columns, empty string "" represents missing character value
            for col in df.columns:
                if pd.api.types.is_object_dtype(df[col].dtype) or pd.api.types.is_string_dtype(df[col].dtype):
                    df[col] = df[col].replace("", np.nan)
            return df

        if suffix == ".csv":
            enc = _detect_csv_file_encoding(file_path)
            dtype_map = _detect_csv_leading_zero_columns(
                file_path,
                encoding=enc,
                wanted_string_columns=wanted,
            )

            return pd.read_csv(
                file_path,
                encoding=enc,
                dtype=dtype_map,
                keep_default_na=False,
                na_values=DIFF_EMPTY_CELL_NA_VALUES,
            )

        if suffix == ".xlsx":
            dtype_map = None
            if wanted:
                raw_cols = pd.read_excel(
                    file_path,
                    sheet_name=0,
                    nrows=0,
                    engine="openpyxl",
                    keep_default_na=False,
                ).columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched

            return pd.read_excel(
                file_path,
                sheet_name=0,
                dtype=dtype_map,
                engine="openpyxl",
                keep_default_na=False,
                na_values=DIFF_EMPTY_CELL_NA_VALUES,
            )

        if suffix == ".xls":
            dtype_map = None
            if wanted:
                raw_cols = pd.read_excel(
                    file_path,
                    sheet_name=0,
                    nrows=0,
                    engine="xlrd",
                    keep_default_na=False,
                ).columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched

            return pd.read_excel(
                file_path,
                sheet_name=0,
                dtype=dtype_map,
                engine="xlrd",
                keep_default_na=False,
                na_values=DIFF_EMPTY_CELL_NA_VALUES,
            )

        raise ValueError(f"Unsupported file type: {suffix}")

    @staticmethod
    def infer_data_type(series: pd.Series) -> str:
        """Infer the data type of a pandas Series."""
        non_null = series.dropna()

        if len(non_null) == 0:
            return "text"

        dtype = series.dtype

        if pd.api.types.is_bool_dtype(dtype):
            return "categorical"

        if pd.api.types.is_numeric_dtype(dtype):
            return "numeric"

        if pd.api.types.is_datetime64_any_dtype(dtype):
            return "date"

        if dtype == object or pd.api.types.is_string_dtype(dtype):
            first_vals = non_null.head(20).tolist()
            if first_vals and all(isinstance(v, (date, datetime)) for v in first_vals):
                return "date"
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    pd.to_datetime(non_null.head(100), errors="raise")
                return "date"
            except (ValueError, TypeError, OverflowError):
                pass

        unique_ratio = len(non_null.unique()) / len(non_null)
        if unique_ratio < 0.1 and len(non_null.unique()) < 50:
            return "categorical"

        return "text"

    @staticmethod
    def get_sample_values(series: pd.Series, max_values: int = MAX_SAMPLE_VALUES) -> List[str]:
        """Get sample values from a Series."""
        unique_values = series.dropna().unique()[:max_values]
        return [str(v) for v in unique_values]

    @classmethod
    def parse_file_with_labels(
        cls,
        file_path: Path,
    ) -> Tuple[int, int, List[ColumnInfo], str, Dict[str, Optional[str]]]:
        """
        Parse a file and extract row/column counts, per-column summaries, and CDISC variable labels.

        Returns:
            Tuple of (row_count, column_count, column_info_list, column_info_json, column_labels)
        """
        declared_columns = {}
        if file_path.suffix.lower() in DATASET_JSON_EXTENSIONS:
            metadata, rows = read_dataset_json(file_path)
            declared_columns = {col["name"]: col for col in metadata["columns"]}
            column_labels = {name: col["label"] for name, col in declared_columns.items()}
            df = pd.DataFrame(rows, columns=list(column_labels), dtype=object)
        else:
            df, column_labels = cls.read_file_with_labels(file_path)

        row_count = int(len(df))
        column_count = int(len(df.columns))

        columns: List[ColumnInfo] = []
        for raw_col in df.columns:
            col_name = str(raw_col)
            series = df[raw_col]
            col_label = column_labels.get(col_name)
            col_info = ColumnInfo(
                name=col_name,
                label=col_label,
                data_type=column_data_type(declared_columns[col_name]) if declared_columns else cls.infer_data_type(series),
                key_sequence=declared_columns.get(col_name, {}).get("keySequence"),
                non_null_count=int(series.notna().sum()),
                unique_count=int(series.nunique()),
                sample_values=cls.get_sample_values(series),
            )
            columns.append(col_info)

        column_info_json = json.dumps([col.model_dump() for col in columns], ensure_ascii=False)
        return row_count, column_count, columns, column_info_json, column_labels

    @classmethod
    def parse_file(cls, file_path: Path) -> Tuple[int, int, List[ColumnInfo], str]:
        """
        Parse a file and extract metadata.

        Returns:
            Tuple of (row_count, column_count, column_info_list, column_info_json)
        """
        row_count, column_count, columns, column_info_json, _ = cls.parse_file_with_labels(file_path)
        return row_count, column_count, columns, column_info_json

    @staticmethod
    def convert_to_serializable(value: Any) -> Any:
        """Convert a value to a JSON-serializable primitive."""
        if value is None:
            return None
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).decode("utf-8", errors="replace")
        if isinstance(value, (list, tuple, np.ndarray)):
            return [FileParser.convert_to_serializable(v) for v in value]
        if isinstance(value, dict):
            return {str(k): FileParser.convert_to_serializable(v) for k, v in value.items()}
        try:
            na_flag = pd.isna(value)
            if isinstance(na_flag, (bool, np.bool_)) and bool(na_flag):
                return None
        except Exception:
            pass
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        if isinstance(value, (int, np.integer)):
            return int(value)
        if isinstance(value, (float, np.floating)):
            fv = float(value)
            if np.isnan(fv) or np.isinf(fv):
                return None
            return fv
        if isinstance(value, Decimal):
            if value.is_nan() or value.is_infinite():
                return None
            if value == value.to_integral_value():
                return int(value)
            return float(value)
        if isinstance(value, (pd.Timestamp, np.datetime64, datetime, date, time)):
            return str(value)
        if isinstance(value, (pd.Timedelta, np.timedelta64)):
            return str(value)
        try:
            return str(value)
        except Exception:
            return None

    @classmethod
    def _read_parquet_window(
        cls,
        file_path: Path,
        offset: int,
        limit: int,
    ) -> Tuple[pd.DataFrame, int, List[str], Dict[str, Optional[str]]]:
        """Slice `[offset : offset + limit]` across Parquet row groups without loading the full table."""
        cls._ensure_non_empty_file(file_path)
        try:
            pq_file = pq.ParquetFile(file_path)
            total_rows = int(pq_file.metadata.num_rows) if pq_file.metadata is not None else 0
            schema = pq_file.schema_arrow
            col_names = [str(name) for name in schema.names]
            labels = cls.extract_parquet_column_labels(schema)

            if total_rows <= 0 or offset >= total_rows or limit <= 0:
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels

            target_end = min(total_rows, offset + limit)
            slices: List[pa.Table] = []
            cursor = 0

            for rg_idx in range(pq_file.num_row_groups):
                rg_rows = int(pq_file.metadata.row_group(rg_idx).num_rows)
                rg_start = cursor
                rg_end = cursor + rg_rows
                cursor = rg_end

                if rg_end <= offset:
                    continue
                if rg_start >= target_end:
                    break

                rg_table = pq_file.read_row_group(rg_idx)
                local_start = max(0, offset - rg_start)
                local_end = min(rg_rows, target_end - rg_start)
                take_len = max(0, local_end - local_start)
                if take_len > 0:
                    slices.append(rg_table.slice(local_start, take_len))

            if not slices:
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels

            combined = slices[0] if len(slices) == 1 else pa.concat_tables(slices)
            return combined.to_pandas(), total_rows, col_names, labels
        except Exception as exc:
            raise ValueError(f"Failed to read Parquet slice: {exc}") from exc

    @classmethod
    def _read_csv_window_with_encoding(
        cls,
        file_path: Path,
        *,
        encoding: str,
        offset: int,
        limit: int,
        known_total_rows: Optional[int] = None,
        stored_text_columns: Optional[Set[str]] = None,
        reject_c1_controls: bool = False,
    ) -> Tuple[pd.DataFrame, int, List[str], Dict[str, Optional[str]]]:
        """Stream `[offset : offset + limit)` in `encoding` while validating raw chunks."""
        with (
            open(file_path, "rb", buffering=0) as raw_fh,
            io.BufferedReader(
                _ValidatedBinaryFileReader(
                    raw_fh,
                    reject_utf16_bom=(encoding == "latin-1"),
                ),
                buffer_size=CSV_WINDOW_STREAM_BYTES,
            ) as buffered_raw,
            io.TextIOWrapper(
                buffered_raw,
                encoding=encoding,
                errors="strict",
                newline="",
            ) as text_stream,
        ):
            raw_reader = csv.reader(text_stream)
            non_empty_records = (row for row in raw_reader if len(row) > 0)
            utf8_c1_deferred = False

            def _reject_c1(cells: Sequence[str], reason: str) -> None:
                nonlocal utf8_c1_deferred
                if not reject_c1_controls:
                    return
                if not any(_C1_CONTROL_RE.search(cell) for cell in cells):
                    return
                # UTF-8 C1 stays on this decoder for a bounded lookahead. Valid
                # UTF-8 (including rows after the requested window) is terminal.
                # A later invalid byte means GB18030 aliases such as U+805B, which
                # share the `C2 81` bytes, and the caller must try the next encoding.
                # Decoded GB18030 C1 is terminal too: do not reinterpret it as Latin-1.
                if encoding == "utf-8-sig":
                    utf8_c1_deferred = True
                    _flush_deferred_c1()
                    return
                if encoding == "gb18030":
                    raise ValueError(reason)
                raise UnicodeDecodeError(encoding, b"\x80", 0, 1, reason)

            def _flush_deferred_c1() -> None:
                if not utf8_c1_deferred:
                    return
                # Continue the same strict UTF-8 decoder so a lead byte already
                # held at a chunk boundary is not re-read as a fresh sequence.
                # Count decoded bytes, not characters, and stop at 64 KB.
                remaining = _CSV_UTF8_C1_LOOKAHEAD_BYTES
                try:
                    while remaining > 0:
                        piece = text_stream.read(min(4096, remaining))
                        if piece == "":
                            break
                        remaining -= len(piece.encode("utf-8"))
                except UnicodeDecodeError:
                    raise
                raise ValueError(_CSV_UTF8_C1_HARD_FAIL)

            header = next(non_empty_records, None)
            if header is None or (all(cell.strip() == "" for cell in header) and len(header) <= 1):
                raise ValueError("Uploaded CSV file contains no tabular header or data.")
            _reject_c1(header, "CSV header contains C1 control characters")

            head_buf = io.StringIO()
            csv.writer(head_buf, lineterminator="\n").writerow(header)
            head_buf.seek(0)
            head_df = pd.read_csv(head_buf, nrows=0)
            col_names = [str(c) for c in head_df.columns]
            labels: Dict[str, Optional[str]] = {c: None for c in col_names}

            if known_total_rows is not None:
                total_rows = int(known_total_rows)
                if total_rows <= 0 or offset >= total_rows or limit <= 0:
                    _flush_deferred_c1()
                    return pd.DataFrame(columns=col_names), total_rows, col_names, labels
                # Stream and skip `offset` data records, stop reading immediately at `offset + limit`
                for skipped_row in itertools.islice(non_empty_records, offset):
                    _reject_c1(skipped_row, "CSV record contains C1 control characters")
                window_records = list(itertools.islice(non_empty_records, limit))
            else:
                skipped = 0
                for skipped_row in itertools.islice(non_empty_records, offset):
                    _reject_c1(skipped_row, "CSV record contains C1 control characters")
                    skipped += 1
                if skipped < offset or limit <= 0:
                    remaining = 0
                    if skipped == offset:
                        for tail_row in non_empty_records:
                            _reject_c1(tail_row, "CSV record contains C1 control characters")
                            remaining += 1
                    total_rows = skipped + remaining
                    _flush_deferred_c1()
                    return pd.DataFrame(columns=col_names), total_rows, col_names, labels
                window_records = list(itertools.islice(non_empty_records, limit))
                remaining = 0
                for tail_row in non_empty_records:
                    _reject_c1(tail_row, "CSV record contains C1 control characters")
                    remaining += 1
                total_rows = skipped + len(window_records) + remaining

            for rec in window_records:
                _reject_c1(rec, "CSV window record contains C1 control characters")

            if not window_records:
                _flush_deferred_c1()
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels

            text_cols = set(stored_text_columns or set())
            slice_dtype_map: Dict[str, Any] = {}
            for col_idx, c_name in enumerate(col_names):
                if c_name in text_cols:
                    slice_dtype_map[c_name] = str
                    continue
                col_vals = [
                    rec[col_idx].strip()
                    for rec in window_records
                    if col_idx < len(rec) and isinstance(rec[col_idx], str) and rec[col_idx].strip()
                ]
                if col_vals and any(_LEADING_ZERO_TOKEN_RE.match(v) for v in col_vals):
                    if not any(_FLOAT_TOKEN_RE.match(v) for v in col_vals):
                        slice_dtype_map[c_name] = str

            slice_buf = io.StringIO()
            writer = csv.writer(slice_buf, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(window_records)
            slice_buf.seek(0)
            slice_df = pd.read_csv(slice_buf, dtype=slice_dtype_map or None)
            _flush_deferred_c1()
            return slice_df, total_rows, col_names, labels

    @classmethod
    def _read_csv_window(
        cls,
        file_path: Path,
        *,
        offset: int,
        limit: int,
        known_total_rows: Optional[int] = None,
        stored_text_columns: Optional[Set[str]] = None,
    ) -> Tuple[pd.DataFrame, int, List[str], Dict[str, Optional[str]]]:
        """
        Stream `[offset : offset + limit)` from a CSV file without calling `Path.read_bytes()`
        or `_detect_csv_file_encoding()` (that helper still scans to EOF for upload ingestion
        and full-table readers).

        Candidate order is the cached full-file encoding (when `parse_file` already resolved
        it) followed by `("utf-8-sig", "gb18030", "latin-1")`. Each attempt opens the file
        unbuffered, validates only the bytes consumed while reading rows `0 .. offset + limit`,
        and stops at that window. `UnicodeDecodeError` inside the window closes the attempt
        and tries the next encoding. C1 controls are rejected for every candidate, including
        `utf-8-sig` and `gb18030`. When UTF-8 has decoded a C1 control inside the window,
        at most 64 KB of further bytes are validated on that same decoder. If they are
        valid UTF-8, `ValueError(_CSV_UTF8_C1_HARD_FAIL)` is terminal and is not
        reinterpreted as GB18030 or Latin-1, whether or not rows follow the window.
        A `UnicodeDecodeError` in that lookahead tries the next encoding. A decoded
        GB18030 C1 control is terminal as well. The window never reads to EOF to
        guess an encoding.
        """
        cls._ensure_non_empty_file(file_path)

        last_decode_err: Optional[UnicodeDecodeError] = None
        for encoding in _csv_window_encoding_candidates(file_path):
            try:
                return cls._read_csv_window_with_encoding(
                    file_path,
                    encoding=encoding,
                    offset=offset,
                    limit=limit,
                    known_total_rows=known_total_rows,
                    stored_text_columns=stored_text_columns,
                    reject_c1_controls=True,
                )
            except UnicodeDecodeError as exc:
                if encoding == "utf-8-sig" and exc.reason == _CSV_UTF8_C1_HARD_FAIL:
                    raise
                last_decode_err = exc
        if last_decode_err is not None:
            raise last_decode_err
        raise UnicodeDecodeError(
            "utf-8",
            b"",
            0,
            0,
            "CSV window encoding could not be resolved",
        )

    @classmethod
    def _read_window_dataframe(
        cls,
        file_path: Path,
        *,
        offset: int,
        limit: int,
        known_total_rows: Optional[int] = None,
        stored_text_columns: Optional[Set[str]] = None,
    ) -> Tuple[pd.DataFrame, int, List[str], Dict[str, Optional[str]]]:
        """
        Format-aware windowed reader returning `(slice_df, total_rows, all_col_names, intrinsic_labels)`.
        Avoids full-table materialization/serialization when previewing page windows.
        """
        cls._ensure_non_empty_file(file_path)
        suffix = file_path.suffix.lower()

        if suffix == ".parquet":
            return cls._read_parquet_window(file_path, offset=offset, limit=limit)

        if suffix == ".sas7bdat":
            _, meta_only = cls._read_pyreadstat_sas7bdat(file_path, metadataonly=True)
            col_names = [str(c) for c in (meta_only.column_names or [])]
            labels = {c: None for c in col_names}
            labels.update(cls._clean_labels_dict(meta_only.column_names_to_labels))
            total_rows = (
                int(meta_only.number_rows)
                if meta_only.number_rows is not None
                else (int(known_total_rows) if known_total_rows is not None else 0)
            )
            if total_rows <= 0 or offset >= total_rows:
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels
            slice_df, _ = cls._read_pyreadstat_sas7bdat(
                file_path,
                row_offset=offset,
                row_limit=limit,
            )
            return slice_df, total_rows, col_names, labels

        if suffix == ".xpt":
            _, meta_only = cls._read_pyreadstat_xport(file_path, metadataonly=True)
            col_names = [str(c) for c in (meta_only.column_names or [])]
            labels = {c: None for c in col_names}
            labels.update(cls._clean_labels_dict(meta_only.column_names_to_labels))

            if known_total_rows is not None:
                total_rows = int(known_total_rows)
            elif meta_only.number_rows is not None:
                total_rows = int(meta_only.number_rows)
            elif col_names:
                cnt_df, _ = cls._read_pyreadstat_xport(file_path, usecols=[col_names[0]])
                total_rows = int(len(cnt_df))
            else:
                total_rows = 0

            if total_rows <= 0 or offset >= total_rows:
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels
            slice_df, _ = cls._read_pyreadstat_xport(
                file_path,
                row_offset=offset,
                row_limit=limit,
            )
            return slice_df, total_rows, col_names, labels

        if suffix == ".csv":
            return cls._read_csv_window(
                file_path,
                offset=offset,
                limit=limit,
                known_total_rows=known_total_rows,
                stored_text_columns=stored_text_columns,
            )

        if suffix in (".xlsx", ".xls"):
            engine = "openpyxl" if suffix == ".xlsx" else "xlrd"
            head_df = pd.read_excel(file_path, sheet_name=0, nrows=0, engine=engine)
            col_names = [str(c) for c in head_df.columns]
            labels = {c: None for c in col_names}

            if known_total_rows is not None:
                total_rows = int(known_total_rows)
            elif col_names:
                cnt_df = pd.read_excel(file_path, sheet_name=0, usecols=[0], engine=engine)
                total_rows = int(len(cnt_df))
            else:
                total_rows = 0

            if total_rows <= 0 or offset >= total_rows:
                return pd.DataFrame(columns=col_names), total_rows, col_names, labels

            skip_arg = range(1, offset + 1) if offset > 0 else None
            slice_df = pd.read_excel(
                file_path,
                sheet_name=0,
                engine=engine,
                skiprows=skip_arg,
                nrows=limit,
            )
            return slice_df, total_rows, col_names, labels

        raise ValueError(f"Unsupported file type: {suffix}")

    @classmethod
    def read_preview_slice(
        cls,
        file_path: Path,
        *,
        file_id: str,
        file_name: str,
        dataset_id: Optional[str] = None,
        file_type: Optional[str] = None,
        offset: int = 0,
        limit: int = DEFAULT_PREVIEW_LIMIT,
        known_total_rows: Optional[int] = None,
        stored_column_info_json: Optional[str] = None,
        label_overrides: Optional[Mapping[str, Optional[str]]] = None,
        column_filter: Optional[str] = None,
        projected_columns: Optional[Sequence[str]] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
        metadata_only: bool = False,
    ) -> Dict[str, Any]:
        """
        Read a bounded `[offset : offset + limit]` page of a tabular file along with merged
        CDISC / `#17` variable labels and pagination metadata.
        """
        stored_by_name: Dict[str, Dict[str, Any]] = {}
        if stored_column_info_json:
            try:
                parsed = json.loads(stored_column_info_json)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict) and item.get("name"):
                            stored_by_name[str(item["name"])] = item
            except json.JSONDecodeError:
                stored_by_name = {}

        stored_text_columns: Set[str] = {
            col_name
            for col_name, col_meta in stored_by_name.items()
            if str(col_meta.get("data_type") or "").strip().lower() == "text"
        }

        if file_path.suffix.lower() == ".parquet":
            return cls._read_parquet_preview_slice(
                file_path,
                file_id=file_id,
                file_name=file_name,
                dataset_id=dataset_id,
                file_type=file_type,
                offset=offset,
                limit=limit,
                stored_by_name=stored_by_name,
                label_overrides=label_overrides,
                column_filter=column_filter,
                projected_columns=projected_columns,
                should_cancel=should_cancel,
                metadata_only=metadata_only,
            )
        if projected_columns is not None:
            raise PreviewValidationError("Exact column projection requires a Parquet file")
        if metadata_only:
            raise PreviewValidationError("Metadata-only preview requires a Parquet file")

        dataset_json_metadata = None
        declared_columns = {}
        if file_path.suffix.lower() in DATASET_JSON_EXTENSIONS:
            try:
                metadata, window_rows = read_dataset_json(
                    file_path, offset=offset, limit=limit, should_cancel=should_cancel,
                )
            except InterruptedError as exc:
                raise PreviewCancelled() from exc
            declared_columns = {col["name"]: col for col in metadata["columns"]}
            all_col_names = list(declared_columns)
            intrinsic_labels = {name: col["label"] for name, col in declared_columns.items()}
            total_rows = metadata["records"]
            dataset_json_metadata = {
                key: metadata[key]
                for key in ("datasetJSONVersion", "itemGroupOID", "records", "name", "label", "studyOID", "sourceSystem")
                if key in metadata
            }
            slice_df = pd.DataFrame(window_rows, columns=all_col_names, dtype=object)
        else:
            slice_df, total_rows, all_col_names, intrinsic_labels = cls._read_window_dataframe(
                file_path,
                offset=offset,
                limit=limit,
                known_total_rows=known_total_rows,
                stored_text_columns=stored_text_columns,
            )

        merged_labels: Dict[str, Optional[str]] = {}
        all_columns_meta: List[ColumnInfo] = []

        for col_name in all_col_names:
            stored = stored_by_name.get(col_name)
            lbl = intrinsic_labels.get(col_name)
            if declared_columns:
                if label_overrides and col_name in label_overrides:
                    lbl = label_overrides[col_name]
            else:
                if stored and _normalize_label_text(stored.get("label")):
                    lbl = _normalize_label_text(stored.get("label"))
                if label_overrides and col_name in label_overrides:
                    ov_lbl = _normalize_label_text(label_overrides[col_name])
                    if ov_lbl is not None:
                        lbl = ov_lbl

            merged_labels[col_name] = lbl

            if stored is not None:
                col_info = ColumnInfo(
                    name=col_name,
                    label=lbl,
                    data_type=str(stored.get("data_type") or "text"),
                    non_null_count=int(stored.get("non_null_count") or 0),
                    unique_count=int(stored.get("unique_count") or 0),
                    sample_values=[str(v) for v in (stored.get("sample_values") or [])],
                )
            elif col_name in slice_df.columns:
                series = slice_df[col_name]
                col_info = ColumnInfo(
                    name=col_name,
                    label=lbl,
                    data_type=cls.infer_data_type(series),
                    non_null_count=int(series.notna().sum()),
                    unique_count=int(series.nunique()),
                    sample_values=cls.get_sample_values(series),
                )
            else:
                col_info = ColumnInfo(
                    name=col_name,
                    label=lbl,
                    data_type="text",
                    non_null_count=0,
                    unique_count=0,
                    sample_values=[],
                )
            if declared_columns:
                col_info.data_type = column_data_type(declared_columns[col_name])
                col_info.key_sequence = declared_columns[col_name].get("keySequence")
            all_columns_meta.append(col_info)

        norm_filter = (column_filter or "").strip().lower()
        if norm_filter:
            visible_columns = [
                col
                for col in all_columns_meta
                if norm_filter in col.name.lower()
                or (col.label is not None and norm_filter in col.label.lower())
            ]
        else:
            visible_columns = all_columns_meta

        visible_col_names = [col.name for col in visible_columns]

        rows: List[Dict[str, Any]] = []
        if len(slice_df) > 0:
            df_str_cols = {str(c): c for c in slice_df.columns}
            for _, row in slice_df.iterrows():
                row_dict: Dict[str, Any] = {}
                for c_name in visible_col_names:
                    raw_c = df_str_cols.get(c_name)
                    val = row[raw_c] if raw_c is not None else None
                    if declared_columns and (
                        isinstance(val, Decimal) or (type(val) is int and abs(val) > 2**53 - 1)
                    ):
                        row_dict[c_name] = str(val)
                    else:
                        row_dict[c_name] = cls.convert_to_serializable(val)
                rows.append(row_dict)

        has_more = (offset + len(slice_df)) < total_rows
        resolved_type = (file_type or file_path.suffix.lstrip(".")).lower()

        return {
            "dataset_id": dataset_id,
            "file_id": file_id,
            "file_name": file_name,
            "file_type": resolved_type,
            "parse_status": "parsed",
            "parse_error": None,
            "row_count": total_rows,
            "total_rows": total_rows,
            "column_count": len(all_col_names),
            "total_columns": len(all_col_names),
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "columns": [col.model_dump() for col in visible_columns],
            "all_columns": [col.model_dump() for col in all_columns_meta],
            "column_labels": merged_labels,
            "dataset_json_metadata": dataset_json_metadata,
            "rows": rows,
            "sample_rows": rows,
        }

    @classmethod
    def _read_parquet_preview_slice(
        cls,
        file_path: Path,
        *,
        file_id: str,
        file_name: str,
        dataset_id: Optional[str],
        file_type: Optional[str],
        offset: int,
        limit: int,
        stored_by_name: Mapping[str, Dict[str, Any]],
        label_overrides: Optional[Mapping[str, Optional[str]]],
        column_filter: Optional[str],
        projected_columns: Optional[Sequence[str]],
        should_cancel: Optional[Callable[[], bool]],
        metadata_only: bool,
    ) -> Dict[str, Any]:
        cls._ensure_non_empty_file(file_path)
        parquet = pq.ParquetFile(file_path)
        try:
            schema = parquet.schema_arrow
            names = [str(name) for name in schema.names]
            if projected_columns is not None:
                if not projected_columns or len(projected_columns) > 500:
                    raise PreviewValidationError("Invalid projected column count")
                requested = set(projected_columns)
                if not requested.issubset(set(names)):
                    raise PreviewValidationError("Unknown projected column")
            else:
                requested = None

            intrinsic = cls.extract_parquet_column_labels(schema)
            merged_labels: Dict[str, Optional[str]] = {}
            for name in names:
                stored_label = _normalize_label_text(stored_by_name.get(name, {}).get("label"))
                label = stored_label or intrinsic.get(name)
                if label_overrides and name in label_overrides:
                    label = _normalize_label_text(label_overrides[name]) or label
                merged_labels[name] = label
            needle = (column_filter or "").strip().lower()
            visible_names = [
                name for name in names
                if (requested is None or name in requested)
                and (not needle or needle in name.lower() or needle in (merged_labels[name] or "").lower())
            ]

            total_rows = int(parquet.metadata.num_rows)
            target_end = min(total_rows, offset + limit)
            slices: List[pa.Table] = []
            cursor = 0
            if visible_names and offset < total_rows and not metadata_only:
                for index in range(parquet.num_row_groups):
                    if should_cancel and should_cancel():
                        raise PreviewCancelled()
                    group_rows = int(parquet.metadata.row_group(index).num_rows)
                    group_start, group_end = cursor, cursor + group_rows
                    cursor = group_end
                    if group_end <= offset:
                        continue
                    if group_start >= target_end:
                        break
                    group = parquet.read_row_group(index, columns=visible_names)
                    local_start = max(0, offset - group_start)
                    local_end = min(group_rows, target_end - group_start)
                    if local_end > local_start:
                        slices.append(group.slice(local_start, local_end - local_start))
            table = (slices[0] if len(slices) == 1 else pa.concat_tables(slices)) if slices else None
            values = table.to_pylist() if table is not None else []
            window_length = max(0, target_end - offset)
            visible_set = set(visible_names)
            nullable_integer_names = {
                name for name in visible_names
                if table is not None and pa.types.is_integer(schema.field(name).type)
                and table.column(name).null_count > 0
            }
            numeric_only_with_float = table is not None and bool(visible_names) and all(
                pa.types.is_integer(schema.field(name).type) or pa.types.is_floating(schema.field(name).type)
                for name in visible_names
            ) and any(pa.types.is_floating(schema.field(name).type) for name in visible_names)

            def serialized_cell(name: str, value: Any) -> Any:
                result = cls.convert_to_serializable(value)
                if isinstance(result, int) and not isinstance(result, bool) and (
                    name in nullable_integer_names or numeric_only_with_float
                ):
                    return float(result)
                return result

            rows = [
                {name: serialized_cell(name, value) for name, value in record.items()}
                for record in values
            ] if visible_names else ([{} for _ in range(window_length)] if not metadata_only else [])

            all_meta: List[ColumnInfo] = []
            for name in names:
                stored = stored_by_name.get(name)
                if stored is not None:
                    meta = ColumnInfo(
                        name=name, label=merged_labels[name],
                        data_type=str(stored.get("data_type") or "text"),
                        non_null_count=int(stored.get("non_null_count") or 0),
                        unique_count=int(stored.get("unique_count") or 0),
                        sample_values=[str(v) for v in (stored.get("sample_values") or [])],
                    )
                else:
                    arrow_type = schema.field(name).type
                    data_type = "date" if pa.types.is_temporal(arrow_type) else (
                        "categorical" if pa.types.is_boolean(arrow_type) else
                        "numeric" if pa.types.is_integer(arrow_type) or pa.types.is_floating(arrow_type) or pa.types.is_decimal(arrow_type)
                        else "text"
                    )
                    observed = [record.get(name) for record in rows] if name in visible_set else []
                    series = pd.Series(observed)
                    meta = ColumnInfo(
                        name=name, label=merged_labels[name], data_type=data_type,
                        non_null_count=int(series.notna().sum()),
                        unique_count=int(series.nunique()) if observed else 0,
                        sample_values=cls.get_sample_values(series) if observed else [],
                    )
                all_meta.append(meta)
            visible = [meta for meta in all_meta if meta.name in visible_set]
            return {
                "dataset_id": dataset_id, "file_id": file_id, "file_name": file_name,
                "file_type": (file_type or "parquet").lower(), "parse_status": "parsed",
                "parse_error": None, "row_count": total_rows, "total_rows": total_rows,
                "column_count": len(names), "total_columns": len(names),
                "offset": offset, "limit": limit,
                "has_more": offset + window_length < total_rows,
                "columns": [col.model_dump() for col in visible],
                "all_columns": [col.model_dump() for col in all_meta],
                "column_labels": merged_labels, "rows": rows, "sample_rows": rows,
                "metadata_only": metadata_only,
            }
        finally:
            parquet.close()

    @classmethod
    def get_preview(
        cls,
        file_path: Path,
        file_id: str,
        file_name: str,
        *,
        dataset_id: Optional[str] = None,
        file_type: Optional[str] = None,
        offset: int = 0,
        limit: int = DEFAULT_PREVIEW_LIMIT,
        known_total_rows: Optional[int] = None,
        stored_column_info_json: Optional[str] = None,
        label_overrides: Optional[Mapping[str, Optional[str]]] = None,
        column_filter: Optional[str] = None,
    ) -> dict:
        """Get a paginated preview of the file including column labels and sliced rows."""
        return cls.read_preview_slice(
            file_path,
            file_id=file_id,
            file_name=file_name,
            dataset_id=dataset_id,
            file_type=file_type,
            offset=offset,
            limit=limit,
            known_total_rows=known_total_rows,
            stored_column_info_json=stored_column_info_json,
            label_overrides=label_overrides,
            column_filter=column_filter,
        )
