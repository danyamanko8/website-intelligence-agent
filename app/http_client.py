"""HTTP client for URLs that come from outside: user input, sitemaps, redirects.

Every connection goes only to a public IP address. The check happens when the
socket is opened and the checked address is the one connected to, so redirects
and DNS answers that change between the check and the request are covered too.
"""

import ipaddress
import socket
from urllib.parse import urlsplit

import httpcore
import httpx

from app.config import get_settings

MAX_RESPONSE_BYTES = 5_000_000
_NAT64_PREFIX = ipaddress.ip_network("64:ff9b::/96")


class UnsafeUrlError(Exception):
    """The URL points at something other than the public web."""


class ResponseTooLargeError(Exception):
    pass


REQUEST_ERRORS = (httpx.HTTPError, httpx.InvalidURL, UnsafeUrlError, ResponseTooLargeError)


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif ip.sixtofour or ip in _NAT64_PREFIX:
            return False
    return ip.is_global and not ip.is_multicast


def resolve_public(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    if not all(is_public_address(address) for address in addresses):
        raise UnsafeUrlError(f"{host} is not a public address")
    return addresses


def ensure_public_url(url: str) -> None:
    """Raises UnsafeUrlError for a non-web scheme or a host on a private network.
    A host that does not resolve passes: the request itself reports that."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeUrlError(f"{url} is not a web address")
    try:
        resolve_public(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError):
        return


class _PublicOnlyBackend(httpcore.SyncBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addresses = resolve_public(host, port)
        except (socket.gaierror, UnicodeError) as exc:
            raise httpcore.ConnectError(f"could not resolve {host}") from exc

        error: Exception | None = None
        for address in addresses:
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error or httpcore.ConnectError(f"no address for {host}")


class _PublicOnlyTransport(httpx.HTTPTransport):
    def __init__(self) -> None:
        super().__init__(trust_env=False)
        # httpx has no public option for the network backend.
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(), network_backend=_PublicOnlyBackend()
        )


def _client(follow_redirects: bool) -> httpx.Client:
    settings = get_settings()
    return httpx.Client(
        transport=_PublicOnlyTransport(),
        headers={"User-Agent": settings.user_agent},
        timeout=settings.request_timeout_seconds,
        follow_redirects=follow_redirects,
        trust_env=False,
    )


def get(url: str, *, follow_redirects: bool = True, max_bytes: int = MAX_RESPONSE_BYTES) -> httpx.Response:
    with _client(follow_redirects) as client, client.stream("GET", url) as response:
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > max_bytes:
                raise ResponseTooLargeError(f"{url} is larger than {max_bytes} bytes")

    headers = {name: response.headers[name] for name in ("content-type", "location") if name in response.headers}
    return httpx.Response(response.status_code, headers=headers, content=bytes(body), request=response.request)


def post_json(url: str, payload: dict) -> httpx.Response:
    with _client(follow_redirects=False) as client:
        return client.post(url, json=payload)
