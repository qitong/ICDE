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


def _scrub_pem_private_keys_linear(text: str) -> str:
    r"""
    Scrub closed and unclosed PEM private key blocks in strict `O(N)` linear time
    using bounded `str.find` without regex `[\s\S]*?` backtracking.
    """
    if "-----BEGIN " not in text or "PRIVATE KEY-----" not in text:
        return text

    begin_prefix = "-----BEGIN "
    key_suffix = "PRIVATE KEY-----"
    end_prefix = "-----END "

    n = len(text)
    cursor = 0
    last_emit = 0
    out_parts: List[str] = []

    while cursor < n:
        b_idx = text.find(begin_prefix, cursor)
        if b_idx == -1:
            break

        label_start = b_idx + len(begin_prefix)
        # PEM key type labels (e.g. "RSA ", "EC ", "OPENSSH ", "ENCRYPTED ") are < 48 chars
        k_idx = text.find(key_suffix, label_start, min(n, label_start + 48))
        if k_idx == -1:
            cursor = label_start
            continue

        label = text[label_start:k_idx]
        if any(ch not in _PEM_LABEL_CHARS for ch in label):
            cursor = label_start
            continue

        hdr_end = k_idx + len(key_suffix)
        out_parts.append(text[last_emit:b_idx])
        out_parts.append(REDACTED_VALUE)

        # Locate matching `-----END <LABEL>PRIVATE KEY-----` linearly
        search_end = hdr_end
        closed_end_pos = -1
        while search_end < n:
            e_idx = text.find(end_prefix, search_end)
            if e_idx == -1:
                break
            e_label_start = e_idx + len(end_prefix)
            ek_idx = text.find(key_suffix, e_label_start, min(n, e_label_start + 48))
            if ek_idx != -1 and all(
                ch in _PEM_LABEL_CHARS for ch in text[e_label_start:ek_idx]
            ):
                closed_end_pos = ek_idx + len(key_suffix)
                break
            search_end = e_label_start

        if closed_end_pos == -1:
            # Unclosed/truncated PEM private key block: redact through end of string in O(1)
            last_emit = n
            break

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
        Python / JSON data structures while preserving numeric types.
        """
        if value is None or isinstance(value, (bool, int, float)):
            return value

        if _depth > 32:
            return cls.scrub_string(str(value))

        if isinstance(value, Mapping):
            cleaned_dict: dict[str, Any] = {}
            for raw_k, raw_v in value.items():
                key_str = str(raw_k)
                safe_key = cls.scrub_string(key_str)
                if cls.is_sensitive_key(key_str, raw_v):
                    cleaned_dict[safe_key] = REDACTED_VALUE
                else:
                    cleaned_dict[safe_key] = cls.scrub_data(
                        raw_v,
                        _depth=_depth + 1,
                        _json_depth=_json_depth,
                    )
            return cleaned_dict

        if isinstance(value, list):
            return [
                cls.scrub_data(item, _depth=_depth + 1, _json_depth=_json_depth)
                for item in value
            ]

        if isinstance(value, tuple):
            return [
                cls.scrub_data(item, _depth=_depth + 1, _json_depth=_json_depth)
                for item in value
            ]

        if isinstance(value, str):
            if _json_depth < MAX_JSON_DECODE_DEPTH:
                stripped = value.strip()
                if (stripped.startswith("{") and stripped.endswith("}")) or (
                    stripped.startswith("[") and stripped.endswith("]")
                ):
                    try:
                        parsed = json.loads(stripped)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        parsed = None
                    if isinstance(parsed, (Mapping, list)):
                        re_dumped = json.dumps(
                            cls.scrub_data(
                                parsed,
                                _depth=_depth + 1,
                                _json_depth=_json_depth + 1,
                            ),
                            ensure_ascii=False,
                        )
                        return cls.scrub_string(re_dumped)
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
                        scrubbed_inner = cls.scrub_data(
                            decoded_str,
                            _depth=_depth + 1,
                            _json_depth=_json_depth + 1,
                        )
                        inner_str = (
                            scrubbed_inner
                            if isinstance(scrubbed_inner, str)
                            else json.dumps(scrubbed_inner, ensure_ascii=False)
                        )
                        re_encoded = json.dumps(inner_str, ensure_ascii=False)
                        return cls.scrub_string(re_encoded)
            return cls.scrub_string(value)

        return cls.scrub_string(str(value))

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
    def _is_safe_prefix_end(text: str, cut_idx: int) -> bool:
        """
        Verify `text[:cut_idx]` ends on whitespace AND does not end right after a dangling
        credential keyword or operator (`Bearer `, `Basic `, `api_key: `, `token= `, etc.).
        """
        if cut_idx <= 0 or cut_idx > len(text):
            return False
        if text[cut_idx - 1] not in (" ", "\n", "\t", "\r"):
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
        if last_word in _DANGLING_VALUE_KEYWORDS:
            return False

        return True

    def _find_safe_cut_index(self) -> int:
        buf = self._pending
        n = len(buf)
        if n <= self._holdback_chars:
            return 0

        upper_bound = n - self._holdback_chars

        # Do not cut past an unclosed `-----BEGIN` marker while buffer is within `max_buffer_chars`
        begin_pos = buf.find("-----BEGIN")
        if begin_pos != -1:
            end_pos = buf.find("PRIVATE KEY-----", begin_pos + 10)
            has_closed_pem = False
            if end_pos != -1:
                close_hdr = buf.find("-----END ", end_pos + 16)
                if close_hdr != -1 and buf.find("PRIVATE KEY-----", close_hdr + 9) != -1:
                    has_closed_pem = True
            if not has_closed_pem:
                if n <= self._max_buffer_chars:
                    upper_bound = min(upper_bound, begin_pos)
                else:
                    # Buffer exceeded cap on an unclosed PEM block: scrub in place so redaction completes
                    self._pending = SecretScrubber.scrub_string(buf)
                    buf = self._pending
                    n = len(buf)
                    upper_bound = max(0, n - self._holdback_chars)

        if upper_bound <= 0:
            return 0

        idx = upper_bound
        while idx > 0:
            if buf[idx - 1] in (" ", "\n", "\t", "\r") and self._is_safe_prefix_end(buf, idx):
                return idx
            idx -= 1

        # Fallback if a single continuous non-whitespace token exceeds `max_buffer_chars`
        if n > self._max_buffer_chars:
            self._pending = SecretScrubber.scrub_string(buf)
            if len(self._pending) > self._max_buffer_chars:
                return len(self._pending) - self._holdback_chars

        return 0

    def feed(self, chunk: str) -> str:
        """Append raw `chunk` and return any safe scrubbed prefix ready for SSE emission."""
        if not chunk:
            return ""
        self._raw_parts.append(chunk)
        self._pending += chunk

        cut_idx = self._find_safe_cut_index()
        if cut_idx <= 0:
            return ""

        ready_raw = self._pending[:cut_idx]
        self._pending = self._pending[cut_idx:]
        return SecretScrubber.scrub_string(ready_raw)

    def flush(self) -> str:
        """Flush and scrub all remaining buffered text at turn / tool / approval boundaries."""
        if not self._pending:
            return ""
        remaining = self._pending
        self._pending = ""
        scrubbed_val = SecretScrubber.scrub_data(remaining)
        scrubbed_str = (
            scrubbed_val
            if isinstance(scrubbed_val, str)
            else json.dumps(scrubbed_val, ensure_ascii=False)
        )
        return SecretScrubber.scrub_string(scrubbed_str)
