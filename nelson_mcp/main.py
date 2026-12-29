# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Nelson MCP entry point — bootstraps the module framework.

Responsibilities:
1. Resolve module load order from dependency graph (_manifest.py)
2. Initialize core services first, then all other modules
3. Auto-discover tools from each module's tools/ subpackage
4. Register UNO components (MainJob, DispatchHandler)

All runtime code lives under nelson_mcp/. This file is the single entry
point registered in META-INF/manifest.xml.
"""

import logging
import os
import sys
import threading

# ── File logger (debug even when LO console is hidden) ──────────────────────
# Inline setup (cannot import nelson_mcp.framework here — __init__.py has heavy deps).
# Mirrors framework/logging.py setup_logging() — keep in sync.
_log_path = os.environ.get("NELSON_LOG_PATH",
                           os.path.join(os.path.expanduser("~"), "nelson.log"))
_logger = logging.getLogger("nelson")
_logger.handlers.clear()
_logger.propagate = False
_handler = logging.FileHandler(_log_path, mode="w", encoding="utf-8")
_handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(name)s — %(message)s"))
_logger.addHandler(_handler)
_logger.setLevel(logging.DEBUG)

log = logging.getLogger("nelson.main")

_version = "?"
try:
    _vf = os.path.join(os.path.dirname(__file__), "version.py")
    with open(_vf, encoding="utf-8") as _f:
        for _line in _f:
            if _line.startswith("EXTENSION_VERSION"):
                _version = _line.split("=", 1)[1].strip().strip("\"'")
                break
except Exception:
    pass
_build_id = "dev"
try:
    _bid_path = os.path.join(os.path.dirname(__file__), "_build_id.py")
    with open(_bid_path, encoding="utf-8") as _bf:
        for _bl in _bf:
            if _bl.startswith("BUILD_ID"):
                _build_id = _bl.split("=", 1)[1].strip().strip("\"'")
                break
except Exception:
    pass
log.info("=== Nelson MCP %s (build %s) — main.py loaded ===", _version, _build_id)

# Extension identifier (matches description.xml)
EXTENSION_ID = "org.extension.nelson"

# ── Singleton registries ──────────────────────────────────────────────

_services = None
_tools = None
_modules = []
_init_lock = threading.Lock()
_initialized = False
# Phase 2 (module start) is claimed once, and runs outside _init_lock (#2625).
_phase2_claimed = False
_ready = threading.Event()


def _setup_bundled_sqlite3(base_path):
    """Make sqlite3 importable on Windows via bundled sqlite3.dll + ctypes.

    LO's Python on Windows doesn't include a working sqlite3 module.
    We bundle sqlite3.dll (from sqlite.org) and wrap it via ctypes in
    sqlite3_ctypes.py — pure Python, no .pyd needed.  This is always
    used on Windows for consistent behavior across all machines.
    """
    if sys.platform != "win32":
        return

    try:
        from nelson_mcp.framework import sqlite3_ctypes
        sys.modules["sqlite3"] = sqlite3_ctypes
        sys.modules["sqlite3.dbapi2"] = sqlite3_ctypes
        # Verify it actually works
        sqlite3_ctypes.connect(":memory:").close()
        log.info("sqlite3_ctypes loaded (sqlite %s)",
                 sqlite3_ctypes.sqlite_version)
    except Exception as e:
        log.warning("sqlite3 unavailable — indexing will be disabled: %s", e)


def _ensure_extension_on_path(ctx):
    """Add the extension's install directory to sys.path."""
    ext_path = None
    try:
        import uno
        pip = ctx.getValueByName(
            "/singletons/com.sun.star.deployment.PackageInformationProvider")
        ext_url = pip.getPackageLocation(EXTENSION_ID)
        if ext_url.startswith("file://"):
            ext_path = str(uno.fileUrlToSystemPath(ext_url))
        else:
            ext_path = ext_url
        if ext_path and ext_path not in sys.path:
            sys.path.insert(0, ext_path)
    except Exception:
        pass

    # Also ensure nelson_mcp/ parent is on path so "nelson_mcp.xxx" imports work
    plugin_dir = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(plugin_dir)
    if parent not in sys.path:
        sys.path.insert(0, parent)

    # Load bundled sqlite3 via ctypes wrapper (Windows)
    try:
        _setup_bundled_sqlite3(ext_path or parent)
    except Exception:
        log.exception("_setup_bundled_sqlite3 failed")


