# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Filter, sort and aggregate a table without writing to the sheet (#2630).

"Top 10 emitters in 2022" on a 50 000-row sheet used to mean reading
megabytes, sorting the user's table in place, or knowing AGGREGATE. The
calc_query tool reads the needed columns in bulk and hands them here; this
module is plain Python over lists, so it is tested without LibreOffice.
"""

import re

from nelson_mcp.modules.calc.iso_dates import parse_iso, serial

OPS = ("=", "!=", ">", ">=", "<", "<=", "contains", "in", "empty",
       "not_empty")
AGGREGATES = ("sum", "avg", "min", "max", "count")
MAX_LIMIT = 1000
_LETTERS = re.compile(r"^[A-Za-z]{1,3}$")
_ORDERING = (">", ">=", "<", "<=")
# A date in any notation, or the start of an ISO one ("2026-12").
_DATE_LIKE = re.compile(
    r"^(\d{1,4}[./-]\d{1,2}[./-]\d{1,4}|\d{4}-\d{2})$")


class QueryError(ValueError):
    """A query that cannot run, with a reason the agent can act on."""


def column_letter_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def resolve_column(headers, ref):
    """Index of *ref* in *headers*: a header name (case-insensitive), else a
    column letter relative to the table's first column."""
    if isinstance(ref, int) and not isinstance(ref, bool):
        if 0 <= ref < len(headers):
            return ref
        raise QueryError("Column index %d out of range." % ref)
    if not isinstance(ref, str) or not ref.strip():
        raise QueryError("A column must be a header name or a letter.")
    wanted = ref.strip().casefold()
    for i, h in enumerate(headers):
        if str(h).strip().casefold() == wanted:
            return i
    if _LETTERS.match(ref.strip()):
        i = column_letter_index(ref.strip())
        if 0 <= i < len(headers):
            return i
    raise QueryError("No column %r. Headers: %s"
                     % (ref, ", ".join(str(h) for h in headers)))


def _is_empty(v):
    return v is None or (isinstance(v, str) and v == "")


def _number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


class _Date:
    """An ISO date in a condition. Calc stores dates as serial numbers, so
    comparing one as text matched every row or none."""

    def __init__(self, when, null_date):
        self.when = when
        self.serial = serial(when, null_date)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _condition_value(header, op, value, cells, null_date):
    """*value* ready to compare with *cells*. Refuses one that can only give
    a wrong answer, instead of returning no rows or all of them."""
    if op in ("empty", "not_empty"):
        return value
    if op == "in":
        if not isinstance(value, (list, tuple)):
            raise QueryError("'in' needs a list of values.")
        return [_condition_value(header, "=", v, cells, null_date)
                for v in value]
    if not isinstance(value, str) or _number(value) is not None:
        return value
    if op != "contains":
        parsed = parse_iso(value)
        if parsed:
            return _Date(parsed[0], null_date)
    if any(_is_number(c) for c in cells):
        has_text = any(isinstance(c, str) and c and _number(c) is None
                       for c in cells)
        date_like = bool(_DATE_LIKE.match(value.strip()))
        ordering = op in _ORDERING
        if ((date_like or ordering) and not has_text) or (
                date_like and ordering):
            raise QueryError(
                "Column %r holds numbers or dates, so %s %r cannot be "
                "compared. Write a date as 'YYYY-MM-DD' and a number "
                "without separators (1234.56); select a period with >= "
                "and <." % (header, op, value))
    return value


def _matches(cell, op, value):
    if op == "empty":
        return _is_empty(cell)
    if op == "not_empty":
        return not _is_empty(cell)
    if _is_empty(cell):
        return False
    if op == "in":
        return any(_matches(cell, "=", v) for v in value)
    if op == "contains":
        return str(value).casefold() in str(cell).casefold()
    if isinstance(value, _Date):
        if _is_number(cell):
            left, right = float(cell), value.serial
        else:
            parsed = parse_iso(cell)
            if parsed is None:
                return op == "!="
            left, right = parsed[0], value.when
    elif _number(cell) is not None and _number(value) is not None:
        left, right = _number(cell), _number(value)
    elif op in _ORDERING and (_number(cell) is None) != (
            _number(value) is None):
        return False                        # a number and a text: no order
    else:
        left, right = str(cell).casefold(), str(value).casefold()
    if op == "=":
        return left == right
    if op == "!=":
        return left != right
    try:
        return {">": left > right, ">=": left >= right,
                "<": left < right, "<=": left <= right}[op]
    except TypeError:
        return False


