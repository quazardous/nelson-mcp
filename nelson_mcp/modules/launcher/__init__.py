# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Launcher module — launches an external AI CLI tool connected to Nelson MCP.

The parent module owns the subprocess lifecycle and terminal detection;
each child provider supplies its binary, auto-config, and install scripts
via the CliProvider protocol.
"""

import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading

from nelson_mcp.framework.module_base import ModuleBase

log = logging.getLogger("nelson.launcher")

# Windows: open subprocess in a new console window (not hidden)
_CREATION_FLAGS = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if sys.platform == "win32" else 0

def check_cli_installed(services):
    """Check if the selected CLI binary is available in PATH."""
    if not services or not hasattr(services, "launcher_manager"):
        return {"status": "unknown", "message": "Services not ready"}

    cfg = services.config.proxy_for("launcher")
    provider_name = cfg.get("provider")
    if not provider_name:
        return {"status": "unknown", "message": "No provider selected"}

    provider = services.launcher_manager.get_provider(provider_name)
    if provider is None:
        return {"status": "ko", "message": "Provider '%s' not found" % provider_name}

    if shutil.which(provider.binary_name):
        return {"status": "ok", "message": "'%s' found in PATH" % provider.binary_name}
    else:
        return {"status": "ko",
                "message": "'%s' not found — click Install" % provider.binary_name}



def get_provider_options(services):
    """Return available CLI providers as option dicts.

    Called dynamically by the options handler to populate the provider
    select widget. Discovers registered providers from the launcher_manager.
    """
    try:
        if services and hasattr(services, "launcher_manager"):
            mgr = services.launcher_manager
            return [
                {"value": name, "label": prov.label if hasattr(prov, "label") else name.title()}
                for name, prov in sorted(mgr.providers.items())
            ]
    except Exception:
        log.debug("get_provider_options: services not ready yet")
    return []


# Terminal helpers — delegated to shared framework module
from nelson_mcp.framework.terminal import find_terminal as _find_terminal  # noqa: E402
from nelson_mcp.framework.terminal import build_terminal_cmd as _build_terminal_cmd  # noqa: E402


class LauncherManager:
    """Registry for CLI providers."""

    def __init__(self):
        self.providers = {}

    def register_provider(self, name, provider):
        self.providers[name] = provider
        log.info("CLI provider registered: %s", name)

    def get_provider(self, name):
        return self.providers.get(name)


class LauncherModule(ModuleBase):

    def initialize(self, services):
        self._services = services
        self._process = None
        self._lock = threading.Lock()
        self._manager = LauncherManager()
        services.register_instance("launcher_manager", self._manager)

    def shutdown(self):
        self._stop_process()

    # ── Action dispatch ──────────────────────────────────────────────

    def on_action(self, action):
        if action == "launch_cli":
            self._action_launch()
        else:
            super().on_action(action)

    def get_menu_text(self, action):
        if action == "launch_cli":
            provider = self._get_provider_silent()
            label = provider.label if provider else "AI CLI"
            if self._is_running():
                return "%s Running" % label
            return "Launch %s" % label
        return None

    def get_menu_icon(self, action):
        if action == "launch_cli":
            return "running" if self._is_running() else "cli"
        return None

    # ── Process state ────────────────────────────────────────────────

    def _is_running(self):
        return self._process is not None and self._process.poll() is None

    def _stop_process(self):
        proc = self._process
        if proc is None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        except Exception:
            log.exception("Error stopping CLI process")
        finally:
            self._process = None

    # ── Helpers ──────────────────────────────────────────────────────

    def _get_provider_silent(self):
        """Return the selected provider or None (no UI)."""
        cfg = self._services.config.proxy_for(self.name)
        provider_name = cfg.get("provider")
        if not provider_name:
            return None
        return self._manager.get_provider(provider_name)

    def _get_provider(self):
        """Return the selected provider or None + show error."""
        from nelson_mcp.framework.dialogs import msgbox
        from nelson_mcp.framework.uno_context import get_ctx

        provider = self._get_provider_silent()
        if provider is not None:
            return provider

        cfg = self._services.config.proxy_for(self.name)
        provider_name = cfg.get("provider")
        if not provider_name:
            msgbox(get_ctx(), "Nelson",
                   "No AI CLI provider selected.\n"
                   "Go to Options → Nelson → Launcher to pick one.")
        else:
            msgbox(get_ctx(), "Nelson",
                   "CLI provider '%s' not found." % provider_name)
        return None

    def _get_mcp_url(self):
        """Build the MCP base URL from HTTP config."""
        http_cfg = self._services.config.proxy_for("http")
        port = http_cfg.get("port") or 8766
        host = http_cfg.get("host") or "localhost"
        scheme = "https" if http_cfg.get("use_ssl") else "http"
        return "%s://%s:%s" % (scheme, host, port), host, port

    # ── Launch logic ─────────────────────────────────────────────────

    def _action_launch(self):
        from nelson_mcp.framework.dialogs import msgbox
        from nelson_mcp.framework.uno_context import get_ctx

        ctx = get_ctx()

        if self._is_running():
            msgbox(ctx, "Nelson", "AI CLI is already running.")
            return

        provider = self._get_provider()
        if provider is None:
            return

        cfg = self._services.config.proxy_for(self.name)
        provider_cfg = self._services.config.proxy_for(
            "launcher.%s" % provider.name)
        args_str = provider_cfg.get("args") or ""
        auto_config = cfg.get("auto_config", True)
        terminal = cfg.get("terminal") or ""
        mcp_url, host, port = self._get_mcp_url()

        # Resolve working directory
        cwd = provider_cfg.get("cwd") or provider.default_cwd
        os.makedirs(cwd, exist_ok=True)

        # Check command exists
        if not shutil.which(provider.binary_name):
            msgbox(ctx, "Nelson",
                   "Command '%s' not found.\n"
                   "Make sure it is installed and in your PATH.\n\n"
                   "Use 'Install AI CLI' from the menu to get install instructions."
                   % provider.binary_name)
            return

        # Build CLI command
        cli_cmd = [provider.binary_name]

        # Provider-specific args
        cli_cmd.extend(provider.get_args(mcp_url, provider_cfg))

        # User override args with placeholder substitution
        if args_str:
            expanded = args_str.format(
                mcp_url=mcp_url,
                port=port,
                host=host,
            )
            cli_cmd.extend(shlex.split(expanded))

        # Build environment
        env = os.environ.copy()

        # Auto-config: write MCP config into cwd
        if auto_config:
            # When the server requires a token, the config written for the
            # client has to carry it, or the CLI starts and every call is 401.
            token = (self._services.config.proxy_for("http")
                     .get("auth_token") or "").strip()
            headers = {"Authorization": "Bearer %s" % token} if token else None
            try:
                provider.setup_env(mcp_url, env, cwd, provider_cfg,
                                   headers=headers)
            except Exception:
                log.exception("Auto-config failed for %s", provider.name)

        # Wrap CLI command so the terminal stays open on exit/crash
        if sys.platform == "win32":
            # On Windows, CREATE_NEW_CONSOLE opens a new window — no terminal wrapper
            # Quote args containing spaces for PowerShell
            ps_parts = []
            for c in cli_cmd:
                if " " in c or "'" in c:
                    ps_parts.append("'%s'" % c.replace("'", "''"))
                else:
                    ps_parts.append(c)
            inner = "& " + " ".join(ps_parts)
            full_cmd = [
                "powershell", "-Command",
                "%s; Write-Host; Write-Host 'CLI exited. Press Enter to close.';"
                " Read-Host" % inner,
            ]
        else:
            # Detect terminal (Linux/macOS only)
            try:
                term = _find_terminal(terminal)
            except Exception:
                log.exception("Terminal detection failed")
                msgbox(ctx, "Nelson", "Could not find a terminal emulator.")
                return

            if not shutil.which(term) and not (sys.platform == "darwin" and term == "open"):
                msgbox(ctx, "Nelson",
                       "Terminal '%s' not found.\n"
                       "Install it or set a different one in Options." % term)
                return

            shell_str = " ".join(shlex.quote(c) for c in cli_cmd)
            cli_cmd = [
                "bash", "-c",
                "%s; echo; echo 'CLI exited. Press Enter to close.'; read" % shell_str,
            ]
            full_cmd = _build_terminal_cmd(term, cli_cmd)

        # Launch
        try:
            log.info("Launching CLI: %s", " ".join(str(c) for c in full_cmd))
            log.info("Working directory: %s", cwd)
            self._process = subprocess.Popen(
                full_cmd,
                env=env,
                cwd=cwd,
                start_new_session=True,
                creationflags=_CREATION_FLAGS,
            )

            # Monitor in background thread to update menu when process exits
            t = threading.Thread(
                target=self._wait_for_exit,
                daemon=True,
                name="launcher-monitor",
            )
            t.start()

        except FileNotFoundError:
            msgbox(ctx, "Nelson",
                   "Failed to launch: terminal '%s' not found." % term)
        except Exception:
            log.exception("Failed to launch CLI")
            msgbox(ctx, "Nelson",
                   "Failed to launch AI CLI.\nCheck ~/nelson.log for details.")

    def _wait_for_exit(self):
        """Wait for CLI process to exit, then trigger menu update."""
        proc = self._process
        if proc is None:
            return
        try:
            proc.wait()
        except Exception:
            pass
        finally:
            self._process = None
            if hasattr(self._services, "events"):
                self._services.events.emit("menu:update")