def _load_manifest():
    """Load the generated module manifest.

    Returns a list of module descriptors sorted by dependency order.
    Each descriptor is a dict with keys: name, module_class, requires, config, ...
    """
    try:
        from nelson_mcp._manifest import MODULES
        return MODULES
    except ImportError:
        log.warning("_manifest.py not found — using fallback discovery")
        return _fallback_discover_modules()


def _fallback_discover_modules():
    """Discover modules by scanning nelson_mcp/modules/ for module.yaml files.

    Used when _manifest.py has not been generated (dev mode).
    Requires PyYAML.
    """
    modules_dir = os.path.join(os.path.dirname(__file__), "modules")
    if not os.path.isdir(modules_dir):
        return []

    result = []
    for entry in sorted(os.listdir(modules_dir)):
        yaml_path = os.path.join(modules_dir, entry, "module.yaml")
        if not os.path.isfile(yaml_path):
            continue
        try:
            import yaml
            with open(yaml_path, encoding="utf-8") as f:
                manifest = yaml.safe_load(f)
            manifest.setdefault("name", entry)
            result.append(manifest)
        except Exception:
            log.exception("Failed to load %s", yaml_path)

    return _topo_sort(result)


def _topo_sort(modules):
    """Topological sort of modules by 'requires' dependencies.

    Ensures core is always first. Returns sorted list.
    """
    by_name = {m["name"]: m for m in modules}
    # Services provided by each module
    provides = {}
    for m in modules:
        for svc in m.get("provides_services", []):
            provides[svc] = m["name"]

    visited = set()
    order = []

    def visit(name):
        if name in visited:
            return
        visited.add(name)
        m = by_name.get(name)
        if m is None:
            return
        for req in m.get("requires", []):
            provider = provides.get(req, req)
            if provider in by_name:
                visit(provider)
        order.append(m)

    # core first
    if "core" in by_name:
        visit("core")
    for name in by_name:
        visit(name)

    return order


def _import_module_class(module_manifest):
    """Import and return the ModuleBase subclass for a module."""
    name = module_manifest["name"]
    # Directory convention: dots in name map to underscores
    package = "nelson_mcp.modules.%s" % name.replace(".", "_")
    try:
        import importlib
        mod = importlib.import_module(package)
        # Find the ModuleBase subclass
        from nelson_mcp.framework.module_base import ModuleBase
        for attr in dir(mod):
            obj = getattr(mod, attr)
            if (isinstance(obj, type) and issubclass(obj, ModuleBase)
                    and obj is not ModuleBase):
                return obj
    except Exception:
        log.exception("Failed to import module: %s", name)
    return None


def get_services():
    """Return the global ServiceRegistry (lazy-init)."""
    global _services
    if _services is None:
        bootstrap()
    return _services


def get_tools():
    """Return the global ToolRegistry (lazy-init)."""
    global _tools
    if _tools is None:
        bootstrap()
    return _tools


