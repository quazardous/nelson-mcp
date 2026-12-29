# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Central tool registry with auto-discovery and unified execution."""

import importlib
import inspect
import logging
import os
import pkgutil

from nelson_mcp.framework.tool_base import ToolBase
from nelson_mcp.framework.schema_convert import to_mcp_schema

log = logging.getLogger("nelson.tools")

_DOC_TYPE_KEYS = frozenset(("writer", "calc", "draw", "impress"))


def _flatten_doc_type_params(kwargs, doc_type):
    """Merge doc-type-specific nested params into top-level kwargs.

    Tools can declare doc-type-specific parameters as nested objects
    (e.g. ``"writer": {"locator": "..."}``).  This function extracts
    the block matching *doc_type*, merges it into the top-level dict,
    and discards blocks for other doc types.

    This lets tool code remain flat — ``kwargs["locator"]`` — while
    the MCP schema clearly groups parameters by document type.
    """
    merged = {}
    for k, v in kwargs.items():
        if k in _DOC_TYPE_KEYS:
            if k == doc_type and isinstance(v, dict):
                merged.update(v)
            # discard other doc-type blocks silently
        else:
            merged[k] = v
    return merged


class ToolRegistry:
    """Discovers, registers, and dispatches tools.

    Tools are auto-discovered from each module's ``tools/`` subpackage
    and registered here.  The MCP server uses this single registry.
    """

    def __init__(self, services):
        self._services = services
        self._tools = {}  # name -> ToolBase instance
        self._aliases = {}  # deprecated name -> current name
        self._alias_args = {}  # deprecated name -> pinned kwargs
        self.batch_mode = False  # suppress per-tool cache invalidation

    # ── Registration ──────────────────────────────────────────────────

    def register(self, tool):
        """Register a single ToolBase instance.

        A tool may declare ``aliases`` — former names that still resolve
        to it. Aliases are callable but deliberately absent from
        ``tools/list``, so a rename never breaks existing callers (custom
        endpoints, agent prompts, scripts) while the new name is the only
        one advertised. Two forms::

            aliases = ["list_images"]                    # plain rename
            aliases = {"add_table_rows":                 # merged tool
                       {"action": "add", "axis": "rows"}}

        The mapping form carries the arguments that make the old name mean
        what it used to. When several tools are merged behind one, each
        former name keeps its exact behaviour by pinning the parameters
        that used to be implied by the name itself.
        """
        if tool.name in self._tools:
            log.warning("Tool already registered, replacing: %s", tool.name)
        self._tools[tool.name] = tool
        declared = getattr(tool, "aliases", None) or ()
        for alias in declared:
            if alias in self._tools:
                log.warning(
                    "Alias '%s' of tool '%s' collides with a registered "
                    "tool name; ignoring the alias", alias, tool.name)
                continue
            self._aliases[alias] = tool.name
            if isinstance(declared, dict) and declared[alias]:
                self._alias_args[alias] = dict(declared[alias])

    def register_many(self, tools):
        for t in tools:
            self.register(t)

    def discover(self, package_path, package_name):
        """Auto-discover ToolBase subclasses in a package directory.

        Scans *package_path* for Python modules, imports them, and
        registers any concrete ToolBase subclass found.

        Args:
            package_path: Filesystem path to the package directory.
            package_name: Dotted Python package name (e.g. "nelson_mcp.modules.writer.tools").
        """
        if not os.path.isdir(package_path):
            return

        count = 0
        for importer, modname, ispkg in pkgutil.iter_modules([package_path]):
            if modname.startswith("_"):
                continue
            fqn = f"{package_name}.{modname}"
            try:
                mod = importlib.import_module(fqn)
            except Exception:
                log.exception("Failed to import tool module: %s", fqn)
                continue

            for _attr_name, obj in inspect.getmembers(mod, inspect.isclass):
                if (
                    issubclass(obj, ToolBase)
                    and obj is not ToolBase
                    and getattr(obj, "name", None)
                ):
                    try:
                        instance = obj()
                        self.register(instance)
                        count += 1
                    except Exception:
                        log.exception("Failed to instantiate tool: %s", obj)

        if count:
            log.info("Discovered %d tools from %s", count, package_name)

    # ── Lookup ────────────────────────────────────────────────────────

    def get(self, name):
        """Get a tool by its current name or a deprecated alias, or None.

        Silent by design — callers may resolve a name several times per
        request. ``execute`` logs the deprecation once, where it matters.
        """
        tool = self._tools.get(name)
        if tool is not None:
            return tool
        current = self._aliases.get(name)
        if current is None:
            return None
        return self._tools.get(current)

    def list_tool_names(self):
        """Return all registered tool names (aliases excluded)."""
        return list(self._tools.keys())

    def resolve_alias(self, name):
        """Return the current name for *name*, or None if it is not an alias."""
        return self._aliases.get(name)

    def alias_args(self, name):
        """Return the arguments pinned to an alias of a merged tool."""
        return self._alias_args.get(name) or {}

    def _service_available(self, service_name):
        """Check if a service has at least one registered instance."""
        svc = self._services.get(service_name)
        if svc is None:
            return False
        lister = getattr(svc, "list_instances", None)
        if lister is None:
            return True  # service exists but has no instance concept
        try:
            return bool(lister())
        except Exception:
            return False

    def tools_for_doc_type(self, doc_type):
        """Return tools compatible with *doc_type* (or all if doc_type is None)."""
        for tool in self._tools.values():
            if tool.doc_types is not None and doc_type not in tool.doc_types:
                continue
            if tool.requires_service and not self._service_available(
                    tool.requires_service):
                continue
            yield tool

    # ── Schema generation ─────────────────────────────────────────────

    def get_mcp_schemas(self, doc_type=None):
        """Return list of MCP tools/list schemas."""
        return [to_mcp_schema(t, doc_type)
                for t in self.tools_for_doc_type(doc_type)]

    def get_mcp_schemas_for_types(self, doc_types):
        """Schemas for the tools of any type in *doc_types*.

        With one type this is get_mcp_schemas(); with several, a tool's
        per-type option blocks are all kept, since more than one applies.
        With none, the tools that need no document.
        """
        doc_types = set(doc_types or ())
        if len(doc_types) <= 1:
            return self.get_mcp_schemas(next(iter(doc_types), None))
        seen, schemas = set(), []
        for doc_type in sorted(doc_types):
            for tool in self.tools_for_doc_type(doc_type):
                if tool.name not in seen:
                    seen.add(tool.name)
                    schemas.append(to_mcp_schema(tool, None))
        return schemas

    # ── Execution ─────────────────────────────────────────────────────

    def execute(self, tool_name, ctx, **kwargs):
        """Execute a tool by name.

        Args:
            tool_name: Registered tool name.
            ctx:       ToolContext for this invocation.
            **kwargs:  Tool arguments.

        Returns:
            dict result from the tool.

        Raises:
            KeyError:     Tool not found.
            ValueError:   Validation failed or doc_type incompatible.
        """
        tool = self.get(tool_name)  # resolves deprecated aliases too
        if tool is None:
            raise KeyError(f"Unknown tool: {tool_name}")
        if tool.name != tool_name:
            log.info("Tool '%s' is a deprecated alias for '%s'",
                     tool_name, tool.name)
            # An alias of a merged tool pins the arguments its name used
            # to imply (e.g. add_table_rows -> action=add, axis=rows).
            # They win over anything supplied: the old signature had no
            # way to express them, so a caller cannot mean otherwise.
            pinned = self.alias_args(tool_name)
            if pinned:
                kwargs = dict(kwargs)
                kwargs.update(pinned)

        bus = self._services.get("events")

        # Check doc_type compatibility
        if tool.doc_types and ctx.doc_type and ctx.doc_type not in tool.doc_types:
            err_msg = (
                "Tool '%s' requires %s but active document is %s."
                % (tool_name, "/".join(tool.doc_types), ctx.doc_type))
            if bus:
                bus.emit("tool:failed", name=tool_name, error=err_msg,
                         caller=ctx.caller)
            return {
                "status": "error",
                "code": "incompatible_doc_type",
                "message": err_msg,
                "hint": ("Open a %s document first, or pass _document to "
                         "target one." % "/".join(tool.doc_types)),
                "retryable": False,
            }

        # Validate parameters (before flattening — schema has nested doc-type objects)
        ok, err = tool.validate(**kwargs)
        if not ok:
            if bus:
                bus.emit("tool:failed", name=tool_name, error=err,
                         caller=ctx.caller)
            return {
                "status": "error",
                "code": "invalid_params",
                "message": err,
                "retryable": False,
            }

        # Flatten doc-type-specific nested params
        kwargs = _flatten_doc_type_params(kwargs, ctx.doc_type)

        # Emit executing event
        if bus:
            bus.emit("tool:executing", name=tool_name, caller=ctx.caller,
                     kwargs=kwargs)

        # Cache invalidation moved AFTER execution (see below)

        # Auto-enable track changes for MCP mutations. Compare the tool's
        # own name, not the name it was called by: a call through a
        # deprecated alias would otherwise slip past this guard and
        # re-enable recording underneath the very tool disabling it.
        mutates = tool.detects_mutation(**kwargs)
        if (mutates and ctx.caller == "mcp"
                and ctx.doc is not None
                and tool.name != "change_set"):
            self._ensure_track_changes(ctx.doc)

        # Generate action ID for mutations (tracked in undo + result)
        import uuid
        action_id = None
        undo_mgr = None
        if mutates and ctx.doc is not None:
            action_id = uuid.uuid4().hex[:8]
            if tool.opens_undo_context:
                try:
                    undo_mgr = ctx.doc.getUndoManager()
                    undo_mgr.enterUndoContext(
                        "Nelson: %s [%s]" % (tool_name, action_id))
                except Exception:
                    undo_mgr = None

        # Equations die silently with the text they are anchored in: note
        # which exist, to say which a write removed (GitHub #49).
        watch_equations = (mutates and ctx.doc is not None
                           and ctx.doc_type == "writer"
                           and tool.opens_undo_context
                           and not tool.name.startswith("equation_"))
        equations_before = _equation_names(ctx.doc) \
            if watch_equations else None

        signer = self._services.get("change_author") \
            if mutates and ctx.doc is not None else None
        try:
            with _deferred_invalidation(), _signing(signer, ctx.doc):
                result = tool.execute(ctx, **kwargs)
        except Exception as exc:
            if undo_mgr:
                try:
                    undo_mgr.leaveUndoContext()
                except Exception:
                    pass
            log.exception("Tool execution failed: %s", tool_name)
            if bus:
                bus.emit("tool:failed", name=tool_name, error=str(exc), caller=ctx.caller)
            return {
                "status": "error",
                "code": "execution_error",
                "message": str(exc) or type(exc).__name__,
                "retryable": _is_retryable(exc),
            }

        if undo_mgr:
            try:
                undo_mgr.leaveUndoContext()
            except Exception:
                pass

        _with_message(result)

        if equations_before and isinstance(result, dict):
            removed = sorted(equations_before - _equation_names(ctx.doc))
            if removed:
                result["equations_removed"] = removed
                _add_warning(result, (
                    "This call removed %d equation(s) with the text they "
                    "were in: %s. doc_undo restores them."
                    % (len(removed), ", ".join(removed))))

        # Add action_id to result for traceability
        if action_id and isinstance(result, dict):
            result["_action_id"] = action_id

        if bus:
            bus.emit("tool:completed", name=tool_name, caller=ctx.caller,
                     result=result, is_mutation=mutates,
                     doc=ctx.doc)

        # Invalidate cache AFTER execution so the tool uses valid data
        # and the next tool gets a fresh scan
        if mutates and not self.batch_mode:
            doc_svc = self._services.get("document")
            if doc_svc:
                doc_svc.invalidate_cache(ctx.doc)

        return result

    def _ensure_track_changes(self, doc):
        """Turn change recording on, only if explicitly asked to (#22).

        This used to run on every MCP mutation, which meant the first edit
        flipped a document-wide, sticky flag that nobody had chosen: from
        then on everything was recorded, including the user's own manual
        typing, with superseded values kept inside the saved file. A
        document that arrives without change recording is now left alone —
        Nelson has no mandate to override that.

        Turning it on is opt-in via ``core.auto_enable_track_changes``.
        Keeping an agent from switching it *off* is a separate setting,
        ``core.force_track_changes``, enforced in the tracking tool.
        """
        try:
            cfg_svc = self._services.get("config")
            if cfg_svc is None:
                return
            if not cfg_svc.proxy_for("core").get("auto_enable_track_changes"):
                return
            if not hasattr(doc, "getPropertyValue"):
                return
            if not doc.getPropertyValue("RecordChanges"):
                doc.setPropertyValue("RecordChanges", True)
                log.info("Change recording turned on "
                         "(core.auto_enable_track_changes)")
        except Exception:
            pass  # document type without the property

    @property
    def tool_names(self):
        return list(self._tools.keys())

    def __len__(self):
        return len(self._tools)


