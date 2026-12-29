# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Writer text fields a template is filled through (GitHub #62).

Two kinds, the ones a document's author leaves for someone to fill:

- input: a field anchored in the text, named by its Hint
  (<text:text-input text:description="ClientName">). Each holds its own
  value; two input fields may share a name, and setting the name sets both.
- user: a document variable (<text:user-field-decls>), shown wherever a
  <text:user-field-get> refers to it. The value lives on the field master,
  so setting it once updates every reference.

Reads showed only the value, as plain text, and writing that text replaced
the field with static text (and for a user field, one reference only). The
reads now mark them, the text writers refuse to overwrite them, and
doc_set_properties sets them by name.

Computed fields (page numbers, dates, cross-references) are not listed:
they are not filled by hand, and doc_update_fields refreshes them.
"""

INPUT = "com.sun.star.text.TextField.Input"
USER = "com.sun.star.text.TextField.User"
_USER_MASTER = "com.sun.star.text.fieldmaster.User."


def kind_of(field):
    """'input', 'user', or None for any other field."""
    try:
        if field.supportsService(INPUT):
            return "input"
        if field.supportsService(USER):
            return "user"
    except Exception:
        pass
    return None


def name_of(field, kind=None):
    """The name a template fills the field by."""
    kind = kind or kind_of(field)
    try:
        if kind == "input":
            return field.getPropertyValue("Hint") or ""
        if kind == "user":
            return field.getTextFieldMaster().getPropertyValue("Name")
    except Exception:
        pass
    return ""


def value_of(field, kind=None):
    """The value the field shows."""
    kind = kind or kind_of(field)
    try:
        if kind == "input":
            return field.getPropertyValue("Content") or ""
        return field.getPresentation(False)
    except Exception:
        return ""


def marker(field):
    """How text_read shows a template field, or None for any other."""
    kind = kind_of(field)
    if kind is None:
        return None
    return "[field %s %s: %s]" % (kind, name_of(field, kind),
                                  value_of(field, kind))


def template_fields(doc):
    """Every input field and user-field reference, in no fixed order."""
    found = []
    try:
        enum = doc.getTextFields().createEnumeration()
    except Exception:
        return found
    while enum.hasMoreElements():
        field = enum.nextElement()
        if kind_of(field):
            found.append(field)
    return found


def has_template_fields(doc):
    try:
        enum = doc.getTextFields().createEnumeration()
        while enum.hasMoreElements():
            if kind_of(enum.nextElement()):
                return True
    except Exception:
        pass
    return False


def listing(doc):
    """One entry per name: kind, name, value, and how many places show it.

    A user variable declared but shown nowhere is listed too (count 0): a
    template may set it for later use.
    """
    entries = {}
    for field in template_fields(doc):
        kind = kind_of(field)
        key = (kind, name_of(field, kind))
        entry = entries.setdefault(key, {
            "kind": kind, "name": key[1], "value": value_of(field, kind),
            "count": 0})
        entry["count"] += 1
    for name, master in _user_masters(doc):
        key = ("user", name)
        if key not in entries:
            entries[key] = {"kind": "user", "name": name,
                            "value": _master_value(master), "count": 0}
    return sorted(entries.values(), key=lambda e: (e["kind"], e["name"]))


def set_values(doc, values):
    """Set template fields by name. Returns (set, unknown).

    *set* maps each name to how many places now show the new value. A name
    can be an input field's (every input field of that name is set) or a
    user variable's (its declaration is set, so every reference follows).
    Nothing is written when a name is unknown.
    """
    inputs = {}
    for field in template_fields(doc):
        if kind_of(field) == "input":
            inputs.setdefault(name_of(field, "input"), []).append(field)
    masters = dict(_user_masters(doc))
    unknown = [n for n in values if n not in inputs and n not in masters]
    if unknown:
        return {}, unknown
    for name, value in values.items():       # refuse before writing any
        if name in masters and _numeric(masters[name]):
            try:
                float(value)
            except (TypeError, ValueError):
                raise ValueError("User field %r holds a number; %r is not "
                                 "one. Nothing was written." % (name, value))
    done = {}
    for name, value in values.items():
        text = _as_text(value)
        count = 0
        if name in masters:
            _set_master(masters[name], value, text)
            count += _references(doc, name)
        for field in inputs.get(name, ()):
            field.setPropertyValue("Content", text)
            count += 1
        done[name] = count
    try:
        doc.getTextFields().refresh()
    except Exception:
        pass
    return done, []


def overlapping(doc, text_range):
    """Names of the template fields that *text_range* overlaps.

    Compared by anchor, not by walking portions: a search finds the text
    inside an input field, and a range ending inside one still destroys
    it. A field in another text (a table cell, a frame) cannot be compared
    and is not counted.
    """
    names = []
    try:
        text = text_range.getText()
        start, end = text_range.getStart(), text_range.getEnd()
    except Exception:
        return names
    for field in template_fields(doc):
        try:
            anchor = field.getAnchor()
            # compareRegionStarts(a, b) > 0 when a comes before b.
            if text.compareRegionStarts(start, anchor.getEnd()) > 0 \
                    and text.compareRegionStarts(anchor.getStart(), end) > 0:
                names.append(name_of(field))
            elif text.compareRegionStarts(anchor.getStart(),
                                          anchor.getEnd()) == 0 \
                    and text.compareRegionStarts(start, anchor.getStart()) >= 0 \
                    and text.compareRegionStarts(anchor.getStart(), end) >= 0 \
                    and text.compareRegionStarts(start, end) != 0:
                names.append(name_of(field))   # a field with no width
        except Exception:
            continue                            # another text
    return names


def refusal(names, where):
    """The error a text writer answers instead of overwriting fields."""
    unique = sorted(set(names))
    return {
        "status": "error",
        "code": "has_fields",
        "message": ("%s holds template field(s) %s; writing its text would "
                    "replace them with static text." % (where,
                                                        ", ".join(unique))),
        "hint": ("Set a field's value with doc_set_properties(fields={name: "
                 "value}); change the text around it with text_replace."),
        "fields": unique,
        "retryable": False,
    }


# ── internals ────────────────────────────────────────────────────────

def _user_masters(doc):
    try:
        masters = doc.getTextFieldMasters()
        names = masters.getElementNames()
    except Exception:
        return []
    out = []
    for full in names:
        if full.startswith(_USER_MASTER):
            try:
                master = masters.getByName(full)
                out.append((master.getPropertyValue("Name"), master))
            except Exception:
                continue
    return out


def _master_value(master):
    try:
        content = master.getPropertyValue("Content")
        if content:
            return content
        value = master.getPropertyValue("Value")
        return ("%g" % value) if value is not None else ""
    except Exception:
        return ""


def _numeric(master):
    try:
        return bool(master.getPropertyValue("IsExpression"))
    except Exception:
        return False


def _set_master(master, value, text):
    """A text variable takes Content; a number variable (IsExpression)
    takes Value. Value is never set on a text variable: Writer evaluates
    it, and '2027-01-01' became 2025."""
    if _numeric(master):
        master.setPropertyValue("Value", float(value))
    master.setPropertyValue("Content", text)


def _references(doc, name):
    count = 0
    for field in template_fields(doc):
        if kind_of(field) == "user" and name_of(field, "user") == name:
            count += 1
    return count


def _as_text(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
