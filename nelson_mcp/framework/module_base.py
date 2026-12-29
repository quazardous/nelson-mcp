# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Base class for all modules."""

import logging
from abc import ABC
from typing import Any, Optional

log = logging.getLogger("nelson.module_base")


class ModuleBase(ABC):
    """Base class for all Nelson MCP modules.

    Modules declare their manifest in module.yaml (config, requires,
    provides_services). This class handles the runtime behavior:
    initialization, event wiring, and shutdown.

    The ``name`` attribute is set automatically from _manifest.py at load
    time — it does NOT need to be set in the subclass.
    """

    name: Optional[str] = None

    def initialize(self, services: Any) -> None:
        """Phase 1: Called in dependency order during bootstrap.

        Use this to register services, wire event subscriptions, and
        create internal objects. All core services are available.

        Args:
            services: ServiceRegistry with attribute access to all
                      registered services (services.config, services.events …).
        """

    def start(self, services: Any) -> None:
        """Phase 2a: Called on the VCL main thread after ALL modules
        have initialized.

        Safe for UNO operations: document listeners, UI setup, toolkit
        calls. Dispatched via execute_on_main_thread (blocking).
        Called in dependency order.

        Args:
            services: ServiceRegistry with attribute access to all
                      registered services.
        """

    def start_background(self, services: Any) -> None:
        """Phase 2b: Called on the Job thread after all start() complete.

        Launch background tasks: HTTP servers, LLM connections, polling.
        Called in dependency order.

        Args:
            services: ServiceRegistry with attribute access to all
                      registered services.
        """

    def shutdown(self) -> None:
        """Stop background tasks, close connections.

        Called in reverse dependency order on extension unload."""

    # ── Action dispatch ──────────────────────────────────────────────

    def on_action(self, action: str) -> None:
        """Handle an action dispatched from menu/shortcut. Override in subclass."""
        log.warning("Unhandled action '%s' on module '%s'", action, self.name)

    def get_menu_text(self, action: str) -> Optional[str]:
        """Return dynamic menu text for an action, or None for default.

        Override in subclass to provide state-dependent menu labels.
        Return None to keep the static title from module.yaml.
        """
        return None

    def get_menu_icon(self, action: str) -> Optional[str]:
        """Return dynamic icon name prefix for an action, or None for default.

        Override in subclass to provide state-dependent menu icons.
        Return an icon prefix like "running", "stopped", "starting".
        The framework will load ``{prefix}_16.png`` from ``extension/icons/``.
        Return None to keep the icon declared in module.yaml.
        """
        return None

    # ── Dialog helpers ───────────────────────────────────────────────

    def load_dialog(self, dialog_name: str) -> Any:
        """Load an XDL dialog from this module's dialogs/ directory."""
        from nelson_mcp.framework.dialogs import load_module_dialog
        return load_module_dialog(self.name, dialog_name)

    def load_framework_dialog(self, dialog_name: str) -> Any:
        """Load a reusable framework dialog template."""
        from nelson_mcp.framework.dialogs import load_framework_dialog
        return load_framework_dialog(dialog_name)
