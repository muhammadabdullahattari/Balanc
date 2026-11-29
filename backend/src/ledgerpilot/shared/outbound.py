"""Outbound HTTPS to addresses that users supply (webhooks, portals, chat hooks).

A URL a user typed must never reach this server's own network: loopback, private
ranges, link-local and cloud metadata addresses are refused. The host is resolved
once, every address it resolves to must be public, and the connection is made to
the checked address while TLS still verifies the certificate for the hostname, so a
second DNS answer cannot redirect the request. Redirects are never followed, and
the response is capped in time and size.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

from ledgerpilot.shared.errors import DomainError

MAX_RESPONSE_BYTES = 1_000_000


@dataclass(frozen=True)
class Target:
    host: str
    path: str
    address: str


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes


def _refuse(reason: str) -> DomainError:
    return DomainError("ERR_OUTBOUND_URL", reason, 422)


def check_url(url: str, *, allowed_hosts: frozenset[str] | None = None) -> tuple[str, str]:
    """Validate the URL's form; return (host, path with query)."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise _refuse("Enter a valid https:// address.") from None
    if parts.scheme != "https" or not parts.hostname:
        raise _refuse("Use an https:// address.")
    if parts.username or parts.password:
        raise _refuse("Do not put a username or password in the address.")
    if port not in (None, 443):
        raise _refuse("Use the standard HTTPS port.")
    host = parts.hostname.lower().rstrip(".")
    if allowed_hosts is not None and host not in allowed_hosts:
        raise _refuse("This address is not one of the supported services.")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return host, path


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def resolve(url: str, *, allowed_hosts: frozenset[str] | None = None) -> Target:
    """Check the URL and pin it to a public address."""
    host, path = check_url(url, allowed_hosts=allowed_hosts)
    try:
        answers = {
            str(info[4][0]) for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        }
    except (socket.gaierror, UnicodeError):
        raise _refuse("That address could not be found.") from None
    if not answers or not all(_public(a.split("%")[0]) for a in answers):
        raise _refuse("That address points to a private or reserved network.")
    return Target(host=host, path=path, address=sorted(answers)[0])


class _PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to a checked address but verify TLS for the original hostname."""

    def __init__(self, target: Target, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(target.host, 443, timeout=timeout, context=context)
        self._address = target.address
        self._ssl = context

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), timeout=self.timeout)
        self.sock = self._ssl.wrap_socket(raw, server_hostname=self.host)


def send(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
    allowed_hosts: frozenset[str] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> Reply:
    """Make one request to a user-supplied URL. A redirect is returned, not followed."""
    target = resolve(url, allowed_hosts=allowed_hosts)
    connection = _PinnedHTTPS(target, timeout, ssl.create_default_context())
    try:
        connection.request(method, target.path, body=body, headers=headers or {})
        response = connection.getresponse()
        content = response.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise _refuse("The response was larger than allowed.")
        return Reply(response.status, content)
    finally:
        connection.close()
