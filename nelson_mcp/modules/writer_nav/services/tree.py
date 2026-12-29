# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""TreeService — heading tree, content strategies, AI annotations.

Ported from mcp-libre services/writer/tree.py.
"""

import bisect
import logging

log = logging.getLogger("nelson.writer.nav.tree")


class TreeService:
    """Heading tree navigation with per-document caching."""

    def __init__(self, doc_svc, bm_svc, events):
        self._doc_svc = doc_svc
        self._bm_svc = bm_svc
        self._tree_cache = {}  # doc_key -> root node
        self._ai_summary_cache = {}  # doc_key -> {para_index: summary}
        events.subscribe("document:cache_invalidated",
                         self._on_cache_invalidated)

    def _reader(self, doc):
        """Paragraph text as text_read shows it (tracked changes, equations)."""
        from nelson_mcp.modules.writer import tracked_text
        return tracked_text.reader(
            doc, getattr(self._doc_svc, "_services", None))

    def _on_cache_invalidated(self, doc=None, **_kw):
        if doc is None:
            self._tree_cache.clear()
            self._ai_summary_cache.clear()
        else:
            key = self._doc_svc.doc_key(doc)
            self._tree_cache.pop(key, None)
            self._ai_summary_cache.pop(key, None)

    # ── Tree building ──────────────────────────────────────────────

    def build_heading_tree(self, doc):
        """Build heading tree from paragraph enumeration. Single pass.

        Returns root node dict:
            {"level": 0, "text": "root", "para_index": -1,
             "children": [...], "body_paragraphs": N}
        """
        key = self._doc_svc.doc_key(doc)
        if key in self._tree_cache:
            return self._tree_cache[key]

        text = doc.getText()
        enum = text.createEnumeration()
        rd = self._reader(doc)
        root = {"level": 0, "text": "root", "para_index": -1,
                "children": [], "body_paragraphs": 0}
        stack = [root]
        para_index = 0

        while enum.hasMoreElements():
            element = enum.nextElement()
            is_para = element.supportsService(
                "com.sun.star.text.Paragraph")
            is_table = element.supportsService(
                "com.sun.star.text.TextTable")

            if is_para:
                outline_level = 0
                try:
                    outline_level = element.getPropertyValue("OutlineLevel")
                except Exception:
                    pass
                if outline_level > 0:
                    while (len(stack) > 1
                           and stack[-1]["level"] >= outline_level):
                        stack.pop()
                    node = {"level": outline_level,
                            "text": rd.text(element),
                            "para_index": para_index,
                            "children": [], "body_paragraphs": 0}
                    stack[-1]["children"].append(node)
                    stack.append(node)
                else:
                    stack[-1]["body_paragraphs"] += 1
            elif is_table:
                stack[-1]["body_paragraphs"] += 1

            para_index += 1
            self._doc_svc.yield_to_gui()

        self._tree_cache[key] = root
        return root

    def _count_all_children(self, node):
        count = len(node.get("children", []))
        for child in node.get("children", []):
            if "children" in child:
                count += self._count_all_children(child)
        return count + node.get("body_paragraphs", 0)

    def _find_node_by_para_index(self, node, para_index):
        if node.get("para_index") == para_index:
            return node
        for child in node.get("children", []):
            found = self._find_node_by_para_index(child, para_index)
            if found is not None:
                return found
        return None

    # ── Heading lookup for search results ──────────────────────────

    def _get_flat_headings(self, doc):
        """Return sorted list of {para_index, level, text} for all headings.

        Cached alongside tree — invalidated together.
        """
        root = self.build_heading_tree(doc)
        headings = []
        self._collect_headings(root["children"], headings)
        headings.sort(key=lambda h: h["para_index"])
        return headings

    def _collect_headings(self, children, result):
        for child in children:
            result.append({
                "para_index": child["para_index"],
                "level": child["level"],
                "text": child["text"],
            })
            if child.get("children"):
                self._collect_headings(child["children"], result)

    def find_heading_for_paragraph(self, doc, para_index):
        """Find the parent heading for a paragraph index.

        Returns {"text": str, "level": int, "para_index": int,
                 "bookmark": str|None} or None if before first heading.
        Uses bisect on cached flat heading list — O(log n).
        """
        headings = self._get_flat_headings(doc)
        if not headings:
            return None
        indexes = [h["para_index"] for h in headings]
        pos = bisect.bisect_right(indexes, para_index) - 1
        if pos < 0:
            return None
        h = headings[pos]
        bookmark_map = self._bm_svc.get_mcp_bookmark_map(doc)
        return {
            "text": h["text"],
            "level": h["level"],
            "para_index": h["para_index"],
            "bookmark": bookmark_map.get(h["para_index"]),
        }

    def enrich_search_results(self, doc, matches):
        """Add heading context to a list of search result dicts.

        Each match dict must have a "paragraph_index" key.
        Adds a "heading" key with {text, level, para_index, bookmark}.
        Efficient: builds flat heading list + bookmark map once,
        then bisects for each match — O(n log h) where h = heading count.
        """
        headings = self._get_flat_headings(doc)
        if not headings:
            return
        indexes = [h["para_index"] for h in headings]
        bookmark_map = self._bm_svc.get_mcp_bookmark_map(doc)

        for match in matches:
            pi = match.get("paragraph_index")
            if pi is None:
                continue
            pos = bisect.bisect_right(indexes, pi) - 1
            if pos < 0:
                continue
            h = headings[pos]
            match["heading"] = {
                "text": h["text"],
                "level": h["level"],
                "para_index": h["para_index"],
                "bookmark": bookmark_map.get(h["para_index"]),
            }

    # ── Content strategies ─────────────────────────────────────────

    def _get_body_preview(self, doc, heading_para_index, max_chars=100):
        rd = self._reader(doc)
        text = doc.getText()
        enum = text.createEnumeration()
        idx = 0
        preview_parts = []
        found_heading = (heading_para_index == -1)

        while enum.hasMoreElements():
            element = enum.nextElement()
            is_para = element.supportsService(
                "com.sun.star.text.Paragraph")
            if idx == heading_para_index:
                found_heading = True
                idx += 1
                continue
            if found_heading and is_para:
                outline_level = 0
                try:
                    outline_level = element.getPropertyValue("OutlineLevel")
                except Exception:
                    pass
                if outline_level > 0:
                    break
                para_text = rd.text(element).strip()
                if para_text:
                    preview_parts.append(para_text)
                    if sum(len(p) for p in preview_parts) >= max_chars:
                        break
            idx += 1

        full_preview = " ".join(preview_parts)
        if len(full_preview) > max_chars:
            full_preview = full_preview[:max_chars] + "..."
        return full_preview

    def _get_full_body_text(self, doc, heading_para_index):
        rd = self._reader(doc)
        text = doc.getText()
        enum = text.createEnumeration()
        idx = 0
        parts = []
        found_heading = (heading_para_index == -1)

        while enum.hasMoreElements():
            element = enum.nextElement()
            is_para = element.supportsService(
                "com.sun.star.text.Paragraph")
            if idx == heading_para_index:
                found_heading = True
                idx += 1
                continue
            if found_heading and is_para:
                outline_level = 0
                try:
                    outline_level = element.getPropertyValue("OutlineLevel")
                except Exception:
                    pass
                if outline_level > 0:
                    break
                parts.append(rd.text(element))
            idx += 1

        return "\n".join(parts)

    def get_ai_summaries_map(self, doc):
        """Build {para_index: summary} map from MCP-AI annotations."""
        key = self._doc_svc.doc_key(doc)
        if key in self._ai_summary_cache:
            return self._ai_summary_cache[key]

        summaries = {}
        try:
            fields_supplier = doc.getTextFields()
            enum = fields_supplier.createEnumeration()
            para_ranges = self._doc_svc.get_paragraph_ranges(doc)

            while enum.hasMoreElements():
                field = enum.nextElement()
                if not field.supportsService(
                        "com.sun.star.text.textfield.Annotation"):
                    continue
                try:
                    author = field.getPropertyValue("Author")
                except Exception:
                    continue
                if author != "MCP-AI":
                    continue
                content = field.getPropertyValue("Content")
                anchor = field.getAnchor()
                para_idx = self._doc_svc.find_paragraph_for_range(
                    anchor, para_ranges, doc.getText())
                if para_idx >= 0:
                    summaries[para_idx] = content
        except Exception as e:
            log.error("Failed to get AI summaries: %s", e)

        self._ai_summary_cache[key] = summaries
        return summaries

    def _apply_content_strategy(self, node, doc, ai_summaries, strategy,
                                max_chars=100):
        para_idx = node.get("para_index", -1)
        if strategy in ("none", "heading_only"):
            pass
        elif strategy == "ai_summary_first":
            if para_idx in ai_summaries:
                node["ai_summary"] = ai_summaries[para_idx]
            else:
                node["body_preview"] = self._get_body_preview(
                    doc, para_idx, max_chars)
        elif strategy == "first_lines":
            node["body_preview"] = self._get_body_preview(
                doc, para_idx, max_chars)
            if para_idx in ai_summaries:
                node["ai_summary"] = ai_summaries[para_idx]
        elif strategy == "full":
            node["body_text"] = self._get_full_body_text(doc, para_idx)

    def _serialize_tree_node(self, child, doc, ai_summaries,
                             content_strategy, depth, current_depth=1,
                             bookmark_map=None):
        node = {
            "type": "heading",
            "level": child["level"],
            "text": child["text"],
            "para_index": child["para_index"],
            "bookmark": (bookmark_map or {}).get(child["para_index"]),
            "children_count": self._count_all_children(child),
            "body_paragraphs": child["body_paragraphs"],
        }
        self._apply_content_strategy(
            node, doc, ai_summaries, content_strategy)
        if depth == 0 or current_depth < depth:
            if child.get("children"):
                node["children"] = [
                    self._serialize_tree_node(
                        sub, doc, ai_summaries, content_strategy,
                        depth, current_depth + 1, bookmark_map)
                    for sub in child["children"]
                ]
        return node

    # ── Public tree API ────────────────────────────────────────────

    def get_document_tree(self, doc, content_strategy="first_lines",
                          depth=1):
        """Get serialized document tree with content strategies."""
        tree = self.build_heading_tree(doc)
        bookmark_map = self._bm_svc.ensure_heading_bookmarks(doc)
        ai_summaries = (
            self.get_ai_summaries_map(doc)
            if content_strategy in ("ai_summary_first", "first_lines")
            else {})

        children = [
            self._serialize_tree_node(
                child, doc, ai_summaries, content_strategy,
                depth, bookmark_map=bookmark_map)
            for child in tree["children"]
        ]

        # Count total paragraphs
        text = doc.getText()
        enum = text.createEnumeration()
        total = 0
        while enum.hasMoreElements():
            enum.nextElement()
            total += 1

        try:
            self._doc_svc.annotate_pages(children, doc)
        except Exception:
            pass

        page_count = self._doc_svc.get_page_count(doc)

        return {
            "status": "ok",
            "content_strategy": content_strategy,
            "depth": depth,
            "children": children,
            "body_before_first_heading": tree["body_paragraphs"],
            "total_paragraphs": total,
            "page_count": page_count,
        }

    def get_heading_children(self, doc, heading_para_index=None,
                             heading_bookmark=None, locator=None,
                             content_strategy="first_lines", depth=1):
        """Get children of a heading (body paragraphs + sub-headings)."""
        rd = self._reader(doc)
        if locator is not None and heading_para_index is None:
            resolved = self._doc_svc.resolve_locator(doc, locator)
            heading_para_index = resolved.get("para_index")
        elif heading_bookmark is not None and heading_para_index is None:
            if not hasattr(doc, "getBookmarks"):
                return {"status": "error",
                        "error": "Document doesn't support bookmarks"}
            bm_sup = doc.getBookmarks()
            if not bm_sup.hasByName(heading_bookmark):
                return {"status": "error",
                        "error": "Bookmark '%s' not found"
                                 % heading_bookmark}
            bm = bm_sup.getByName(heading_bookmark)
            anchor = bm.getAnchor()
            para_ranges = self._doc_svc.get_paragraph_ranges(doc)
            heading_para_index = self._doc_svc.find_paragraph_for_range(
                anchor, para_ranges, doc.getText())

        if heading_para_index is None:
            return {"status": "error",
                    "error": "Provide locator, heading_para_index, "
                             "or heading_bookmark"}

        tree = self.build_heading_tree(doc)
        bookmark_map = self._bm_svc.ensure_heading_bookmarks(doc)
        target = self._find_node_by_para_index(tree, heading_para_index)
        if target is None:
            return {"status": "error",
                    "error": "Heading at paragraph %d not found"
                             % heading_para_index}

        ai_summaries = (
            self.get_ai_summaries_map(doc)
            if content_strategy in ("ai_summary_first", "first_lines")
            else {})

        children = []
        text = doc.getText()
        enum = text.createEnumeration()
        idx = 0
        found_heading = False
        parent_level = target["level"]

        while enum.hasMoreElements():
            element = enum.nextElement()
            is_para = element.supportsService(
                "com.sun.star.text.Paragraph")
            if idx == heading_para_index:
                found_heading = True
                idx += 1
                continue
            if found_heading and is_para:
                outline_level = 0
                try:
                    outline_level = element.getPropertyValue("OutlineLevel")
                except Exception:
                    pass
                if outline_level > 0 and outline_level <= parent_level:
                    break
                if outline_level > 0:
                    break
                para_text = rd.text(element)
                preview = (para_text[:100] + "..."
                           if len(para_text) > 100 else para_text)
                if content_strategy == "full":
                    children.append({"type": "body",
                                     "para_index": idx,
                                     "text": para_text})
                elif content_strategy not in ("none", "heading_only"):
                    children.append({"type": "body",
                                     "para_index": idx,
                                     "preview": preview})
                else:
                    children.append({"type": "body",
                                     "para_index": idx})
            idx += 1
            self._doc_svc.yield_to_gui()

        for child in target["children"]:
            node = self._serialize_tree_node(
                child, doc, ai_summaries, content_strategy,
                depth, bookmark_map=bookmark_map)
            children.append(node)

        return {
            "status": "ok",
            "parent": {
                "level": target["level"],
                "text": target["text"],
                "para_index": target["para_index"],
                "bookmark": bookmark_map.get(target["para_index"]),
            },
            "content_strategy": content_strategy,
            "depth": depth,
            "children": children,
        }

    # ── AI annotations ─────────────────────────────────────────────

    def add_ai_summary(self, doc, para_index=None, summary="",
                       locator=None):
        """Add an MCP-AI annotation at a paragraph."""
        if locator is not None and para_index is None:
            resolved = self._doc_svc.resolve_locator(doc, locator)
            para_index = resolved.get("para_index")
        if para_index is None:
            return {"status": "error",
                    "error": "Provide locator or para_index"}

        # Check the target before removing the old summary: a bad index
        # (negative, past the end, a table's slot) used to delete it first.
        target, _ = self._doc_svc.find_paragraph_element(doc, para_index)
        if target is None:
            return {"status": "error",
                    "error": "Paragraph %d not found" % para_index}
        refused = self._doc_svc.not_a_paragraph(target, para_index)
        if refused:
            return refused

        doc_text = doc.getText()
        self._remove_ai_annotation_at(doc, para_index)

        annotation = doc.createInstance(
            "com.sun.star.text.textfield.Annotation")
        annotation.setPropertyValue("Author", "MCP-AI")
        annotation.setPropertyValue("Content", summary)
        cursor = doc_text.createTextCursorByRange(target.getStart())
        doc_text.insertTextContent(cursor, annotation, False)

        self._ai_summary_cache.pop(
            self._doc_svc.doc_key(doc), None)

        try:
            if doc.hasLocation():
                doc.store()
        except Exception:
            pass

        return {"status": "ok",
                "message": "Added AI summary at paragraph %d" % para_index,
                "para_index": para_index,
                "summary_length": len(summary)}

    def get_ai_summaries(self, doc):
        """List all MCP-AI annotations."""
        summaries_map = self.get_ai_summaries_map(doc)
        summaries = [{"para_index": idx, "summary": text}
                     for idx, text in sorted(summaries_map.items())]
        return {"status": "ok", "summaries": summaries,
                "count": len(summaries)}

    def remove_ai_summary(self, doc, para_index=None, locator=None):
        """Remove MCP-AI annotation at a paragraph."""
        if locator is not None and para_index is None:
            resolved = self._doc_svc.resolve_locator(doc, locator)
            para_index = resolved.get("para_index")
        if para_index is None:
            return {"status": "error",
                    "error": "Provide locator or para_index"}
        removed = self._remove_ai_annotation_at(doc, para_index)
        self._ai_summary_cache.pop(
            self._doc_svc.doc_key(doc), None)
        if removed:
            try:
                if doc.hasLocation():
                    doc.store()
            except Exception:
                pass
        return {"status": "ok", "removed": removed,
                "para_index": para_index}

    def _remove_ai_annotation_at(self, doc, para_index):
        try:
            fields = doc.getTextFields()
            enum = fields.createEnumeration()
            para_ranges = self._doc_svc.get_paragraph_ranges(doc)
            text_obj = doc.getText()
            while enum.hasMoreElements():
                field = enum.nextElement()
                if not field.supportsService(
                        "com.sun.star.text.textfield.Annotation"):
                    continue
                try:
                    author = field.getPropertyValue("Author")
                except Exception:
                    continue
                if author != "MCP-AI":
                    continue
                anchor = field.getAnchor()
                idx = self._doc_svc.find_paragraph_for_range(
                    anchor, para_ranges, text_obj)
                if idx == para_index:
                    text_obj.removeTextContent(field)
                    return True
        except Exception as e:
            log.error("Failed to remove AI annotation: %s", e)
        return False

    # ── Locator resolution (called by document.resolve_locator) ────

    def resolve_writer_locator(self, doc, loc_type, loc_value):
        """Resolve Writer-specific locators to enriched result.

        Returns dict with:
            para_index: int
            locator_type: str
            locator_value: str
            confidence: "exact" | "prefix" | "substring" | "ambiguous"
            canonical: str (bookmark locator if available)
            heading: {text, level, para_index, bookmark} or None
            alternatives: list (only for ambiguous heading_text)
        """
        result = {"locator_type": loc_type, "locator_value": loc_value}

        if loc_type == "bookmark":
            r = self._resolve_bookmark_locator(doc, loc_value)
            result.update(r)
            result["confidence"] = "exact"

        elif loc_type == "page":
            page_num = int(loc_value)
            try:
                controller = doc.getCurrentController()
                vc = controller.getViewCursor()
                saved = doc.getText().createTextCursorByRange(
                    vc.getStart())
                saved_page = vc.getPage()
                doc.lockControllers()
                try:
                    vc.jumpToPage(page_num)
                    vc.jumpToStartOfPage()
                    anchor = vc.getStart()
                finally:
                    doc.unlockControllers()
                # Restore AFTER unlock so viewport actually scrolls back
                vc.jumpToPage(saved_page)
                vc.gotoRange(saved, False)
                para_ranges = self._doc_svc.get_paragraph_ranges(doc)
                text_obj = doc.getText()
                para_idx = self._doc_svc.find_paragraph_for_range(
                    anchor, para_ranges, text_obj)
                result["para_index"] = para_idx
                result["confidence"] = "exact"
            except Exception as e:
                raise ValueError(
                    "Cannot resolve page:%s — %s" % (loc_value, e))

        elif loc_type == "section":
            if not hasattr(doc, "getTextSections"):
                raise ValueError("Document does not support sections")
            sections = doc.getTextSections()
            if not sections.hasByName(loc_value):
                raise ValueError("Section '%s' not found" % loc_value)
            section = sections.getByName(loc_value)
            anchor = section.getAnchor()
            para_ranges = self._doc_svc.get_paragraph_ranges(doc)
            text_obj = doc.getText()
            para_idx = self._doc_svc.find_paragraph_for_range(
                anchor, para_ranges, text_obj)
            result["para_index"] = para_idx
            result["section_name"] = loc_value
            result["confidence"] = "exact"

        elif loc_type == "heading":
            parts = [int(p) for p in loc_value.split(".")]
            tree = self.build_heading_tree(doc)
            node = tree
            for part in parts:
                children = node.get("children", [])
                if part < 1 or part > len(children):
                    raise ValueError(
                        "Heading index %d out of range (1..%d) "
                        "in 'heading:%s'" % (part, len(children), loc_value))
                node = children[part - 1]
            result["para_index"] = node["para_index"]
            result["confidence"] = "exact"

        elif loc_type == "heading_text":
            match = self._find_heading_by_text_enriched(doc, loc_value)
            if match is None:
                raise ValueError(
                    "No heading matching '%s' found" % loc_value)
            result["para_index"] = match["para_index"]
            result["confidence"] = match["confidence"]
            if match.get("alternatives"):
                result["alternatives"] = match["alternatives"]

        else:
            raise ValueError("Unknown Writer locator type: '%s'" % loc_type)

        # Enrich with heading context and canonical locator
        pi = result.get("para_index")
        if pi is not None:
            heading = self.find_heading_for_paragraph(doc, pi)
            if heading:
                result["heading"] = heading
                bm = heading.get("bookmark")
                if bm:
                    result["canonical"] = "bookmark:%s" % bm
        return result

    def _resolve_bookmark_locator(self, doc, bookmark_name):
        if not hasattr(doc, "getBookmarks"):
            raise ValueError("Document doesn't support bookmarks")
        bookmarks = doc.getBookmarks()
        if not bookmarks.hasByName(bookmark_name):
            hint = "Bookmark '%s' not found." % bookmark_name
            if bookmark_name.startswith("_mcp_"):
                hint += (" Use heading_text:<text> locator for resilient "
                         "heading addressing, or call nav_tree "
                         "to refresh bookmarks.")
                existing = [n for n in bookmarks.getElementNames()
                            if n.startswith("_mcp_")]
                if existing:
                    hint += (" Existing bookmarks: "
                             + ", ".join(existing[:10]))
            raise ValueError(hint)
        bm = bookmarks.getByName(bookmark_name)
        anchor = bm.getAnchor()
        para_ranges = self._doc_svc.get_paragraph_ranges(doc)
        text_obj = doc.getText()
        para_idx = self._doc_svc.find_paragraph_for_range(
            anchor, para_ranges, text_obj)
        return {"para_index": para_idx}

    def _find_heading_by_text(self, doc, search_text):
        """Find heading by text (case-insensitive, fuzzy)."""
        result = self._find_heading_by_text_enriched(doc, search_text)
        return result

    def _find_heading_by_text_enriched(self, doc, search_text):
        """Find heading by text with confidence and ambiguity detection.

        Returns dict with para_index, text, level, bookmark, confidence,
        and alternatives (if ambiguous). Or None if not found.
        """
        tree = self.build_heading_tree(doc)
        bookmark_map = self._bm_svc.get_mcp_bookmark_map(doc)
        headings = self._flatten_headings(tree)

        search_lower = search_text.lower().strip()
        if not search_lower:
            return None

        def _enrich(h):
            h["bookmark"] = bookmark_map.get(h["para_index"])
            return h

        # Pass 1: exact match
        exact = [h for h in headings
                 if h["text"].lower().strip() == search_lower]
        if exact:
            result = _enrich(exact[0])
            result["confidence"] = "exact"
            if len(exact) > 1:
                result["confidence"] = "ambiguous"
                result["alternatives"] = [
                    {"text": h["text"], "para_index": h["para_index"],
                     "level": h["level"],
                     "bookmark": bookmark_map.get(h["para_index"])}
                    for h in exact
                ]
            return result

        # Pass 2: prefix match
        prefix = [h for h in headings
                  if h["text"].lower().strip().startswith(search_lower)]
        if prefix:
            result = _enrich(prefix[0])
            result["confidence"] = "prefix"
            if len(prefix) > 1:
                result["confidence"] = "ambiguous"
                result["alternatives"] = [
                    {"text": h["text"], "para_index": h["para_index"],
                     "level": h["level"],
                     "bookmark": bookmark_map.get(h["para_index"])}
                    for h in prefix
                ]
            return result

        # Pass 3: substring match
        substr = [h for h in headings
                  if search_lower in h["text"].lower()]
        if substr:
            result = _enrich(substr[0])
            result["confidence"] = "substring"
            if len(substr) > 1:
                result["confidence"] = "ambiguous"
                result["alternatives"] = [
                    {"text": h["text"], "para_index": h["para_index"],
                     "level": h["level"],
                     "bookmark": bookmark_map.get(h["para_index"])}
                    for h in substr
                ]
            return result

        return None

    def _flatten_headings(self, node):
        result = []
        for child in node.get("children", []):
            result.append({
                "text": child["text"],
                "para_index": child["para_index"],
                "level": child["level"],
            })
            result.extend(self._flatten_headings(child))
        return result
