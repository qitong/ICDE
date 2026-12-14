"""
Dual-layer credential scrubber (`SecretScrubber`), streaming boundary holdback scrubber
(`StreamingSecretScrubber`), and UTF-8 100KB (`102,400` bytes) safe payload truncator
for ICDE chat turn persistence and local audit log export.

Guarantees:
1. Layer 1 (Recursive Dictionary / Multi-Layer Encoded JSON Key Scrubbing):
   - Case-insensitive, separator-normalized sensitive key matching (`api_key`, `authorization`,
     `bearer`, `token`, `access_token`, `x_icde_trial_token`, `secret`, `client_secret`,
     `password`, `private_key`, `cookie`, etc. -> `"[REDACTED]"`).
   - Recursively decodes bounded multi-encoded JSON strings (`{...}`, `[...]`, and `"..."` string
     literals) up to `MAX_JSON_DECODE_DEPTH = 6`, scrubbing keys and values at every level.
   - Explicit whitelist preservation for integer/metric token fields (`prompt_tokens`,
     `completion_tokens`, `total_tokens`, `max_tokens`, `token_count`, `tokens_used`,
     `token_source`, etc.) so observability counters are never corrupted.
2. Layer 2 (Strict Linear-Time `O(N)` String & Stack-Trace Pattern Scrubbing):
   - Uses `O(N)` linear scanners around `"://"` (URL userinfo credentials) and `"-----BEGIN "`
     (closed & unclosed PEM private key blocks) with zero super-linear regex backtracking on
     `150KB+` adversarial strings.
   - Uses ASCII non-identifier boundaries `(?<![A-Za-z0-9_-])` so secrets concatenated
     directly adjacent to multibyte CJK characters never escape matching.
   - Scrubs `sk-*` / `ant-*`, `Bearer` / `Basic` headers, `ghp_*` / `github_pat_*` /
     `AIza*` / `AKIA*` / `xox*` tokens, inline key-value assignments (including arbitrarily
     backslash-escaped JSON quotes `\"api_key\": \"...\"` / `\\\"token\\\":\\\"...\\\"`), and
     personal host paths (`<REDACTED_PATH>`).
3. Streaming Holdback Defense (`StreamingSecretScrubber`):
   - Buffers live SSE text deltas behind a rolling holdback window so credentials split across
     arbitrary chunk boundaries (`"Authorization: Bearer "` + `"secret"`, `"sk-"` + `"..."`, etc.)
     are never emitted unredacted over SSE or persisted to `chat_messages`.
4. Scrub-Before-Truncate UTF-8 `102,400`-Byte Ceiling:
   - Executes full dual-layer scrubbing BEFORE checking byte length so credentials straddling
     the `102,400`-byte boundary are replaced prior to slicing on valid UTF-8 boundaries.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, List, Optional

MAX_PAYLOAD_BYTES: int = 100 * 1024  # 102,400 bytes
MAX_JSON_DECODE_DEPTH: int = 6
STREAM_HOLDBACK_CHARS: int = 256
MAX_STREAM_BUFFER_CHARS: int = 16 * 1024  # 16,384 chars cap for unclosed PEM / non-whitespace runs
_STREAM_BATCH_EMIT_CHARS: int = 2048
_MAX_JSON_HOLDBACK_WINDOW: int = 2048
_LONG_SENSITIVE_QUOTE_TRIGGER_CHARS: int = 1024

REDACTED_VALUE: str = "[REDACTED]"
REDACTED_PATH_VALUE: str = "<REDACTED_PATH>"
TRUNCATION_SUFFIX: str = "...[TRUNCATED]"

SAFE_TOKEN_METRIC_KEYS = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "max_tokens",
        "min_tokens",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "tokens_used",
        "token_count",
        "token_limit",
        "token_budget",
        "token_source",
        "token_usage",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
    }
)

SENSITIVE_EXACT_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "gemini_api_key",
        "kimi_api_key",
        "moonshot_api_key",
        "authorization",
        "proxy_authorization",
        "www_authenticate",
        "bearer",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "bearer_token",
        "session_token",
        "csrf_token",
        "x_icde_trial_token",
        "trial_auth_token",
        "icde_auth_token",
        "secret",
        "client_secret",
        "app_secret",
        "jwt_secret",
        "webhook_secret",
        "encryption_key",
        "llm_encryption_key",
        "password",
        "passwd",
        "pwd",
        "icde_auth_password",
        "opencode_server_password",
        "private_key",
        "access_key",
        "access_key_id",
        "secret_key",
        "secret_access_key",
        "cookie",
        "set_cookie",
        "session_key",
        "credential",
        "credentials",
    }
)

SENSITIVE_KEY_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_secret",
    "_password",
    "_passwd",
    "_pwd",
    "_private_key",
    "_access_key",
    "_secret_key",
    "_auth_token",
    "_access_token",
    "_refresh_token",
    "_id_token",
    "_bearer_token",
    "_trial_token",
    "_session_key",
    "_cookie",
    "_credentials",
)

_KEY_NORM_RE = re.compile(r"[^a-z0-9]+")

# RFC 3986 scheme & authority delimiter character sets for O(N) URL userinfo scanner
_RFC3986_SCHEME_ALPHA = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
_RFC3986_SCHEME_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+.-"
)
_URL_AUTHORITY_STOP_CHARS = frozenset("/?# \t\r\n'\"<>)[],;\\")
_PEM_LABEL_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")
_PEM_BEGIN_PREFIX: str = "-----BEGIN "
_PEM_END_PREFIX: str = "-----END "
_PEM_KEY_SUFFIX: str = "PRIVATE KEY-----"
_PEM_LABEL_WINDOW: int = 48
_PEM_MAX_LABEL_LEN: int = _PEM_LABEL_WINDOW - len(_PEM_KEY_SUFFIX)  # 32 chars
_PEM_MAX_BEGIN_BANNER_LEN: int = len(_PEM_BEGIN_PREFIX) + _PEM_LABEL_WINDOW  # 59 chars
_PEM_STREAM_TAIL_OVERLAP: int = 80

# HTTP Bearer / Basic scheme credentials (literal keyword prefix -> O(N), CJK-safe ASCII boundary)
_BEARER_BASIC_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(Bearer|Basic)[ \t]+(?!\[REDACTED\])[A-Za-z0-9._~+/=-]+"
)

# Common API token prefixes (literal prefixes + disjoint single char class -> strict O(N))
_KNOWN_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-ant-[A-Za-z0-9_-]{8,}"
    r"|sk-[A-Za-z0-9_-]{8,}"
    r"|ant-[A-Za-z0-9_-]{8,}"
    r"|gh[pousr]_[A-Za-z0-9_]{12,}"
    r"|github_pat_[A-Za-z0-9_]{12,}"
    r"|AIza[0-9A-Za-z_-]{16,}"
    r"|AKIA[0-9A-Z]{16}(?![A-Za-z0-9])"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r")"
)

# Inline key=value / "key": "value" / \"key\": \"value\" header matcher (strict O(N):
# anchored at identifier start `(?<![A-Za-z0-9_.-])` with bounded single char class `{1,95}`
# and validated dynamically via `SecretScrubber.is_sensitive_key`)
_KV_KEY_HEADER_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])"
    r"([A-Za-z][A-Za-z0-9_-]{1,95})"
    r"((?:\\*['\"])?)"
    r"([ \t]*[=:][ \t]*)"
    r"((?:\\*['\"])?)"
)

_UNQUOTED_VALUE_STOP_CHARS = frozenset(" \t\r\n'\"\\,;}{)]")
_PATH_TOKEN_STOP_CHARS = frozenset(" \t\r\n'\"\\,;}{)]>")
_URL_USERINFO_SUPPRESS_STOPS = frozenset("@/?# \t\r\n'\"<>)[],;\\")

# Personal host home directory paths (macOS / Linux / Windows)
# Disjoint `/` vs segment characters -> strict O(N), leaves adjacent CJK characters intact
_UNIX_PERSONAL_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:(?:/private)?/Users|/home)/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._~@-]+)*"
)
_WINDOWS_PERSONAL_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])[A-Za-z]:\\Users\\[A-Za-z0-9._-]+(?:\\[A-Za-z0-9._~@-]+)*"
)

# Cleanup regex if a byte-budget slice happened to split a redaction placeholder right at the tail
_PARTIAL_PLACEHOLDER_TAIL_RE = re.compile(
    r"(?:\[REDACTE?D?|\[REDAC?T?|\[RED?A?|\[RE?|<REDACTED_PAT?H?|<REDACTED_?P?A?|<REDAC?T?E?D?|<RE?D?)$"
)

# Trailing keywords before a whitespace boundary that require holding back for the following value
_DANGLING_VALUE_KEYWORDS = frozenset(
    {
        "bearer",
        "basic",
        "authorization",
        "proxy-authorization",
        "proxy_authorization",
        "api_key",
        "apikey",
        "x-api-key",
        "x_api_key",
        "token",
        "access_token",
        "refresh_token",
        "auth_token",
        "x-icde-trial-token",
        "x_icde_trial_token",
        "trial_auth_token",
        "secret",
        "client_secret",
        "password",
        "passwd",
        "pwd",
        "private_key",
        "secret_key",
        "access_key",
        "cookie",
        "set-cookie",
        "set_cookie",
        "session_key",
    }
)


def _find_pem_begin_banner(text: str, start: int = 0) -> Optional[tuple[int, int]]:
    """Locate earliest `-----BEGIN <LABEL>PRIVATE KEY-----` at or after `start` in `O(N)`."""
    n = len(text)
    cursor = max(0, start)
    while cursor < n:
        b_idx = text.find(_PEM_BEGIN_PREFIX, cursor)
        if b_idx == -1:
            return None
        label_start = b_idx + len(_PEM_BEGIN_PREFIX)
        k_idx = text.find(
            _PEM_KEY_SUFFIX,
            label_start,
            min(n, label_start + _PEM_LABEL_WINDOW),
        )
        if k_idx == -1:
            cursor = label_start
            continue
        label = text[label_start:k_idx]
        if any(ch not in _PEM_LABEL_CHARS for ch in label):
            cursor = label_start
            continue
        return b_idx, k_idx + len(_PEM_KEY_SUFFIX)
    return None


def _find_pem_end_banner(text: str, start: int = 0) -> Optional[tuple[int, int]]:
    """Locate earliest `-----END <LABEL>PRIVATE KEY-----` at or after `start` in `O(N)`."""
    n = len(text)
    cursor = max(0, start)
    while cursor < n:
        e_idx = text.find(_PEM_END_PREFIX, cursor)
        if e_idx == -1:
            return None
        e_label_start = e_idx + len(_PEM_END_PREFIX)
        ek_idx = text.find(
            _PEM_KEY_SUFFIX,
            e_label_start,
            min(n, e_label_start + _PEM_LABEL_WINDOW),
        )
        if ek_idx != -1 and all(
            ch in _PEM_LABEL_CHARS for ch in text[e_label_start:ek_idx]
        ):
            return e_idx, ek_idx + len(_PEM_KEY_SUFFIX)
        cursor = e_label_start
    return None


def _is_partial_pem_begin_banner(candidate: str) -> bool:
    """Return True if `candidate` is a non-empty proper prefix of a valid PEM `BEGIN` banner."""
    if not candidate or len(candidate) >= _PEM_MAX_BEGIN_BANNER_LEN:
        return False
    if len(candidate) <= len(_PEM_BEGIN_PREFIX):
        return _PEM_BEGIN_PREFIX.startswith(candidate)
    if not candidate.startswith(_PEM_BEGIN_PREFIX):
        return False
    rest = candidate[len(_PEM_BEGIN_PREFIX) :]
    if len(rest) <= _PEM_MAX_LABEL_LEN and all(ch in _PEM_LABEL_CHARS for ch in rest):
        return True
    min_k = max(0, len(rest) - len(_PEM_KEY_SUFFIX) + 1)
    max_k = min(len(rest), _PEM_MAX_LABEL_LEN + 1)
    for k in range(min_k, max_k):
        if _PEM_KEY_SUFFIX.startswith(rest[k:]) and all(
            ch in _PEM_LABEL_CHARS for ch in rest[:k]
        ):
            return True
    return False


def _find_partial_pem_begin_tail(buf: str) -> Optional[int]:
    """If `buf` ends with an incomplete `-----BEGIN <LABEL>PRIVATE KEY-----` prefix, return its index."""
    n = len(buf)
    start = max(0, n - (_PEM_MAX_BEGIN_BANNER_LEN - 1))
    idx = buf.find("-", start)
    while idx != -1:
        if _is_partial_pem_begin_banner(buf[idx:]):
            return idx
        idx = buf.find("-", idx + 1)
    return None


def _scrub_pem_private_keys_linear(text: str) -> str:
    r"""
    Scrub closed and unclosed PEM private key blocks in strict `O(N)` linear time
    using bounded `str.find` without regex `[\s\S]*?` backtracking.
    """
    if _PEM_BEGIN_PREFIX not in text or _PEM_KEY_SUFFIX not in text:
        return text

    n = len(text)
    cursor = 0
    last_emit = 0
    out_parts: List[str] = []

    while cursor < n:
        begin_match = _find_pem_begin_banner(text, cursor)
        if begin_match is None:
            break
        b_idx, hdr_end = begin_match

        out_parts.append(text[last_emit:b_idx])
        out_parts.append(REDACTED_VALUE)

        end_match = _find_pem_end_banner(text, hdr_end)
        if end_match is None:
            # Unclosed/truncated PEM private key block: redact through end of string in O(1)
            last_emit = n
            break

        _, closed_end_pos = end_match
        last_emit = closed_end_pos
        cursor = closed_end_pos

    if not out_parts:
        return text
    if last_emit < n:
        out_parts.append(text[last_emit:])
    return "".join(out_parts)


def _has_valid_preceding_url_scheme(text: str, colon_idx: int) -> bool:
    """
    Inspect at most `32` preceding RFC-3986 scheme characters before `://` in `O(1)` time.
    """
    if colon_idx <= 0:
        return False
    if text[colon_idx - 1] not in _RFC3986_SCHEME_CHARS:
        return False

    limit = max(0, colon_idx - 32)
    i = colon_idx - 1
    has_alpha = False
    while i >= limit and text[i] in _RFC3986_SCHEME_CHARS:
        if text[i] in _RFC3986_SCHEME_ALPHA:
            has_alpha = True
        i -= 1
    return has_alpha


def _scrub_url_userinfo_linear(text: str) -> str:
    """
    Scrub `scheme://user:pass@host` and `scheme://token@host` userinfo credentials
    in strict `O(N)` linear time with zero regex backtracking.
    """
    if "://" not in text or "@" not in text:
        return text

    n = len(text)
    search_from = 0
    last_emit = 0
    out_parts: List[str] = []

    while search_from < n:
        sep_idx = text.find("://", search_from)
        if sep_idx == -1:
            break

        auth_start = sep_idx + 3
        if not _has_valid_preceding_url_scheme(text, sep_idx):
            search_from = auth_start
            continue

        # Scan forward through authority segment up to first path/query/whitespace delimiter
        # (never crosses `/`, so consecutive `://` occurrences never re-scan overlapping regions)
        i = auth_start
        at_idx = -1
        while i < n and text[i] not in _URL_AUTHORITY_STOP_CHARS:
            if text[i] == "@":
                at_idx = i
            i += 1

        if at_idx > auth_start:
            userinfo = text[auth_start:at_idx]
            if userinfo != REDACTED_VALUE:
                out_parts.append(text[last_emit:auth_start])
                out_parts.append(REDACTED_VALUE)
                last_emit = at_idx

        search_from = max(auth_start, i)

    if not out_parts:
        return text
    if last_emit < n:
        out_parts.append(text[last_emit:])
    return "".join(out_parts)


@dataclass(frozen=True)
class ScrubbedPayload:
    """Result of dual-layer secret scrubbing and UTF-8 byte-ceiling enforcement."""

    text: str
    truncated: bool
    original_bytes: int
    byte_length: int


class SecretScrubber:
    """Stateless dual-layer credential and personal-path scrubber with UTF-8 100KB ceiling."""

    MAX_BYTES: int = MAX_PAYLOAD_BYTES

    @staticmethod
    def normalize_key(key: str) -> str:
        return _KEY_NORM_RE.sub("_", str(key).strip().lower()).strip("_")

    @classmethod
    def is_sensitive_key(cls, key: str, value: Any = None) -> bool:
        """
        Return True if dictionary `key` is a credential/secret field, while strictly
        protecting integer/metric token count fields (`prompt_tokens`, `total_tokens`, etc.).
        """
        norm = cls.normalize_key(key)
        if not norm:
            return False
        if norm in SAFE_TOKEN_METRIC_KEYS:
            return False
        if (
            (norm.endswith("_tokens") or norm.endswith("_token_count"))
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            return False
        if norm in SENSITIVE_EXACT_KEYS:
            return True
        if norm.endswith(SENSITIVE_KEY_SUFFIXES):
            return True
        if norm.endswith("_token") and not isinstance(value, (bool, int, float, Mapping, list, tuple)):
            return True
        return False

    @classmethod
    def _is_already_redacted_kv_value(
        cls,
        norm_key: str,
        raw_val: str,
        text: str,
        val_end: int,
    ) -> bool:
        if (
            not raw_val
            or raw_val in (REDACTED_VALUE, REDACTED_PATH_VALUE)
            or raw_val.startswith("[REDACTED")
            or raw_val.startswith("<REDACTED_PATH")
        ):
            return True
        if norm_key in ("authorization", "proxy_authorization"):
            low = raw_val.lower()
            if low in ("bearer", "basic"):
                tail = text[val_end : val_end + 24].lstrip()
                if tail.startswith(REDACTED_VALUE):
                    return True
            elif low.startswith(("bearer ", "basic ")):
                rest = raw_val.split(None, 1)
                if len(rest) == 2 and rest[1].lstrip().startswith(REDACTED_VALUE):
                    return True
        return False

    @classmethod
    def _scrub_kv_secrets_linear(cls, text: str) -> str:
        """
        Strict `O(N)` linear key-value assignment scrubber dynamically backed by
        `SecretScrubber.is_sensitive_key` across unquoted, quoted (`"..."`/`'...'`),
        and multi-backslash-escaped (`\\"key\\": \\"value\\"`) assignments.
        """
        n = len(text)
        skip_until = 0
        last_emit = 0
        out_parts: List[str] = []

        for match in _KV_KEY_HEADER_RE.finditer(text):
            if match.start() < skip_until:
                continue

            key_name, key_close_q, sep, val_open_q = match.groups()
            norm_key = cls.normalize_key(key_name)
            if norm_key in SAFE_TOKEN_METRIC_KEYS:
                continue

            # Fast preliminary check before extracting value
            if not cls.is_sensitive_key(key_name):
                continue

            val_start = match.end()
            if val_start >= n:
                break

            if val_open_q in ('"', "'"):
                # Unescaped quote: scan linearly to matching unescaped quote (or EOF if unclosed)
                escaped = False
                val_end = n
                i = val_start
                while i < n:
                    ch = text[i]
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == val_open_q:
                        val_end = i
                        break
                    i += 1
                raw_val = text[val_start:val_end]
                if cls._is_already_redacted_kv_value(norm_key, raw_val, text, val_end):
                    skip_until = min(n, val_end + 1)
                    continue
                out_parts.append(text[last_emit:val_start])
                out_parts.append(REDACTED_VALUE)
                last_emit = val_end
                skip_until = min(n, val_end + 1)
            elif val_open_q:
                # Backslash-escaped quote delimiter (e.g. `\"` or `\\\"`)
                close_idx = text.find(val_open_q, val_start)
                # Also bound at unescaped outer quote or newline if malformed
                unquoted_stop = text.find('"', val_start)
                if close_idx != -1:
                    val_end = close_idx
                elif unquoted_stop != -1 and (unquoted_stop == 0 or text[unquoted_stop - 1] != "\\"):
                    val_end = unquoted_stop
                else:
                    val_end = n
                raw_val = text[val_start:val_end]
                if cls._is_already_redacted_kv_value(norm_key, raw_val, text, val_end):
                    skip_until = min(n, val_end + len(val_open_q))
                    continue
                out_parts.append(text[last_emit:val_start])
                out_parts.append(REDACTED_VALUE)
                last_emit = val_end
                skip_until = min(n, val_end + len(val_open_q))
            else:
                # Unquoted value: consume contiguous token up to delimiter
                i = val_start
                while i < n:
                    ch = text[i]
                    if ch in _UNQUOTED_VALUE_STOP_CHARS:
                        if ch == "\\" and i + 1 < n and text[i + 1] not in _UNQUOTED_VALUE_STOP_CHARS:
                            i += 2
                            continue
                        break
                    i += 1
                val_end = i
                raw_val = text[val_start:val_end]
                if not raw_val:
                    continue
                # Respect integer/float exemptions on `*_token` / `*_tokens` keys
                if raw_val.isdigit() and not cls.is_sensitive_key(key_name, int(raw_val)):
                    skip_until = val_end
                    continue
                if raw_val in ("true", "false", "null", "None", "True", "False") and not (
                    norm_key in SENSITIVE_EXACT_KEYS or norm_key.endswith(SENSITIVE_KEY_SUFFIXES)
                ):
                    skip_until = val_end
                    continue
                if cls._is_already_redacted_kv_value(norm_key, raw_val, text, val_end):
                    skip_until = val_end
                    continue
                out_parts.append(text[last_emit:val_start])
                out_parts.append(REDACTED_VALUE)
                last_emit = val_end
                skip_until = val_end

        if not out_parts:
            return text
        if last_emit < n:
            out_parts.append(text[last_emit:])
        return "".join(out_parts)

    @classmethod
    def scrub_string(cls, text: str) -> str:
        """Apply strict `O(N)` Layer 2 scrubbing across a string or stack trace."""
        if not text:
            return text

        sanitized = text
        sanitized = _scrub_pem_private_keys_linear(sanitized)
        sanitized = _scrub_url_userinfo_linear(sanitized)
        sanitized = _BEARER_BASIC_RE.sub(rf"\1 {REDACTED_VALUE}", sanitized)
        sanitized = _KNOWN_TOKEN_PREFIX_RE.sub(REDACTED_VALUE, sanitized)
        if ":" in sanitized or "=" in sanitized:
            sanitized = cls._scrub_kv_secrets_linear(sanitized)
        if "/Users/" in sanitized or "/home/" in sanitized:
            sanitized = _UNIX_PERSONAL_PATH_RE.sub(REDACTED_PATH_VALUE, sanitized)
        if ":\\" in sanitized:
            sanitized = _WINDOWS_PERSONAL_PATH_RE.sub(REDACTED_PATH_VALUE, sanitized)
        return sanitized

    @classmethod
    def _scrub_data_tracked(
        cls,
        value: Any,
        *,
        _depth: int = 0,
        _json_depth: int = 0,
    ) -> tuple[Any, bool]:
        """
        Internal recursive dual-layer scrubber returning `(scrubbed_value, was_redacted)`.
        When a JSON-encoded string produces zero redactions across Layer 1 and Layer 2,
        `was_redacted` is `False` and the exact original string formatting is preserved.
        """
        if value is None or isinstance(value, (bool, int, float)):
            return value, False

        if _depth > 32:
            raw_s = str(value)
            scrubbed_s = cls.scrub_string(raw_s)
            return scrubbed_s, (scrubbed_s != value)

        if isinstance(value, Mapping):
            cleaned_dict: dict[str, Any] = {}
            changed = False
            for raw_k, raw_v in value.items():
                key_str = str(raw_k)
                safe_key = cls.scrub_string(key_str)
                if safe_key != raw_k:
                    changed = True
                if cls.is_sensitive_key(key_str, raw_v):
                    cleaned_dict[safe_key] = REDACTED_VALUE
                    if raw_v != REDACTED_VALUE:
                        changed = True
                else:
                    sub_val, sub_changed = cls._scrub_data_tracked(
                        raw_v,
                        _depth=_depth + 1,
                        _json_depth=_json_depth,
                    )
                    cleaned_dict[safe_key] = sub_val
                    if sub_changed:
                        changed = True
            return cleaned_dict, changed

        if isinstance(value, list):
            cleaned_list: list[Any] = []
            changed = False
            for item in value:
                sub_item, sub_changed = cls._scrub_data_tracked(
                    item,
                    _depth=_depth + 1,
                    _json_depth=_json_depth,
                )
                cleaned_list.append(sub_item)
                if sub_changed:
                    changed = True
            return cleaned_list, changed

        if isinstance(value, tuple):
            cleaned_tuple_list: list[Any] = []
            for item in value:
                sub_item, _ = cls._scrub_data_tracked(
                    item,
                    _depth=_depth + 1,
                    _json_depth=_json_depth,
                )
                cleaned_tuple_list.append(sub_item)
            return cleaned_tuple_list, True

        if isinstance(value, str):
            if _json_depth < MAX_JSON_DECODE_DEPTH:
                l_stripped = value.lstrip()
                leading_ws = value[: len(value) - len(l_stripped)]
                stripped = l_stripped.rstrip()
                trailing_ws = l_stripped[len(stripped) :]

                if (stripped.startswith("{") and stripped.endswith("}")) or (
                    stripped.startswith("[") and stripped.endswith("]")
                ):
                    try:
                        parsed = json.loads(stripped)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        parsed = None
                    if isinstance(parsed, (Mapping, list)):
                        scrubbed_parsed, inner_changed = cls._scrub_data_tracked(
                            parsed,
                            _depth=_depth + 1,
                            _json_depth=_json_depth + 1,
                        )
                        if not inner_changed:
                            layer2_str = cls.scrub_string(value)
                            return layer2_str, (layer2_str != value)
                        seps = (
                            (",", ":")
                            if (": " not in stripped and ", " not in stripped)
                            else None
                        )
                        re_dumped = json.dumps(
                            scrubbed_parsed,
                            ensure_ascii=False,
                            separators=seps,
                        )
                        return f"{leading_ws}{cls.scrub_string(re_dumped)}{trailing_ws}", True
                elif (
                    len(stripped) >= 2
                    and stripped.startswith('"')
                    and stripped.endswith('"')
                ):
                    try:
                        decoded_str = json.loads(stripped)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        decoded_str = None
                    if isinstance(decoded_str, str) and decoded_str != value:
                        scrubbed_inner, inner_changed = cls._scrub_data_tracked(
                            decoded_str,
                            _depth=_depth + 1,
                            _json_depth=_json_depth + 1,
                        )
                        if not inner_changed:
                            layer2_str = cls.scrub_string(value)
                            return layer2_str, (layer2_str != value)
                        inner_str = (
                            scrubbed_inner
                            if isinstance(scrubbed_inner, str)
                            else json.dumps(scrubbed_inner, ensure_ascii=False)
                        )
                        re_encoded = json.dumps(inner_str, ensure_ascii=False)
                        return f"{leading_ws}{cls.scrub_string(re_encoded)}{trailing_ws}", True

                if ("{" in stripped or "[" in stripped) and (
                    ":" in stripped or '\\"' in stripped
                ):
                    span_scrubbed, span_changed = cls._scrub_embedded_json_spans(
                        value,
                        _depth=_depth,
                        _json_depth=_json_depth,
                    )
                    if span_changed:
                        return cls.scrub_string(span_scrubbed), True

            layer2_val = cls.scrub_string(value)
            return layer2_val, (layer2_val != value)

        fallback_str = cls.scrub_string(str(value))
        return fallback_str, True

    @classmethod
    def _scrub_embedded_json_spans(
        cls,
        text: str,
        *,
        _depth: int,
        _json_depth: int,
    ) -> tuple[str, bool]:
        """
        Linear `O(N)` scanner locating balanced top-level `{...}` / `[...]` JSON substrings
        embedded in mixed prose and scrubbing them recursively while preserving exact bytes
        on unmodified spans.
        """
        n = len(text)
        cursor = 0
        last_emit = 0
        out_parts: List[str] = []
        any_changed = False

        while cursor < n:
            b_brace = text.find("{", cursor)
            b_brack = text.find("[", cursor)
            if b_brace == -1 and b_brack == -1:
                break
            if b_brace == -1:
                start_idx = b_brack
            elif b_brack == -1:
                start_idx = b_brace
            else:
                start_idx = b_brace if b_brace < b_brack else b_brack

            if text.startswith(REDACTED_VALUE, start_idx):
                cursor = start_idx + len(REDACTED_VALUE)
                continue

            # Fast RFC 8259 first-token check to skip prose brackets like `[Note: ...]` in O(1)
            j = start_idx + 1
            while j < n and text[j] in (" ", "\t", "\r", "\n"):
                j += 1
            if j >= n:
                break
            open_ch = text[start_idx]
            first_inner = text[j]
            if open_ch == "{" and first_inner not in ('"', "}"):
                cursor = start_idx + 1
                continue
            if open_ch == "[" and first_inner not in (
                '"',
                "{",
                "[",
                "]",
                "-",
                "0",
                "1",
                "2",
                "3",
                "4",
                "5",
                "6",
                "7",
                "8",
                "9",
                "t",
                "f",
                "n",
            ):
                cursor = start_idx + 1
                continue

            depth = 0
            in_dq = False
            escaped = False
            end_idx = -1

            for i in range(start_idx, n):
                ch = text[i]
                if in_dq:
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == '"':
                        in_dq = False
                else:
                    if ch == '"':
                        in_dq = True
                    elif ch in ("{", "["):
                        depth += 1
                    elif ch in ("}", "]"):
                        depth -= 1
                        if depth == 0:
                            end_idx = i
                            break

            if end_idx == -1:
                break

            span = text[start_idx : end_idx + 1]
            if len(span) >= 4:
                try:
                    parsed_span = json.loads(span)
                except (json.JSONDecodeError, TypeError, ValueError):
                    parsed_span = None
                if isinstance(parsed_span, (Mapping, list)):
                    scrubbed_span_obj, span_changed = cls._scrub_data_tracked(
                        parsed_span,
                        _depth=_depth + 1,
                        _json_depth=_json_depth + 1,
                    )
                    if span_changed:
                        seps = (
                            (",", ":")
                            if (": " not in span and ", " not in span)
                            else None
                        )
                        re_dumped = json.dumps(
                            scrubbed_span_obj,
                            ensure_ascii=False,
                            separators=seps,
                        )
                        out_parts.append(text[last_emit:start_idx])
                        out_parts.append(re_dumped)
                        last_emit = end_idx + 1
                        any_changed = True

            cursor = end_idx + 1

        if not any_changed:
            return text, False
        if last_emit < n:
            out_parts.append(text[last_emit:])
        return "".join(out_parts), True

    @classmethod
    def scrub_data(
        cls,
        value: Any,
        *,
        _depth: int = 0,
        _json_depth: int = 0,
    ) -> Any:
        """
        Recursively apply Layer 1 (sensitive dict keys & multi-layer JSON decoding up to
        `MAX_JSON_DECODE_DEPTH = 6`) + Layer 2 (`O(N)` string scrubbing) across arbitrary
        Python / JSON data structures while preserving numeric types and exact non-secret
        JSON string formatting.
        """
        scrubbed_value, _ = cls._scrub_data_tracked(
            value,
            _depth=_depth,
            _json_depth=_json_depth,
        )
        return scrubbed_value

    @classmethod
    def scrub_text_with_limit(
        cls,
        raw: Optional[str],
        *,
        max_bytes: int = MAX_PAYLOAD_BYTES,
    ) -> ScrubbedPayload:
        """
        Scrub `raw` with Layer 1 (when JSON text) + Layer 2 FIRST, then enforce
        the `max_bytes` (`102,400` UTF-8 bytes) ceiling on valid UTF-8 character boundaries.
        """
        if raw is None or raw == "":
            return ScrubbedPayload(
                text="",
                truncated=False,
                original_bytes=0,
                byte_length=0,
            )

        raw_str = str(raw)
        original_bytes = len(raw_str.encode("utf-8"))

        # 1. Always scrub BEFORE checking or slicing bytes so boundary-crossing secrets cannot escape
        scrubbed_val = cls.scrub_data(raw_str)
        scrubbed_str = (
            scrubbed_val
            if isinstance(scrubbed_val, str)
            else json.dumps(scrubbed_val, ensure_ascii=False, default=str)
        )
        scrubbed_str = cls.scrub_string(scrubbed_str)
        encoded = scrubbed_str.encode("utf-8")

        if len(encoded) <= max_bytes:
            return ScrubbedPayload(
                text=scrubbed_str,
                truncated=False,
                original_bytes=original_bytes,
                byte_length=len(encoded),
            )

        suffix_bytes = TRUNCATION_SUFFIX.encode("utf-8")
        if max_bytes <= len(suffix_bytes):
            tiny = suffix_bytes[:max_bytes].decode("utf-8", errors="ignore")
            tiny_bytes = tiny.encode("utf-8")
            return ScrubbedPayload(
                text=tiny,
                truncated=True,
                original_bytes=original_bytes,
                byte_length=len(tiny_bytes),
            )

        budget = max_bytes - len(suffix_bytes)
        # Valid UTF-8 boundary truncation: incomplete trailing multibyte sequence is dropped cleanly
        prefix = encoded[:budget].decode("utf-8", errors="ignore")
        prefix = _PARTIAL_PLACEHOLDER_TAIL_RE.sub("", prefix)
        # Post-truncation tail re-scrub defence
        prefix = cls.scrub_string(prefix)
        prefix_encoded = prefix.encode("utf-8")
        if len(prefix_encoded) > budget:
            prefix = prefix_encoded[:budget].decode("utf-8", errors="ignore")
            prefix = _PARTIAL_PLACEHOLDER_TAIL_RE.sub("", prefix)

        final_text = f"{prefix}{TRUNCATION_SUFFIX}"
        final_len = len(final_text.encode("utf-8"))
        return ScrubbedPayload(
            text=final_text,
            truncated=True,
            original_bytes=original_bytes,
            byte_length=final_len,
        )

    @classmethod
    def scrub_json_with_limit(
        cls,
        value: Any,
        *,
        max_bytes: int = MAX_PAYLOAD_BYTES,
    ) -> ScrubbedPayload:
        """
        Scrub an arbitrary structured payload (dict/list/str/scalar) with Layer 1 + Layer 2
        and serialize as valid UTF-8 JSON strictly `<= max_bytes` (`102,400` bytes).
        """
        if value is None:
            return ScrubbedPayload(
                text="{}",
                truncated=False,
                original_bytes=0,
                byte_length=2,
            )

        raw_serialized = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, default=str)
        )
        original_bytes = len(raw_serialized.encode("utf-8"))

        scrubbed_obj = cls.scrub_data(value)
        scrubbed_json = json.dumps(scrubbed_obj, ensure_ascii=False, default=str)
        scrubbed_json = cls.scrub_string(scrubbed_json)
        encoded = scrubbed_json.encode("utf-8")

        if len(encoded) <= max_bytes:
            return ScrubbedPayload(
                text=scrubbed_json,
                truncated=False,
                original_bytes=original_bytes,
                byte_length=len(encoded),
            )

        # Wrap truncated JSON preview inside a valid closed-set JSON object strictly <= max_bytes
        empty_envelope = json.dumps(
            {
                "_truncated": True,
                "original_bytes": original_bytes,
                "preview": TRUNCATION_SUFFIX,
            },
            ensure_ascii=False,
        )
        overhead_bytes = len(empty_envelope.encode("utf-8"))
        if max_bytes <= overhead_bytes:
            return cls.scrub_text_with_limit(scrubbed_json, max_bytes=max_bytes)

        preview_budget = max_bytes - overhead_bytes
        candidate_bytes = encoded[:preview_budget]

        while True:
            prefix = candidate_bytes.decode("utf-8", errors="ignore")
            prefix = _PARTIAL_PLACEHOLDER_TAIL_RE.sub("", prefix)
            prefix = cls.scrub_string(prefix)
            envelope_str = json.dumps(
                {
                    "_truncated": True,
                    "original_bytes": original_bytes,
                    "preview": f"{prefix}{TRUNCATION_SUFFIX}",
                },
                ensure_ascii=False,
            )
            envelope_len = len(envelope_str.encode("utf-8"))
            if envelope_len <= max_bytes or not candidate_bytes:
                return ScrubbedPayload(
                    text=envelope_str,
                    truncated=True,
                    original_bytes=original_bytes,
                    byte_length=envelope_len,
                )
            # JSON string escaping (`\"`, `\\`, `\n`) can add bytes; shrink proportionally
            excess = envelope_len - max_bytes
            trim_by = max(excess, 16)
            if trim_by >= len(candidate_bytes):
                candidate_bytes = b""
            else:
                candidate_bytes = candidate_bytes[:-trim_by]


class StreamingSecretScrubber:
    """
    Rolling boundary-holdback scrubber for live SSE `content` / `text_delta` streams.

    1. Records every unsplit incoming chunk in `raw_parts` so final `ChatMessage.content`
       persistence scrubs the complete joined raw turn string (`full_scrubbed_text()`).
    2. Holds back at least `holdback_chars` (`256`) and never cuts inside a non-whitespace
       token, after a dangling assignment/auth keyword (`Bearer `, `api_key: `, `token=`, etc.),
       or inside an unclosed `-----BEGIN ... PRIVATE KEY-----` block (up to `max_buffer_chars`).
    3. `.flush()` emits the scrubbed remainder prior to `tool_call`, `approval_required`,
       `workspace_event`, `error`, or `done` SSE frames.
    """

    def __init__(
        self,
        *,
        holdback_chars: int = STREAM_HOLDBACK_CHARS,
        max_buffer_chars: int = MAX_STREAM_BUFFER_CHARS,
    ) -> None:
        self._holdback_chars = max(32, int(holdback_chars))
        self._max_buffer_chars = max(self._holdback_chars * 2, int(max_buffer_chars))
        self._emit_batch_threshold = min(
            self._max_buffer_chars,
            self._holdback_chars + _STREAM_BATCH_EMIT_CHARS,
        )
        self._pending_parts: List[str] = []
        self._pending_len: int = 0
        self._next_scan_len: int = self._emit_batch_threshold
        self._pem_scanned_len: int = 0
        self._raw_parts: List[str] = []
        self._in_pem_block: bool = False
        self._pem_tail: str = ""
        self._suppress_quote_delim: Optional[str] = None
        self._suppress_quote_escaped: bool = False
        self._suppress_quote_tail: str = ""
        self._suppress_unquoted_token: bool = False
        self._suppress_unquoted_stops: frozenset[str] = _UNQUOTED_VALUE_STOP_CHARS

    def _get_pending_str(self) -> str:
        if not self._pending_parts:
            return ""
        if len(self._pending_parts) == 1:
            return self._pending_parts[0]
        joined = "".join(self._pending_parts)
        self._pending_parts = [joined]
        self._pending_len = len(joined)
        return joined

    def _set_pending_str(self, val: str) -> None:
        if val:
            self._pending_parts = [val]
            self._pending_len = len(val)
        else:
            self._pending_parts = []
            self._pending_len = 0
        self._next_scan_len = max(
            self._emit_batch_threshold,
            min(self._max_buffer_chars + 1, self._pending_len + _STREAM_BATCH_EMIT_CHARS),
        )
        self._pem_scanned_len = min(self._pem_scanned_len, self._pending_len)

    @property
    def _pending(self) -> str:
        return self._get_pending_str()

    @_pending.setter
    def _pending(self, val: str) -> None:
        self._set_pending_str(val)

    @property
    def raw_joined_text(self) -> str:
        return "".join(self._raw_parts)

    def full_scrubbed_text(self, *, max_bytes: int = MAX_PAYLOAD_BYTES) -> str:
        """Scrub the complete joined raw turn text for SQLite `ChatMessage.content` persistence."""
        joined = "".join(self._raw_parts)
        if not joined:
            return ""
        return SecretScrubber.scrub_text_with_limit(joined, max_bytes=max_bytes).text

    @staticmethod
    def _looks_like_rfc8259_container_open(text: str, open_idx: int, limit: int) -> bool:
        """
        Return True if `text[open_idx]` (`{` or `[`) is followed by a plausible RFC-8259
        JSON token rather than C/JS/prose braces like `if (a > 0) {\nAAAA`.
        """
        open_ch = text[open_idx]
        j = open_idx + 1
        while j < limit and text[j] in (" ", "\t", "\r", "\n"):
            j += 1
        if j >= limit:
            # Right at buffer boundary before next token arrives: conservatively treat as JSON
            return True
        nxt = text[j]
        if open_ch == "{":
            return nxt in ('"', "}")
        return nxt in (
            '"',
            "{",
            "[",
            "]",
            "-",
            "0",
            "1",
            "2",
            "3",
            "4",
            "5",
            "6",
            "7",
            "8",
            "9",
            "t",
            "f",
            "n",
        )

    @classmethod
    def _is_balanced_json_prefix(cls, text: str, cut_idx: int) -> bool:
        """
        Return True iff the bounded trailing window of `text[:cut_idx]` (`<= 2,048` chars)
        has zero unclosed RFC-8259 JSON `{` / `[` containers and is not inside an unclosed `"`.
        """
        limit = min(len(text), cut_idx)
        start = max(0, limit - _MAX_JSON_HOLDBACK_WINDOW)
        window = text[start:limit]
        if '"' not in window and "{" not in window and "[" not in window:
            return True

        depth = 0
        in_dq = False
        escaped = False
        for i in range(start, limit):
            ch = text[i]
            if in_dq:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_dq = False
            else:
                if ch == '"':
                    in_dq = True
                elif ch in ("{", "["):
                    if depth > 0 or cls._looks_like_rfc8259_container_open(text, i, limit):
                        depth += 1
                elif ch in ("}", "]"):
                    if depth > 0:
                        depth -= 1
        return depth == 0 and not in_dq

    @staticmethod
    def _is_safe_prefix_end_local(text: str, cut_idx: int) -> bool:
        """
        Strict `O(1)` local suffix check (never slices `text[:cut_idx]`!) verifying `cut_idx`
        does not end on an incomplete PEM `BEGIN` banner, dangling operator/quote/escape,
        `Bearer`/`Basic`, or any `SecretScrubber.is_sensitive_key` identifier.
        """
        pem_window = text[max(0, cut_idx - _PEM_MAX_BEGIN_BANNER_LEN) : cut_idx]
        if "-" in pem_window and _find_partial_pem_begin_tail(pem_window) is not None:
            return False

        tail_window = text[max(0, cut_idx - 96) : cut_idx].rstrip(" \t\r\n")
        if not tail_window:
            return True

        if tail_window[-1] in (":", "=", "'", '"', "\\"):
            return False

        i = len(tail_window) - 1
        while i >= 0 and (tail_window[i].isalnum() or tail_window[i] in ("_", "-")):
            i -= 1
        last_word = tail_window[i + 1 :].lower()
        if last_word and (
            last_word in _DANGLING_VALUE_KEYWORDS
            or SecretScrubber.is_sensitive_key(last_word)
        ):
            return False

        return True

    @classmethod
    def _is_safe_prefix_end(cls, text: str, cut_idx: int) -> bool:
        if cut_idx <= 0 or cut_idx > len(text):
            return False
        if text[cut_idx - 1] not in (" ", "\n", "\t", "\r"):
            return False
        if not cls._is_balanced_json_prefix(text, cut_idx):
            return False
        return cls._is_safe_prefix_end_local(text, cut_idx)

    @classmethod
    def _find_last_safe_cut_index(cls, buf: str, max_cut_idx: int) -> int:
        """
        Bounded `O(1)` (`<= 2,048` chars) scanner returning the largest `cut_idx <= max_cut_idx`
        where `buf[:cut_idx]` ends on safe top-level whitespace.
        """
        limit = min(len(buf), max_cut_idx)
        if limit <= 0:
            return 0

        partial_pem_pos = _find_partial_pem_begin_tail(buf)
        if partial_pem_pos is not None:
            limit = min(limit, partial_pem_pos)
        if limit <= 0:
            return 0

        win_start = max(0, limit - _MAX_JSON_HOLDBACK_WINDOW)
        window = buf[win_start:limit]

        # Fast C-level backward search when no JSON containers or double quotes exist in window
        if '"' not in window and "{" not in window and "[" not in window:
            idx = limit
            while idx > win_start:
                ws_pos = max(
                    buf.rfind(" ", win_start, idx),
                    buf.rfind("\n", win_start, idx),
                    buf.rfind("\t", win_start, idx),
                    buf.rfind("\r", win_start, idx),
                )
                if ws_pos == -1:
                    return 0
                cut_pos = ws_pos + 1
                if cls._is_safe_prefix_end_local(buf, cut_pos):
                    return cut_pos
                idx = ws_pos
            return 0

        depth = 0
        in_dq = False
        escaped = False
        best_cut = 0

        for i in range(win_start, limit):
            ch = buf[i]
            if in_dq:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_dq = False
            else:
                if ch == '"':
                    in_dq = True
                elif ch in ("{", "["):
                    if depth > 0 or cls._looks_like_rfc8259_container_open(buf, i, len(buf)):
                        depth += 1
                elif ch in ("}", "]"):
                    if depth > 0:
                        depth -= 1

            cut_pos = i + 1
            if (
                depth == 0
                and not in_dq
                and ch in (" ", "\n", "\t", "\r")
                and cls._is_safe_prefix_end_local(buf, cut_pos)
            ):
                best_cut = cut_pos

        return best_cut

    @staticmethod
    def _find_unclosed_sensitive_quote(buf: str) -> Optional[tuple[int, str, bool]]:
        """
        If `buf` currently ends inside an unclosed quoted value assigned to a sensitive key,
        return `(val_start_idx, quote_delim, trailing_escape_active)`.
        """
        if ('"' not in buf and "'" not in buf) or (":" not in buf and "=" not in buf):
            return None
        n = len(buf)
        skip_until = 0
        for m in _KV_KEY_HEADER_RE.finditer(buf):
            if m.start() < skip_until:
                continue
            key_name, _, _, val_open_q = m.groups()
            if not val_open_q or not SecretScrubber.is_sensitive_key(key_name):
                continue
            val_start = m.end()
            if val_open_q in ('"', "'"):
                escaped = False
                closed_at = -1
                i = val_start
                while i < n:
                    ch = buf[i]
                    if escaped:
                        escaped = False
                    elif ch == "\\":
                        escaped = True
                    elif ch == val_open_q:
                        closed_at = i
                        break
                    i += 1
                if closed_at == -1:
                    return val_start, val_open_q, escaped
                skip_until = closed_at + 1
            else:
                close_pos = buf.find(val_open_q, val_start)
                if close_pos == -1:
                    trailing_bs = len(buf) - len(buf.rstrip("\\"))
                    return val_start, val_open_q, (trailing_bs > 0)
                skip_until = close_pos + len(val_open_q)
        return None

    def _consume_active_suppression(self, text: str) -> str:
        """
        Consume incoming characters while stateful long-value suppression (`_in_pem_block`,
        `_suppress_quote_delim`, or `_suppress_unquoted_token`) is armed, returning any
        unsuppressed suffix after the closing banner/quote/delimiter.
        """
        cur = text
        while cur:
            if self._in_pem_block:
                combined = self._pem_tail + cur
                if _PEM_END_PREFIX not in combined:
                    self._pem_tail = (
                        combined[-_PEM_STREAM_TAIL_OVERLAP:]
                        if len(combined) > _PEM_STREAM_TAIL_OVERLAP
                        else combined
                    )
                    return ""
                end_match = _find_pem_end_banner(combined, 0)
                if end_match is None:
                    self._pem_tail = (
                        combined[-_PEM_STREAM_TAIL_OVERLAP:]
                        if len(combined) > _PEM_STREAM_TAIL_OVERLAP
                        else combined
                    )
                    return ""
                _, closed_end_pos = end_match
                self._in_pem_block = False
                self._pem_tail = ""
                cur = combined[closed_end_pos:]
                continue

            if self._suppress_quote_delim is not None:
                delim = self._suppress_quote_delim
                if len(delim) == 1:
                    search_pos = 0
                    if self._suppress_quote_escaped:
                        self._suppress_quote_escaped = False
                        search_pos = 1
                    found_close = -1
                    q_idx = cur.find(delim, search_pos)
                    while q_idx != -1:
                        bs = 0
                        k = q_idx - 1
                        while k >= search_pos and cur[k] == "\\":
                            bs += 1
                            k -= 1
                        if bs % 2 == 0:
                            found_close = q_idx
                            break
                        q_idx = cur.find(delim, q_idx + 1)
                    if found_close == -1:
                        rem = cur[search_pos:]
                        if rem:
                            trailing_bs = len(rem) - len(rem.rstrip("\\"))
                            self._suppress_quote_escaped = (trailing_bs % 2 == 1)
                        return ""
                    self._suppress_quote_delim = None
                    self._suppress_quote_escaped = False
                    # Include the closing quote `delim` so JSON structure stays 100% valid!
                    cur = cur[found_close:]
                    continue
                else:
                    combined_q = self._suppress_quote_tail + cur
                    c_idx = combined_q.find(delim)
                    if c_idx == -1:
                        keep = len(delim)
                        self._suppress_quote_tail = (
                            combined_q[-keep:] if len(combined_q) > keep else combined_q
                        )
                        return ""
                    self._suppress_quote_delim = None
                    self._suppress_quote_tail = ""
                    self._suppress_quote_escaped = False
                    cur = combined_q[c_idx:]
                    continue

            if self._suppress_unquoted_token:
                stops = self._suppress_unquoted_stops
                stop_idx = -1
                for i, ch in enumerate(cur):
                    if ch in stops:
                        stop_idx = i
                        break
                if stop_idx == -1:
                    return ""
                self._suppress_unquoted_token = False
                self._suppress_unquoted_stops = _UNQUOTED_VALUE_STOP_CHARS
                cur = cur[stop_idx:]
                continue

            break
        return cur

    def _compact_and_scan_suppression(self) -> str:
        """
        Compact `_pending_parts` into a single string, collapse any complete or unclosed
        PEM `BEGIN` banners, and engage stateful quotesuppression on long (`>= 1,024`-char)
        unclosed sensitive quoted values before they can cross the `2,048`-char window.
        """
        buf = self._get_pending_str()
        if not buf:
            return ""

        scan_start = max(0, self._pem_scanned_len - _PEM_MAX_BEGIN_BANNER_LEN)
        if _PEM_BEGIN_PREFIX in buf[scan_start:]:
            begin_match = _find_pem_begin_banner(buf, scan_start)
            while begin_match is not None:
                b_idx, hdr_end = begin_match
                end_match = _find_pem_end_banner(buf, hdr_end)
                if end_match is not None:
                    _, closed_end_pos = end_match
                    buf = buf[:b_idx] + REDACTED_VALUE + buf[closed_end_pos:]
                    begin_match = _find_pem_begin_banner(buf, b_idx + len(REDACTED_VALUE))
                else:
                    pem_body = buf[hdr_end:]
                    buf = buf[:b_idx] + REDACTED_VALUE
                    self._in_pem_block = True
                    self._pem_tail = (
                        pem_body[-_PEM_STREAM_TAIL_OVERLAP:]
                        if len(pem_body) > _PEM_STREAM_TAIL_OVERLAP
                        else pem_body
                    )
                    break
            self._set_pending_str(buf)
        self._pem_scanned_len = len(buf)

        if (
            not self._in_pem_block
            and self._suppress_quote_delim is None
            and len(buf) >= _LONG_SENSITIVE_QUOTE_TRIGGER_CHARS
            and ('"' in buf or "'" in buf)
            and (":" in buf or "=" in buf)
        ):
            unclosed_q = self._find_unclosed_sensitive_quote(buf)
            if unclosed_q is not None:
                val_start, q_delim, q_escaped = unclosed_q
                if len(buf) - val_start >= _LONG_SENSITIVE_QUOTE_TRIGGER_CHARS:
                    collapsed = buf[:val_start] + REDACTED_VALUE
                    self._set_pending_str(collapsed)
                    self._suppress_quote_delim = q_delim
                    self._suppress_quote_escaped = q_escaped
                    self._suppress_quote_tail = "\\" if (len(q_delim) > 1 and q_escaped) else ""
                    return collapsed
            # Scrub any already-closed long sensitive quoted values in place before window cutting
            scrubbed_closed_kv = SecretScrubber._scrub_kv_secrets_linear(buf)
            if scrubbed_closed_kv != buf:
                self._set_pending_str(scrubbed_closed_kv)
                buf = scrubbed_closed_kv

        return buf

    def _handle_overflow_buffer(self, buf: str) -> int:
        """
        Handle `len(buf) > self._max_buffer_chars` without leaking long unclosed quoted or
        unquoted secrets (`custom_api_key`, `Bearer `, `sk-`, `https://user:...`, `/Users/...`).
        """
        # 1. Check any unclosed quoted sensitive value regardless of body length
        unclosed_q = self._find_unclosed_sensitive_quote(buf)
        if unclosed_q is not None:
            val_start, q_delim, q_escaped = unclosed_q
            collapsed = buf[:val_start] + REDACTED_VALUE
            self._set_pending_str(collapsed)
            self._suppress_quote_delim = q_delim
            self._suppress_quote_escaped = q_escaped
            self._suppress_quote_tail = "\\" if (len(q_delim) > 1 and q_escaped) else ""
            if len(collapsed) > self._max_buffer_chars:
                return len(collapsed)
            return 0

        # 2. Check unclosed URL userinfo (`https://user:AAAA...` before `@host` arrives)
        last_ws = max(
            buf.rfind(" "),
            buf.rfind("\n"),
            buf.rfind("\t"),
            buf.rfind("\r"),
        )
        tok_start = last_ws + 1
        tail_tok = buf[tok_start:]
        sep_rel = tail_tok.find("://")
        if sep_rel != -1:
            sep_abs = tok_start + sep_rel
            if _has_valid_preceding_url_scheme(buf, sep_abs):
                after_scheme = buf[sep_abs + 3 :]
                if "@" not in after_scheme and not any(
                    ch in _URL_AUTHORITY_STOP_CHARS for ch in after_scheme
                ):
                    collapsed = buf[: sep_abs + 3] + REDACTED_VALUE
                    self._set_pending_str(collapsed)
                    self._suppress_unquoted_token = True
                    self._suppress_unquoted_stops = _URL_USERINFO_SUPPRESS_STOPS
                    return len(collapsed) if len(collapsed) > self._max_buffer_chars else 0

        # 3. Check active unquoted secret token (`Bearer AAAA...`, `sk-AAAA...`, `key=AAAA...`, `/Users/AAAA...`)
        scrubbed = SecretScrubber.scrub_string(buf)
        if not buf.endswith((REDACTED_VALUE, REDACTED_PATH_VALUE)) and scrubbed.endswith(
            (REDACTED_VALUE, REDACTED_PATH_VALUE)
        ):
            self._set_pending_str(scrubbed)
            self._suppress_unquoted_token = True
            self._suppress_unquoted_stops = (
                _PATH_TOKEN_STOP_CHARS
                if scrubbed.endswith(REDACTED_PATH_VALUE)
                else _UNQUOTED_VALUE_STOP_CHARS
            )
            return len(scrubbed) if len(scrubbed) > self._max_buffer_chars else 0

        # 4. Ordinary non-secret continuous run > `max_buffer_chars`
        self._set_pending_str(scrubbed)
        if len(scrubbed) > self._max_buffer_chars:
            fallback_cut = len(scrubbed) - self._holdback_chars
            partial_after_scrub = _find_partial_pem_begin_tail(scrubbed)
            if partial_after_scrub is not None:
                fallback_cut = min(fallback_cut, partial_after_scrub)
            return max(0, fallback_cut)
        return 0

    def feed(self, chunk: str) -> str:
        """Append raw `chunk` and return any safe scrubbed prefix ready for SSE emission."""
        if not chunk:
            return ""
        self._raw_parts.append(chunk)

        remaining_in = chunk
        if (
            self._in_pem_block
            or self._suppress_quote_delim is not None
            or self._suppress_unquoted_token
        ):
            remaining_in = self._consume_active_suppression(chunk)
            if not remaining_in:
                return ""

        self._pending_parts.append(remaining_in)
        self._pending_len += len(remaining_in)

        # O(1) batching fast path: zero bytes are emitted below `_next_scan_len`,
        # so compaction/scanning only runs once per ~2KB batch or upon `flush()`!
        if self._pending_len < self._next_scan_len:
            return ""

        buf = self._compact_and_scan_suppression()
        if self._in_pem_block or self._suppress_quote_delim is not None:
            if len(buf) <= self._holdback_chars:
                return ""

        n = len(buf)
        if n <= self._holdback_chars:
            self._next_scan_len = max(
                self._emit_batch_threshold,
                min(self._max_buffer_chars + 1, n + _STREAM_BATCH_EMIT_CHARS),
            )
            return ""

        upper_bound = n - self._holdback_chars
        cut_idx = self._find_last_safe_cut_index(buf, upper_bound)
        if cut_idx <= 0 and n > self._max_buffer_chars:
            cut_idx = self._handle_overflow_buffer(buf)
            buf = self._get_pending_str()
            n = len(buf)

        if cut_idx <= 0:
            self._next_scan_len = min(self._max_buffer_chars + 1, n + _STREAM_BATCH_EMIT_CHARS)
            return ""

        ready_raw = buf[:cut_idx]
        self._set_pending_str(buf[cut_idx:])
        return self._scrub_chunk_preserving_json(ready_raw)

    @staticmethod
    def _scrub_chunk_preserving_json(chunk: str) -> str:
        if ("{" in chunk or "[" in chunk or chunk.lstrip().startswith('"')) and (
            ":" in chunk or '\\"' in chunk
        ):
            scrubbed_val = SecretScrubber.scrub_data(chunk)
            scrubbed_str = (
                scrubbed_val
                if isinstance(scrubbed_val, str)
                else json.dumps(scrubbed_val, ensure_ascii=False)
            )
            return SecretScrubber.scrub_string(scrubbed_str)
        return SecretScrubber.scrub_string(chunk)

    def flush(self, *, terminal: bool = True) -> str:
        """
        Flush and scrub buffered text at turn (`terminal=True`) or mid-turn interleaved event
        (`terminal=False`) boundaries.
        """
        buf = self._compact_and_scan_suppression()

        if terminal:
            self._in_pem_block = False
            self._pem_tail = ""
            self._suppress_quote_delim = None
            self._suppress_quote_escaped = False
            self._suppress_quote_tail = ""
            self._suppress_unquoted_token = False
            self._suppress_unquoted_stops = _UNQUOTED_VALUE_STOP_CHARS
            if not buf:
                return ""
            self._set_pending_str("")
            return self._scrub_chunk_preserving_json(buf)

        if not buf:
            return ""

        # Active PEM or unquoted-token suppression: `buf` already ends with `[REDACTED]`;
        # emit `prefix + [REDACTED]` once (unless inside an unclosed JSON container) while
        # keeping active suppression armed across `tool_call`!
        if self._in_pem_block or self._suppress_unquoted_token:
            if not self._is_balanced_json_prefix(buf, len(buf)):
                return ""
            self._set_pending_str("")
            return self._scrub_chunk_preserving_json(buf)

        # Active quoted sensitive-value suppression: keep unclosed JSON/quote prefix buffered
        # until matching closing quote arrives (unless prefix itself > max_buffer_chars)
        if self._suppress_quote_delim is not None:
            last_safe = self._find_last_safe_cut_index(buf, len(buf))
            if last_safe <= 0:
                return ""
            ready_q = buf[:last_safe]
            self._set_pending_str(buf[last_safe:])
            return self._scrub_chunk_preserving_json(ready_q)

        last_safe_ws = self._find_last_safe_cut_index(buf, len(buf))
        if last_safe_ws <= 0:
            return ""

        ready_prefix = buf[:last_safe_ws]
        self._set_pending_str(buf[last_safe_ws:])
        return self._scrub_chunk_preserving_json(ready_prefix)
