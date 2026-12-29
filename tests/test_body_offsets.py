# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""body_offsets() measures the paragraph break instead of assuming it.

A cursor's getString() writes a break as the platform's line end: one
character on Linux, two on Windows. Offsets once assumed one everywhere,
so on Windows every range drifted a character per paragraph.
"""

import pytest

from nelson_mcp.modules.writer.ops import body_offsets


class _Para:
    def __init__(self, full, start, end):
        self._full, self._start, self._end = full, start, end

    def supportsService(self, name):
        return name == "com.sun.star.text.Paragraph"

    def getString(self):
        return self._full[self._start:self._end]

    def getStart(self):
        return self._start

    def getEnd(self):
        return self._end


class _Cursor:
    def __init__(self, full, at=0):
        self._full, self._a, self._b = full, at, at

    def gotoStart(self, expand):
        self._a = self._b = 0

    def gotoRange(self, point, expand):
        self._b = point
        if not expand:
            self._a = point

    def getString(self):
        a, b = sorted((self._a, self._b))
        return self._full[a:b]


class _Text:
    """A body of plain paragraphs joined by *sep*, positions as ints."""

    def __init__(self, paragraphs, sep):
        self.full = sep.join(paragraphs)
        self.paras = []
        pos = 0
        for p in paragraphs:
            self.paras.append(_Para(self.full, pos, pos + len(p)))
            pos += len(p) + len(sep)

    def createEnumeration(self):
        items = iter(self.paras)

        class _Enum:
            def __init__(self):
                self._next = next(items, None)

            def hasMoreElements(self):
                return self._next is not None

            def nextElement(self):
                cur, self._next = self._next, next(items, None)
                return cur
        return _Enum()

    def createTextCursor(self):
        return _Cursor(self.full)

    def createTextCursorByRange(self, point):
        return _Cursor(self.full, point)


@pytest.mark.parametrize("sep", ["\n", "\r\n"])
def test_offsets_match_the_cursor_count(sep):
    text = _Text(["Alpha", "Beta", "Gamma"], sep)
    layout = body_offsets(text)
    for el, is_table, start, end, _run in layout:
        assert not is_table
        # The offset of a paragraph is what text_find measures: the length
        # of the cursor's string from the top of the body to its start.
        assert text.full[start:end] == el.getString()
        assert start == len(text.full[:el.getStart()])
