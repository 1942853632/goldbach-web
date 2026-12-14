"""Offline tests for the keep-alive urllib handlers in deploy.web.http_pool."""

import http.server
import io
import json
import threading
import time
import unittest
import urllib.request
from unittest.mock import MagicMock, patch

from deploy import github_identity
from deploy.web import http_pool
from deploy.web.control_plane import ci_v4


class FakeRawResponse:
    def __init__(self, body=b'{"ok":true}', status=200, reason="OK", will_close=False):
        self.status = status
        self.reason = reason
        self.headers = {"Content-Type": "application/json"}
        self.will_close = will_close
        self._body = body
        self._pos = 0
        self._closed = False

    def read(self, amt=None):
        if amt is None:
            amt = len(self._body) - self._pos
        chunk = self._body[self._pos:self._pos + amt]
        self._pos += len(chunk)
        if self._pos >= len(self._body):
            self._closed = True
        return chunk

    def read1(self, n=-1):
        return self.read(None if n is None or n < 0 else n)

    def readline(self, limit=-1):
        raise AssertionError("unexpected readline")

    def isclosed(self):
        return self._closed

    @property
    def closed(self):
        return self._closed

    def close(self):
        self._closed = True

    def info(self):
        return self.headers

    def getcode(self):
        return self.status


class FakeConnection:
    def __init__(self, handler, host, timeout):
        self.handler = handler
        self.host = host
        self.timeout = timeout
        self.sock = None
        self.requests = []
        self.tunnel = None
        self.debuglevel = 0
        self.closed = False
        self._pending = None

    def set_debuglevel(self, level):
        self.debuglevel = level

    def set_tunnel(self, host, headers=None):
        self.tunnel = (host, headers)

    def request(self, method, selector, data=None, headers=None, encode_chunked=False):
        self.requests.append(
            {"method": method, "selector": selector, "data": data, "headers": dict(headers or {})}
        )
        behavior = self.handler.behaviors.pop(0) if self.handler.behaviors else FakeRawResponse()
        if isinstance(behavior, BaseException):
            raise behavior
        self._pending = behavior

    def getresponse(self):
        if isinstance(self._pending, BaseException):
            raise self._pending
        return self._pending

    def close(self):
        self.closed = True


class FakeHTTPSHandler(http_pool.PooledHTTPSHandler):
    def __init__(self, pool):
        super().__init__(pool=pool)
        self.created = []
        self.behaviors = []

    def _new_connection(self, host, timeout):
        conn = FakeConnection(self, host, timeout)
        self.created.append(conn)
        return conn