def _phase1(ctx):
    """Load, sort and initialize modules; register services and tools.

    Pure Python work (plus configuration reads). Called with _init_lock held.
    """
    global _services, _tools, _modules

    if True:
        if ctx:
            _ensure_extension_on_path(ctx)
            # Store fallback ctx for environments where uno module
            # is not importable (shouldn't happen in LO, but safe)
            from nelson_mcp.framework.uno_context import set_fallback_ctx
            set_fallback_ctx(ctx)

        from nelson_mcp.framework.service_registry import ServiceRegistry
        from nelson_mcp.framework.tool_registry import ToolRegistry

        _services = ServiceRegistry()
        _tools = ToolRegistry(_services)

        # Register the tool registry itself as a service
        _services.register_instance("tools", _tools)

        # Register the framework-level job manager
        from nelson_mcp.framework.job_manager import JobManager
        _services.register_instance("jobs", JobManager())

        # Load and sort modules
        manifests = _load_manifest()

        manifest_dict = {m["name"]: m for m in manifests}

        # ── Phase 1: initialize modules ──────────────────────────────
        log.info("── Phase 1: initialize ─────────────────────────────")

        for manifest in manifests:
            name = manifest["name"]
            if name == "main":
                continue  # framework-level config, not a loadable module
            cls = _import_module_class(manifest)
            if cls is None:
                log.warning("Skipping module with no class: %s", name)
                continue

            instance = cls()
            instance.name = name

            try:
                instance.initialize(_services)
                log.info("Module initialized: %s", name)
            except Exception:
                log.exception("Failed to initialize module: %s", name)
                continue

            _modules.append(instance)

            # After core registers config service, load all config defaults
            # so subsequent modules can read their config during init
            if name == "core":
                config_svc = _services.get("config")
                if config_svc:
                    config_svc.set_manifest(manifest_dict)
                    log.info("Config defaults loaded for %d modules",
                             len(manifest_dict))
                    # Log level is deferred until after bootstrap completes
                    # so all bootstrap messages are visible regardless of config

            # Auto-discover tools from this module's tools/ subpackage
            # Directory convention: dots in name map to underscores
            # e.g. "tunnel.bore" -> modules/tunnel_bore/tools
            dir_name = name.replace(".", "_")
            tools_dir = os.path.join(
                os.path.dirname(__file__), "modules", dir_name, "tools")
            if os.path.isdir(tools_dir):
                tools_pkg = "nelson_mcp.modules.%s.tools" % dir_name
                log.info("Discovering tools: %s", tools_pkg)
                try:
                    _tools.discover(tools_dir, tools_pkg)
                except Exception:
                    log.exception("Tool discovery failed: %s", tools_pkg)

        # Wire event bus into config service
        log.info("Wiring event bus into config service...")
        if config_svc:
            events_svc = _services.get("events")
            if events_svc:
                config_svc.set_events(events_svc)

        # And into the document service: without it document changes never
        # reached the tree, proximity, bookmark and search-index caches, which
        # then served stale results after every edit (#2642).
        document_svc = _services.get("document")
        events_svc = _services.get("events")
        if document_svc and events_svc:
            document_svc.set_events(events_svc)

        # Initialize services that need a UNO context
        log.info("Initializing services with UNO context...")
        if ctx:
            _services.initialize_all(ctx)
        log.info("Services initialized.")

        log.info("── Phase 1 complete: %d modules initialized ────────",
                 len(_modules))

        # Emit modules:initialized event
        events_svc = _services.get("events")
        if events_svc:
            events_svc.emit("modules:initialized",
                            modules=[m.name for m in _modules])


def _phase2a_start_all():
    """Run every module's start() in dependency order. Main thread."""
    started = 0
    for mod in _modules:
        try:
            mod.start(_services)
            started += 1
            log.info("Module started: %s", mod.name)
        except Exception:
            log.exception("Failed to start module: %s", mod.name)
    return started


