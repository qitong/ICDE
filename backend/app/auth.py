"""
Pure ASGI mandatory entry & API authentication middleware for ICDE remote trials.

Designed without `BaseHTTPMiddleware` so Server-Sent Events (`/api/chat/stream`,
`/api/harness/stream`) stream unbuffered with zero AnyIO task-group side effects.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
from typing import Iterable, Mapping, Optional, Tuple

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
AUTH_REALM_HEADER = 'Basic realm="ICDE Synthetic Trial", charset="UTF-8"'


def is_env_truthy(value: Optional[str]) -> bool:
    """Return True when an environment variable string represents an enabled flag."""
    if value is None:
        return False
    return value.strip().lower() in TRUTHY_ENV_VALUES


def constant_time_equals(left: str, right: str) -> bool:
    """Compare two strings in constant time using SHA-256 digests."""
    left_digest = hashlib.sha256(left.encode("utf-8")).digest()
    right_digest = hashlib.sha256(right.encode("utf-8")).digest()
    return hmac.compare_digest(left_digest, right_digest)


def _extract_authorization_header(headers: Iterable[Tuple[bytes, bytes]]) -> Optional[str]:
    for key, raw_value in headers:
        if key.lower() == b"authorization":
            return raw_value.decode("latin-1")
    return None


def _verify_basic_credentials(
    encoded_credentials: str,
    expected_user: str,
    expected_password: str,
) -> bool:
    try:
        decoded_bytes = base64.b64decode(encoded_credentials, validate=True)
        decoded = decoded_bytes.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False

    if ":" not in decoded:
        return False

    provided_user, provided_password = decoded.split(":", 1)
    user_ok = constant_time_equals(provided_user, expected_user)
    pass_ok = constant_time_equals(provided_password, expected_password)
    return user_ok and pass_ok


class TrialAuthMiddleware:
    """
    Pure ASGI authentication boundary for ICDE trial deployments.

    - Exempts `GET /healthz` and `HEAD /healthz` for container liveness probes.
    - Fails closed (`503 Service Unavailable`) when `ICDE_TRIAL_MODE` is truthy
      and neither `ICDE_AUTH_PASSWORD` nor `ICDE_AUTH_TOKEN` is configured.
    - Enforces HTTP Basic or Bearer authentication across 100% of UI, static asset,
      docs, REST, SSE, and MCP routes whenever auth is enabled/configured.
    - Passes requests through unchanged in unconfigured local dev / unit tests.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self.app = app
        self._explicit_env = env

    def _get_env(self) -> Mapping[str, str]:
        return self._explicit_env if self._explicit_env is not None else os.environ

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET").upper()
        if path == "/healthz" and method in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return

        env = self._get_env()
        trial_mode = is_env_truthy(env.get("ICDE_TRIAL_MODE"))
        auth_enabled = is_env_truthy(env.get("ICDE_AUTH_ENABLED"))
        auth_password = env.get("ICDE_AUTH_PASSWORD") or ""
        auth_token = env.get("ICDE_AUTH_TOKEN") or ""
        auth_user = (env.get("ICDE_AUTH_USER") or "").strip() or "icde-trial"

        has_password = len(auth_password) > 0
        has_token = len(auth_token) > 0

        if trial_mode and not has_password and not has_token:
            response = JSONResponse(
                status_code=503,
                content={
                    "detail": "Trial mode requires authentication credentials to be configured"
                },
            )
            await response(scope, receive, send)
            return

        auth_active = trial_mode or auth_enabled or has_password or has_token
        if not auth_active:
            await self.app(scope, receive, send)
            return

        auth_header = _extract_authorization_header(scope.get("headers", ()))
        authenticated = False
        if auth_header:
            parts = auth_header.strip().split(" ", 1)
            if len(parts) == 2:
                scheme = parts[0].lower()
                credential = parts[1].strip()
                if scheme == "basic" and has_password and credential:
                    authenticated = _verify_basic_credentials(
                        credential,
                        expected_user=auth_user,
                        expected_password=auth_password,
                    )
                elif scheme == "bearer" and has_token and credential:
                    authenticated = constant_time_equals(credential, auth_token)

        if not authenticated:
            response = JSONResponse(
                status_code=401,
                content={"detail": "Authentication required"},
                headers={"WWW-Authenticate": AUTH_REALM_HEADER},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