class ConnectionPoolTests(unittest.TestCase):
    def make(self):
        self.now = [100.0]
        self.pool = http_pool.ConnectionPool(idle_ttl=25.0, clock=lambda: self.now[0])
        self.handler = FakeHTTPSHandler(self.pool)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), self.handler)

    def open(self, url="https://api.example.test/user", amt=None):
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with self.opener.open(req, timeout=5) as resp:
            return resp.status, resp.read(amt)

    def test_reuses_https_connection_and_keeps_host_header(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b'{"n":1}'), FakeRawResponse(b'{"n":2}')]
        self.assertEqual(self.open(), (200, b'{"n":1}'))
        self.assertEqual(self.open(), (200, b'{"n":2}'))
        self.assertEqual(len(self.handler.created), 1)
        conn = self.handler.created[0]
        self.assertEqual(len(conn.requests), 2)
        headers = {k.lower(): v for k, v in conn.requests[0]["headers"].items()}
        self.assertNotIn("connection", headers)
        self.assertEqual(headers.get("host"), "api.example.test")
        self.assertEqual(self.pool.idle_count(), 1)

    def test_reused_connection_dropped_by_peer_is_retried_once(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"first")]
        self.assertEqual(self.open()[1], b"first")
        self.handler.behaviors = [ConnectionResetError("peer closed"), FakeRawResponse(b"second")]
        self.assertEqual(self.open()[1], b"second")
        self.assertEqual(len(self.handler.created), 2)
        self.assertTrue(self.handler.created[0].closed)
        self.assertEqual(len(self.handler.created[1].requests), 1)

    def test_response_with_connection_close_is_not_pooled(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"one", will_close=True), FakeRawResponse(b"two")]
        self.assertEqual(self.open()[1], b"one")
        self.assertEqual(self.pool.idle_count(), 0)
        self.assertEqual(self.open()[1], b"two")
        self.assertEqual(len(self.handler.created), 2)

    def test_partially_read_response_is_discarded_on_close(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"abcdef"), FakeRawResponse(b"next")]
        self.assertEqual(self.open(amt=2)[1], b"ab")
        self.assertTrue(self.handler.created[0].closed)
        self.assertEqual(self.pool.idle_count(), 0)
        self.assertEqual(self.open()[1], b"next")
        self.assertEqual(len(self.handler.created), 2)

    def test_idle_connection_expires_after_ttl(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"a"), FakeRawResponse(b"b")]
        self.open()
        self.now[0] += 26.0
        self.open()
        self.assertEqual(len(self.handler.created), 2)
        self.assertTrue(self.handler.created[0].closed)

    def test_error_response_is_not_pooled_and_close_discards_connection(self):
        import urllib.error
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"missing", status=404, reason="Not Found")]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.open()
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(self.pool.idle_count(), 0)
        caught.exception.close()
        self.assertTrue(self.handler.created[0].closed)

    def test_https_proxy_uses_tunnel_to_target_host(self):
        self.make()
        self.handler.behaviors = [FakeRawResponse(b"proxied")]
        proxy = urllib.request.ProxyHandler({"https": "http://127.0.0.1:7890"})
        opener = urllib.request.build_opener(proxy, self.handler)
        req = urllib.request.Request("https://api.example.test/user")
        with opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.read(), b"proxied")
        conn = self.handler.created[0]
        self.assertEqual(conn.tunnel[0], "api.example.test")
        self.assertEqual(conn.requests[0]["selector"], "/user")

    def test_wiring_uses_pooled_handlers_for_github_and_ci_v4(self):
        fake_opener = MagicMock()
        fake_opener.open.return_value.__enter__.return_value.read.return_value = b'{"ok": true}'
        with patch.object(github_identity.urllib.request, "build_opener", return_value=fake_opener) as build:
            github_identity.github_json("https://github.com/login/device/code")
        self.assertTrue(any(isinstance(h, http_pool.PooledHTTPSHandler) for h in build.call_args.args))

        fake_resp = MagicMock()
        fake_resp.status = 200
        fake_resp.read.return_value = b"{}"
        fake_resp.read1.side_effect = [b"{}", b""]
        fake_opener.open.return_value.__enter__.return_value = fake_resp
        client = ci_v4.CiV4Client(base_url="https://ci.example.test", token="tok")
        req = urllib.request.Request("https://ci.example.test/ci/v4/jobs/x/log?offset=0&limit=8")
        with patch.object(ci_v4.urllib.request, "build_opener", return_value=fake_opener) as build:
            self.assertEqual(client._open(req, timeout_s=1.0, log_limit=8)[0], 200)
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, http_pool.PooledHTTPHandler) for h in handlers))
        self.assertTrue(any(isinstance(h, http_pool.PooledHTTPSHandler) for h in handlers))


class _KeepAliveServerHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = 0
    lock = threading.Lock()

    def handle(self):
        with _KeepAliveServerHandler.lock:
            _KeepAliveServerHandler.connections += 1
        super().handle()

    def do_GET(self):
        body = json.dumps({"path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class LoopbackHTTPTests(unittest.TestCase):
    def test_plain_http_reuses_connection_against_real_server(self):
        _KeepAliveServerHandler.connections = 0
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _KeepAliveServerHandler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        pool = http_pool.ConnectionPool()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), http_pool.PooledHTTPHandler(pool=pool))
        try:
            port = server.server_address[1]
            for path in ("/a", "/b"):
                with opener.open(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                    self.assertEqual(json.loads(resp.read()), {"path": path})
            self.assertEqual(_KeepAliveServerHandler.connections, 1)
        finally:
            pool.close_all()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
