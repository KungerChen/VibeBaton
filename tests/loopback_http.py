"""Keep small loopback test requests together across early HTTP rejections."""

from __future__ import annotations

from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import HTTPHandler, ProxyHandler, Request, build_opener, urlopen


def _small_body(body: object) -> bool:
    return isinstance(body, bytes) and 0 < len(body) <= 4096


class LoopbackHTTPConnection(HTTPConnection):
    def request(self, method, url, body=None, headers=None, *, encode_chunked=False):
        headers = headers or {}
        if (self.host != "127.0.0.1" or not _small_body(body) or encode_chunked
                or any(name.lower() == "transfer-encoding" for name in headers)):
            return super().request(method, url, body, headers, encode_chunked=encode_chunked)

        # Windows can abort the connection if the server rejects the headers and
        # closes before the second send. Keep the exact bytes produced by http.client.
        parts: list[bytes] = []
        with patch.object(self, "send", parts.append):
            super().request(method, url, body, headers)
        self.send(b"".join(parts))


class _LoopbackHandler(HTTPHandler):
    def http_open(self, req):
        return self.do_open(LoopbackHTTPConnection, req)


def open_loopback_request(request: Request, *, timeout: float):
    if (request.type == "http" and urlsplit(request.full_url).hostname == "127.0.0.1"
            and _small_body(request.data) and not request.has_header("Transfer-encoding")):
        return build_opener(ProxyHandler({}), _LoopbackHandler()).open(request, timeout=timeout)
    return urlopen(request, timeout=timeout)
