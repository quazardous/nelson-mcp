# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""A custom endpoint can list the tools of every open document type."""

from types import SimpleNamespace

from nelson_mcp.framework.service_registry import ServiceRegistry
from nelson_mcp.framework.tool_base import ToolBase
from nelson_mcp.framework.tool_registry import ToolRegistry
from nelson_mcp.modules.mcp import _flag
from nelson_mcp.modules.mcp.protocol import MCPProtocolHandler


def _tool(name, doc_types):
    class _T(ToolBase):
        parameters = {"type": "object", "properties": {}}
        is_mutation = False

        def execute(self, ctx, **kwargs):
            return {"status": "ok"}
    _T.name = name
    _T.description = name
    _T.doc_types = doc_types
    return _T()


def _registry():
    reg = ToolRegistry(ServiceRegistry())
    reg.register_many([_tool("doc_info", None),
                       _tool("text_read", ["writer"]),
                       _tool("calc_read", ["calc"]),
                       _tool("slide_list", ["impress"])])
    return reg


def _names(schemas):
    return sorted(s["name"] for s in schemas)


def test_schemas_for_several_types_are_their_union():
    reg = _registry()
    assert _names(reg.get_mcp_schemas_for_types({"writer", "calc"})) == [
        "calc_read", "doc_info", "text_read"]
    assert _names(reg.get_mcp_schemas_for_types({"writer"})) == [
        "doc_info", "text_read"]
    assert _names(reg.get_mcp_schemas_for_types(set())) == ["doc_info"]


class _Watcher:
    def __init__(self, active, open_types):
        self._state = {"doc_type": active, "open_doc_types": open_types}

    def refresh(self):
        pass

    def snapshot(self):
        return dict(self._state)


def _list(open_documents, active, open_types, lines=None):
    watcher = _Watcher(active, frozenset(open_types))
    services = SimpleNamespace(
        tools=_registry(),
        get=lambda name: watcher if name == "active_document" else None)
    handler = MCPProtocolHandler(services, tool_filter=lines,
                                 open_documents=open_documents)
    handler._detect_active_doc_type = lambda: active
    return _names(handler._mcp_tools_list({})["tools"])


def test_an_open_documents_endpoint_lists_every_open_type():
    assert _list(True, "writer", {"writer", "calc"}) == [
        "calc_read", "doc_info", "text_read"]
    # The default follows the active document only.
    assert _list(False, "writer", {"writer", "calc"}) == [
        "doc_info", "text_read"]


def test_the_tool_list_still_narrows_it():
    assert _list(True, "writer", {"writer", "calc"},
                 lines={"calc_*", "doc_info"}) == ["calc_read", "doc_info"]


def test_checkbox_values():
    assert _flag(True) and _flag("true") and _flag(" Yes ")
    assert not _flag(False) and not _flag("") and not _flag("0")
