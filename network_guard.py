"""Restrict the pinned collector to public HTTPS GitHub source files."""
from __future__ import annotations

import gzip
import io
import ipaddress
import re
import socket
import ssl
from types import SimpleNamespace
from urllib.parse import urlsplit
import urllib.request

ALLOWED_HOSTS = {"raw.githubusercontent.com", "github.com"}
MAX_BYTES = 16 * 1024 * 1024


def validate_url(url: str) -> None:
    address = urlsplit(url)
    if (address.scheme != "https" or address.hostname not in ALLOWED_HOSTS
            or address.username or address.password or address.port not in {None, 443}):
        raise ValueError("collector_destination_denied")
    addresses = socket.getaddrinfo(address.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("collector_address_denied")


def header_number(text: str) -> int:
    value = text.strip()
    if len(value) > 30 or not re.fullmatch(r"[0-9]+", value):
        raise ValueError("non_numeric_subscription_header")
    return int(value)


def bounded_gzip_decompress(data: bytes, *, limit: int = MAX_BYTES) -> bytes:
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        output = compressed.read(limit + 1)
    if len(output) > limit:
        raise ValueError("collector_decompressed_response_too_large")
    return output


class BoundedResponse:
    def __init__(self, response, *, limit: int = MAX_BYTES):
        self.response = response
        self.remaining = limit

    def read(self, size: int | None = -1) -> bytes:
        size = -1 if size is None else size
        amount = min(size, self.remaining + 1) if size >= 0 else self.remaining + 1
        data = self.response.read(amount)
        self.remaining -= len(data)
        if self.remaining < 0:
            self.close()
            raise ValueError("collector_response_too_large")
        return data

    def __getattr__(self, name: str):
        return getattr(self.response, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_urlopen(url, data=None, timeout=30, **kwargs):
    target = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    validate_url(target)
    opener = urllib.request.build_opener(
        SafeRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    response = opener.open(url, data=data, timeout=min(float(timeout), 30))
    return BoundedResponse(response)


def install() -> None:
    import utils
    import crawl.helpers
    utils.CTX = ssl.create_default_context()
    # The fixed PageChannel uses this fallback after UTF-8 decoding fails.
    # Replace only its module reference, leaving stdlib gzip unchanged.
    utils.gzip = SimpleNamespace(decompress=bounded_gzip_decompress)
    # This pinned version uses eval on external numeric headers. Shadow only
    # that module's lookup; upstream files and Python builtins remain intact.
    crawl.helpers.eval = header_number
    urllib.request.urlopen = safe_urlopen
