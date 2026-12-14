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

# Inline key=value / "key": "value" / \"key\": \"value\" assignments (strict O(N): anchored on
# literal keyword with zero optional prefix before keyword and disjoint value/escape classes)
_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])"
    r"(api[_-]?key|x[_-]?api[_-]?key|openai[_-]?api[_-]?key|anthropic[_-]?api[_-]?key|"
    r"gemini[_-]?api[_-]?key|kimi[_-]?api[_-]?key|moonshot[_-]?api[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|bearer[_-]?token|"
    r"x[_-]icde[_-]trial[_-]token|trial[_-]auth[_-]token|icde[_-]auth[_-]token|"
    r"client[_-]?secret|secret[_-]?key|access[_-]?key|private[_-]?key|session[_-]?key|"
    r"encryption[_-]?key|llm[_-]?encryption[_-]?key|"
    r"password|passwd|pwd|icde[_-]auth[_-]password|opencode[_-]server[_-]password|"
    r"proxy[_-]?authorization|authorization|set[_-]?cookie|cookie|secret|token)"
    r"((?:\\*['\"])?)"
    r"([ \t]*[=:][ \t]*)"
    r"((?:\\*['\"])?)"
    r"(?!\[REDACTED\]|<REDACTED_PATH>)"
    r"([^\s'\"\\,;}{)\]]+(?:\\+[^'\"\s\\,;}{)\]][^\s'\"\\,;}{)\]]*)*)"
)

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

    @staticmethod
    def _replace_kv_secret(match: re.Match[str]) -> str:
        key_name, key_close_q, sep, val_open_q, raw_val = match.groups()
        if (
            raw_val in (REDACTED_VALUE, REDACTED_PATH_VALUE)
            or raw_val.startswith("[REDACTED")
            or raw_val.startswith("<REDACTED_PATH")
        ):
            return match.group(0)

        norm_key = SecretScrubber.normalize_key(key_name)
        if norm_key in SAFE_TOKEN_METRIC_KEYS:
            return match.group(0)

        # Preserve already-scrubbed `"Authorization": "Bearer [REDACTED]"`
        if norm_key in ("authorization", "proxy_authorization") and raw_val.lower() in (
            "bearer",
            "basic",
        ):
            tail = match.string[match.end(5) : match.end(5) + 24].lstrip()
            if tail.startswith(REDACTED_VALUE):
                return match.group(0)

        return f"{key_name}{key_close_q}{sep}{val_open_q}{REDACTED_VALUE}"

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
            sanitized = _KV_SECRET_RE.sub(cls._replace_kv_secret, sanitized)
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

                if "{" in stripped or "[" in stripped:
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
        self._pending: str = ""
        self._raw_parts: List[str] = []
        self._in_pem_block: bool = False
        self._pem_tail: str = ""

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
    def _is_balanced_json_prefix(text: str, cut_idx: int) -> bool:
        """
        Return True iff `text[:cut_idx]` has zero unclosed `{` / `[` containers and is not
        currently inside an unclosed double-quoted string literal (`"`).
        """
        depth = 0
        in_dq = False
        escaped = False
        limit = min(len(text), cut_idx)
        for i in range(limit):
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
                    if depth > 0:
                        depth -= 1
        return depth == 0 and not in_dq

    @staticmethod
    def _is_safe_prefix_end_local(text: str, cut_idx: int) -> bool:
        """
        `O(1)` local suffix check verifying `text[:cut_idx]` does not end on an incomplete
        PEM `BEGIN` banner, a dangling operator/quote/escape (`=`, `:`, `'`, `"`, `\\`),
        `Bearer`/`Basic`, or any sensitive key name (`SecretScrubber.is_sensitive_key`).
        """
        if _find_partial_pem_begin_tail(text[:cut_idx]) is not None:
            return False

        tail_window = text[max(0, cut_idx - 96) : cut_idx].rstrip(" \t\r\n")
        if not tail_window:
            return True

        if tail_window[-1] in (":", "=", "'", '"', "\\"):
            return False

        # Extract the last ASCII word token before the whitespace boundary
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
        """
        Verify `text[:cut_idx]` ends on whitespace AND is outside any unclosed JSON object/array,
        double-quoted string, incomplete PEM `BEGIN` banner, or dangling credential keyword/operator.
        """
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
        Single-pass `O(N)` scanner returning the largest `cut_idx <= max_cut_idx` where
        `buf[:cut_idx]` ends on safe top-level whitespace (`_is_safe_prefix_end` is True).
        """
        limit = min(len(buf), max_cut_idx)
        if limit <= 0:
            return 0

        partial_pem_pos = _find_partial_pem_begin_tail(buf)
        if partial_pem_pos is not None:
            limit = min(limit, partial_pem_pos)
        if limit <= 0:
            return 0

        depth = 0
        in_dq = False
        escaped = False
        best_cut = 0

        for i, ch in enumerate(buf):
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
                    if depth > 0:
                        depth -= 1

            cut_pos = i + 1
            if cut_pos > limit:
                break
            if (
                depth == 0
                and not in_dq
                and ch in (" ", "\n", "\t", "\r")
                and cls._is_safe_prefix_end_local(buf, cut_pos)
            ):
                best_cut = cut_pos

        return best_cut

    def _ingest_chunk(self, chunk: str) -> None:
        """
        Stateful `O(N)` PEM private-key suppression across arbitrary chunk sizes and
        buffer lengths (`100B` to `50KB+`), using an `80`-char rolling tail overlap buffer
        to detect split `-----END <LABEL>PRIVATE KEY-----` banners across 1-byte boundaries.
        """
        text = chunk
        while text:
            if self._in_pem_block:
                combined = self._pem_tail + text
                end_match = _find_pem_end_banner(combined, 0)
                if end_match is None:
                    if len(combined) > _PEM_STREAM_TAIL_OVERLAP:
                        self._pem_tail = combined[-_PEM_STREAM_TAIL_OVERLAP:]
                    else:
                        self._pem_tail = combined
                    return
                _, closed_end_pos = end_match
                self._in_pem_block = False
                self._pem_tail = ""
                text = combined[closed_end_pos:]
                continue

            prev_len = len(self._pending)
            self._pending += text
            text = ""
            scan_start = max(0, prev_len - _PEM_MAX_BEGIN_BANNER_LEN)
            begin_match = _find_pem_begin_banner(self._pending, scan_start)
            while begin_match is not None:
                b_idx, hdr_end = begin_match
                end_match = _find_pem_end_banner(self._pending, hdr_end)
                if end_match is not None:
                    _, closed_end_pos = end_match
                    self._pending = (
                        self._pending[:b_idx]
                        + REDACTED_VALUE
                        + self._pending[closed_end_pos:]
                    )
                    begin_match = _find_pem_begin_banner(
                        self._pending,
                        b_idx + len(REDACTED_VALUE),
                    )
                else:
                    pem_body = self._pending[hdr_end:]
                    self._pending = self._pending[:b_idx] + REDACTED_VALUE
                    self._in_pem_block = True
                    self._pem_tail = (
                        pem_body[-_PEM_STREAM_TAIL_OVERLAP:]
                        if len(pem_body) > _PEM_STREAM_TAIL_OVERLAP
                        else pem_body
                    )
                    break

    def _find_safe_cut_index(self) -> int:
        buf = self._pending
        n = len(buf)
        if n <= self._holdback_chars:
            return 0

        upper_bound = n - self._holdback_chars
        safe_cut = self._find_last_safe_cut_index(buf, upper_bound)
        if safe_cut > 0:
            return safe_cut

        # Fallback if a single continuous non-whitespace / unclosed run exceeds `max_buffer_chars`
        if n > self._max_buffer_chars:
            self._pending = SecretScrubber.scrub_string(buf)
            if len(self._pending) > self._max_buffer_chars:
                fallback_cut = len(self._pending) - self._holdback_chars
                partial_after_scrub = _find_partial_pem_begin_tail(self._pending)
                if partial_after_scrub is not None:
                    fallback_cut = min(fallback_cut, partial_after_scrub)
                return max(0, fallback_cut)

        return 0

    def feed(self, chunk: str) -> str:
        """Append raw `chunk` and return any safe scrubbed prefix ready for SSE emission."""
        if not chunk:
            return ""
        self._raw_parts.append(chunk)
        self._ingest_chunk(chunk)

        cut_idx = self._find_safe_cut_index()
        if cut_idx <= 0:
            return ""

        ready_raw = self._pending[:cut_idx]
        self._pending = self._pending[cut_idx:]
        return self._scrub_chunk_preserving_json(ready_raw)

    @staticmethod
    def _scrub_chunk_preserving_json(chunk: str) -> str:
        scrubbed_val = SecretScrubber.scrub_data(chunk)
        scrubbed_str = (
            scrubbed_val
            if isinstance(scrubbed_val, str)
            else json.dumps(scrubbed_val, ensure_ascii=False)
        )
        return SecretScrubber.scrub_string(scrubbed_str)

    def flush(self, *, terminal: bool = True) -> str:
        """
        Flush and scrub buffered text at turn (`terminal=True`) or mid-turn interleaved event
        (`terminal=False`) boundaries.

        When `terminal=False`, NEVER flushes unfinished non-whitespace tokens or unclosed
        constructs (`buf[last_safe_ws:]`), guaranteeing provable immunity against arbitrary
        1-byte interleaved `tool_call` splits across all credential families.
        """
        if terminal:
            self._in_pem_block = False
            self._pem_tail = ""
            if not self._pending:
                return ""
            remaining = self._pending
            self._pending = ""
            return self._scrub_chunk_preserving_json(remaining)

        if not self._pending:
            return ""

        # Active PEM suppression: `_pending` already ends with `[REDACTED]`; emit `prefix + [REDACTED]`
        # once (unless inside an unclosed JSON container) while keeping `_in_pem_block` & `_pem_tail` armed!
        if self._in_pem_block:
            if not self._is_balanced_json_prefix(self._pending, len(self._pending)):
                return ""
            ready_pem_prefix = self._pending
            self._pending = ""
            return self._scrub_chunk_preserving_json(ready_pem_prefix)

        buf = self._pending
        last_safe_ws = self._find_last_safe_cut_index(buf, len(buf))
        if last_safe_ws <= 0:
            return ""

        ready_prefix = buf[:last_safe_ws]
        self._pending = buf[last_safe_ws:]
        return self._scrub_chunk_preserving_json(ready_prefix)
