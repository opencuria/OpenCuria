"""Context labels that name controls by label, layout or neighbor (``context.py``)."""

from __future__ import annotations

import re
import unittest
from typing import Any

from driver_fixtures import driver_for, tree_text


class ContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_labels_name_controls_and_layout_gives_context(self):
        objects: dict[str, dict[str, Any]] = {
            "/f": {
                "role": "frame",
                "name": "GTK",
                "children": ["/grid"],
                "extents": (0, 0, 600, 400),
            },
            "/grid": {
                "role": "panel",
                "children": [
                    "/yes",
                    "/no",
                    "/ads",
                    "/hno",
                    "/hyes",
                    "/name",
                    "/name-label",
                ],
            },
            "/hno": {"role": "label", "name": "No", "extents": (100, 10, 40, 20)},
            "/hyes": {"role": "label", "name": "Yes", "extents": (200, 10, 40, 20)},
            "/ads": {
                "role": "label",
                "name": "Contains ads",
                "extents": (0, 50, 90, 20),
            },
            "/no": {
                "role": "radio button",
                "extents": (110, 50, 20, 20),
                "actions": ["click"],
                "states": ["enabled", "visible", "showing", "focusable", "checked"],
            },
            "/yes": {
                "role": "radio button",
                "extents": (210, 50, 20, 20),
                "actions": ["click"],
                "states": ["enabled", "visible", "showing", "focusable"],
            },
            "/name-label": {
                "role": "label",
                "name": "App name",
                "extents": (0, 100, 80, 20),
            },
            "/name": {
                "role": "text",
                "labels": ["/name-label"],
                "text": "1.0",
                "extents": (100, 100, 200, 20),
                "states": ["enabled", "visible", "showing", "editable", "focusable"],
            },
        }
        driver, bound = driver_for(objects)
        text = tree_text(await driver._tree(bound, {}))
        assert "radio button (unchecked) Context: Contains ads \u203a Yes" in text
        assert "radio button (checked) Context: Contains ads \u203a No" in text
        assert "text (settable) App name, Value: 1.0" in text

    async def test_values_inside_a_control_box_do_not_label_it(self):
        objects: dict[str, dict[str, Any]] = {
            "/f": {
                "role": "frame",
                "name": "Form",
                "children": ["/row"],
                "extents": (0, 0, 800, 600),
            },
            "/row": {
                "role": "section",
                "children": ["/label", "/select"],
                "extents": (0, 100, 800, 40),
            },
            "/label": {
                "role": "static",
                "name": "Subjects",
                "extents": (10, 110, 80, 20),
            },
            "/select": {
                "role": "section",
                "children": ["/chipbox", "/input"],
                "extents": (200, 102, 500, 36),
            },
            "/chipbox": {
                "role": "section",
                "children": ["/chip", "/remove"],
                "extents": (205, 106, 80, 28),
            },
            "/chip": {"role": "static", "name": "Maths", "extents": (210, 110, 50, 20)},
            "/remove": {
                "role": "push button",
                "name": "Remove Maths",
                "actions": ["press"],
                "extents": (262, 110, 20, 20),
            },
            "/input": {
                "role": "combo box",
                "extents": (280, 108, 300, 24),
                "actions": ["click"],
                "states": ["enabled", "visible", "showing", "focusable", "editable"],
            },
            "/radio": {
                "role": "radio button",
                "description": "Google Find what you need",
                "actions": ["click"],
                "states": ["enabled", "visible", "showing", "focusable"],
            },
        }
        objects["/row"]["children"].append("/radio")
        driver, bound = driver_for(objects)
        text = tree_text(await driver._tree(bound, {}))
        assert re.search(r"combo box \([^)]*settable\) Context: Subjects", text)
        assert "Context: Maths" not in text
        assert (
            "radio button (unchecked) Description: Google Find what you need\n"
            in text + "\n"
        )

    async def test_text_right_of_a_checkbox_labels_it(self):
        objects: dict[str, dict[str, Any]] = {
            "/f": {
                "role": "frame",
                "name": "Form",
                "children": ["/heading", "/form"],
                "extents": (0, 0, 800, 600),
            },
            "/heading": {
                "role": "heading",
                "name": "Checkboxes",
                "extents": (10, 10, 200, 30),
            },
            "/form": {
                "role": "form",
                "children": ["/one", "/one-text", "/two", "/two-text"],
                "extents": (10, 50, 300, 50),
            },
            "/one": {
                "role": "check box",
                "actions": ["check"],
                "extents": (10, 50, 13, 13),
                "states": ["enabled", "visible", "showing", "focusable"],
            },
            "/one-text": {
                "role": "static",
                "name": "checkbox 1",
                "extents": (27, 50, 70, 15),
            },
            "/two": {
                "role": "check box",
                "actions": ["check"],
                "extents": (10, 72, 13, 13),
                "states": ["enabled", "visible", "showing", "focusable", "checked"],
            },
            "/two-text": {
                "role": "static",
                "name": "checkbox 2",
                "extents": (27, 72, 70, 15),
            },
        }
        driver, bound = driver_for(objects)
        text = tree_text(await driver._tree(bound, {}))
        assert "check box (unchecked) Context: checkbox 1" in text
        assert "check box (checked) Context: checkbox 2" in text
