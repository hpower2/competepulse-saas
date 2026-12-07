"""SSRF-safe URL validator blocking private IPs, loopback, link-local, and metadata hosts."""

from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse


class SSRFError(ValueError):
    """Raised when a URL fails SSRF safety validation."""


_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
}

_BLOCKED_NETWORKS = [
    ipaddress.ip_network("100.64.0.0/10"),   # Carrier-grade NAT (RFC 6598)
    ipaddress.ip_network("169.254.0.0/16"),  # AWS/GCP/Azure link-local & metadata
    ipaddress.ip_network("fd00:ec2::/32"),   # AWS IPv6 IMDS
]


def is_ip_blocked(ip_str: str) -> bool:
    """Return True if an IP address is private, loopback, link-local, reserved, or metadata."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True

    # Unwrap IPv4-mapped IPv6 addresses (e.g., ::ffff:127.0.0.1)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True

    for net in _BLOCKED_NETWORKS:
        if ip.version == net.version and ip in net:
            return True

    return False


def validate_url(url: str, *, allow_private: bool | None = None, resolve_dns: bool = True) -> str:
    """Validate that a URL is HTTP(S) and does not point to private/internal/metadata hosts.

    Raises SSRFError if unsafe. Returns the normalized URL string if safe.
    """
    if not isinstance(url, str) or not url.strip():
        raise SSRFError("URL must be a non-empty string")

    cleaned = url.strip()
    parsed = urlparse(cleaned)

    if parsed.scheme.lower() not in ("http", "https"):
        raise SSRFError(f"Unsupported URL scheme '{parsed.scheme}': only http and https are allowed")

    if not parsed.netloc or not parsed.hostname:
        raise SSRFError("URL must include a valid hostname")

    if parsed.username or parsed.password:
        raise SSRFError("URLs with embedded credentials are not allowed")

    if allow_private is None:
        allow_private = os.environ.get("COMPETEPULSE_ALLOW_PRIVATE_URLS", "").strip() == "1"

    if allow_private:
        return cleaned

    host = parsed.hostname.lower().rstrip(".")

    if host in _BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal") or host.endswith(".localhost"):
        raise SSRFError(f"Blocked internal/local hostname: '{host}'")

    # Check if hostname is already an IP literal
    is_ip_literal = False
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        if is_ip_blocked(host):
            raise SSRFError(f"Blocked non-public IP address: '{host}'")
        return cleaned

    # Resolve DNS and verify all returned A / AAAA records are public
    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise SSRFError(f"DNS resolution failed for host '{host}': {exc}") from exc

        if not infos:
            raise SSRFError(f"No DNS records found for host '{host}'")

        for _family, _type, _proto, _canon, sockaddr in infos:
            ip_str = sockaddr[0]
            if is_ip_blocked(ip_str):
                raise SSRFError(f"Hostname '{host}' resolved to blocked non-public IP '{ip_str}'")

    return cleaned
