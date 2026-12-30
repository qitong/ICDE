"""Validate custom LLM endpoints before storing or using them."""

import ipaddress
import os
import socket
from urllib.parse import urlsplit


_NAT64_PREFIXES = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)


def _require_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address,
                            *, allow_loopback: bool) -> None:
    if isinstance(address, ipaddress.IPv6Address):
        if any(address in prefix for prefix in _NAT64_PREFIXES):
            raise ValueError("Private LLM base URL address is not allowed")
        embedded = [address.ipv4_mapped, address.sixtofour]
        if address.teredo:
            embedded.extend(address.teredo)
        for ipv4 in embedded:
            if ipv4 is not None:
                _require_public_address(ipv4, allow_loopback=False)
    if address.is_loopback and allow_loopback:
        return
    if (address.is_multicast or address.is_private or address.is_loopback
            or address.is_link_local or address.is_reserved or address.is_unspecified
            or not address.is_global):
        raise ValueError("Private LLM base URL address is not allowed")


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
    if not host or "@" in parsed.netloc or parsed.fragment or parsed.query:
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
        _require_public_address(address, allow_loopback=local_opt_in and local_host)
    return url
