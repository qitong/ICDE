"""
Dual-layer credential scrubber (`SecretScrubber`) and UTF-8 100KB (`102,400` bytes)
safe payload truncator for ICDE chat turn persistence and local audit log export.

Guarantees:
1. Layer 1 (Recursive Dictionary / JSON Key Scrubbing):
   - Case-insensitive, separator-normalized sensitive key matching (`api_key`, `authorization`,
     `bearer`, `token`, `access_token`, `x_icde_trial_token`, `secret`, `client_secret`,
     `password`, `private_key`, `cookie`, etc. -> `"[REDACTED]"`).
   - Explicit whitelist preservation for integer/metric token fields (`prompt_tokens`,
     `completion_tokens`, `total_tokens`, `max_tokens`, `token_count`, `tokens_used`,
     `token_source`, etc.) so observability counters are never corrupted.
2. Layer 2 (String & Stack-Trace Pattern Scrubbing):
   - Uses ASCII non-identifier boundaries `(?<![A-Za-z0-9_-])` so secrets concatenated
     directly adjacent to multibyte CJK characters never escape regex matching.
   - Scrubs `sk-*` / `ant-*`, `Bearer` / `Basic` headers, `ghp_*` / `github_pat_*` /
     `AIza*` / `AKIA*` / `xox*` tokens, PEM private key blocks, URL userinfo credentials,
     inline key-value secret assignments, and personal host paths (`<REDACTED_PATH>`).
3. Scrub-Before-Truncate UTF-8 `102,400`-Byte Ceiling:
   - Always executes full dual-layer scrubbing BEFORE checking byte length so credentials
     straddling the `102,400`-byte boundary are replaced prior to slicing.
   - Truncates strictly at valid UTF-8 character boundaries (`decode('utf-8', errors='ignore')`)
     and appends `"...[TRUNCATED]"` so final UTF-8 byte length is strictly `<= 102,400`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

MAX_PAYLOAD_BYTES: int = 100 * 1024  # 102,400 bytes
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

_PEM_PRIVATE_KEY_CLOSED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
)
_PEM_PRIVATE_KEY_UNCLOSED_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*$"
)

# URL userinfo credentials: scheme://user:pass@host or scheme://token@host
_URL_USER_PASS_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@'\"<>]+):([^@\s/'\"<>]+)(@)"
)
_URL_SINGLE_USERINFO_RE = re.compile(
    r"([a-zA-Z][a-zA-Z0-9+.-]*://)(?!\[REDACTED\]@)([^/\s:@'\"<>\[\]]+)(@)"
)

# HTTP Bearer / Basic scheme credentials (ASCII boundary supports adjacent CJK characters)
_BEARER_BASIC_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])(Bearer|Basic)\s+(?!\[REDACTED\])[A-Za-z0-9._~+/=-]+"
)

# Common API token prefixes (sk-*, ant-*, ghp_*, github_pat_*, AIza*, AKIA*, xox*)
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

# Inline key=value / "key": "value" assignments in tracebacks, logs, and serialized text
_KV_SECRET_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])"
    r"(['\"]?)"
    r"(api[_-]?key|x[_-]?api[_-]?key|openai[_-]?api[_-]?key|anthropic[_-]?api[_-]?key|"
    r"gemini[_-]?api[_-]?key|kimi[_-]?api[_-]?key|moonshot[_-]?api[_-]?key|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|bearer[_-]?token|"
    r"x[_-]icde[_-]trial[_-]token|trial[_-]auth[_-]token|icde[_-]auth[_-]token|"
    r"client[_-]?secret|secret[_-]?key|access[_-]?key|private[_-]?key|session[_-]?key|"
    r"encryption[_-]?key|llm[_-]?encryption[_-]?key|"
    r"password|passwd|pwd|icde[_-]auth[_-]password|opencode[_-]server[_-]password|"
    r"proxy[_-]?authorization|authorization|set[_-]?cookie|cookie|secret|token)"
    r"\1"
    r"(\s*[=:]\s*)"
    r"(['\"]?)"
    r"([^\s'\",;}{)\]]+)"
    r"(\4)"
)

# Personal host home directory paths (macOS / Linux / Windows)
# Restricted to ASCII path segments so adjacent multibyte CJK characters remain intact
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
        q_key, key_name, sep, q_val, raw_val, q_val_end = match.groups()
        if raw_val in (REDACTED_VALUE, REDACTED_PATH_VALUE):
            return match.group(0)

        norm_key = SecretScrubber.normalize_key(key_name)
        if norm_key in SAFE_TOKEN_METRIC_KEYS:
            return match.group(0)

        # Preserve already-scrubbed `"Authorization": "Bearer [REDACTED]"`
        if norm_key in ("authorization", "proxy_authorization") and raw_val.lower() in (
            "bearer",
            "basic",
        ):
            tail = match.string[match.end(5) : match.end(5) + 20].lstrip()
            if tail.startswith(REDACTED_VALUE):
                return match.group(0)

        return f"{q_key}{key_name}{q_key}{sep}{q_val}{REDACTED_VALUE}{q_val_end}"

    @classmethod
    def scrub_string(cls, text: str) -> str:
        """Apply Layer 2 regex scrubbing across a string or stack trace."""
        if not text:
            return text

        sanitized = text
        sanitized = _PEM_PRIVATE_KEY_CLOSED_RE.sub(REDACTED_VALUE, sanitized)
        sanitized = _PEM_PRIVATE_KEY_UNCLOSED_RE.sub(REDACTED_VALUE, sanitized)
        sanitized = _URL_USER_PASS_RE.sub(rf"\1{REDACTED_VALUE}\4", sanitized)
        sanitized = _URL_SINGLE_USERINFO_RE.sub(rf"\1{REDACTED_VALUE}\3", sanitized)
        sanitized = _BEARER_BASIC_RE.sub(rf"\1 {REDACTED_VALUE}", sanitized)
        sanitized = _KNOWN_TOKEN_PREFIX_RE.sub(REDACTED_VALUE, sanitized)
        sanitized = _KV_SECRET_RE.sub(cls._replace_kv_secret, sanitized)
        sanitized = _UNIX_PERSONAL_PATH_RE.sub(REDACTED_PATH_VALUE, sanitized)
        sanitized = _WINDOWS_PERSONAL_PATH_RE.sub(REDACTED_PATH_VALUE, sanitized)
        return sanitized

    @classmethod
    def scrub_data(cls, value: Any, *, _depth: int = 0) -> Any:
        """
        Recursively apply Layer 1 (sensitive dict keys) + Layer 2 (string regexes)
        across arbitrary Python / JSON data structures while preserving numeric types.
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
                    cleaned_dict[safe_key] = cls.scrub_data(raw_v, _depth=_depth + 1)
            return cleaned_dict

        if isinstance(value, list):
            return [cls.scrub_data(item, _depth=_depth + 1) for item in value]

        if isinstance(value, tuple):
            return [cls.scrub_data(item, _depth=_depth + 1) for item in value]

        if isinstance(value, str):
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
                        cls.scrub_data(parsed, _depth=_depth + 1),
                        ensure_ascii=False,
                    )
                    return cls.scrub_string(re_dumped)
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
