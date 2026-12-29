# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Generic threaded HTTP server with route dispatch.

Extracted from the MCP module so any module can register HTTP endpoints.
The server handles CORS, JSON encode/decode, and main-thread dispatch.
Route handlers are looked up from an HttpRouteRegistry instance.
"""

import errno
import hmac
import json
import logging
import socketserver
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

log = logging.getLogger("nelson.framework.http_server")


def read_json_body(handler):
    """Read and parse a JSON body from an HTTP request handler.

    Returns the parsed dict, or None if the body is invalid JSON
    (in which case a 400 response is already sent).
    """
    content_length = int(handler.headers.get("Content-Length", 0))
    if content_length == 0:
        return {}
    raw = handler.rfile.read(content_length).decode("utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        log.warning("Invalid JSON body: %s", raw[:200])
        send_json(handler, 400, {"error": "Invalid JSON"})
        return None


def send_json(handler, status, data):
    """Send a JSON response with CORS headers."""
    handler.send_response(status)
    send_cors_headers(handler)
    handler.send_header("Content-Type", "application/json")
    handler.end_headers()
    handler.wfile.write(json.dumps(
        data, ensure_ascii=False, default=str).encode("utf-8"))


# Browser origins allowed to call this server. Empty by default: a page
# the user happens to be visiting must not be able to drive LibreOffice.
# Non-browser MCP clients send no Origin header and are unaffected.
_allowed_origins = frozenset()


def set_allowed_origins(origins):
    """Set the browser origins allowed to call this server.

    Accepts a comma-separated string or an iterable. An empty value
    blocks every browser origin, which is the default.
    """
    global _allowed_origins
    if isinstance(origins, str):
        origins = origins.split(",")
    _allowed_origins = frozenset(
        o.strip() for o in (origins or ()) if o and o.strip())
    if _allowed_origins:
        log.info("CORS: allowing browser origins %s",
                 ", ".join(sorted(_allowed_origins)))
    else:
        log.info("CORS: no browser origin allowed (MCP clients unaffected)")


def origin_allowed(handler):
    """Return ``(allowed, origin)`` for this request.

    A request with no ``Origin`` header is not browser-initiated — every
    MCP client over stdio or plain HTTP lands here — and is allowed. A
    request that carries one is allowed only if it is on the list.

    The MCP Streamable HTTP spec requires validating Origin on all
    incoming connections to prevent DNS rebinding attacks.
    """
    origin = handler.headers.get("Origin")
    if not origin:
        return True, None
    return origin in _allowed_origins, origin


# Access token. Empty by default, which keeps the server open to local
# clients as it always was. Once set it is required on every request, and it
# must be set before the server can be reached from anywhere but this machine.
_auth_token = ""

_LOOPBACK_HOSTS = frozenset(("localhost", "127.0.0.1", "::1", "ip6-localhost"))


def set_auth_token(token):
    """Set the access token. An empty value turns authentication off."""
    global _auth_token
    _auth_token = (token or "").strip()
    log.info("HTTP access token %s", "set: every request must carry it"
             if _auth_token else "not set: local clients need none")


def auth_required():
    return bool(_auth_token)


def is_loopback_host(host):
    """True when binding to *host* keeps the server on this machine only."""
    h = (host or "").strip().lower().strip("[]")
    return h in _LOOPBACK_HOSTS or h.startswith("127.")


def auth_ok(handler):
    """Whether this request carries the access token, when one is set.

    Accepted as ``Authorization: Bearer <token>``, or as a ``token`` query
    parameter for MCP clients that cannot set a header — some hosted
    connectors only take a URL. The query form puts the secret in the URL, so
    it ends up wherever URLs are logged; the header is preferred whenever the
    client allows it. Compared in constant time.
    """
    if not _auth_token:
        return True
    expected = _auth_token.encode("utf-8")
    header = handler.headers.get("Authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        if hmac.compare_digest(value.strip().encode("utf-8"), expected):
            return True
    query = parse_qs(urlparse(handler.path).query)
    for candidate in query.get("token", []):
        if hmac.compare_digest(candidate.encode("utf-8"), expected):
            return True
    return False


class ExposureRefused(RuntimeError):
    """Raised instead of binding a reachable server that has no token."""


def send_cors_headers(handler):
    """Send CORS headers, echoing only an allowed origin.

    Never ``*``: that would let any page the user is visiting read the
    response, which on a localhost-bound server is the whole attack.
    """
    handler.send_header("Vary", "Origin")
    allowed, origin = origin_allowed(handler)
    if not origin or not allowed:
        return
    handler.send_header("Access-Control-Allow-Origin", origin)
    handler.send_header("Access-Control-Allow-Methods",
                        "GET, POST, DELETE, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers",
                        "Content-Type, Authorization, Mcp-Session-Id")
    handler.send_header("Access-Control-Expose-Headers",
                        "Mcp-Session-Id")


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    """HTTP server that handles each request in its own thread."""
    daemon_threads = True
    allow_reuse_address = True


# A restart usually races the previous process releasing the port, so a
# first bind can fail while the old listener is still going away.
_BIND_RETRIES = 5
_BIND_RETRY_DELAY = 0.4


class GenericRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler that dispatches to registered routes."""

    route_registry = None  # HttpRouteRegistry, set by HttpServer.start()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_OPTIONS(self):
        if not self._check_origin(preflight=True):
            return
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def _check_origin(self, preflight=False):
        """Reject a browser origin that is not on the list.

        Returns True when the request may proceed. On rejection the
        response is already sent, without CORS headers, so the browser
        blocks it regardless of the status code.
        """
        allowed, origin = origin_allowed(self)
        if allowed:
            return True
        log.warning("Rejected %srequest from origin %s (%s)",
                    "preflight " if preflight else "", origin, self.path)
        self.send_response(403)
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _check_auth(self):
        """Reject a request without the access token, when one is set.

        Returns True when the request may proceed. Checked after the origin,
        so a refused browser origin gets 403 whatever it sends.
        """
        if auth_ok(self):
            return True
        log.warning("Rejected unauthenticated %s %s from %s", self.command,
                    urlparse(self.path).path, self.client_address[0])
        body = json.dumps({
            "error": "unauthorized",
            "message": ("This Nelson server requires an access token. Send "
                        "'Authorization: Bearer <token>', or append "
                        "?token=<token> for clients that cannot set a header. "
                        "The token is in Options > Nelson MCP > HTTP."),
        }).encode("utf-8")
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Bearer realm="nelson"')
        send_cors_headers(self)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def _dispatch(self, method):
        if not self._check_origin():
            return
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        route = self.route_registry.match(method, path) if self.route_registry else None

        if route is None:
            self._send_json(404, {"error": "Not found"})
            return

        try:
            if route.raw:
                if route.main_thread:
                    from nelson_mcp.framework.main_thread import execute_on_main_thread
                    execute_on_main_thread(route.handler, self)
                else:
                    route.handler(self)
            else:
                body = self._read_body()
                if body is None:
                    return  # _read_body already sent error response
                query = parse_qs(urlparse(self.path).query)
                if route.main_thread:
                    from nelson_mcp.framework.main_thread import execute_on_main_thread
                    status, data = execute_on_main_thread(
                        route.handler, body, self.headers, query)
                else:
                    status, data = route.handler(body, self.headers, query)
                self._send_json(status, data)
        except Exception as e:
            log.error("%s %s error: %s", method, path, e, exc_info=True)
            self._send_json(500, {"error": str(e)})

    def _read_body(self):
        return read_json_body(self)

    def _send_json(self, status, data):
        send_json(self, status, data)

    def _send_cors_headers(self):
        send_cors_headers(self)

    def log_message(self, fmt, *args):
        log.info("%s - %s", self.client_address[0], fmt % args)