def _with_message(result):
    """Give an error result a ``message``, the key the rest of Nelson uses.

    Several Calc tools put the reason in ``error`` (GitHub #33, follow-up).
    ``error`` stays, for clients that already read it.
    """
    if (isinstance(result, dict) and result.get("status") == "error"
            and "message" not in result and "error" in result):
        result["message"] = str(result["error"])
    return result


def _signing(signer, doc):
    """Sign tracked changes as writer.change_author during a mutation (#2636)."""
    if signer is None:
        import contextlib
        return contextlib.nullcontext()
    return signer.signing(doc)


def _deferred_invalidation():
    """DocumentCache.deferring(), or a no-op where the core module is absent."""
    try:
        from nelson_mcp.modules.core.services.document import DocumentCache
        return DocumentCache.deferring()
    except Exception:
        import contextlib
        return contextlib.nullcontext()


# Failures that can pass on their own: the document or LibreOffice was busy
# or going away. Everything else — a bad argument, an illegal range, a UNO
# RuntimeException like "End of content node doesn't have the proper start
# node" — fails the same way again, and an agent told to retry loops (#2637).
_TRANSIENT = ("DisposedException", "TimeoutError", "ConnectionError",
              "InterruptedException")


def _is_retryable(exc):
    names = {cls.__name__ for cls in type(exc).__mro__}
    return any(name in names for name in _TRANSIENT)


def _equation_names(doc):
    """Names of the Writer equations in *doc*; empty set if unknown.

    The one Writer-specific helper here: the check must wrap every write,
    and only the registry sees every write.
    """
    try:
        from nelson_mcp.modules.writer import equations
        return set(equations.math_objects(doc))
    except Exception:
        return set()


def _add_warning(result, text):
    previous = result.get("warning")
    result["warning"] = "%s %s" % (previous, text) if previous else text
