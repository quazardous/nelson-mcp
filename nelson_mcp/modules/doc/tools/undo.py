# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Undo/doc_redo tools for all document types via XUndoManager."""

from nelson_mcp.framework.tool_base import ToolBase


def _get_undo_manager(doc):
    """Return the UndoManager for any document type."""
    if hasattr(doc, "getUndoManager"):
        return doc.getUndoManager()
    raise RuntimeError("Document does not support doc_undo.")


class Undo(ToolBase):
    """Undo the last action."""

    name = "doc_undo"
    aliases = ["undo"]
    description = (
        "Undo the last action in the document. "
        "Can doc_undo multiple steps. Works on all document types."
    )
    parameters = {
        "type": "object",
        "properties": {
            "steps": {
                "type": "integer",
                "description": "Number of steps to doc_undo (default: 1).",
            },
        },
        "required": [],
    }
    doc_types = None
    is_mutation = True
    # Never inside an undo context of its own: LibreOffice refuses to undo
    # or redo while one is open, so the call would undo nothing (GitHub #47).
    opens_undo_context = False

    def execute(self, ctx, **kwargs):
        steps = kwargs.get("steps", 1)
        try:
            um = _get_undo_manager(ctx.doc)
            undone = 0
            for _ in range(steps):
                if not um.isUndoPossible():
                    break
                um.undo()
                undone += 1
            return {
                "status": "ok",
                "undone": undone,
                "can_undo": um.isUndoPossible(),
                "can_redo": um.isRedoPossible(),
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}


class Redo(ToolBase):
    """Redo the last undone action."""

    name = "doc_redo"
    aliases = ["redo"]
    description = (
        "Redo the last undone action in the document. "
        "Can doc_redo multiple steps. Works on all document types."
    )
    parameters = {
        "type": "object",
        "properties": {
            "steps": {
                "type": "integer",
                "description": "Number of steps to doc_redo (default: 1).",
            },
        },
        "required": [],
    }
    doc_types = None
    is_mutation = True
    # Never inside an undo context of its own: LibreOffice refuses to undo
    # or redo while one is open, so the call would undo nothing (GitHub #47).
    opens_undo_context = False

    def execute(self, ctx, **kwargs):
        steps = kwargs.get("steps", 1)
        try:
            um = _get_undo_manager(ctx.doc)
            redone = 0
            for _ in range(steps):
                if not um.isRedoPossible():
                    break
                um.redo()
                redone += 1
            return {
                "status": "ok",
                "redone": redone,
                "can_undo": um.isUndoPossible(),
                "can_redo": um.isRedoPossible(),
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}
