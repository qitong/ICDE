"""Validate custom LLM endpoints before storing or using them."""

import ipaddress
import os
import socket
from urllib.parse import urlsplit


def validate_llm_base_url(value: str) -> str:
    """Allow public HTTPS endpoints and explicitly opted-in local HTTP endpoints."""
    url = value.strip()
    if not url:
        return url
    if any(char.isspace() for char in url) or "\\" in url:
        raise ValueError("Invalid LLM base URL")
    parsed = urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid LLM base URL port") from exc
    if not host or parsed.username or parsed.password or parsed.fragment or parsed.query:
        raise ValueError("Invalid LLM base URL")
    local_opt_in = os.getenv("ICDE_ALLOW_LOCAL_LLM_BASE_URL") == "1"
    local_host = host in {"localhost", "127.0.0.1"}
    if parsed.scheme == "http":
        if not (local_opt_in and local_host):
            raise ValueError("HTTP LLM base URL requires explicit loopback opt-in")
    elif parsed.scheme != "https":
        raise ValueError("LLM base URL must use HTTPS")
    if port == 0:
        raise ValueError("Invalid LLM base URL port")
    if host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Private LLM base URL is not allowed")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(entry[4][0]) for entry in socket.getaddrinfo(
                host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM,
            )]
        except (OSError, ValueError) as exc:
            raise ValueError("LLM base URL host cannot be resolved safely") from exc
    if not addresses:
        raise ValueError("LLM base URL host cannot be resolved safely")
    for address in addresses:
        if address.is_loopback and local_opt_in and local_host:
            continue
        if not address.is_global:
            raise ValueError("Private LLM base URL address is not allowed")
    return url
