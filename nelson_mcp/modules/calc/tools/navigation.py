# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Calc navigation tools: named ranges, data regions, sheet overview."""

import logging

from nelson_mcp.framework.tool_base import ToolBase
from nelson_mcp.modules.calc.address_utils import index_to_column

log = logging.getLogger("nelson.calc")


def _range_address_str(ra):
    """Convert a RangeAddress to 'Sheet.A1:D10' style."""
    return "%s%d:%s%d" % (
        index_to_column(ra.StartColumn), ra.StartRow + 1,
        index_to_column(ra.EndColumn), ra.EndRow + 1,
    )


class ListNamedRanges(ToolBase):
    """List all named ranges in the spreadsheet."""

    name = "calc_named_range_list"
    aliases = ["list_named_ranges"]
    intent = "navigate"
    description = (
        "List all named ranges defined in the Calc spreadsheet. "
        "Returns name, formula/content, and range address."
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }
    doc_types = ["calc"]
    is_mutation = False

    def execute(self, ctx, **kwargs):
        doc = ctx.doc
        try:
            named_ranges = doc.NamedRanges
            result = []
            for name in named_ranges.getElementNames():
                nr = named_ranges.getByName(name)
                entry = {"name": name}
                try:
                    entry["content"] = nr.getContent()
                except Exception:
                    pass
                try:
                    ra = nr.getReferredCells().getRangeAddress()
                    entry["range"] = _range_address_str(ra)
                except Exception:
                    pass
                result.append(entry)
            return {
                "status": "ok",
                "named_ranges": result,
                "count": len(result),
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}


class GetSheetOverview(ToolBase):
    """Get an overview of a sheet's data regions and structure."""

    name = "calc_sheet_overview"
    aliases = ["get_sheet_overview"]
    intent = "navigate"
    description = (
        "Get an overview of a Calc sheet: used area, column headers with "
        "each column's type and filled count, a few sample rows, data "
        "regions, charts, merged cells, and annotations count. Start here "
        "before reading a large sheet; use calc_query to filter or "
        "aggregate it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "sheet_name": {
                "type": "string",
                "description": "Sheet name (active sheet if omitted).",
            },
        },
        "required": [],
    }
    doc_types = ["calc"]
    is_mutation = False

    def execute(self, ctx, **kwargs):
        doc = ctx.doc
        try:
            sheet_name = kwargs.get("sheet_name")
            if sheet_name:
                sheets = doc.getSheets()
                if not sheets.hasByName(sheet_name):
                    return {"status": "error",
                            "message": "Sheet not found: %s" % sheet_name}
                sheet = sheets.getByName(sheet_name)
            else:
                controller = doc.getCurrentController()
                sheet = controller.getActiveSheet()

            result = {"status": "ok", "sheet": sheet.getName()}

            # Used area via cursor
            try:
                cursor = sheet.createCursor()
                cursor.gotoStartOfUsedArea(False)
                cursor.gotoEndOfUsedArea(True)
                ra = cursor.getRangeAddress()
                result["used_area"] = _range_address_str(ra)
                result["used_rows"] = ra.EndRow - ra.StartRow + 1
                result["used_cols"] = ra.EndColumn - ra.StartColumn + 1
            except Exception:
                result["used_area"] = None
                ra = None

            if ra is not None:
                try:
                    result.update(_columns_profile(sheet, ra))
                except Exception:
                    pass

            # Charts
            try:
                charts = sheet.getCharts()
                result["chart_count"] = charts.getCount()
                result["charts"] = list(charts.getElementNames())
            except Exception:
                result["chart_count"] = 0

            # Annotations
            try:
                result["annotation_count"] = sheet.getAnnotations().getCount()
            except Exception:
                result["annotation_count"] = 0

            # Merged cells - count via querying
            try:
                merge_count = 0
                if hasattr(cursor, "getMergedArea"):
                    # Iterate used area to find merges
                    pass  # expensive, skip for overview
                result["has_merges"] = sheet.getPropertyValue("HasMergedCells") if hasattr(sheet, "getPropertyValue") else None
            except Exception:
                pass

            # Draw page (shapes on sheet)
            try:
                dp = sheet.DrawPage
                result["shape_count"] = dp.getCount()
            except Exception:
                result["shape_count"] = 0

            return result
        except Exception as e:
            return {"status": "error", "error": str(e)}


_PROFILE_COLS = 79
_PROFILE_ROWS = 10000
_SAMPLE_ROWS = 5


def _columns_profile(sheet, ra):
    """Headers, per-column type and filled count, and sample rows (#2630).

    Reads the first row of the used area as headers and profiles up to
    10 000 rows below it, in one getDataArray call.
    """
    from nelson_mcp.modules.calc.address_utils import index_to_column

    last_col = min(ra.EndColumn, ra.StartColumn + _PROFILE_COLS - 1)
    last_row = min(ra.EndRow, ra.StartRow + _PROFILE_ROWS)
    data = sheet.getCellRangeByPosition(
        ra.StartColumn, ra.StartRow, last_col, last_row).getDataArray()
    if not data:
        return {}
    headers, body = list(data[0]), data[1:]
    columns = []
    for i, header in enumerate(headers):
        values = [row[i] for row in body if row[i] != ""]
        numbers = sum(1 for v in values if isinstance(v, float))
        kind = ("empty" if not values else
                "number" if numbers == len(values) else
                "text" if numbers == 0 else "mixed")
        columns.append({
            "column": index_to_column(ra.StartColumn + i),
            "header": header if header != "" else None,
            "type": kind,
            "filled": len(values),
        })
    profile = {
        "columns": columns,
        "sample_rows": [[None if v == "" else v for v in row]
                        for row in body[:_SAMPLE_ROWS]],
    }
    total_rows = ra.EndRow - ra.StartRow
    if total_rows > _PROFILE_ROWS:
        profile["profiled_rows"] = _PROFILE_ROWS
    if ra.EndColumn > last_col:
        profile["profiled_columns"] = _PROFILE_COLS
    return profile
