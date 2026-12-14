import socket

import httpx
import pytest
import respx

from app import http_client
from app.http_client import ResponseTooLargeError, UnsafeUrlError, ensure_public_url, is_public_address


def resolve_to(monkeypatch, *addresses):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80)) for address in addresses]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: infos)


@pytest.mark.parametrize("address", ["93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
def test_public_addresses(address):
    assert is_public_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.18.0.2",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "fe80::1%en0",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
    ],
)
def test_non_public_addresses(address):
    assert not is_public_address(address)


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://localhost:8000/", "http://[::1]/", "http://2130706433/", "file:///etc/passwd"]
)
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(UnsafeUrlError):
        ensure_public_url(url)


def test_a_host_with_one_private_address_is_rejected(monkeypatch):
    resolve_to(monkeypatch, "93.184.215.14", "10.0.0.5")

    with pytest.raises(UnsafeUrlError):
        ensure_public_url("https://mixed.example.com/")


def test_connection_to_a_private_address_is_refused_at_the_socket(monkeypatch):
    # The name passed an earlier check and now points inside: DNS rebinding.
    resolve_to(monkeypatch, "127.0.0.1")

    with pytest.raises(UnsafeUrlError):
        http_client.get("http://rebinding.example.com/")


def test_connection_uses_the_address_that_was_checked(monkeypatch):
    resolve_to(monkeypatch, "93.184.215.14")
    connected = []

    def connect(self, host, port, *args):
        connected.append((host, port))
        raise http_client.httpcore.ConnectError("no network in tests")

    monkeypatch.setattr(http_client.httpcore.SyncBackend, "connect_tcp", connect)

    with pytest.raises(httpx.ConnectError):
        http_client.get("http://acme.example.com/")
    assert connected == [("93.184.215.14", 80)]


def test_unknown_host_is_a_connection_error(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror("unknown")

    monkeypatch.setattr(socket, "getaddrinfo", fail)

    ensure_public_url("https://nowhere.example.com/")
    with pytest.raises(httpx.ConnectError):
        http_client.get("https://nowhere.example.com/")


@respx.mock
def test_large_response_is_cut_off():
    respx.get("https://acme.example.com/").mock(return_value=httpx.Response(200, content=b"x" * 2000))

    with pytest.raises(ResponseTooLargeError):
        http_client.get("https://acme.example.com/", max_bytes=1000)


@respx.mock
def test_requests_name_the_bot(settings):
    route = respx.get("https://acme.example.com/").mock(return_value=httpx.Response(200))

    http_client.get("https://acme.example.com/")

    assert route.calls[0].request.headers["user-agent"] == settings.user_agent
