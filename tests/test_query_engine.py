# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""calc_query engine (#2630)."""

import pytest

from nelson_mcp.modules.calc.query_engine import QueryError, run_query

H = ["country", "year", "iso_code", "co2"]
ROWS = [
    ["China", 2022.0, "CHN", 11711.808],
    ["World", 2022.0, "", 37149.8],
    ["United States", 2022.0, "USA", 5055.403],
    ["India", 2022.0, "IND", 2831.132],
    ["China", 2021.0, "CHN", 11472.0],
    ["Czechia", 2022.0, "CZE", "95.1"],      # a number stored as text
    ["Nowhere", 2022.0, "NWH", ""],
]


def test_top_emitters():
    res = run_query(H, ROWS,
                    where=[{"column": "year", "op": "=", "value": 2022},
                           {"column": "iso_code", "op": "not_empty"}],
                    select=["country", "co2"], order_by="co2 desc", limit=3)
    assert res["rows"] == [["China", 11711.808], ["United States", 5055.403],
                           ["India", 2831.132]]
    assert res["matched"] == 5 and res["truncated"] is True


def test_text_numbers_compare_as_numbers_and_empties_sort_last():
    res = run_query(H, ROWS, where=[{"column": "co2", "op": ">", "value": 90}],
                    select=["country"], order_by={"column": "co2"}, limit=10)
    assert res["rows"][0] == ["Czechia"]
    res = run_query(H, ROWS, select=["country", "co2"],
                    order_by="co2 desc", limit=10)
    assert res["rows"][-1] == ["Nowhere", ""]


def test_group_by_and_aggregates():
    res = run_query(H, ROWS, group_by=["country"],
                    aggregate=[{"column": "co2", "fn": "sum"},
                               {"fn": "count"}],
                    order_by="sum(co2) desc", limit=2)
    assert res["columns"] == ["country", "sum(co2)", "count"]
    assert res["rows"][0] == ["World", 37149.8, 1]
    assert res["rows"][1] == ["China", 23183.808, 2]


def test_columns_by_letter_and_case_insensitive_names():
    res = run_query(H, ROWS, where=[{"column": "A", "op": "contains",
                                     "value": "unit"}],
                    select=["COUNTRY", "d"])
    assert res["rows"] == [["United States", 5055.403]]


def test_in_operator():
    res = run_query(H, ROWS, where=[{"column": "iso_code", "op": "in",
                                     "value": ["CHN", "IND"]}],
                    select=["country"])
    assert len(res["rows"]) == 3


@pytest.mark.parametrize("kwargs, message", [
    ({"where": [{"column": "nope", "op": "="}]}, "Headers: country"),
    ({"where": [{"column": "year", "op": "~"}]}, "Allowed:"),
    ({"limit": 0}, "positive"),
    ({"aggregate": [{"column": "co2", "fn": "median"}]}, "fn in"),
])
def test_errors_say_what_is_allowed(kwargs, message):
    with pytest.raises(QueryError, match=message):
        run_query(H, ROWS, **kwargs)


def test_limit_is_capped():
    res = run_query(H, ROWS * 300, limit=5000)
    assert res["returned"] == 1000


# 46327 = 2026-11-01, 46357 = 2026-12-01, 46387 = 2026-12-31
DATED = [[46327.0, "Rent", -1200.5], [46357.0, "Rent", -1200.5],
         [46357.604, "Food", -20.0], [46387.0, "Food", -30.0]]


def _dated(op, value, rows=DATED, **kw):
    return run_query(["Date", "What", "Amount"], rows, where=[
        {"column": "Date", "op": op, "value": value}], **kw)["matched"]


@pytest.mark.parametrize("op, value, matched", [
    (">=", "2026-12-01", 3), ("<", "2026-12-01", 1), ("=", "2026-12-01", 1),
    ("!=", "2026-12-01", 3), (">", "2026-12-01 14:00", 2), (">=", 46357, 3),
    ("in", ["2026-11-01", "2026-12-31"], 2),
])
def test_iso_dates_compare_with_date_cells(op, value, matched):
    assert _dated(op, value) == matched


def test_dates_follow_the_null_date_of_the_document():
    rows = [[r[0] - 1462] + r[1:] for r in DATED]
    assert _dated(">=", "2026-12-01", rows, null_date=(1904, 1, 1)) == 3


@pytest.mark.parametrize("op, value", [
    (">=", "01.12.2026"), ("=", "01.12.2026"), ("<", "12/01/2026"),
    ("contains", "2026-12"), (">", "last month"), ("in", ["01.12.2026"]),
])
def test_a_date_that_cannot_match_is_refused(op, value):
    with pytest.raises(QueryError, match="YYYY-MM-DD"):
        _dated(op, value)


def test_dates_stored_as_text():
    rows = [["2026-11-30", "", 1.0], ["2026-12-01", "", 1.0],
            ["01.12.2026", "", 1.0], [46357.0, "", 1.0]]
    assert _dated(">=", "2026-12-01", rows) == 2


def test_text_has_no_order_against_a_number():
    rows = [["", "", "1.234,56"], ["", "", 200.0], ["", "", 5.0]]
    res = run_query(["Date", "What", "Amount"], rows, where=[
        {"column": "Amount", "op": ">", "value": 100}])
    assert res["matched"] == 1


def test_text_filters_still_work_in_mixed_columns():
    rows = [["2026-12-A", "", 1.0], [7.0, "", 1.0]]
    assert _dated("contains", "2026-12", rows) == 1
    assert _dated("=", "n/a", rows) == 0
