# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""CSV values with a decimal comma or point, and DD.MM.YYYY dates."""

import datetime

import pytest

from nelson_mcp.modules.calc.csv_values import (
    decimal_separators, dotted_date, number, read_rows)


def values(csv_data, given=None):
    rows = read_rows(csv_data)
    seps, notes = decimal_separators(rows, given)
    return [[number(c, seps[i]) for i, c in enumerate(r)]
            for r in rows], notes


def test_german_bank_export():
    got, notes = values("Betrag;Saldo\n1.234,56;1.234\n-50,00;2.000\n")
    assert got[1:] == [[1234.56, 1234.0], [-50.0, 2000.0]]
    assert notes == []


def test_comma_file_with_quoted_german_amounts():
    got, _ = values('Name,Amount\nA,"-1.234,56"\nB,"12,5"\n')
    assert [r[1] for r in got[1:]] == [-1234.56, 12.5]


def test_decimal_point_and_english_grouping():
    got, _ = values('Name,Amount\nA,"1,234.56"\nB,12.5\nC,"1,234"\nD,1e3\n')
    assert [r[1] for r in got[1:]] == [1234.56, 12.5, 1234.0, 1000.0]


@pytest.mark.parametrize("line, columns", [
    ("01.12.2026;Rent;-1.200,50\n02.12.2026;Food;-3,20", 3),
    ("a;b;c\n1;2;3", 3), ("a,b\n1;x,2", 2), ('a,"b;c"\n1,2', 2),
])
def test_delimiter(line, columns):
    assert {len(r) for r in read_rows(line)} == {columns}


def test_a_column_mixing_both_notations_is_refused():
    with pytest.raises(ValueError, match="decimal_separator"):
        values("Text;Betrag\nA;1.234,56\nB;12.50")
    got, _ = values("Text;Betrag\nA;1.234,56\nB;12.50", given=",")
    assert [r[1] for r in got[1:]] == [1234.56, None]


def test_columns_may_differ():
    got, _ = values("Betrag;Version\n1,50;2.5\n")
    assert got[1] == [1.5, 2.5]


def test_ambiguous_numbers_are_reported():
    got, notes = values("Betrag\n1.234\n5.678")
    assert got[1] == [1.234] and "1.234 was read as 1.234" in notes[0]
    got, notes = values("Betrag\n1.234\n5.678", given=",")
    assert got[1] == [1234.0] and notes == []


@pytest.mark.parametrize("text, expected", [
    ("01.12.2026", datetime.datetime(2026, 12, 1)),
    ("1.2.2026", datetime.datetime(2026, 2, 1)),
    ("31.02.2026", None), ("01.12.26", None), ("12/01/2026", None),
    ("1.234", None),
])
def test_dotted_dates(text, expected):
    assert dotted_date(text) == expected
