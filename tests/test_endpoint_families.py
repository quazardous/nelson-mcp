# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""A custom endpoint can name a tool family with a wildcard (table_*)."""

from types import SimpleNamespace

from nelson_mcp.modules.mcp.protocol import MCPProtocolHandler
from nelson_mcp.modules.mcp import PRESETS


class _Registry:
    def resolve_alias(self, name):
        return {"create_table": "table_create"}.get(name)


def _handler(*lines):
    services = SimpleNamespace(tools=_Registry())
    return MCPProtocolHandler(services, tool_filter=set(lines))


def test_family_pattern_covers_the_family_only():
    h = _handler("text_read", "table_*")
    assert h._allows("table_create")
    assert h._allows("table_structure")
    assert h._allows("text_read")
    assert not h._allows("text_set")


def test_without_the_pattern_the_family_is_off():
    h = _handler("text_read", "create_table")
    assert h._allows("table_create")        # alias still normalised
    assert not h._allows("table_set")


def test_no_filter_allows_everything():
    assert _handler()._allows("table_set")


def test_presets_leave_tables_optional():
    for name in ("writer-edit", "writer-read"):
        enabled = [t for t in PRESETS[name] if not t.startswith("#")]
        assert not [t for t in enabled if t.startswith("table_")], name
        assert any(t.startswith("# table_") for t in PRESETS[name]), name


def test_an_uncommented_preset_line_is_its_pattern():
    from nelson_mcp.modules.mcp import parse_tool_lines
    text = "text_read\n# text_set\ntable_*        (table tools: uncomment)\n"
    assert parse_tool_lines(text) == {"text_read", "table_*"}
