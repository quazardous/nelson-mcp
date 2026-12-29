# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""MCP JSON-RPC protocol handler.

Pure protocol logic — no HTTP server, no request handler class.
Route handlers are registered with the HTTP route registry by MCPModule.
"""

import json
import logging
import queue
import threading
import time
import uuid

from nelson_mcp.framework.main_thread import execute_on_main_thread

log = logging.getLogger("nelson.mcp.protocol")

# MCP protocol version we advertise
MCP_PROTOCOL_VERSION = "2025-11-25"

# Backpressure — one tool execution at a time
_tool_semaphore = threading.Semaphore(1)
_WAIT_TIMEOUT = 5.0
_PROCESS_TIMEOUT = 60.0


class BusyError(Exception):
    """The VCL main thread is already processing another tool call."""


# JSON-RPC helpers
def _jsonrpc_ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


# Standard JSON-RPC error codes
_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603
_SERVER_BUSY = -32000
_EXECUTION_TIMEOUT = -32001

# Session management — pre-initialized so every response includes it
_mcp_session_id = str(uuid.uuid4())


def _count_open_documents(doc_svc):
    """Count open office documents without touching them.

    Enumerates components only: no cache entry, no listener, no id.
    """
    try:
        desktop = doc_svc._get_desktop()
        components = desktop.getComponents().createEnumeration()
    except Exception:
        return 0
    count = 0
    while components.hasMoreElements():
        try:
            comp = components.nextElement()
            if comp.supportsService("com.sun.star.document.OfficeDocument"):
                count += 1
        except Exception:
            continue
    return count


def _tool_error(code, message, hint=None, retryable=False):
    """Build a structured tool error response."""
    err = {
        "status": "error",
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if hint:
        err["hint"] = hint
    return err


# ── SSE client registry — server→client notifications ────────────────────
# Each live GET-SSE connection registers a queue.Queue here; broadcasts are
# enqueued and drained by the connection thread. Shared across all protocol
# handlers (main + custom endpoints) so one broadcast reaches every stream.
_sse_lock = threading.Lock()
_sse_clients = []  # list[queue.Queue]


def _sse_register():
    q = queue.Queue()
    with _sse_lock:
        _sse_clients.append(q)
    return q


def _sse_unregister(q):
    with _sse_lock:
        try:
            _sse_clients.remove(q)
        except ValueError:
            pass


def _sse_has_clients():
    with _sse_lock:
        return bool(_sse_clients)


def broadcast_notification(method, params=None):
    """Enqueue a JSON-RPC notification frame to every live SSE client."""
    frame = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        frame["params"] = params
    data = ("data: %s\n\n" % json.dumps(
        frame, ensure_ascii=False, default=str)).encode("utf-8")
    with _sse_lock:
        clients = list(_sse_clients)
    for q in clients:
        try:
            q.put_nowait(data)
        except Exception:
            pass
    return len(clients)


class MCPProtocolHandler:
    """MCP JSON-RPC protocol — route handlers for the HTTP server."""

    def __init__(self, services, tool_filter=None, open_documents=False):
        self.services = services
        # True: list the tools of every open document's type, not only the
        # active one's, so a client sees Writer and Calc tools while both
        # are open. Calls still target the active document unless
        # _document names another.
        self.open_documents = bool(open_documents)
        self.tool_registry = services.tools
        # set of tool names, or None for all. Names are normalised through
        # the alias map so a custom endpoint configured with a tool's
        # former name keeps working after a rename.
        self.tool_filter = self._normalise_filter(tool_filter)
        self.event_bus = getattr(services, "events", None)
        self.version = "unknown"
        try:
            from nelson_mcp.version import EXTENSION_VERSION
            self.version = EXTENSION_VERSION
        except ImportError:
            pass

    def _normalise_filter(self, tool_filter):
        """Map any deprecated tool names in a custom endpoint to current ones.

        A line holding a wildcard (``table_*``) names a tool family and is
        kept as a pattern: the whole family can be switched on or off with
        one line, and tools later added to it follow.
        """
        if not tool_filter:
            return tool_filter
        resolve = getattr(self.tool_registry, "resolve_alias", None)
        out = set()
        for name in tool_filter:
            if any(c in name for c in "*?["):
                out.add(name)
                continue
            current = resolve(name) if resolve else None
            if current:
                log.info("Custom endpoint lists deprecated tool '%s' → '%s'",
                         name, current)
            out.add(current or name)
        return out

    def _allows(self, name):
        """True when this endpoint exposes the tool *name*."""
        if not self.tool_filter:
            return True
        if name in self.tool_filter:
            return True
        import fnmatch
        return any(fnmatch.fnmatchcase(name, pattern)
                   for pattern in self.tool_filter
                   if any(c in pattern for c in "*?["))

    # ── Raw handlers (receive GenericRequestHandler) ─────────────────

    def handle_mcp_post(self, handler):
        """POST /mcp — MCP streamable-http (JSON-RPC 2.0)."""
        body = self._read_body(handler)
        if body is None:
            return
        self._handle_mcp(body, handler)

    def handle_mcp_sse(self, handler):
        """GET /mcp — SSE notification stream (keepalive)."""
        accept = handler.headers.get("Accept", "")
        if "text/event-stream" not in accept:
            self._send_json(handler, 406, {
                "error": "Not Acceptable: must Accept text/event-stream"})
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        self._send_cors_headers(handler)
        handler.end_headers()
        q = _sse_register()
        try:
            while True:
                try:
                    data = q.get(timeout=15)
                except queue.Empty:
                    data = b": keepalive\n\n"
                handler.wfile.write(data)
                handler.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            _sse_unregister(q)

    def handle_mcp_delete(self, handler):
        """DELETE /mcp — refused: sessions cannot be terminated by a client.

        Nelson has a single session id for the whole process, shared by every
        client and every endpoint. Ending it on one client's DELETE would cut
        all the others off, so the Streamable HTTP spec's own answer for a
        server that does not let clients terminate sessions applies: 405.
        Answering 200 while terminating nothing told the client a lie.
        """
        handler.send_response(405)
        handler.send_header("Allow", "GET, POST, OPTIONS")
        handler.send_header("Content-Length", "0")
        self._send_cors_headers(handler)
        handler.end_headers()

    def handle_sse_stream(self, handler):
        """GET /sse — legacy SSE transport (keepalive only)."""
        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "keep-alive")
            handler.send_header("X-Accel-Buffering", "no")
            self._send_cors_headers(handler)
            handler.end_headers()
            log.info("[SSE] GET stream opened")
            q = _sse_register()
            try:
                while True:
                    try:
                        data = q.get(timeout=15)
                    except queue.Empty:
                        data = b": keepalive\n\n"
                    handler.wfile.write(data)
                    handler.wfile.flush()
            finally:
                _sse_unregister(q)
        except (BrokenPipeError, ConnectionResetError, OSError):
            log.info("[SSE] GET stream disconnected")

    def handle_sse_post(self, handler):
        """POST /sse or /messages — streamable HTTP (same as /mcp)."""
        body = self._read_body(handler)
        if body is None:
            return
        msg = body
        method = msg.get("method", "?") if isinstance(msg, dict) else "batch"
        req_id = msg.get("id") if isinstance(msg, dict) else None
        log.info("[SSE] POST <<< %s (id=%s)", method, req_id)

        result = self._process_jsonrpc(msg)
        if result is None:
            handler.send_response(202)
            self._send_cors_headers(handler)
            handler.end_headers()
            return

        status, response = result
        handler.send_response(status)
        self._send_cors_headers(handler)
        handler.send_header("Content-Type", "application/json")
        handler.end_headers()
        out = json.dumps(response, ensure_ascii=False, default=str)
        log.info("[SSE] POST >>> %s (id=%s) -> %d", method, req_id, status)
        handler.wfile.write(out.encode("utf-8"))

    # ── MCP protocol handler ─────────────────────────────────────────

    def _handle_mcp(self, msg, handler):
        """Route MCP JSON-RPC request(s) — single or batch."""
        global _mcp_session_id

        method = msg.get("method", "?") if isinstance(msg, dict) else "batch"
        req_id = msg.get("id") if isinstance(msg, dict) else None
        log.info("[MCP] <<< %s (id=%s)", method, req_id)

        is_initialize = (isinstance(msg, dict)
                         and msg.get("method") == "initialize")

        # Validate incoming session ID. A session from before a restart gets
        # 404, not 409: the Streamable HTTP spec (Session Management, 3-4)
        # makes 404 the signal a client MUST answer by re-initializing. With
        # 409 no client recovered by itself after LibreOffice restarted.
        client_session = handler.headers.get("Mcp-Session-Id")
        if (client_session
                and client_session != _mcp_session_id
                and not is_initialize):
            log.warning("[MCP] Stale session ID: client=%s server=%s",
                        client_session, _mcp_session_id)
            self._send_json(handler, 404, {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32000,
                    "message": (
                        "Session expired (server restarted). "
                        "Please re-initialize the MCP connection."
                    ),
                },
            })
            return

        # Batch request
        if isinstance(msg, list):
            responses = []
            for item in msg:
                result = self._process_jsonrpc(item)
                if result is not None:
                    _status, response = result
                    responses.append(response)
            if responses:
                handler.send_response(200)
                self._send_cors_headers(handler)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Mcp-Session-Id", _mcp_session_id)
                handler.end_headers()
                handler.wfile.write(json.dumps(
                    responses, ensure_ascii=False, default=str
                ).encode("utf-8"))
            else:
                handler.send_response(202)
                self._send_cors_headers(handler)
                handler.send_header("Mcp-Session-Id", _mcp_session_id)
                handler.end_headers()
            return

        # Single request
        result = self._process_jsonrpc(msg)
        if result is None:
            handler.send_response(202)
            self._send_cors_headers(handler)
            if _mcp_session_id:
                handler.send_header("Mcp-Session-Id", _mcp_session_id)
            handler.end_headers()
            return
        status, response = result

        # Session ID is stable for the server's lifetime — generated at
        # module import time.  A redeploy restarts the process and gets
        # a new ID automatically.

        handler.send_response(status)
        self._send_cors_headers(handler)
        handler.send_header("Content-Type", "application/json")
        if _mcp_session_id:
            handler.send_header("Mcp-Session-Id", _mcp_session_id)
        handler.end_headers()
        out = json.dumps(response, ensure_ascii=False, default=str)
        log.info("[MCP] >>> %s (id=%s) -> %d", method, req_id, status)
        handler.wfile.write(out.encode("utf-8"))

    # ── MCP method handlers ──────────────────────────────────────────

    def _tool_list_note(self):
        if self.open_documents:
            return ("THE TOOL LIST COVERS every type of document open in "
                    "LibreOffice, not only the one in front. A tool works on "
                    "the active document unless you pass _document (from "
                    "doc_list_open) to name another; a tool for another "
                    "type answers incompatible_doc_type.\n"
                    "\n")
        return ("THE TOOL LIST DEPENDS on the type of the active document, "
                "so a tool you need may be absent simply because the wrong "
                "document is in front. Switching documents changes the list "
                "and you are notified when it does.\n"
                "\n")

    def _mcp_initialize(self, params):
        client_version = params.get("protocolVersion", MCP_PROTOCOL_VERSION)
        return {
            "protocolVersion": client_version,
            "capabilities": {
                "tools": {"listChanged": True},
                "resources": {"listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {
                "name": "Nelson MCP",
                "version": self.version,
            },
            "instructions": (
                "Nelson edits documents that are open in LibreOffice right "
                "now. You are working on the user's live document, not a "
                "copy: edits appear on their screen immediately and there is "
                "no separate commit step.\n"
                "\n"
                "START HERE. Call doc_list_open first to see what is already "
                "open. If the user names a document, it is probably one of "
                "those, or in doc_recent — open it with doc_open. Only call "
                "doc_create when they explicitly want a NEW empty document; "
                "it does not open theirs.\n"
                "\n"
                "IN A WRITER DOCUMENT, call nav_outline before editing. It "
                "returns the heading tree with stable bookmarks, and "
                "'bookmark:NAME' keeps pointing at the right place after "
                "edits shift paragraph numbers. Prefer it to counting "
                "paragraphs.\n"
                "\n"
                + self._tool_list_note() +
                "BEFORE A LARGE OR DESTRUCTIVE EDIT, prefer doc_save_as to "
                "work on a copy. Undo exists (doc_undo) but does not survive "
                "closing the document."
            ),
        }

    def _mcp_ping(self, params):
        return {}

    def _mcp_tools_list(self, params):
        doc_type = self._detect_active_doc_type()
        if self.open_documents:
            watcher = self.services.get("active_document")
            types = set(watcher.snapshot().get("open_doc_types") or ()) \
                if watcher is not None else set()
            if doc_type:
                types.add(doc_type)
            schemas = self.tool_registry.get_mcp_schemas_for_types(types)
        else:
            schemas = self.tool_registry.get_mcp_schemas(doc_type)
        if self.tool_filter:
            schemas = [s for s in schemas if self._allows(s["name"])]
        return {"tools": schemas}

    def _mcp_resources_list(self, params):
        return {"resources": []}

    def _mcp_prompts_list(self, params):
        return {"prompts": []}

    def _mcp_tools_call(self, params):
        tool_name = params.get("name")
        arguments = params.get("arguments", {})
        if not tool_name:
            raise ValueError("Missing 'name' in tools/call params")
        # A caller may still use a tool's former name; compare against the
        # current one so aliases work on filtered endpoints too.
        resolve = getattr(self.tool_registry, "resolve_alias", None)
        canonical = (resolve(tool_name) if resolve else None) or tool_name
        if not self._allows(canonical):
            raise ValueError(
                "Tool '%s' not available on this endpoint" % tool_name)

        if self.event_bus:
            self.event_bus.emit("mcp:request", tool=tool_name, args=arguments)

        result = self._execute_with_backpressure(tool_name, arguments)

        if self.event_bus:
            snippet = str(result)[:100] if result else ""
            self.event_bus.emit("mcp:result", tool=tool_name,
                                result_snippet=snippet)

        is_error = (isinstance(result, dict)
                    and result.get("status") == "error")
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(result, ensure_ascii=False,
                                       default=str),
                }
            ],
            "isError": is_error,
        }

    # ── JSON-RPC processing ──────────────────────────────────────────

    def _process_jsonrpc(self, msg):
        """Process a JSON-RPC message.

        Returns (http_status, response_dict) or None for notifications.
        """
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return (400, _jsonrpc_error(
                None, _INVALID_REQUEST, "Invalid JSON-RPC 2.0 request"))

        method = msg.get("method", "")
        params = msg.get("params", {})
        req_id = msg.get("id")

        if req_id is None:
            return None

        handler = {
            "initialize":      self._mcp_initialize,
            "ping":            self._mcp_ping,
            "tools/list":      self._mcp_tools_list,
            "tools/call":      self._mcp_tools_call,
            "resources/list":  self._mcp_resources_list,
            "prompts/list":    self._mcp_prompts_list,
        }.get(method)

        if handler is None:
            return (400, _jsonrpc_error(
                req_id, _METHOD_NOT_FOUND,
                "Unknown method: %s" % method))

        try:
            result = handler(params)
            return (200, _jsonrpc_ok(req_id, result))
        except BusyError as e:
            log.warning("MCP %s: busy (%s)", method, e)
            return (429, _jsonrpc_error(
                req_id, _SERVER_BUSY, str(e),
                {"code": "server_busy", "retryable": True,
                 "hint": "LibreOffice main thread is processing another "
                         "request. Retry after a short delay."}))
        except TimeoutError as e:
            log.error("MCP %s: timeout (%s)", method, e)
            return (504, _jsonrpc_error(
                req_id, _EXECUTION_TIMEOUT, str(e),
                {"code": "execution_timeout", "retryable": True,
                 "hint": "The tool took too long. LibreOffice may be "
                         "blocked by a dialog or heavy operation."}))
        except Exception as e:
            log.error("MCP %s error: %s", method, e, exc_info=True)
            return (500, _jsonrpc_error(
                req_id, _INTERNAL_ERROR, str(e),
                {"code": "internal_error", "retryable": False}))

    # ── Backpressure execution ───────────────────────────────────────

    def _execute_with_backpressure(self, tool_name, arguments):
        """Execute a tool on the VCL main thread with backpressure."""
        acquired = _tool_semaphore.acquire(timeout=_WAIT_TIMEOUT)
        if not acquired:
            raise BusyError(
                "LibreOffice is busy processing another tool call. "
                "Please wait a moment and retry.")
        try:
            return execute_on_main_thread(
                self._execute_tool_on_main, tool_name, arguments,
                timeout=_PROCESS_TIMEOUT)
        finally:
            _tool_semaphore.release()

    def _execute_tool_on_main(self, tool_name, arguments):
        """Execute a tool via the ToolRegistry. Runs on main thread."""
        from nelson_mcp.framework.tool_context import ToolContext

        registry = self.tool_registry
        svc_registry = self.services
        doc_svc = svc_registry.document

        # Extract _document meta-parameter (not passed to tool)
        doc_uri = arguments.pop("_document", None)

        # Resolve target document
        doc = None
        doc_type = None
        try:
            if doc_uri:
                doc = self._resolve_document_uri(doc_svc, doc_uri)
                if doc is None:
                    return _tool_error(
                        "document_not_found",
                        "Document not found: %s" % doc_uri,
                        hint="Use doc_list_open to see available docs.",
                        retryable=False,
                    )
            else:
                doc = doc_svc.get_active_document()
            if doc:
                doc_type = doc_svc.detect_doc_type(doc)
        except Exception:
            pass

        # Check if tool requires an open document (resolve aliases, else a
        # tool called by a former name looks unknown and is wrongly treated
        # as requiring a document).
        tool = registry.get(tool_name)
        if doc is None and (tool is None or tool.requires_doc):
            open_docs = _count_open_documents(doc_svc)
            if open_docs:
                # Documents exist but none is active: typically the moment
                # right after one was opened, while the window system has
                # not made it current yet (#34). Waiting fixes it, and naming
                # the document fixes it for good.
                return _tool_error(
                    "no_active_document",
                    "%d document(s) open, but none is active right now."
                    % open_docs,
                    hint=("Retry, or pass _document (see doc_list_open) to "
                          "address a document explicitly."),
                    retryable=True,
                )
            return _tool_error(
                "no_document",
                "No document open in LibreOffice.",
                hint="Use doc_create or doc_open first.",
                retryable=False,
            )

        # Get UNO context
        ctx = None
        try:
            import uno
            ctx = uno.getComponentContext()
        except Exception:
            pass

        context = ToolContext(
            doc=doc,
            ctx=ctx,
            doc_type=doc_type,
            services=svc_registry,
            caller="mcp",
        )

        # _resolved names the document the tool worked on. Tools that need no
        # document (doc_open, doc_create, doc_list_open) did not work on the
        # one that happened to be active, and reporting it next to the new
        # document's doc_id reads as a contradiction (#2626). Read before the
        # call: doc_close leaves nothing to read afterwards.
        resolved = None
        if doc is not None and (tool is None or tool.requires_doc):
            resolved = self._document_identity(doc, doc_svc, doc_type)

        t0 = time.perf_counter()
        result = registry.execute(tool_name, context, **arguments)
        elapsed = time.perf_counter() - t0
        self._refresh_active_document()

        if isinstance(result, dict):
            result["_elapsed_ms"] = round(elapsed * 1000, 1)
            if doc_uri:
                result["_document"] = doc_uri
            result["_session"] = _mcp_session_id
            if resolved is not None:
                result["_resolved"] = resolved
                self._enrich_result(result, doc, doc_svc, doc_type)

        return result

    def _refresh_active_document(self):
        """Bring /health's snapshot up to date after a tool call.

        A document loaded over MCP raises its events on a UNO bridge
        thread; the watcher only posts a refresh then, which may run before
        the document is current, so /health kept the previous one until
        something else refreshed it (GitHub #41). Tool calls run on the
        main thread, so refreshing here adds no UNO call off it.
        """
        watcher = self.services.get("active_document")
        if watcher is None:
            return
        try:
            watcher.refresh()
        except Exception:
            log.debug("active document refresh after a tool call failed",
                      exc_info=True)

    @staticmethod
    def _document_identity(doc, doc_svc, doc_type):
        """doc_id, type and title of *doc*, or None if it cannot be read."""
        try:
            doc_id = doc_svc.get_doc_id(doc)
        except Exception:
            return None
        title = ""
        try:
            title = (doc.getDocumentProperties().Title
                     or doc.getCurrentController().getFrame().getTitle())
        except Exception:
            pass
        return {"doc_id": doc_id, "doc_type": doc_type,
                "title": title or None}

    def _enrich_result(self, result, doc, doc_svc, doc_type):
        """Add lightweight view meta (sheet, page) to a result. No scanning."""
        if doc is None:
            return

        try:
            controller = doc.getCurrentController()
        except Exception:
            return

        # --- Writer meta ---
        # idxV2: _page disabled — vc.getPage() may trigger layout recalc
        # which repositions the viewport. Will be re-enabled with proper
        # cursor tracking.
        # if doc_type == "writer":
        #     try:
        #         vc = controller.getViewCursor()
        #         result["_page"] = vc.getPage()
        #     except Exception:
        #         pass

        # --- Calc meta ---
        if doc_type == "calc":
            try:
                sheet = controller.getActiveSheet()
                result["_sheet"] = sheet.getName()
            except Exception:
                pass

        # --- Draw/Impress meta ---
        elif doc_type in ("draw", "impress"):
            try:
                page = controller.getCurrentPage()
                # Find page index
                pages = doc.getDrawPages()
                for i in range(pages.getCount()):
                    if pages.getByIndex(i) == page:
                        result["_page_index"] = i
                        break
            except Exception:
                pass

    def _resolve_document_uri(self, doc_svc, uri):
        """Resolve a document URI to a UNO model.

        Supported formats:
            id:<doc_id>              — by the doc_id Nelson handed out
            path:<file_path>         — by file system path
            file:<file_url>          — by file:// URL
            title:<frame_title>      — by frame title (partial match)
            <32-hex-chars>           — bare doc_id shorthand

        Returns the UNO model, or None if not found.
        Also activates the matching frame so subsequent calls target it.
        """
        import re

        scheme, _, value = uri.partition(":")

        # Bare 32-char hex → treat as id
        if not value and re.fullmatch(r"[0-9a-f]{32}", scheme):
            value = scheme
            scheme = "id"

        desktop = doc_svc._get_desktop()
        if desktop is None:
            return None

        frames = desktop.getFrames()
        for i in range(frames.getCount()):
            try:
                frame = frames.getByIndex(i)
                controller = frame.getController()
                if controller is None:
                    continue
                model = controller.getModel()
                if model is None or not hasattr(model, "supportsService"):
                    continue

                match = False
                if scheme == "id":
                    match = (doc_svc.find_doc_id(model) == value)
                elif scheme == "path":
                    try:
                        import uno as _uno
                        model_path = _uno.fileUrlToSystemPath(model.getURL())
                        match = (model_path == value)
                    except Exception:
                        pass
                elif scheme == "file":
                    match = (model.getURL() == value)
                elif scheme == "title":
                    match = (value.lower() in frame.getTitle().lower())

                if match:
                    frame.activate()
                    log.debug("_resolve_document_uri: activated %s → %s",
                              uri, frame.getTitle())
                    return model
            except Exception:
                continue

        return None

    # ── Health endpoint ────────────────────────────────────────────────

    def handle_health(self, handler):
        """GET /health — readiness probe.

        Answers from the active-document snapshot the main thread keeps: no
        UNO call on the HTTP thread, which during startup is the Nelson side
        of the GitHub #35/#37 deadlock (#2625).
        """
        watcher = self.services.get("active_document")
        state = watcher.snapshot() if watcher is not None else {}
        data = {
            "status": "ok",
            "version": self.version,
            "session_id": _mcp_session_id,
            "tools": len(self.tool_registry),
            "document": {
                "available": state.get("available"),
                "doc_type": state.get("doc_type"),
                "doc_id": state.get("doc_id"),
            },
            "default_save_dir": state.get("default_save_dir"),
        }
        if not state.get("known"):
            data["document"]["pending"] = True
        self._send_json(handler, 200, data)

    def handle_tool_reference(self, handler):
        """GET /api/tools — HTML tool reference page."""
        from nelson_mcp.framework.http_server import send_cors_headers
        # Every document type: without one, only the tools that need no
        # document were listed, about 26 of them (GitHub #62).
        schemas = self.tool_registry.get_mcp_schemas_for_types(
            ("writer", "calc", "impress", "draw"))

        html = ['<!DOCTYPE html><html><head>',
                '<meta charset="utf-8">',
                '<title>Nelson MCP — Tool Reference</title>',
                '<style>',
                'body{font-family:system-ui;margin:2em;max-width:900px}',
                'h1{color:#333}h2{color:#555;border-bottom:1px solid #ddd;padding-bottom:4px}',
                '.tool{margin:1em 0;padding:1em;background:#f8f8f8;border-radius:6px}',
                '.tool h3{margin:0 0 .3em;font-size:1.1em}',
                '.desc{color:#666;margin:.3em 0}',
                '.params{margin:.5em 0 0;font-size:.9em}',
                '.param{margin:.2em 0 .2em 1em}',
                '.pname{font-weight:bold;color:#333}',
                '.ptype{color:#888;font-size:.85em}',
                '.required{color:#c44}',
                'code{background:#eee;padding:1px 4px;border-radius:3px;font-size:.9em}',
                '#search{width:100%;padding:8px;font-size:1em;margin:1em 0;border:1px solid #ccc;border-radius:4px}',
                '</style></head><body>',
                '<h1>Nelson MCP — Tool Reference</h1>',
                '<p>%d tools available. Version %s.</p>' % (
                    len(schemas), self.version),
                '<input id="search" type="text" placeholder="Filter tools..." oninput="filter()">']

        for s in sorted(schemas, key=lambda x: x["name"]):
            name = s["name"]
            desc = s.get("description", "")
            props = s.get("inputSchema", {}).get("properties", {})
            required = set(s.get("inputSchema", {}).get("required", []))

            html.append('<div class="tool" data-name="%s">' % name)
            html.append('<h3><code>%s</code></h3>' % name)
            if desc:
                html.append('<div class="desc">%s</div>' % desc)
            if props:
                html.append('<div class="params">')
                for pname, pschema in props.items():
                    if pname == "_document":
                        continue
                    ptype = pschema.get("type", "")
                    pdesc = pschema.get("description", "")
                    req = ' <span class="required">*</span>' if pname in required else ""
                    enum = pschema.get("enum")
                    enum_str = ""
                    if enum:
                        enum_str = " (%s)" % ", ".join(
                            '<code>%s</code>' % e for e in enum)
                    html.append(
                        '<div class="param">'
                        '<span class="pname">%s</span>%s '
                        '<span class="ptype">%s</span>%s'
                        '%s</div>' % (
                            pname, req, ptype, enum_str,
                            " — %s" % pdesc if pdesc else ""))
                html.append('</div>')
            html.append('</div>')

        html.append('<script>function filter(){var q=document.getElementById("search").value.toLowerCase();document.querySelectorAll(".tool").forEach(function(t){t.style.display=t.textContent.toLowerCase().includes(q)?"":"none"})}</script>')
        html.append('</body></html>')

        body = "\n".join(html).encode("utf-8")
        handler.send_response(200)
        send_cors_headers(handler)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.end_headers()
        handler.wfile.write(body)

    # ── Helpers ───────────────────────────────────────────────────────

    def _detect_active_doc_type(self):
        # Runs on the HTTP thread, where UNO must not be touched (#2625): the
        # document-event watcher re-reads the active document on the main
        # thread — events can lag behind a doc_create that just returned —
        # and its last state answers if the main thread is busy.
        watcher = self.services.get("active_document")
        if watcher is None:
            return None
        try:
            execute_on_main_thread(watcher.refresh, timeout=5.0)
        except Exception:
            log.debug("active document refresh for tools/list failed",
                      exc_info=True)
        return watcher.snapshot().get("doc_type")

    def _read_body(self, handler):
        from nelson_mcp.framework.http_server import read_json_body
        return read_json_body(handler)

    def _send_json(self, handler, status, data):
        from nelson_mcp.framework.http_server import send_json
        send_json(handler, status, data)

    def _send_cors_headers(self, handler):
        from nelson_mcp.framework.http_server import send_cors_headers
        send_cors_headers(handler)
