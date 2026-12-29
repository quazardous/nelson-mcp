# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Template fields set by name (GitHub #62), on a fake document."""

import pytest

from nelson_mcp.modules.writer import fields as fl


class _Props:
    def __init__(self, **values):
        self.values = dict(values)
        self.writes = []

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        self.writes.append((name, value))
        self.values[name] = value


class _Master(_Props):
    pass


class _Field(_Props):
    def __init__(self, service, master=None, **values):
        super().__init__(**values)
        self.service, self.master = service, master

    def supportsService(self, name):
        return name == self.service

    def getTextFieldMaster(self):
        return self.master

    def getPresentation(self, _):
        return self.master.values["Content"]


class _Enum:
    def __init__(self, items):
        self.items = list(items)

    def hasMoreElements(self):
        return bool(self.items)

    def nextElement(self):
        return self.items.pop(0)


class _Doc:
    def __init__(self, fields, masters):
        self.fields, self.masters = fields, masters
        self.refreshed = 0
        doc = self

        class _Fields:
            def createEnumeration(self):
                return _Enum(doc.fields)

            def refresh(self):
                doc.refreshed += 1
        self._fields = _Fields()

        class _Masters:
            def getElementNames(self):
                return ["com.sun.star.text.fieldmaster.User." + n
                        for n in doc.masters]

            def getByName(self, full):
                return doc.masters[full.rsplit(".", 1)[1]]
        self._masters = _Masters()

    def getTextFields(self):
        return self._fields

    def getTextFieldMasters(self):
        return self._masters


def _sample():
    date = _Master(Name="ContractDate", Content="2027-01-01",
                   IsExpression=False, Value=0.0)
    total = _Master(Name="Total", Content="10", IsExpression=True, Value=10.0)
    unused = _Master(Name="Spare", Content="", IsExpression=False, Value=0.0)
    client = _Field(fl.INPUT, Hint="ClientName", Content="ACME s.r.o.")
    refs = [_Field(fl.USER, date), _Field(fl.USER, date),
            _Field(fl.USER, total)]
    doc = _Doc([client] + refs, {"ContractDate": date, "Total": total,
                                 "Spare": unused})
    return doc, client, date, total


def test_listing_names_kinds_values_and_counts():
    doc, *_ = _sample()
    listed = {e["name"]: e for e in fl.listing(doc)}
    assert listed["ClientName"] == {"kind": "input", "name": "ClientName",
                                    "value": "ACME s.r.o.", "count": 1}
    assert listed["ContractDate"]["count"] == 2
    assert listed["Spare"]["count"] == 0          # declared, shown nowhere


def test_marker():
    _, client, *_ = _sample()
    assert fl.marker(client) == "[field input ClientName: ACME s.r.o.]"


def test_set_values_by_name():
    doc, client, date, _ = _sample()
    done, unknown = fl.set_values(
        doc, {"ClientName": "New client", "ContractDate": "2028-02-02"})
    assert unknown == [] and done == {"ClientName": 1, "ContractDate": 2}
    assert client.values["Content"] == "New client"
    # A text variable takes Content only: Value would evaluate the date.
    assert date.writes == [("Content", "2028-02-02")]
    assert doc.refreshed == 1


def test_numeric_variable_takes_value():
    doc, _, _, total = _sample()
    fl.set_values(doc, {"Total": 12.5})
    assert ("Value", 12.5) in total.writes


def test_unknown_name_writes_nothing():
    doc, client, date, _ = _sample()
    done, unknown = fl.set_values(doc, {"ClientName": "X", "Nope": "Y"})
    assert unknown == ["Nope"] and done == {}
    assert client.writes == [] and date.writes == []


def test_non_number_for_numeric_variable_writes_nothing():
    doc, client, _, total = _sample()
    with pytest.raises(ValueError):
        fl.set_values(doc, {"ClientName": "X", "Total": "lots"})
    assert client.writes == [] and total.writes == []
