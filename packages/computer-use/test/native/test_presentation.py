"""The agent-visible element list of a window (``presentation.py``)."""

from __future__ import annotations

import unittest
from typing import Any

from driver_fixtures import driver_for, form, tree_text


class PresentationTests(unittest.IsolatedAsyncioTestCase):
    async def test_compact_tree_contexts_and_hidden_widgets(self):
        driver, bound = driver_for(form())
        result = await driver._tree(bound, {})
        text = tree_text(result)
        assert result["source"] == "at_spi"
        assert "entry (settable) Keywords, Value: old" in text  # placeholder removed
        assert "￼" not in text
        assert "Secondary Actions: activate" not in text  # default verbs are implied
        assert "push button Save\n" in text + "\n"  # redundant text child dropped
        assert "container" not in text  # unnamed wrappers flattened
        assert "combo box (collapsed) Language, Value: English" in text
        assert "menu item (selected) English" in text  # options of a closed list stay
        assert "radio button (unchecked) Context: Violence \u203a None" in text
        assert "Unmount" not in text  # invisible
        assert "push button List View" in text  # visible control in hidden container

    async def test_truncation_is_reported(self):
        objects: dict[str, dict[str, Any]] = {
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
        assert result["truncated"]
        assert "Partial tree" in result["notice"]

    async def test_pages_of_unselected_tabs_are_folded_but_queryable(self):
        shown = ["enabled", "visible", "showing"]
        objects: dict[str, dict[str, Any]] = {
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
        assert "check box (unchecked) Show line numbers" in text
        assert "page tab Editor [2 controls]" in text
        assert "automatic indentation" not in text
        folded = [n["name"] for n in tree["nodes"] if n.get("folded")]
        assert "Enable automatic indentation" in folded

    async def test_footnotes_and_image_links_take_one_line(self):
        objects: dict[str, dict[str, Any]] = {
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
        assert "link [8]" in text
        assert "superscript" not in text
        assert "text 8" not in text
        assert "image Portrait" not in text
        assert "link Portrait" in text

    async def test_gtk4_sensitive_controls_are_not_disabled(self):
        objects: dict[str, dict[str, Any]] = {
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
        assert node["line"] == "button 7"
        assert "disabled" not in node["states"]

    async def test_hidden_containers_keep_only_named_operable_controls(self):
        objects: dict[str, dict[str, Any]] = {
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
        assert "List View" in text
        assert "Unmount" not in text
        assert "Folder Name" not in text
