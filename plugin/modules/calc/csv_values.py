# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Reads the values of a CSV whose numbers may use a decimal comma.

A German bank export writes 1.234,56 and 01.12.2026. Read with float() alone,
the first stayed text and was left out of every sum, and 1.234 became 1.234
instead of 1234. The notation is worked out per column; a column that mixes
both is refused rather than guessed. No UNO here.
"""

import csv
import datetime
import io
import re

_DECIMAL = {
    # Certain evidence for each separator. 1.234 and 1,234 are not: they may
    # be a decimal number or a grouped one.
    ",": re.compile(r"^[+-]?(\d{1,3}(\.\d{3})+,\d+|\d{1,3}(\.\d{3}){2,}"
                    r"|\d+,(\d{1,2}|\d{4,})|(0|\d{4,}),\d{3})$"),
    ".": re.compile(r"^[+-]?(\d{1,3}(,\d{3})+\.\d+|\d{1,3}(,\d{3}){2,}"
                    r"|\d+\.(\d{1,2}|\d{4,})|(0|\d{4,})\.\d{3})$"),
}
_AMBIGUOUS = re.compile(r"^[+-]?[1-9]\d{0,2}[.,]\d{3}$")
_GROUPED = {
    ",": re.compile(r"^[+-]?\d{1,3}(\.\d{3})+(,\d+)?$"),
    ".": re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$"),
}
_PLAIN_COMMA = re.compile(r"^[+-]?\d+,\d+$")
_DOTTED_DATE = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")


def read_rows(csv_data):
    """Rows of *csv_data*, split at semicolons or commas."""
    def rows(delimiter):
        return list(csv.reader(io.StringIO(csv_data), delimiter=delimiter))

    first_line = csv_data.split("\n")[0]
    if ";" not in first_line:
        return rows(",")
    # Semicolons that split every row alike are the delimiter, even when
    # commas occur too: 01.12.2026;Rent;-1.200,50
    split = rows(";")
    widths = {len(r) for r in split if r}
    if "," not in first_line or (len(widths) == 1 and widths != {1}):
        return split
    return rows(",")


def decimal_separators(rows, given=None):
    """(separator per column, notes). A column's separator is "," or ".", or
    None when nothing in it or in the rest of the file settles it. Raises
    ValueError for a column that uses both."""
    width = max((len(r) for r in rows), default=0)
    if given:
        return [given] * width, []
    found, unclear = [], {}
    for col in range(width):
        cells = [r[col].strip() for r in rows if col < len(r)]
        seen = {sep: next((c for c in cells if pattern.match(c)), None)
                for sep, pattern in _DECIMAL.items()}
        if seen[","] and seen["."]:
            raise ValueError(
                "Column %d mixes decimal comma (%s) and decimal point (%s). "
                "Nothing was imported. Correct the values, or pass "
                "decimal_separator."
                % (col + 1, seen[","], seen["."]))
        found.append("," if seen[","] else "." if seen["."] else None)
        example = next((c for c in cells if _AMBIGUOUS.match(c)), None)
        if example and found[col] is None:
            unclear[col] = example
    elsewhere = set(found) - {None}
    notes = []
    for col, example in unclear.items():
        if len(elsewhere) == 1:
            found[col] = next(iter(elsewhere))
        else:
            value = number(example, None)
            notes.append(
                "Column %d: %s was %s; pass decimal_separator if that is "
                "wrong." % (col + 1, example, "kept as text" if value is None
                            else "read as %s" % value))
    return found, notes


def number(text, decimal):
    """float value of *text* written with *decimal*, or None for a text."""
    text = text.strip()
    if decimal and _GROUPED[decimal].match(text):
        group = "." if decimal == "," else ","
        return float(text.replace(group, "").replace(decimal, "."))
    if decimal == ",":
        if _PLAIN_COMMA.match(text):
            return float(text.replace(",", "."))
        if "." in text:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def dotted_date(text):
    """datetime of a DD.MM.YYYY date, else None. Dots with a four-digit year
    at the end are day-first everywhere, unlike 01/12/2026."""
    m = _DOTTED_DATE.match(text.strip())
    if not m:
        return None
    day, month, year = (int(g) for g in m.groups())
    try:
        return datetime.datetime(year, month, day)
    except ValueError:
        return None
