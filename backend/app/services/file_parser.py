import csv
from datetime import date, datetime, time
from decimal import Decimal
import io
import itertools
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import warnings

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyreadstat

from ..config import DEFAULT_PREVIEW_LIMIT, MAX_SAMPLE_VALUES
from ..schemas.dataset import ColumnInfo

DIFF_EMPTY_CELL_NA_VALUES = [""]

PARQUET_FIELD_LABEL_KEYS = (
    "label",
    "sas:label",
    "cdisc_label",
    "variable_label",
    "description",
    "comment",
)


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


def _decode_csv_bytes(raw_bytes: bytes) -> str:
    """
    Validate non-empty, NUL-free UTF-8 / UTF-8-SIG CSV bytes (consistent with `#17` CodebookService).
    Rejects binary payloads containing NUL bytes (`\\x00`) or invalid UTF-8 byte sequences.
    """
    if not raw_bytes:
        raise ValueError("Uploaded CSV file is empty (0 bytes).")
    if b"\x00" in raw_bytes:
        raise ValueError("Malformed CSV file: binary NUL bytes detected.")

    decoded = raw_bytes.decode("utf-8-sig")
    if not decoded.strip():
        raise ValueError("Uploaded CSV file contains no tabular header or data.")
    return decoded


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

        if suffix == ".csv":
            decoded = _decode_csv_bytes(file_path.read_bytes())
            df_head = pd.read_csv(
                io.StringIO(decoded),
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
            decoded = _decode_csv_bytes(file_path.read_bytes())
            if wanted:
                raw_cols = pd.read_csv(io.StringIO(decoded), nrows=0).columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched
            df = pd.read_csv(io.StringIO(decoded), dtype=dtype_map)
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

        if suffix in (".sas7bdat", ".xpt", ".parquet"):
            df, _ = cls.read_file_with_labels(file_path, string_columns=string_columns)
            # In SAS/XPT character columns, empty string "" represents missing character value
            for col in df.columns:
                if pd.api.types.is_object_dtype(df[col].dtype) or pd.api.types.is_string_dtype(df[col].dtype):
                    df[col] = df[col].replace("", np.nan)
            return df

        if suffix == ".csv":
            raw_bytes = file_path.read_bytes()
            decoded_text = raw_bytes.decode("utf-8-sig")
            if "\x00" in decoded_text or not decoded_text.strip():
                raise ValueError("Tabular CSV file is malformed or empty.")

            dtype_map = None
            if wanted:
                raw_cols = pd.read_csv(
                    io.StringIO(decoded_text),
                    nrows=0,
                    keep_default_na=False,
                ).columns
                matched = {raw_c: str for raw_c in raw_cols if str(raw_c) in wanted}
                if matched:
                    dtype_map = matched

            return pd.read_csv(
                io.StringIO(decoded_text),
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
                data_type=cls.infer_data_type(series),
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
    def _read_csv_window(
        cls,
        file_path: Path,
        *,
        offset: int,
        limit: int,
        known_total_rows: Optional[int] = None,
    ) -> Tuple[pd.DataFrame, int, List[str], Dict[str, Optional[str]]]:
        """
        Stream `[offset : offset + limit)` from a CSV file without calling `Path.read_bytes()`
        or materializing/decoding the full file into memory.
        """
        cls._ensure_non_empty_file(file_path)

        with open(file_path, "rb") as bf:
            prefix_sample = bf.read(65536)
        if not prefix_sample:
            raise ValueError("Uploaded CSV file is empty (0 bytes).")
        if b"\x00" in prefix_sample:
            raise ValueError("Malformed CSV file: binary NUL bytes detected.")

        for enc in ("utf-8-sig", "gb18030", "latin-1"):
            try:
                with open(file_path, "r", encoding=enc, newline="") as text_stream:
                    raw_reader = csv.reader(text_stream)
                    non_empty_records = (row for row in raw_reader if len(row) > 0)

                    header = next(non_empty_records, None)
                    if header is None or all(cell.strip() == "" for cell in header) and len(header) <= 1:
                        raise ValueError("Uploaded CSV file contains no tabular header or data.")
                    if any("\x00" in cell for cell in header):
                        raise ValueError("Malformed CSV file: binary NUL bytes detected.")

                    head_buf = io.StringIO()
                    csv.writer(head_buf, lineterminator="\n").writerow(header)
                    head_buf.seek(0)
                    head_df = pd.read_csv(head_buf, nrows=0)
                    col_names = [str(c) for c in head_df.columns]
                    labels: Dict[str, Optional[str]] = {c: None for c in col_names}

                    if known_total_rows is not None:
                        total_rows = int(known_total_rows)
                        if total_rows <= 0 or offset >= total_rows or limit <= 0:
                            return pd.DataFrame(columns=col_names), total_rows, col_names, labels
                        # Stream and skip `offset` data records, stop reading immediately at `offset + limit`
                        for skipped_row in itertools.islice(non_empty_records, offset):
                            if any("\x00" in cell for cell in skipped_row):
                                raise ValueError("Malformed CSV file: binary NUL bytes detected.")
                        window_records = list(itertools.islice(non_empty_records, limit))
                    else:
                        skipped = 0
                        for skipped_row in itertools.islice(non_empty_records, offset):
                            if any("\x00" in cell for cell in skipped_row):
                                raise ValueError("Malformed CSV file: binary NUL bytes detected.")
                            skipped += 1
                        if skipped < offset or limit <= 0:
                            remaining = sum(1 for _ in non_empty_records) if skipped == offset else 0
                            total_rows = skipped + remaining
                            return pd.DataFrame(columns=col_names), total_rows, col_names, labels
                        window_records = list(itertools.islice(non_empty_records, limit))
                        remaining = sum(1 for _ in non_empty_records)
                        total_rows = skipped + len(window_records) + remaining

                    for rec in window_records:
                        if any("\x00" in cell for cell in rec):
                            raise ValueError("Malformed CSV file: binary NUL bytes detected.")

                    if not window_records:
                        return pd.DataFrame(columns=col_names), total_rows, col_names, labels

                    slice_buf = io.StringIO()
                    writer = csv.writer(slice_buf, lineterminator="\n")
                    writer.writerow(header)
                    writer.writerows(window_records)
                    slice_buf.seek(0)
                    slice_df = pd.read_csv(slice_buf)
                    return slice_df, total_rows, col_names, labels
            except UnicodeDecodeError:
                continue

        raise ValueError("Failed to decode character encoding in CSV file.")

    @classmethod
    def _read_window_dataframe(
        cls,
        file_path: Path,
        *,
        offset: int,
        limit: int,
        known_total_rows: Optional[int] = None,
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
    ) -> Dict[str, Any]:
        """
        Read a bounded `[offset : offset + limit]` page of a tabular file along with merged
        CDISC / `#17` variable labels and pagination metadata.
        """
        slice_df, total_rows, all_col_names, intrinsic_labels = cls._read_window_dataframe(
            file_path,
            offset=offset,
            limit=limit,
            known_total_rows=known_total_rows,
        )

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

        merged_labels: Dict[str, Optional[str]] = {}
        all_columns_meta: List[ColumnInfo] = []

        for col_name in all_col_names:
            stored = stored_by_name.get(col_name)
            lbl = intrinsic_labels.get(col_name)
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
            "column_labels": merged_labels,
            "rows": rows,
            "sample_rows": rows,
        }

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