def _phase2():
    """Start modules (main thread), then background work, then mark ready.

    Never runs while _init_lock is held, and never from a thread that may
    hold LibreOffice's SolarMutex: either inline on the main thread, or on
    the dedicated nelson-start thread, which holds nothing while it waits
    for the main thread (#2625).
    """
    global _initialized
    from nelson_mcp.framework.main_thread import post_to_main_thread

    log.info("── Phase 2a: start (main thread) ────────────────────")
    if threading.current_thread() is threading.main_thread():
        started = _phase2a_start_all()
    else:
        # One batch, in order: modules start as soon as the main thread is
        # free, and nothing is abandoned half-way on a timeout.
        done = threading.Event()
        result = [0]

        def batch():
            try:
                result[0] = _phase2a_start_all()
            finally:
                done.set()

        post_to_main_thread(batch)
        waited = 0
        while not done.wait(10.0):
            waited += 10
            log.info("Waiting for the main thread to start modules (%ds)",
                     waited)
        started = result[0]
    log.info("── Phase 2a complete: %d/%d modules started ──────────",
             started, len(_modules))

    log.info("── Phase 2b: start_background (job thread) ──────────")
    for mod in _modules:
        try:
            mod.start_background(_services)
            log.info("Module background started: %s", mod.name)
        except Exception:
            log.exception("Failed to background-start module: %s", mod.name)
    log.info("── Phase 2b complete: %d modules background started ─",
             len(_modules))

    events_svc = _services.get("events") if _services else None
    config_svc = _services.get("config") if _services else None
    if events_svc:
        events_svc.emit("modules:started",
                        modules=[m.name for m in _modules])
        events_svc.subscribe("menu:update",
                             lambda **kw: notify_menu_update())

    # Pre-load icons into ImageManager so first menu display has them —
    # UNO work, so on the main thread.
    from nelson_mcp.framework.main_thread import post_to_main_thread
    post_to_main_thread(_update_menu_icons)

    _initialized = True
    _ready.set()
    log.info("Framework bootstrap complete: %d modules, %d tools",
             len(_modules), len(_tools))

    from nelson_mcp.framework.logging import set_log_level
    env_level = os.environ.get("NELSON_LOG_LEVEL")
    if env_level:
        set_log_level(env_level)
        log.info("Log level set to %s (from env)", env_level)
    elif config_svc:
        level = config_svc.proxy_for("core").get("log_level", "DEBUG")
        set_log_level(level)
        log.info("Log level set to %s", level)


def bootstrap(ctx=None, wait=True):
    """Initialize the framework. Returns True once Nelson is ready.

    Idempotent. Phase 1 (initialize) runs under _init_lock; phase 2 (start)
    runs outside it — inline on the main thread, otherwise on a dedicated
    thread — so a UNO callback that LibreOffice runs while holding the
    SolarMutex can never wait on a lock held by a thread that is itself
    waiting for the main thread (#2625, GitHub #35/#37).

    wait=False is for UNO callbacks (menus, dispatch, panels, the formula
    function): it never blocks. If another thread is initializing, or the
    start is not finished, it returns False and the caller degrades.
    """
    global _phase2_claimed

    if _initialized:
        return True

    if wait:
        _init_lock.acquire()
    elif not _init_lock.acquire(blocking=False):
        return False
    try:
        if _services is None:
            _phase1(ctx)
        claim = not _phase2_claimed
        _phase2_claimed = True
    finally:
        _init_lock.release()

    if claim:
        if threading.current_thread() is threading.main_thread():
            _phase2()
        else:
            threading.Thread(target=_phase2, daemon=True,
                             name="nelson-start").start()
    return _initialized


def when_ready(fn):
    """Call fn() on a background thread once Nelson is ready."""
    if _initialized:
        fn()
        return

    def _wait():
        _ready.wait()
        try:
            fn()
        except Exception:
            log.exception("Deferred call after startup failed")

    threading.Thread(target=_wait, daemon=True,
                     name="nelson-when-ready").start()


def shutdown():
    """Shut down all modules and services."""
    global _initialized

    for mod in reversed(_modules):
        try:
            mod.shutdown()
        except Exception:
            log.exception("Error shutting down module: %s", mod.name)

    if _services:
        _services.shutdown_all()

    _initialized = False


# ── UNO component registration ────────────────────────────────────────

# ── Dynamic menu text infrastructure ─────────────────────────────────

_DISPATCH_PROTOCOL = "org.extension.nelson:"

_status_listeners = []  # [(listener, url)]
_status_lock = threading.Lock()


def _dispatch_command(command):
    """Dispatch a module.action command. Used by both MainJob and DispatchHandler."""
    dot = command.find(".")
    if dot <= 0:
        log.warning("Unhandled command: %s", command)
        return

    mod_name = command[:dot]
    action = command[dot + 1:]

    # Framework actions
    if mod_name == "main":
        if action == "help":
            import webbrowser
            ext_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            help_path = os.path.join(ext_dir, "help", "index.html")
            if os.path.isfile(help_path):
                webbrowser.open("file:///" + help_path.replace("\\", "/"))
            else:
                log.warning("Help not found: %s", help_path)
        elif action == "about":
            from nelson_mcp.framework.uno_context import get_ctx
            from nelson_mcp.framework.dialogs import about_dialog
            about_dialog(get_ctx())
        else:
            log.warning("Unhandled framework action: %s", action)
        return

    # Module actions — try longest module name match first
    # e.g. "ai_images.sdapi.sdapi_launch" should match module "ai_images.sdapi"
    best_mod = None
    best_action = None
    for mod in _modules:
        prefix = mod.name + "."
        if command.startswith(prefix) and (best_mod is None or len(mod.name) > len(best_mod.name)):
            best_mod = mod
            best_action = command[len(prefix):]
    if best_mod:
        best_mod.on_action(best_action)
        return

    log.warning("Module not found for command: %s", command)


