# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""HTTP server module — owns the HTTP server lifecycle."""

import logging
import threading

from nelson_mcp.framework.module_base import ModuleBase

log = logging.getLogger("nelson.http")


class HttpModule(ModuleBase):
    """Manages the shared HTTP server and route registry.

    Other modules (MCP, chatbot, debug) register routes via the
    ``http_routes`` service during their initialize() phase.
    This module starts the server in start_background() (phase 2b).
    """

    def initialize(self, services):
        from nelson_mcp.framework.http_routes import HttpRouteRegistry

        self._registry = HttpRouteRegistry()
        services.register_instance("http_routes", self._registry)
        self._server = None
        self._start_lock = threading.Lock()
        self._services = services

        # Built-in endpoints (always available)
        self._registry.add("GET", "/health", self._handle_health)
        self._registry.add("GET", "/", self._handle_info)

        # Config API (disabled by default)
        cfg = services.config.proxy_for(self.name)
        self._config_api_registered = False
        if cfg.get("enable_config_api"):
            self._register_config_routes()

        if hasattr(services, "events"):
            services.events.subscribe("config:changed", self._on_config_changed)

    def start_background(self, services):
        if services.config.proxy_for(self.name).get("enabled"):
            self._start_server(services)

    def _register_config_routes(self):
        self._registry.add("GET", "/api/config", self._handle_config_get)
        self._registry.add("POST", "/api/config", self._handle_config_set)
        self._config_api_registered = True
        log.info("Config API routes enabled")

    def _unregister_config_routes(self):
        self._registry.remove("GET", "/api/config")
        self._registry.remove("POST", "/api/config")
        self._config_api_registered = False
        log.info("Config API routes disabled")

    def _on_config_changed(self, **data):
        key = data.get("key", "")
        if not key.startswith("http."):
            return
        cfg = self._services.config.proxy_for(self.name)

        # Toggle server on/off
        enabled = cfg.get("enabled")
        if enabled and not self._server:
            self._start_server(self._services)
        elif not enabled and self._server:
            self._stop_server()

        # Browser origin list applies live — no restart needed
        if key == "http.allowed_origins":
            from nelson_mcp.framework.http_server import set_allowed_origins
            set_allowed_origins(cfg.get("allowed_origins") or "")

        # So does the access token. Clearing it is refused while the server
        # is bound off-loopback: that would reopen it to the network.
        if key == "http.auth_token":
            from nelson_mcp.framework.http_server import (
                is_loopback_host, set_auth_token)
            token = cfg.get("auth_token") or ""
            host = cfg.get("host") or "localhost"
            if not token.strip() and not is_loopback_host(host) and self._server:
                log.error("Access token cleared while listening on %s: "
                          "stopping the HTTP server rather than leaving it "
                          "open to the network", host)
                self._stop_server()
            else:
                set_auth_token(token)

        # Toggle config API routes
        if key == "http.enable_config_api":
            if cfg.get("enable_config_api") and not self._config_api_registered:
                self._register_config_routes()
            elif not cfg.get("enable_config_api") and self._config_api_registered:
                self._unregister_config_routes()

    def _start_server(self, services):
        # Serialised: a config override applied during bootstrap (e.g.
        # NELSON_SET_CONFIG http.port=...) fires config:changed before
        # start_background runs, so two starts can race. Without the lock
        # the second one binds while the first has not published its
        # server yet, and fails with EADDRINUSE.
        with self._start_lock:
            self._start_server_locked(services)

    def _start_server_locked(self, services):
        from nelson_mcp.framework.http_server import HttpServer

        if self._server is not None and self._server.is_running():
            log.debug("HTTP server already running — not starting a second one")
            return

        cfg = services.config.proxy_for(self.name)
        event_bus = getattr(services, "events", None)

        server = HttpServer(
            route_registry=self._registry,
            port=cfg.get("port") or 8766,
            host=cfg.get("host") or "localhost",
            use_ssl=cfg.get("use_ssl") or False,
            ssl_cert=cfg.get("ssl_cert") or "",
            ssl_key=cfg.get("ssl_key") or "",
            allowed_origins=cfg.get("allowed_origins") or "",
            auth_token=cfg.get("auth_token") or "",
        )
        from nelson_mcp.framework.http_server import ExposureRefused
        try:
            server.start()
        except ExposureRefused as e:
            # A deliberate refusal, not a crash: say why, without a traceback.
            log.error("HTTP server not started: %s", e)
            return
        except OSError as e:
            # Port taken (after the bind retries) — report it plainly and
            # keep self._server untouched rather than dropping a handle to
            # a listener that may still be running.
            log.error("HTTP server not started: %s", e)
            return
        except Exception:
            log.exception("Failed to start HTTP server")
            return

        self._server = server
        if event_bus:
            status = self._server.get_status()
            event_bus.emit("http:server_started",
                           port=status["port"], host=status["host"],
                           url=status["url"])
            event_bus.emit("menu:update")

    def _stop_server(self):
        if self._server:
            self._server.stop()
            self._server = None
            event_bus = getattr(self._services, "events", None)
            if event_bus:
                event_bus.emit("http:server_stopped", reason="shutdown")
                event_bus.emit("menu:update")

    def shutdown(self):
        self._stop_server()

    # ── Action dispatch ──────────────────────────────────────────────

    def on_action(self, action):
        if action == "toggle_server":
            self._action_toggle_server()
        elif action == "server_status":
            self._action_server_status()
        else:
            super().on_action(action)

    def get_menu_text(self, action):
        if action == "toggle_server":
            if self._server and self._server.is_running():
                return "Stop HTTP Server"
            return "Start HTTP Server"
        return None

    def get_menu_icon(self, action):
        running = self._server and self._server.is_running()
        if action == "toggle_server":
            # Show target state: "start" icon when stopped, "stop" icon when running
            return "stopped" if running else "running"
        if action == "server_status":
            return "running" if running else "stopped"
        return None

    def _action_toggle_server(self):
        from nelson_mcp.framework.dialogs import msgbox
        from nelson_mcp.framework.uno_context import get_ctx

        ctx = get_ctx()
        if self._server and self._server.is_running():
            log.info("Stopping HTTP server via toggle")
            self._stop_server()
            msgbox(ctx, "Nelson", "HTTP server stopped")
        else:
            log.info("Starting HTTP server via toggle")
            self._start_server(self._services)
            if self._server and self._server.is_running():
                status = self._server.get_status()
                msgbox(ctx, "Nelson",
                       "HTTP server started\n%s" % status.get("url", ""))
            else:
                msgbox(ctx, "Nelson",
                       "HTTP server failed to start\nCheck ~/nelson.log")

    def _action_server_status(self):
        from nelson_mcp.framework.dialogs import msgbox
        from nelson_mcp.framework.uno_context import get_ctx

        ctx = get_ctx()
        if not self._server:
            msgbox(ctx, "Nelson", "HTTP server is not running")
            return

        status = self._server.get_status()
        running = status.get("running", False)
        if not running:
            msgbox(ctx, "Nelson", "HTTP server not running")
            return

        url = status.get("url", "?")
        routes = status.get("routes", 0)
        msg = "HTTP server running\nRoutes: %d" % routes

        try:
            smgr = ctx.ServiceManager

            dlg_model = smgr.createInstanceWithContext(
                "com.sun.star.awt.UnoControlDialogModel", ctx)
            dlg_model.Title = "Server Status"
            dlg_model.Width = 230
            dlg_model.Height = 80

            lbl = dlg_model.createInstance(
                "com.sun.star.awt.UnoControlFixedTextModel")
            lbl.Name = "Msg"
            lbl.PositionX = 10
            lbl.PositionY = 6
            lbl.Width = 210
            lbl.Height = 24
            lbl.MultiLine = True
            lbl.Label = msg
            dlg_model.insertByName("Msg", lbl)

            # Read-only textfield for the URL — user can select + Ctrl+C
            url_field = dlg_model.createInstance(
                "com.sun.star.awt.UnoControlEditModel")
            url_field.Name = "UrlField"
            url_field.PositionX = 10
            url_field.PositionY = 34
            url_field.Width = 210
            url_field.Height = 14
            url_field.ReadOnly = True
            url_field.Text = url
            dlg_model.insertByName("UrlField", url_field)

            ok_btn = dlg_model.createInstance(
                "com.sun.star.awt.UnoControlButtonModel")
            ok_btn.Name = "OKBtn"
            ok_btn.PositionX = 170
            ok_btn.PositionY = 58
            ok_btn.Width = 50
            ok_btn.Height = 14
            ok_btn.Label = "OK"
            ok_btn.PushButtonType = 1
            dlg_model.insertByName("OKBtn", ok_btn)

            dlg = smgr.createInstanceWithContext(
                "com.sun.star.awt.UnoControlDialog", ctx)
            dlg.setModel(dlg_model)
            toolkit = smgr.createInstanceWithContext(
                "com.sun.star.awt.Toolkit", ctx)
            dlg.createPeer(toolkit, None)
            dlg.execute()
            dlg.dispose()
        except Exception:
            log.exception("Status dialog error")
            msgbox(ctx, "Nelson", "%s\nURL: %s" % (msg, url))

    # ---- Built-in route handlers ----

    def _handle_health(self, body, headers, query):
        from nelson_mcp.version import EXTENSION_VERSION
        return (200, {
            "status": "healthy",
            "server": "Nelson",
            "version": EXTENSION_VERSION,
        })

    def _handle_info(self, body, headers, query):
        from nelson_mcp.version import EXTENSION_VERSION
        routes = self._registry.list_routes()
        return (200, {
            "name": "Nelson",
            "version": EXTENSION_VERSION,
            "description": "Nelson HTTP server",
            "routes": ["%s %s" % (m, p) for m, p in sorted(routes)],
        })

    def _handle_config_get(self, body, headers, query):
        """GET /api/config — read config values; secrets read as "***".

        Query params:
          ?key=ai_ollama.instances   → single key
          ?module=writer             → all keys of a module
          ?prefix=ai_ollama          → all keys with prefix
          (none)                     → all config
        """
        from nelson_mcp.modules.http.config_api_policy import shown
        cfg = self._services.config

        def show(k, v):
            return shown(k, v, getattr(cfg, "_manifest", {}).get(k))

        key = (query.get("key") or [None])[0]
        if key:
            return (200, {"key": key, "value": show(key, cfg.get(key))})

        module = (query.get("module") or [None])[0]
        prefix = (query.get("prefix") or [None])[0]
        all_config = cfg.get_dict()
        if module:
            prefix = module if module.endswith(".") else module + "."
        if prefix:
            all_config = {k: v for k, v in all_config.items()
                          if k.startswith(prefix)}
        return (200, {"config": {k: show(k, v)
                                 for k, v in all_config.items()}})

    def _handle_config_set(self, body, headers, query):
        """POST /api/config — write config values.

        Body: {"key": "value", ...}
        """
        if not body or not isinstance(body, dict):
            return (400, {"error": "Body must be a JSON object of key-value pairs"})

        from nelson_mcp.modules.http.config_api_policy import refused_keys
        refused = refused_keys(body)
        if refused:
            # Refuse the whole batch: a partial write would leave the agent
            # guessing what applied.
            log.warning("Config API refused reserved settings: %s", refused)
            return (403, {
                "error": "reserved_setting",
                "message": ("These settings can only be changed in Tools > "
                            "Options > Nelson, not through the config API: "
                            "%s. Nothing was written." % ", ".join(refused)),
                "refused": refused,
            })

        cfg = self._services.config
        errors = []
        written = []
        for key, value in body.items():
            try:
                cfg.set(key, value)
                written.append(key)
            except Exception as e:
                errors.append({"key": key, "error": str(e)})

        result = {"written": written}
        if errors:
            result["errors"] = errors
            return (207, result)
        return (200, result)

