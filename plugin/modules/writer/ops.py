# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Writer helper operations used by tools.

Low-level UNO helpers for paragraph navigation, selection ranges,
and text cursor manipulation. Tools delegate here rather than
duplicating UNO details.
"""

import logging

log = logging.getLogger("nelson.writer")


def find_paragraph_for_range(anchor, para_ranges, text_obj):
    """Return the 0-based paragraph index that contains *anchor*.

    Iterates *para_ranges* and uses ``compareRegionStarts`` on
    *text_obj* to locate the paragraph whose start/end brackets
    the anchor's start position.

    Returns 0 if no match is found.
    """
    try:
        match_start = anchor.getStart()
        for i, para in enumerate(para_ranges):
            try:
                cmp_start = text_obj.compareRegionStarts(
                    match_start, para.getStart()
                )
                cmp_end = text_obj.compareRegionStarts(
                    match_start, para.getEnd()
                )
                if cmp_start <= 0 and cmp_end >= 0:
                    return i
            except Exception:
                continue
    except Exception:
        log.debug("find_paragraph_for_range: failed", exc_info=True)
    return 0


def get_selection_range(model):
    """Return ``(start_offset, end_offset)`` character positions of the
    current selection (or cursor insertion point).

    Returns ``(0, 0)`` on error or when no text range is available.
    """
    try:
        sel = model.getCurrentController().getSelection()
        if not sel or sel.getCount() == 0:
            rng = model.getCurrentController().getViewCursor()
        else:
            rng = sel.getByIndex(0)

        if not rng or not hasattr(rng, "getStart") or not hasattr(rng, "getEnd"):
            return (0, 0)

        # Measured as text_find measures, so a selection in a table cell
        # gets offsets from the top of the body too.
        text = model.getText()
        layout = body_offsets(text)
        owner = rng.getText()
        start_offset = body_offset(text, owner.createTextCursorByRange(
            rng.getStart()), layout)
        end_offset = body_offset(text, owner.createTextCursorByRange(
            rng.getEnd()), layout)
        if start_offset is None or end_offset is None:
            return (0, 0)
        return (start_offset, end_offset)
    except Exception:
        log.debug("get_selection_range: failed", exc_info=True)
        return (0, 0)


# goRight(nCount, bExpand) takes a short; max 32767 per call.
_GO_RIGHT_CHUNK = 8192


def get_text_cursor_at_range(model, start, end, cells=True):
    """Create a text cursor that selects the character range ``[start, end)``.

    Offsets are the ones text_find and the selection report: the length of
    the body text before a point, as getString() counts it. That count
    includes table cells and tracked deletions but not equations and other
    objects anchored as characters, while goRight() steps over those too:
    moving goRight(start) from the top drifted one character per object,
    which is the "range coordinate mismatch" of docs/known-issues.md.
    The positions are found by measuring instead; see position_at.

    A range inside one table cell selects that text in the cell. A range
    whose ends lie in different texts (from the body into a table, or
    across cells) takes the whole table, as does any table range when
    *cells* is false: a cursor cannot cross from one text to another.

    Returns ``None`` on error or invalid range.
    """
    try:
        doc_len = _doc_length(model)
        start = max(0, min(start, doc_len))
        end = max(0, min(end, doc_len))
        if start > end:
            start, end = end, start
        text = model.getText()
        layout = body_offsets(text)
        first = position_at(text, layout, start, cells=cells)
        last = position_at(text, layout, end, at_end=True, cells=cells)
        if cells and first.getText() != last.getText():
            first = position_at(text, layout, start, cells=False)
            last = position_at(text, layout, end, at_end=True, cells=False)
        owner = first.getText()
        cursor = owner.createTextCursorByRange(first)
        cursor.gotoRange(last, True)
        return cursor
    except Exception:
        log.debug("get_text_cursor_at_range: failed", exc_info=True)
        return None


def body_offsets(text):
    """[[element, is_table, start, end, run]] for *text*, in text_find offsets.

    *text* is the body or a table cell. A paragraph spans its getString()
    and is followed by a break. A table's span is measured: the text from
    its start to the paragraph after it. Tables with no paragraph between
    them form one run and share that span; *run* holds what cell offsets
    are worked out from (see table_cells), None for a paragraph.

    The break's length is measured too, never assumed: a cursor's
    getString() writes it as the platform's line end, one character
    ("\\n") on Linux and macOS, two ("\\r\\n") on Windows.
    """
    layout = []
    enum = text.createEnumeration()
    offset = 0
    brk = None
    prev_end = None
    run = []
    while enum.hasMoreElements():
        el = enum.nextElement()
        if _is_table(el):
            if not run and prev_end is not None:
                if brk is None:
                    brk = paragraph_break_length(text)
                offset = prev_end + brk
            entry = [el, True, offset, offset, None]
            layout.append(entry)
            run.append(entry)
            continue
        if run:
            if brk is None:
                brk = paragraph_break_length(text)
            offset = _close_run(text, run, el.getStart(), brk)
            run = []
        elif prev_end is not None:
            if brk is None:
                brk = _span(text, prev.getEnd(), el.getStart())
            offset = prev_end + brk
        end = offset + len(el.getString())
        layout.append([el, False, offset, end, None])
        prev, prev_end = el, end
    if run:
        _close_run(text, run, None, 0)
    return layout


def _close_run(text, run, next_start, brk):
    """Measure a run of tables; return the offset of what follows it."""
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    if next_start is None:
        cursor.gotoEnd(True)
    else:
        cursor.gotoRange(next_start, True)
    full = cursor.getString()
    begin = run[0][2]
    tables = full[begin:len(full) - brk]
    shared = {"text": tables, "base": begin,
              "tables": [entry[0] for entry in run], "cells": None}
    for entry in run:
        entry[3] = begin + len(tables)
        entry[4] = shared
    return len(full)


def table_cells(run):
    """[(start, end, cell)] for every cell of a run of tables, in offsets.

    The run's text is what a body cursor reads across the tables: each
    cell's text in getCellNames() order, each paragraph followed by a
    break, plus an empty paragraph for each place a merged cell covers.
    So every cell is looked for in turn, skipping only line ends. Should
    the text not read that way, the list is empty and callers keep the
    table whole, as they did before cells were addressable.
    """
    if run["cells"] is not None:
        return run["cells"]
    found = []
    text, base, pos = run["text"], run["base"], 0
    try:
        for table in run["tables"]:
            for name in table.getCellNames():
                cell = table.getCellByName(name)
                own = _measure_all(cell)
                while not text.startswith(own, pos) \
                        and pos < len(text) and text[pos] in "\r\n":
                    pos += 1
                if not text.startswith(own, pos):
                    raise ValueError("cell %s not where expected" % name)
                found.append((base + pos, base + pos + len(own), cell))
                pos += len(own)
        if text[pos:].strip("\r\n"):
            raise ValueError("text left after the last cell")
    except Exception:
        log.debug("table_cells: cells not mapped", exc_info=True)
        found = []
    run["cells"] = found
    return found


def body_offset(text, point, layout=None):
    """The text_find offset of *point* in *text*, or None.

    A point in a table cell is measured in the cell and added to the
    cell's start, nested tables included. A point elsewhere (a frame, a
    header, a footnote) has no offset in the body: None.
    """
    owner = point.getText()
    if owner == text:
        return _measure(text, point.getStart())
    try:
        table = point.getPropertyValue("TextTable")
        cell = point.getPropertyValue("Cell")
    except Exception:
        return None
    if table is None or cell is None:
        return None
    found = _cell_start(text, layout if layout is not None
                        else body_offsets(text),
                        table.getName(), cell.getPropertyValue("CellName"))
    if found is None:
        return None
    base, mapped = found
    if not mapped:
        return base
    return base + _measure(owner, point.getStart())


def _cell_start(text, layout, table_name, cell_name, depth=0):
    """(offset, mapped) where the named cell starts in *text*, or None.

    Nested tables are searched too. When the cells of its table cannot be
    mapped (see table_cells), the offset is the table's own start and
    *mapped* is false: callers then keep the table whole.
    """
    if depth > 8:
        return None
    for el, is_table, t_start, _e, run in layout:
        if not is_table:
            continue
        cells = table_cells(run)
        names = {t.getName() for t in run["tables"]}
        if table_name in names:
            if not cells:
                return t_start, False
            for start, _end, cell in cells:
                if cell.getPropertyValue("CellName") == cell_name \
                        and _table_name(cell) == table_name:
                    return start, True
            continue
        for start, _end, cell in cells:
            if _has_table(cell):
                inner = _cell_start(cell, body_offsets(cell), table_name,
                                    cell_name, depth + 1)
                if inner is not None:
                    return start + inner[0], inner[1]
    return None


def paragraph_break_length(text):
    """How many characters a cursor's getString() gives a paragraph break.

    Measured between the first two adjacent paragraphs; a body with no
    such pair has no break to count, so the platform's line end is only a
    placeholder there.
    """
    enum = text.createEnumeration()
    prev = None
    while enum.hasMoreElements():
        el = enum.nextElement()
        if _is_table(el):
            prev = None
            continue
        if prev is not None:
            return _span(text, prev.getEnd(), el.getStart())
        prev = el
    import os
    return len(os.linesep)


def _span(text, a, b):
    cursor = text.createTextCursorByRange(a)
    cursor.gotoRange(b, True)
    return len(cursor.getString())


def position_at(text, layout, offset, at_end=False, cells=True):
    """A text range at *offset* (see body_offsets).

    An offset inside a table cell lands in that cell, nested tables
    included. With *cells* false, or where the cells cannot be mapped, an
    offset inside a table snaps outside it, so the table is kept whole: a
    start to the end of the paragraph before it, an end to the start of
    the paragraph after it. With *at_end*, objects sitting right at the
    offset are taken in (the end of a range includes them).
    """
    if not layout:
        return text.getStart()
    for i, (el, is_table, s, e, run) in enumerate(layout):
        if is_table and s <= offset <= e:
            if cells:
                for c_start, c_end, cell in table_cells(run):
                    if c_start <= offset <= c_end:
                        return position_at(cell, body_offsets(cell),
                                           offset - c_start, at_end)
            if at_end:
                nxt = next((x for x in layout[i + 1:] if not x[1]), None)
                return nxt[0].getStart() if nxt else text.getEnd()
            prev = next((x for x in reversed(layout[:i]) if not x[1]), None)
            return prev[0].getEnd() if prev else text.getStart()
        if not is_table and s <= offset <= e:
            return _inside(text, el, offset - s, at_end)
    return text.getEnd()


def _is_table(element):
    try:
        return element.supportsService("com.sun.star.text.TextTable")
    except Exception:
        return False


def _has_table(cell):
    enum = cell.createEnumeration()
    while enum.hasMoreElements():
        if _is_table(enum.nextElement()):
            return True
    return False


def _table_name(cell):
    try:
        return cell.createTextCursor().getPropertyValue("TextTable").getName()
    except Exception:
        return None


def _measure_all(text):
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    cursor.gotoEnd(True)
    return cursor.getString()


def _inside(text, para, k, at_end):
    """The point *k* characters (getString count) into *para*."""
    cursor = text.createTextCursorByRange(para.getStart())
    # Objects add steps but no characters, so stepping the characters still
    # missing never overshoots: repeat until the count is reached.
    got = 0
    for _ in range(10000):              # a pass short only by objects
        if got >= k or not cursor.goRight(
                min(k - got, _GO_RIGHT_CHUNK), True):
            break
        got = len(cursor.getString())
    if at_end:
        while True:
            probe = text.createTextCursorByRange(cursor)
            if not probe.goRight(1, True) or len(probe.getString()) != k \
                    or text.compareRegionEnds(probe, para.getEnd()) < 0:
                break
            cursor = probe
    end = cursor.getEnd()
    return text.createTextCursorByRange(end)


def _measure(text, point):
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    cursor.gotoRange(point, True)
    return len(cursor.getString())


def _doc_length(model):
    """Return total character length of the document body text."""
    try:
        text = model.getText()
        cursor = text.createTextCursor()
        cursor.gotoStart(False)
        cursor.gotoEnd(True)
        return len(cursor.getString())
    except Exception:
        return 0