def get_menu_text(command):
    """Get dynamic menu text for a command, or None for default."""
    dot = command.find(".")
    if dot <= 0:
        return None
    # Longest module name match
    best_mod = None
    best_action = None
    for mod in _modules:
        prefix = mod.name + "."
        if command.startswith(prefix) and (best_mod is None or len(mod.name) > len(best_mod.name)):
            best_mod = mod
            best_action = command[len(prefix):]
    if best_mod:
        return best_mod.get_menu_text(best_action)
    return None


def _dispatch_when_ready(ctx, command):
    """Run a menu command now if Nelson is ready, else as soon as it is.

    A dispatch arrives on the main thread with the SolarMutex held: it must
    not wait for the bootstrap (#2625).
    """
    from nelson_mcp.framework.main_thread import post_to_main_thread

    def run():
        _dispatch_command(command)
        notify_menu_update()

    if bootstrap(ctx, wait=False):
        run()
    else:
        log.info("Nelson is starting; %s will run once it is ready", command)
        when_ready(lambda: post_to_main_thread(run))


def notify_menu_update():
    """Push current menu text and icons to all registered status listeners.

    Called by modules when state changes (e.g. server start/stop). The
    listener list is copied under _status_lock and the UNO events are sent
    on the main thread, outside the lock: addStatusListener takes that lock
    while LibreOffice holds the SolarMutex (#2625).
    """
    from nelson_mcp.framework.main_thread import post_to_main_thread

    with _status_lock:
        listeners = list(_status_listeners)

    def fire():
        dead = []
        for listener, url in listeners:
            try:
                _fire_status_event(listener, url, get_menu_text(url.Path))
            except Exception:
                log.debug("Dropping dead status listener for %s", url.Path)
                dead.append(listener)
        if dead:
            with _status_lock:
                _status_listeners[:] = [(l, u) for l, u in _status_listeners
                                        if l not in dead]

    post_to_main_thread(fire)
    # Icons live in the ImageManager: UNO, so on the main thread too.
    post_to_main_thread(_update_menu_icons)


def _fire_status_event(listener, url, text):
    """Send a FeatureStateEvent to one listener."""
    import uno
    ev = uno.createUnoStruct("com.sun.star.frame.FeatureStateEvent")
    ev.FeatureURL = url
    ev.IsEnabled = True
    ev.Requery = False
    if text is not None:
        ev.State = text
    listener.statusChanged(ev)


# ── Dynamic menu icons via XImageManager ──────────────────────────────

# LO document modules that have their own ImageManager
_IMAGE_MANAGER_MODULES = (
    "com.sun.star.text.TextDocument",
    "com.sun.star.sheet.SpreadsheetDocument",
    "com.sun.star.presentation.PresentationDocument",
    "com.sun.star.drawing.DrawingDocument",
)


def _get_menu_icon(command):
    """Get dynamic icon prefix for a command, or None."""
    dot = command.find(".")
    if dot <= 0:
        return None
    best_mod = None
    best_action = None
    for mod in _modules:
        prefix = mod.name + "."
        if command.startswith(prefix) and (best_mod is None or len(mod.name) > len(best_mod.name)):
            best_mod = mod
            best_action = command[len(prefix):]
    if best_mod:
        return best_mod.get_menu_icon(best_action)
    return None


