"""Menus and popovers that open over a bound window (``popups.py``)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from driver_fixtures import driver_for, tree_text


class PopupTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_context_menus_of_the_app_join_the_window_tree(self):
        objects: dict[str, dict[str, Any]] = {
            "/f": {"role": "frame", "name": "Files", "children": ["/cell"]},
            "/cell": {"role": "table cell", "name": "hallo.txt"},
            "/popup": {
                "role": "window",
                "extents": (500, 100, 200, 120),
                "children": ["/menu"],
            },
            "/menu": {"role": "menu", "children": ["/rename"]},
            "/rename": {
                "role": "menu item",
                "name": "Rename...",
                "actions": ["click"],
            },
            "/closed": {
                "role": "window",
                "extents": (500, 100, 200, 120),
                "states": ["enabled", "visible"],
                "children": [],
            },
        }
        driver, bound = driver_for(objects, frames=["/f", "/popup", "/closed"])
        popup = SimpleNamespace(
            id=99, get_attributes=lambda: SimpleNamespace(override_redirect=True)
        )
        driver.root = SimpleNamespace(
            id=1, translate_coords=lambda *_args: SimpleNamespace(child=popup)
        )
        tree = await driver._tree(bound, {})
        text = tree_text(tree)
        assert "menu item Rename..." in text
        assert text.index("hallo.txt") < text.index("Rename...")
        rename = next(n for n in tree["nodes"] if n["name"] == "Rename...")
        assert rename.get("popup")
        # Without the popup only the window remains.
        driver.atspi.frames = ["/f", "/closed"]
        text = tree_text(await driver._tree(bound, {}))
        assert "Rename" not in text
