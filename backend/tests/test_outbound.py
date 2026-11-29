"""User-supplied URLs cannot reach private networks, and requests go where they were checked."""

import socket
from typing import Any

import pytest

from ledgerpilot.shared import outbound
from ledgerpilot.shared.errors import DomainError


def answers(*addresses: str) -> Any:
    def fake(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        family = socket.AF_INET6 if ":" in addresses[0] else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    return fake


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://example.com:8443/hook",
        "ftp://example.com/x",
        "https:///nohost",
        "not a url",
    ],
)
def test_bad_forms_are_refused(url: str) -> None:
    with pytest.raises(DomainError) as refused:
        outbound.check_url(url)
    assert refused.value.code == "ERR_OUTBOUND_URL"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.1",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "224.0.0.1",
    ],
)
def test_private_and_reserved_addresses_are_refused(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", answers(address))
    with pytest.raises(DomainError):
        outbound.resolve("https://hooks.example.com/x")


def test_one_private_answer_among_public_ones_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", answers("93.184.216.34", "10.0.0.1"))
    with pytest.raises(DomainError):
        outbound.resolve("https://hooks.example.com/x")


def test_host_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", answers("93.184.216.34"))
    slack = frozenset({"hooks.slack.com"})
    with pytest.raises(DomainError):
        outbound.resolve("https://evil.example.com/services/x", allowed_hosts=slack)
    assert outbound.resolve("https://hooks.slack.com/services/x", allowed_hosts=slack).host == (
        "hooks.slack.com"
    )


class FakeTLS:
    def __init__(self, sink: dict[str, Any]) -> None:
        self.sink = sink

    def wrap_socket(self, raw: Any, server_hostname: str) -> Any:
        self.sink["sni"] = server_hostname
        return raw


class FakeSocket:
    def __init__(self, reply: bytes) -> None:
        self.reply = reply

    def sendall(self, data: bytes) -> None:
        pass

    def makefile(self, mode: str, *args: Any) -> Any:
        import io

        return io.BytesIO(self.reply)

    def close(self) -> None:
        pass


def wire(monkeypatch: pytest.MonkeyPatch, reply: bytes, sink: dict[str, Any]) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", answers("93.184.216.34"))

    def connect(address: tuple[str, int], timeout: float) -> FakeSocket:
        sink["connected_to"] = address
        # A second lookup now would return a private address; it must not be used.
        monkeypatch.setattr(socket, "getaddrinfo", answers("127.0.0.1"))
        return FakeSocket(reply)

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(outbound.ssl, "create_default_context", lambda: FakeTLS(sink))


def test_connects_to_the_checked_address_with_the_real_hostname_for_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink: dict[str, Any] = {}
    wire(monkeypatch, b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", sink)
    reply = outbound.send("POST", "https://hooks.example.com/x?y=1", body=b"{}")
    assert reply == outbound.Reply(200, b"ok")
    assert sink == {"connected_to": ("93.184.216.34", 443), "sni": "hooks.example.com"}


def test_redirects_are_returned_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    sink: dict[str, Any] = {}
    wire(
        monkeypatch,
        b"HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\nContent-Length: 0\r\n\r\n",
        sink,
    )
    assert outbound.send("GET", "https://hooks.example.com/x").status == 302


def test_oversized_responses_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sink: dict[str, Any] = {}
    wire(monkeypatch, b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n" + b"x" * 20, sink)
    with pytest.raises(DomainError):
        outbound.send("GET", "https://hooks.example.com/x", max_bytes=10)