def _sort_key(v):
    n = _number(v)
    if _is_empty(v):
        return (2, 0, "")
    if n is not None:
        return (0, n, "")
    return (1, 0, str(v).casefold())


def run_query(headers, rows, where=None, select=None, order_by=None,
              limit=50, group_by=None, aggregate=None,
              null_date=(1899, 12, 30)):
    """Apply the query; returns {columns, rows, matched, returned,
    truncated}. *rows* are lists aligned with *headers*; *null_date* is the
    day the document counts its date serials from."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise QueryError("limit must be a positive integer.")
    limit = min(limit, MAX_LIMIT)

    conditions = []
    for cond in where or []:
        if not isinstance(cond, dict) or "column" not in cond:
            raise QueryError("Each where item needs column and op.")
        op = cond.get("op", "=")
        if op not in OPS:
            raise QueryError("Unknown op %r. Allowed: %s"
                             % (op, ", ".join(OPS)))
        idx = resolve_column(headers, cond["column"])
        cells = [r[idx] for r in rows if idx < len(r)]
        conditions.append((idx, op, _condition_value(
            headers[idx], op, cond.get("value"), cells, null_date)))
    kept = [r for r in rows
            if all(_matches(r[i] if i < len(r) else None, op, v)
                   for i, op, v in conditions)]

    specs = _order_specs(order_by)
    if group_by or aggregate:
        columns, out = _group(headers, kept, group_by or [], aggregate or [])
        out = _sorted(out, columns, specs)
    else:
        # Sort on the full rows: ordering by a column not selected is fine.
        out = _sorted(kept, headers, specs)
        idx = ([resolve_column(headers, c) for c in select] if select
               else list(range(len(headers))))
        columns = [headers[i] for i in idx]
        out = [[r[i] if i < len(r) else None for i in idx] for r in out]

    matched = len(out)
    return {"columns": columns, "rows": out[:limit], "matched": matched,
            "returned": min(matched, limit), "truncated": matched > limit}


def _sorted(rows, columns, specs):
    out = list(rows)
    for col, desc in reversed(specs):
        pos = resolve_column(columns, col)
        empties = [r for r in out
                   if pos >= len(r) or _is_empty(r[pos])]
        filled = [r for r in out
                  if pos < len(r) and not _is_empty(r[pos])]
        filled.sort(key=lambda r: _sort_key(r[pos]), reverse=desc)
        out = filled + empties              # empties last either way
    return out


def _order_specs(order_by):
    if not order_by:
        return []
    items = order_by if isinstance(order_by, list) else [order_by]
    specs = []
    for item in items:
        if isinstance(item, str):
            parts = item.strip().rsplit(" ", 1)
            if len(parts) == 2 and parts[1].lower() in ("asc", "desc"):
                specs.append((parts[0], parts[1].lower() == "desc"))
            else:
                specs.append((item.strip(), False))
        elif isinstance(item, dict) and "column" in item:
            specs.append((item["column"], bool(item.get("desc"))))
        else:
            raise QueryError("order_by items are 'column [asc|desc]' or "
                             "{column, desc}.")
    return specs


def _group(headers, rows, group_by, aggregate):
    keys = [resolve_column(headers, c) for c in group_by]
    aggs = []
    for a in aggregate:
        if not isinstance(a, dict) or a.get("fn") not in AGGREGATES:
            raise QueryError("aggregate items are {column, fn} with fn in %s"
                             % ", ".join(AGGREGATES))
        col = a.get("column")
        idx = resolve_column(headers, col) if col is not None else None
        if idx is None and a["fn"] != "count":
            raise QueryError("%s needs a column." % a["fn"])
        name = a.get("as") or ("%s(%s)" % (a["fn"], headers[idx])
                               if idx is not None else "count")
        aggs.append((a["fn"], idx, name))
    groups = {}
    for r in rows:
        key = tuple(r[i] if i < len(r) else None for i in keys)
        groups.setdefault(key, []).append(r)
    out = []
    for key, members in groups.items():
        row = list(key)
        for fn, idx, _ in aggs:
            nums = ([] if idx is None else
                    [n for n in (_number(m[idx]) for m in members)
                     if n is not None])
            if fn == "count":
                row.append(len(members) if idx is None else
                           sum(1 for m in members if not _is_empty(m[idx])))
            elif not nums:
                row.append(None)
            elif fn == "sum":
                row.append(sum(nums))
            elif fn == "avg":
                row.append(sum(nums) / len(nums))
            elif fn == "min":
                row.append(min(nums))
            else:
                row.append(max(nums))
        out.append(row)
    return [headers[i] for i in keys] + [a[2] for a in aggs], out
