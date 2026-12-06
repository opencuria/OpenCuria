"""The agent-visible element list of a window (``presentation.py``)."""

from __future__ import annotations

import unittest

from driver_fixtures import driver_for, form, tree_text


class PresentationTests(unittest.IsolatedAsyncioTestCase):
    async def test_compact_tree_contexts_and_hidden_widgets(self):
        driver, bound = driver_for(form())
        result = await driver._tree(bound, {})
        text = tree_text(result)
        self.assertEqual(result["source"], "at_spi")
        self.assertIn(
            "entry (settable) Keywords, Value: old", text
        )  # placeholder removed
        self.assertNotIn("￼", text)
        self.assertNotIn(
            "Secondary Actions: activate", text
        )  # default verbs are implied
        self.assertIn("push button Save\n", text + "\n")  # redundant text child dropped
        self.assertNotIn("container", text)  # unnamed wrappers flattened
        self.assertIn("combo box (collapsed) Language, Value: English", text)
        self.assertIn(
            "menu item (selected) English", text
        )  # options of a closed list stay
        self.assertIn("radio button (unchecked) Context: Violence › None", text)
        self.assertNotIn("Unmount", text)  # invisible
        self.assertIn(
            "push button List View", text
        )  # visible control in hidden container

    async def test_truncation_is_reported(self):
        objects = {
            "/f": {
                "role": "frame",
                "name": "Big",
                "children": [f"/n{i}" for i in range(50)],
            }
        }
        objects.update(
            {f"/n{i}": {"role": "static", "name": f"Row {i}"} for i in range(50)}
        )
        driver, bound = driver_for(objects)
        result = await driver._tree(bound, {"maxNodes": 20})
        self.assertTrue(result["truncated"])
        self.assertIn("Partial tree", result["notice"])

    async def test_pages_of_unselected_tabs_are_folded_but_queryable(self):
        shown = ["enabled", "visible", "showing"]
        objects = {
            "/f": {"role": "dialog", "name": "Preferences", "children": ["/tabs"]},
            "/tabs": {"role": "page tab list", "children": ["/view", "/editor"]},
            "/view": {
                "role": "page tab",
                "name": "View",
                "states": [*shown, "selected"],
                "children": ["/numbers"],
            },
            "/numbers": {
                "role": "check box",
                "name": "Show line numbers",
                "actions": ["click"],
            },
            "/editor": {
                "role": "page tab",
                "name": "Editor",
                "states": shown,
                "children": ["/indent"],
            },
            "/indent": {
                "role": "panel",
                "states": ["enabled", "visible"],
                "children": ["/auto", "/width"],
            },
            "/auto": {
                "role": "check box",
                "name": "Enable automatic indentation",
                "states": ["enabled", "visible"],
                "actions": ["click"],
            },
            "/width": {
                "role": "spin button",
                "name": "Tab width",
                "states": ["enabled", "visible", "editable"],
            },
        }
        driver, bound = driver_for(objects)
        tree = await driver._tree(bound, {})
        text = "\n".join(n["line"] for n in tree["nodes"] if not n.get("folded"))
        self.assertIn("check box (unchecked) Show line numbers", text)
        self.assertIn("page tab Editor [2 controls]", text)
        self.assertNotIn("automatic indentation", text)
        folded = [n["name"] for n in tree["nodes"] if n.get("folded")]
        self.assertIn("Enable automatic indentation", folded)

    async def test_footnotes_and_image_links_take_one_line(self):
        objects = {
            "/f": {"role": "document web", "name": "Article", "children": ["/p"]},
            "/p": {"role": "paragraph", "children": ["/t", "/sup", "/photo"]},
            "/t": {"role": "static", "name": "Born in London"},
            "/sup": {"role": "superscript", "children": ["/ref"]},
            "/ref": {
                "role": "link",
                "name": "[8]",
                "actions": ["jump"],
                "children": ["/eight"],
            },
            "/eight": {"role": "static", "name": "8"},
            "/photo": {
                "role": "link",
                "name": "Portrait",
                "actions": ["jump"],
                "children": ["/img"],
            },
            "/img": {"role": "image", "name": "Portrait"},
        }
        driver, bound = driver_for(objects)
        text = tree_text(await driver._tree(bound, {}))
        self.assertIn("link [8]", text)
        self.assertNotIn("superscript", text)
        self.assertNotIn("text 8", text)
        self.assertNotIn("image Portrait", text)
        self.assertIn("link Portrait", text)

    async def test_gtk4_sensitive_controls_are_not_disabled(self):
        objects = {
            "/f": {"role": "frame", "name": "Calc", "children": ["/b"]},
            "/b": {
                "role": "button",
                "name": "7",
                "actions": ["click"],
                "states": ["visible", "showing", "sensitive"],
            },
        }
        driver, bound = driver_for(objects)
        node = next(
            n for n in (await driver._tree(bound, {}))["nodes"] if n["name"] == "7"
        )
        self.assertEqual(node["line"], "button 7")
        self.assertNotIn("disabled", node["states"])

    async def test_hidden_containers_keep_only_named_operable_controls(self):
        objects = {
            "/f": {"role": "frame", "name": "Dialog", "children": ["/popover"]},
            "/popover": {
                "role": "panel",
                "states": ["enabled"],
                "children": ["/eject", "/field", "/view"],
            },
            "/eject": {
                "role": "push button",
                "description": "Unmount",
                "states": ["enabled", "visible"],
            },
            "/field": {
                "role": "text",
                "name": "Folder Name",
                "text": "",
                "states": ["enabled", "visible", "editable"],
            },
            "/view": {
                "role": "push button",
                "name": "List View",
                "states": ["enabled", "visible"],
            },
        }
        driver, bound = driver_for(objects)
        text = tree_text(await driver._tree(bound, {}))
        self.assertIn("List View", text)
        self.assertNotIn("Unmount", text)
        self.assertNotIn("Folder Name", text)
