# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Calc sheet management tools.

Each tool is a ToolBase subclass that instantiates CalcBridge and the
appropriate helper class per call using ``ctx.doc``.
"""

import logging

from nelson_mcp.framework.tool_base import ToolBase
from nelson_mcp.framework.tool_merge import (
    merged_parameters, dispatch)
from nelson_mcp.modules.calc.bridge import CalcBridge
from nelson_mcp.modules.calc.manipulator import CellManipulator
from nelson_mcp.modules.calc.analyzer import SheetAnalyzer

logger = logging.getLogger("nelson.calc")


class ListSheets(ToolBase):
    """List all sheet names in the workbook."""

    name = None  # merged
    description = "Lists all sheet names in the workbook."
    parameters = {
        "type": "object",
        "properties": {},
    }
    doc_types = ["calc"]
    tier = "core"
    is_mutation = False

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)

        try:
            result = manipulator.list_sheets()
            return {"status": "ok", "result": result}
        except Exception as e:
            logger.exception("calc_sheet_list failed")
            return {"status": "error", "error": str(e)}


class SwitchSheet(ToolBase):
    """Switch to a specified sheet."""

    name = None  # merged
    intent = "edit"
    description = "Switches to the specified sheet (makes it active)."
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "Name of the sheet to switch to",
            },
        },
        "required": ["sheet_name"],
    }
    doc_types = ["calc"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)
        sheet_name = kwargs["sheet_name"]

        try:
            result = manipulator.switch_sheet(sheet_name)
            return {"status": "ok", "message": result}
        except Exception as e:
            logger.exception("calc_sheet_switch failed")
            return {"status": "error", "error": str(e)}


class CreateSheet(ToolBase):
    """Create a new sheet."""

    name = None  # merged
    intent = "edit"
    description = "Creates a new sheet."
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "New sheet name",
            },
            "position": {
                "type": "integer",
                "description": (
                    "Sheet position (0-based). Appended to end if not "
                    "specified."
                ),
            },
        },
        "required": ["sheet_name"],
    }
    doc_types = ["calc"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)
        sheet_name = kwargs["sheet_name"]
        position = kwargs.get("position")

        try:
            result = manipulator.create_sheet(sheet_name, position=position)
            return {"status": "ok", "message": result}
        except Exception as e:
            logger.exception("calc_sheet_create failed")
            return {"status": "error", "error": str(e)}


class RenameSheet(ToolBase):
    """Rename a sheet."""

    name = None  # merged
    intent = "edit"
    description = (
        "Renames a sheet. LibreOffice rewrites every reference to it "
        "automatically (formulas, cross-sheet references, named ranges, "
        "chart data ranges)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "Current name of the sheet to rename",
            },
            "new_name": {
                "type": "string",
                "description": "New sheet name",
            },
        },
        "required": ["sheet_name", "new_name"],
    }
    doc_types = ["calc"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)
        sheet_name = kwargs["sheet_name"]
        new_name = kwargs["new_name"]

        try:
            result = manipulator.rename_sheet(sheet_name, new_name)
            return {"status": "ok", "message": result}
        except Exception as e:
            logger.exception("calc_sheet_rename failed")
            return {"status": "error", "error": str(e)}


class DeleteSheet(ToolBase):
    """Delete a sheet."""

    name = None  # merged
    intent = "edit"
    description = (
        "Deletes a sheet from the workbook. A workbook must keep at "
        "least one sheet."
    )
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "Name of the sheet to delete",
            },
        },
        "required": ["sheet_name"],
    }
    doc_types = ["calc"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)
        sheet_name = kwargs["sheet_name"]

        try:
            result = manipulator.delete_sheet(sheet_name)
            return {"status": "ok", "message": result}
        except Exception as e:
            logger.exception("calc_sheet_delete failed")
            return {"status": "error", "error": str(e)}


class GetSheetSummary(ToolBase):
    """Return a summary of a sheet."""

    name = None  # merged
    description = (
        "Returns a summary of the active or specified sheet (size, "
        "used cells, column headers, etc.)"
    )
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "Sheet name (active sheet if empty)",
            },
        },
        "required": [],
    }
    doc_types = ["calc"]
    tier = "core"
    is_mutation = False

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        analyzer = SheetAnalyzer(bridge)
        sheet_name = kwargs.get("sheet_name")

        try:
            result = analyzer.get_sheet_summary(sheet_name=sheet_name)
            return {"status": "ok", "result": result}
        except Exception as e:
            logger.exception("calc_sheet_summary failed")
            return {"status": "error", "error": str(e)}


class CreateChart(ToolBase):
    """Create a chart from data."""

    name = None  # merged
    intent = "edit"
    description = (
        "Creates a chart from data. Supports bar, column, line, pie, "
        "or scatter charts."
    )
    parameters = {
        "type": "object",
        "properties": {
            "data_range": {
                "type": "string",
                "description": "Range for chart data (e.g. A1:B10)",
            },
            "chart_type": {
                "type": "string",
                "enum": ["bar", "line", "pie", "scatter", "column"],
                "description": ("Chart type. As in Excel: 'column' draws "
                                "vertical bars, 'bar' horizontal ones."),
            },
            "title": {
                "type": "string",
                "description": "Chart title",
            },
            "position": {
                "type": "string",
                "description": "Cell where chart will be placed (e.g. E1)",
            },
            "has_header": {
                "type": "boolean",
                "description": (
                    "Is first row/column a label? Default: true"
                ),
            },
            "sheet_name": {
                "type": "string",
                "description": (
                    "Sheet to place the chart on (default: the sheet named "
                    "in position, else the active sheet). The data can be "
                    "on another sheet: qualify data_range, e.g. "
                    "'Data Sheet'.A1:B5."
                ),
            },
            "has_legend": {
                "type": "boolean",
                "description": (
                    "Show the legend (default: yes for more than one series "
                    "and for pie charts)."),
            },
        },
        "required": ["data_range", "chart_type"],
    }
    doc_types = ["calc"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        bridge = CalcBridge(ctx.doc)
        manipulator = CellManipulator(bridge)
        data_range = kwargs["data_range"]
        chart_type = kwargs["chart_type"]
        title = kwargs.get("title")
        position = kwargs.get("position")
        has_header = kwargs.get("has_header", True)

        try:
            result = manipulator.create_chart(
                data_range, chart_type,
                title=title, position=position, has_header=has_header,
                sheet_name=kwargs.get("sheet_name"),
                has_legend=kwargs.get("has_legend"),
            )
            return {"status": "ok", **result}
        except Exception as e:
            logger.exception("calc_chart_create failed")
            return {"status": "error", "error": _error_text(e)}


def _error_text(e):
    """A non-empty message: UNO exceptions often stringify to "" (#32)."""
    text = str(e) or getattr(e, "Message", "") or ""
    return text or "%s raised with no message" % type(e).__name__


class CalcSheet(ToolBase):
    """Manage the sheets of a Calc workbook."""

    _IMPL = {
        "list": ListSheets,
        "summary": GetSheetSummary,
        "create": CreateSheet,
        "rename": RenameSheet,
        "delete": DeleteSheet,
        "switch": SwitchSheet,
    }

    name = "calc_sheet"
    aliases = {
        "calc_sheet_list": {"action": "list"},
        "calc_sheet_summary": {"action": "summary"},
        "calc_sheet_create": {"action": "create"},
        "calc_sheet_rename": {"action": "rename"},
        "calc_sheet_delete": {"action": "delete"},
        "calc_sheet_switch": {"action": "switch"},
        "list_sheets": {"action": "list"},
        "get_sheet_summary": {"action": "summary"},
        "create_sheet": {"action": "create"},
        "rename_sheet": {"action": "rename"},
        "delete_sheet": {"action": "delete"},
        "switch_sheet": {"action": "switch"},
    }
    intent = "edit"
    description = (
        "Manage the sheets of a Calc workbook: list them, summarise one, "
        "create, rename, delete, or switch to one. Renaming rewrites "
        "every reference to the sheet automatically."
    )
    parameters = merged_parameters(_IMPL, "What to do with the sheet(s).")
    doc_types = ["calc"]

    def detects_mutation(self, **kwargs):
        return kwargs.get("action") not in ("list", "summary")

    def execute(self, ctx, **kwargs):
        return dispatch(self._IMPL, ctx, kwargs.pop("action", None), kwargs)