def _collect_icon_commands():
    """Collect all command URLs that declare icons in their manifest.

    Returns {command_url: (module_name, icon_prefix)} for the current state.
    """
    try:
        from nelson_mcp._manifest import MODULES
    except ImportError:
        return {}

    result = {}
    for m in MODULES:
        mod_name = m["name"]
        action_icons = m.get("action_icons", {})
        for action_name, default_icon in action_icons.items():
            cmd_url = "%s%s.%s" % (_DISPATCH_PROTOCOL, mod_name, action_name)
            # Ask the module for dynamic icon (may override the default)
            dynamic = _get_menu_icon("%s.%s" % (mod_name, action_name))
            result[cmd_url] = (mod_name, dynamic or default_icon)
    return result


def _load_icon_graphic(module_name, icon_filename):
    """Load a PNG icon from a module's icons/ directory as XGraphic."""
    try:
        import uno
        from com.sun.star.beans import PropertyValue
        ctx = uno.getComponentContext()
        smgr = ctx.ServiceManager
        pip = ctx.getValueByName(
            "/singletons/com.sun.star.deployment.PackageInformationProvider")
        ext_url = pip.getPackageLocation(EXTENSION_ID)
        if not ext_url:
            return None
        gp = smgr.createInstanceWithContext(
            "com.sun.star.graphic.GraphicProvider", ctx)
        pv = PropertyValue()
        pv.Name = "URL"
        pv.Value = "%s/nelson_mcp/modules/%s/icons/%s" % (
            ext_url, module_name, icon_filename)
        return gp.queryGraphic((pv,))
    except Exception as e:
        log.debug("Failed to load icon %s/%s: %s",
                  module_name, icon_filename, e)
        return None


def _update_menu_icons():
    """Push current-state icons into every module's ImageManager."""
    try:
        import uno
        icon_cmds = _collect_icon_commands()
        if not icon_cmds:
            return

        # Group by (module, prefix) to avoid loading the same graphic twice
        key_cmds = {}  # (mod_name, prefix) -> [cmd_urls]
        for cmd_url, (mod_name, prefix) in icon_cmds.items():
            key_cmds.setdefault((mod_name, prefix), []).append(cmd_url)

        # Load graphics
        key_graphics = {}
        for key in key_cmds:
            mod_name, prefix = key
            filename = "%s_16.png" % prefix
            graphic = _load_icon_graphic(mod_name, filename)
            if graphic:
                key_graphics[key] = graphic
            else:
                log.warning("Icon graphic is None for %s/%s", mod_name,
                            filename)

        if not key_graphics:
            return

        ctx = uno.getComponentContext()
        smgr = ctx.ServiceManager

        ok_count = 0

        supplier = smgr.createInstanceWithContext(
            "com.sun.star.ui.ModuleUIConfigurationManagerSupplier", ctx)
        for mod_id in _IMAGE_MANAGER_MODULES:
            try:
                cfg_mgr = supplier.getUIConfigurationManager(mod_id)
                img_mgr = cfg_mgr.getImageManager()
                for key, cmds in key_cmds.items():
                    graphic = key_graphics.get(key)
                    if not graphic:
                        continue
                    for cmd in cmds:
                        try:
                            if img_mgr.hasImage(0, cmd):
                                img_mgr.replaceImages(0, (cmd,), (graphic,))
                            else:
                                img_mgr.insertImages(0, (cmd,), (graphic,))
                            ok_count += 1
                        except Exception as e:
                            log.debug("ImageManager %s cmd %s: %s",
                                      mod_id, cmd, e)
            except Exception as e:
                log.debug("ImageManager skip %s: %s", mod_id, e)

        log.info("Menu icons updated (%d insertions)", ok_count)
    except Exception as e:
        log.warning("Dynamic icon update failed: %s", e)


# ── Conditional menus (visible_if) ─────────────────────────────────────

# ── UNO component registration ────────────────────────────────────────