class HttpServer:
    """Generic threaded HTTP server with optional TLS."""

    def __init__(self, route_registry, port=8766, host="localhost",
                 use_ssl=False, ssl_cert="", ssl_key="",
                 allowed_origins="", auth_token=""):
        self.route_registry = route_registry
        self.port = port
        self.host = host
        self.use_ssl = use_ssl
        self.ssl_cert = ssl_cert
        self.ssl_key = ssl_key
        self.allowed_origins = allowed_origins
        self.auth_token = auth_token
        self._server = None
        self._thread = None
        self._running = False

    def _bind(self):
        """Bind the listening socket, retrying while the port frees up.

        On a restart the previous process may still hold the port for a
        moment, so a first EADDRINUSE is expected rather than fatal.
        """
        last = None
        for attempt in range(1, _BIND_RETRIES + 1):
            try:
                return _ThreadedHTTPServer(
                    (self.host, self.port), GenericRequestHandler)
            except OSError as e:
                if e.errno != errno.EADDRINUSE:
                    raise
                last = e
                if attempt < _BIND_RETRIES:
                    log.debug("Port %s busy, retrying bind (%d/%d)",
                              self.port, attempt, _BIND_RETRIES)
                    time.sleep(_BIND_RETRY_DELAY)
        raise OSError(
            last.errno,
            "Port %s is already in use — another Nelson instance or a "
            "different program is listening on it. Change the port in "
            "Tools > Options > Nelson, or stop the other process."
            % self.port)

    def start(self):
        if self._running:
            log.warning("HTTP server is already running")
            return

        # Refuse before binding: a server reachable from the network with no
        # token hands every open document, and doc_open on any path, to
        # whoever finds the port.
        if not is_loopback_host(self.host) and not (self.auth_token or "").strip():
            raise ExposureRefused(
                "Refusing to listen on %s:%s without an access token: anyone "
                "who can reach that address could read and edit your open "
                "documents. Set a token in Options > Nelson MCP > HTTP, or "
                "bind to localhost." % (self.host, self.port))

        GenericRequestHandler.route_registry = self.route_registry
        set_allowed_origins(self.allowed_origins)
        set_auth_token(self.auth_token)

        self._server = self._bind()

        if self.use_ssl:
            from nelson_mcp.modules.http.ssl_certs import ensure_certs, create_ssl_context
            if self.ssl_cert and self.ssl_key:
                cert_path, key_path = self.ssl_cert, self.ssl_key
                log.info("TLS using custom certs: %s", cert_path)
            else:
                cert_path, key_path = ensure_certs()
                log.info("TLS using auto-generated certs: %s", cert_path)
            ssl_ctx = create_ssl_context(cert_path, key_path)
            self._server.socket = ssl_ctx.wrap_socket(
                self._server.socket, server_side=True)

        self._running = True
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="http-server")
        self._thread.start()

        scheme = "https" if self.use_ssl else "http"
        url = "%s://%s:%s" % (scheme, self.host, self.port)
        log.info("HTTP server ready — %s (%d routes)",
                 url, self.route_registry.route_count)

    def stop(self):
        if not self._running:
            return
        self._running = False
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            log.info("HTTP server stopped")

    def _run(self):
        try:
            self._server.serve_forever()
        except Exception as e:
            if self._running:
                log.error("HTTP server error: %s", e)
        finally:
            self._running = False

    def is_running(self):
        return self._running

    def get_status(self):
        scheme = "https" if self.use_ssl else "http"
        return {
            "running": self._running,
            "host": self.host,
            "port": self.port,
            "ssl": self.use_ssl,
            "url": "%s://%s:%s" % (scheme, self.host, self.port),
            "routes": self.route_registry.route_count,
            "thread_alive": (self._thread.is_alive()
                             if self._thread else False),
        }
