"""Keep-alive urllib handlers for outbound HTTP(S) API calls.

Stock ``urllib.request`` sends ``Connection: close`` and builds a fresh
``http.client`` connection for every request, so each call pays a new TCP/TLS
handshake (expensive for the GitHub device-flow polls and CI v4 log reads).
These handlers plug into ``urllib.request.build_opener`` and reuse idle
connections per destination.  Proxy handling (HTTP_PROXY / HTTPS_PROXY /
NO_PROXY) stays in urllib's ``ProxyHandler``: when it tunnels HTTPS through a
proxy, ``req._tunnel_host`` is preserved and the pooled connection performs the
same CONNECT tunnel as the default handler.

Only the standard library is used.  Connections are pooled per
(scheme, host, tunnel host, tunnel headers); stale idle sockets are discarded
and a reused connection that fails before a response is retried once with a
fresh connection.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

DEFAULT_IDLE_TTL_S = 25.0
DEFAULT_MAX_IDLE_PER_KEY = 6

_SSL_CONTEXT = None
_SSL_CONTEXT_LOCK = threading.Lock()


def default_ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        with _SSL_CONTEXT_LOCK:
            if _SSL_CONTEXT is None:
                _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


class ConnectionPool:
    """Small bounded LIFO pool of idle ``http.client`` connections."""

    def __init__(self, *, idle_ttl: float = DEFAULT_IDLE_TTL_S, max_idle: int = DEFAULT_MAX_IDLE_PER_KEY,
                 clock=time.monotonic):
        self._lock = threading.Lock()
        self._idle: dict[tuple, list[tuple[float, object]]] = {}
        self._idle_ttl = float(idle_ttl)
        self._max_idle = int(max_idle)
        self._clock = clock

    def acquire(self, key: tuple, factory):
        """Return ``(connection, reused)``; callers own the connection."""
        now = self._clock()
        stale = []
        conn = None
        reused = False
        with self._lock:
            bucket = self._idle.get(key)
            if bucket:
                while bucket:
                    stamp, candidate = bucket.pop()
                    if now - stamp <= self._idle_ttl:
                        conn = candidate
                        reused = True
                        break
                    stale.append(candidate)
                if not bucket:
                    self._idle.pop(key, None)
        for old in stale:
            _close_quietly(old)
        if conn is None:
            conn = factory()
        return conn, reused

    def release(self, key: tuple, conn) -> None:
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) < self._max_idle:
                bucket.append((self._clock(), conn))
                return
        _close_quietly(conn)

    def discard(self, conn) -> None:
        _close_quietly(conn)

    def idle_count(self, key: tuple | None = None) -> int:
        with self._lock:
            if key is not None:
                return len(self._idle.get(key, ()))
            return sum(len(bucket) for bucket in self._idle.values())

    def close_all(self) -> None:
        with self._lock:
            buckets = list(self._idle.values())
            self._idle.clear()
        for bucket in buckets:
            for _, conn in bucket:
                _close_quietly(conn)


_DEFAULT_POOL = ConnectionPool()


def default_pool() -> ConnectionPool:
    return _DEFAULT_POOL


class _PooledResponse:
    """Wrap an ``HTTPResponse`` and hand its connection back when fully read."""

    def __init__(self, pool: ConnectionPool, key: tuple, conn, raw, url: str):
        self._pool = pool
        self._key = key
        self._conn = conn
        self._raw = raw
        self._finished = False
        self.url = url
        self.status = raw.status
        self.code = raw.status
        self.reason = raw.reason
        # urllib's error processor reads ``response.msg`` as the reason phrase
        # and ``response.info()`` for headers (see AbstractHTTPHandler.do_open).
        self.msg = raw.reason
        self.headers = raw.headers if hasattr(raw, "headers") else raw.msg

    def info(self):
        return self.headers

    def geturl(self) -> str:
        return self.url

    def getcode(self) -> int:
        return self.status

    def _maybe_release(self) -> None:
        if self._finished:
            return
        raw = self._raw
        if raw.isclosed():
            self._finished = True
            if raw.will_close:
                self._pool.discard(self._conn)
            else:
                self._pool.release(self._key, self._conn)

    def _abort(self) -> None:
        if not self._finished:
            self._finished = True
            self._pool.discard(self._conn)
        try:
            self._raw.close()
        except Exception:
            pass

    def read(self, amt=None):
        try:
            data = self._raw.read(amt)
        except BaseException:
            self._abort()
            raise
        self._maybe_release()
        return data

    def read1(self, n=-1):
        try:
            data = self._raw.read1(n)
        except BaseException:
            self._abort()
            raise
        self._maybe_release()
        return data

    def readline(self, *args, **kwargs):
        try:
            data = self._raw.readline(*args, **kwargs)
        except BaseException:
            self._abort()
            raise
        self._maybe_release()
        return data

    def close(self) -> None:
        if not self._finished:
            if self._raw.isclosed():
                self._maybe_release()
            else:
                self._abort()

    @property
    def closed(self) -> bool:
        return self._raw.closed

    def isclosed(self) -> bool:
        return self._raw.isclosed()

    @property
    def will_close(self) -> bool:
        return self._raw.will_close

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    def __iter__(self):
        return iter(self._raw)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def _pooled_open(handler, req):
    host = req.host
    if not host:
        raise urllib.error.URLError("no host given")
    headers = dict(req.unredirected_hdrs)
    headers.update({k: v for k, v in req.headers.items() if k not in headers})
    # Let the connection reuse its HTTP/1.1 keep-alive socket instead of the
    # default urllib "Connection: close".
    headers = {name.title(): val for name, val in headers.items() if name.lower() != "connection"}
    tunnel_host = getattr(req, "_tunnel_host", None)
    tunnel_headers = None
    if tunnel_host:
        tunnel_headers = {}
        for name in list(headers):
            if name.lower() == "proxy-authorization":
                tunnel_headers["Proxy-Authorization"] = headers.pop(name)
    key = (
        handler._scheme,
        host,
        tunnel_host or "",
        tuple(sorted((tunnel_headers or {}).items())),
    )
    timeout = getattr(req, "timeout", None)
    if timeout is socket._GLOBAL_DEFAULT_TIMEOUT:
        timeout = None
    debuglevel = getattr(handler, "_debuglevel", 0)

    def factory():
        conn = handler._new_connection(host, timeout)
        if debuglevel:
            conn.set_debuglevel(debuglevel)
        if tunnel_host:
            conn.set_tunnel(tunnel_host, headers=tunnel_headers)
        return conn

    pool = handler._pool
    raw = None
    conn = None
    last_error = None
    for attempt in range(2):
        conn, reused = pool.acquire(key, factory)
        try:
            if timeout is not None:
                conn.timeout = timeout
                sock = getattr(conn, "sock", None)
                if sock is not None:
                    sock.settimeout(timeout)
            conn.request(
                req.get_method(),
                req.selector,
                req.data,
                headers,
                encode_chunked=req.has_header("Transfer-encoding"),
            )
            raw = conn.getresponse()
            break
        except (OSError, http.client.HTTPException) as exc:
            last_error = exc
            pool.discard(conn)
            conn = None
            # A pooled connection may have been closed by the peer while idle;
            # retry once on a fresh connection before surfacing the error.
            if reused and attempt == 0:
                continue
            raise
    if raw is None:
        raise last_error  # pragma: no cover - defensive
    return _PooledResponse(pool, key, conn, raw, req.get_full_url())


class PooledHTTPHandler(urllib.request.HTTPHandler):
    """``HTTPHandler`` that reuses idle plain-HTTP connections."""

    _scheme = "http"

    def __init__(self, debuglevel=None, pool: ConnectionPool | None = None):
        super().__init__(debuglevel if debuglevel is not None else 0)
        self._pool = pool if pool is not None else _DEFAULT_POOL

    def _new_connection(self, host, timeout):
        return http.client.HTTPConnection(host, timeout=timeout)

    def http_open(self, req):
        return _pooled_open(self, req)


class PooledHTTPSHandler(urllib.request.HTTPSHandler):
    """``HTTPSHandler`` that reuses idle TLS connections."""

    _scheme = "https"

    def __init__(self, debuglevel=None, context=None, pool: ConnectionPool | None = None):
        super().__init__(debuglevel=debuglevel, context=context or default_ssl_context())
        self._pool = pool if pool is not None else _DEFAULT_POOL

    def _new_connection(self, host, timeout):
        return http.client.HTTPSConnection(host, timeout=timeout, context=self._context)

    def https_open(self, req):
        return _pooled_open(self, req)