try:
    import uno
    import unohelper
    from com.sun.star.task import XJobExecutor, XJob
    from com.sun.star.frame import XDispatch, XDispatchProvider
    from com.sun.star.lang import XInitialization, XServiceInfo

    class MainJob(unohelper.Base, XJobExecutor, XJob):
        """UNO Job component — entry point for OnStartApp bootstrap."""

        def __init__(self, ctx):
            log.info("MainJob.__init__ called")
            self.ctx = ctx

        # ── XJob.execute (OnStartApp event) ──────────────────────────

        def execute(self, args):
            """Called by the Jobs framework on OnStartApp."""
            log.info("MainJob.execute (OnStartApp) called")
            try:
                # Runs on the main thread: never wait on another thread's
                # bootstrap from here (#2625).
                bootstrap(self.ctx, wait=False)
            except Exception:
                log.exception("MainJob.execute bootstrap FAILED")
            return ()

        # ── XJobExecutor.trigger (legacy fallback) ───────────────────

        def trigger(self, args):
            """Fallback dispatch for service: protocol URLs."""
            log.info("MainJob.trigger called with: %r", args)
            try:
                command = args if isinstance(args, str) else ""
                _dispatch_when_ready(self.ctx, command)
            except Exception:
                log.exception("MainJob.trigger FAILED")

    class DispatchHandler(unohelper.Base, XDispatch, XDispatchProvider,
                          XInitialization, XServiceInfo):
        """Protocol handler for org.extension.nelson: URLs.

        Handles menu dispatch and supports dynamic menu text via
        FeatureStateEvent / addStatusListener.
        """

        IMPL_NAME = "org.extension.nelson.DispatchHandler"
        SERVICE_NAMES = ("com.sun.star.frame.ProtocolHandler",)

        def __init__(self, ctx):
            self.ctx = ctx

        # ── XInitialization ──────────────────────────────────────────

        def initialize(self, args):
            pass

        # ── XServiceInfo ─────────────────────────────────────────────

        def getImplementationName(self):
            return self.IMPL_NAME

        def supportsService(self, name):
            return name in self.SERVICE_NAMES

        def getSupportedServiceNames(self):
            return self.SERVICE_NAMES

        # ── XDispatchProvider ────────────────────────────────────────

        def queryDispatch(self, url, target, flags):
            if url.Protocol == _DISPATCH_PROTOCOL:
                return self
            return None

        def queryDispatches(self, requests):
            return [self.queryDispatch(r.FeatureURL, r.FrameName,
                                       r.SearchFlags) for r in requests]

        # ── XDispatch ────────────────────────────────────────────────

        def dispatch(self, url, args):
            command = url.Path
            log.info("DispatchHandler.dispatch: %s", command)
            try:
                _dispatch_when_ready(self.ctx, command)
            except Exception:
                log.exception("DispatchHandler.dispatch FAILED")

        def addStatusListener(self, listener, url):
            with _status_lock:
                _status_listeners.append((listener, url))
            # Send current state immediately
            command = url.Path
            text = get_menu_text(command)
            if text is not None:
                try:
                    _fire_status_event(listener, url, text)
                except Exception:
                    log.debug("Initial status event failed for %s", command)

        def removeStatusListener(self, listener, url):
            with _status_lock:
                _status_listeners[:] = [
                    (l, u) for l, u in _status_listeners
                    if not (l is listener and u.Complete == url.Complete)
                ]

    # Register with LibreOffice
    g_ImplementationHelper = unohelper.ImplementationHelper()
    g_ImplementationHelper.addImplementation(
        MainJob,
        "org.extension.nelson.Main",
        ("com.sun.star.task.Job",),
    )
    g_ImplementationHelper.addImplementation(
        DispatchHandler,
        DispatchHandler.IMPL_NAME,
        DispatchHandler.SERVICE_NAMES,
    )
    log.info("g_ImplementationHelper registered: Main + DispatchHandler")

    # Module-level fallback auto-bootstrap (like mcp-libre)
    def _module_autostart():
        import time
        time.sleep(3)
        if not _initialized:
            log.info("Module-level auto-bootstrap (fallback)")
            try:
                ctx = uno.getComponentContext()
                bootstrap(ctx)
            except Exception:
                log.exception("Module-level auto-bootstrap FAILED")

    threading.Thread(
        target=_module_autostart, daemon=True,
        name="nelson-autoboot").start()
    log.info("Auto-bootstrap thread started (will fire in 3s)")

except ImportError as e:
    log.warning("UNO not available (not inside LO): %s", e)
except Exception as e:
    log.exception("UNO registration FAILED")
