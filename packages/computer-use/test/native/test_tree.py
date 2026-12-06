"""A window's AT-SPI root and the event-maintained tree mirror (``tree.py``)."""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from driver_fixtures import BUS, ROOT, driver_for, form, native, tree_text


def ax_root(driver, metadata: dict) -> tuple[str, str] | None:
    return native.driver.LinuxDriver._ax_root(driver, metadata)


class WindowRootTests(unittest.TestCase):
    def setUp(self):
        self.driver, _ = driver_for({})
        self.metadata = {
            "id": 1,
            "pid": 42,
            "title": "Dialog",
            "x": 10,
            "y": 20,
            "width": 400,
            "height": 300,
        }

    def frames(self, **objects):
        self.driver.atspi.objects = objects
        self.driver.atspi.frames = list(objects)

    def test_title_and_geometry_match_the_window(self):
        self.frames(**{
            "/a": {"role": "frame", "name": "Other", "extents": (500, 500, 100, 100)},
            "/b": {"role": "dialog", "name": "Dialog", "extents": (10, 20, 400, 300)},
        })  # fmt: skip
        self.assertEqual(ax_root(self.driver, self.metadata), (BUS, "/b"))

    def test_another_process_is_never_bound(self):
        self.frames(
            **{
                "/b": {
                    "role": "dialog",
                    "name": "Dialog",
                    "extents": (10, 20, 400, 300),
                }
            }
        )
        self.driver.atspi.process = 99
        self.assertIsNone(ax_root(self.driver, self.metadata))

    def test_a_leaked_identical_frame_loses_to_the_newest(self):
        frame = {"role": "dialog", "name": "Dialog", "extents": (10, 20, 400, 300)}
        self.frames(**{
            "/org/a11y/atspi/accessible/10": dict(frame),
            "/org/a11y/atspi/accessible/99": dict(frame),
        })  # fmt: skip
        self.assertEqual(
            ax_root(self.driver, self.metadata),
            (BUS, "/org/a11y/atspi/accessible/99"),
        )

    def test_unrelated_frames_are_ambiguous(self):
        self.frames(**{
            "/x": {"role": "dialog", "name": "Dialog", "extents": (10, 20, 400, 300)},
            "/y": {"role": "dialog", "name": "Dialog", "extents": (10, 20, 400, 300)},
        })  # fmt: skip
        self.driver._list_windows = lambda: [{**self.metadata}]
        self.assertIsNone(ax_root(self.driver, self.metadata))

    def test_identical_windows_match_frames_by_focus_or_creation_order(self):
        shown = ["enabled", "visible", "showing"]
        self.frames(**{
            "/x": {"role": "frame", "name": "Dialog", "states": list(shown)},
            "/y": {"role": "frame", "name": "Dialog", "states": list(shown)},
        })  # fmt: skip
        first = {**self.metadata, "focused": False}
        second = {**first, "id": first["id"] + 5}
        self.driver._list_windows = lambda: [second, first]
        self.assertEqual(ax_root(self.driver, first), (BUS, "/x"))
        self.assertEqual(ax_root(self.driver, second), (BUS, "/y"))
        # The focused one owns the active frame.
        self.driver.atspi.objects["/y"]["states"].append("active")
        focused = {**first, "focused": True}
        self.assertEqual(ax_root(self.driver, focused), (BUS, "/y"))

    def test_dormant_chromium_apps_are_activated_before_matching(self):
        driver, _ = driver_for(
            {"/f": {"role": "frame", "name": "Chrome", "extents": (0, 0, 800, 600)}},
            frames=[],
        )
        bus = driver.atspi
        original = bus.call

        def call(
            bus_name, path, interface, method, args=None, signature=None, timeout=3000
        ):
            if path == ROOT and bus_name == BUS and method == "GetAttributes":
                bus.frames = ["/f"]
                return ({},)
            if (
                path == ROOT
                and bus_name == BUS
                and method == "GetChildren"
                and not bus.frames
            ):
                return ([(BUS, "/org/a11y/atspi/null")],)
            return original(bus_name, path, interface, method, args, signature, timeout)

        bus.call = call
        metadata = {
            "id": 1,
            "pid": 42,
            "title": "Chrome",
            "x": 0,
            "y": 0,
            "width": 800,
            "height": 600,
        }
        with patch.object(time, "sleep"):
            self.assertEqual(ax_root(driver, metadata), (BUS, "/f"))


class MirrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_element_ids_are_stable_and_queries_see_states(self):
        driver, bound = driver_for(form())
        first = {
            node["name"]: node["id"]
            for node in (await driver._tree(bound, {"fresh": True}))["nodes"]
        }
        second = {
            node["name"]: node["id"]
            for node in (await driver._tree(bound, {"fresh": True}))["nodes"]
        }
        self.assertEqual(first, second)
        entry = next(
            n for n in (await driver._tree(bound, {}))["nodes"] if n["role"] == "entry"
        )
        self.assertIn("editable", entry["states"])
        self.assertIn("focusable", entry["states"])

    async def test_incremental_updates_reread_only_changed_subtrees(self):
        objects = form()
        driver, bound = driver_for(objects)
        await driver._tree(bound, {})
        objects["/wrap"]["children"].append("/new")
        objects["/new"] = {"role": "static", "name": "3 remaining"}
        objects["/entry"]["text"] = "fresh"
        driver.atspi.change("/wrap")
        driver.atspi.change("/entry", "props")
        driver.atspi.calls = 0
        result = await driver._tree(bound, {})
        incremental = driver.atspi.calls
        text = tree_text(result)
        self.assertIn("text 3 remaining", text)
        self.assertIn("Value: fresh", text)
        driver.atspi.calls = 0
        await driver._tree(bound, {"fresh": True})
        self.assertLess(
            incremental, driver.atspi.calls / 2
        )  # not a full walk of the window

    async def test_acting_rereads_the_enclosing_region_without_events(self):
        objects = {
            "/f": {"role": "frame", "name": "Page", "children": ["/doc"]},
            "/doc": {
                "role": "document web",
                "name": "Page",
                "children": ["/table", "/other"],
            },
            "/table": {"role": "table", "children": ["/head", "/r1", "/r2"]},
            "/head": {
                "role": "column header",
                "name": "Last Name",
                "actions": ["click"],
            },
            "/r1": {"role": "table row", "children": ["/c1"]},
            "/c1": {"role": "table cell", "name": "Smith"},
            "/r2": {"role": "table row", "children": ["/c2"]},
            "/c2": {"role": "table cell", "name": "Bach"},
            "/other": {"role": "heading", "name": "Elsewhere"},
        }
        driver, bound = driver_for(objects)
        await driver._tree(bound, {})
        header = next(
            n
            for n in (await driver._tree(bound, {}))["nodes"]
            if n["name"] == "Last Name"
        )
        driver._ref(bound, header["id"])  # acted on
        objects["/table"]["children"] = ["/head", "/r2", "/r1"]  # re-sorted silently
        names = [
            n["name"]
            for n in (await driver._tree(bound, {}))["nodes"]
            if n["role"] == "table cell"
        ]
        self.assertEqual(names, ["Bach", "Smith"])

    async def test_defunct_objects_reread_their_parent(self):
        objects = form()
        driver, bound = driver_for(objects)
        await driver._tree(bound, {})
        objects["/doc"]["children"] = ["/fresh"]
        objects["/fresh"] = {"role": "heading", "name": "Next page"}
        driver.atspi.changes[BUS] = {
            "structure": set(),
            "props": set(),
            "documents": set(),
            "defunct": {"/wrap"},
            "overflow": False,
        }
        self.assertIn("heading Next page", tree_text(await driver._tree(bound, {})))

    async def test_unknown_document_load_forces_a_full_read(self):
        objects = form()
        driver, bound = driver_for(objects)
        await driver._tree(bound, {})
        objects["/doc"]["children"].append("/late")
        objects["/late"] = {"role": "heading", "name": "Late content"}
        driver.atspi.changes[BUS] = {
            "structure": {"/late-doc"},
            "props": set(),
            "documents": {"/late-doc"},
            "overflow": False,
        }
        self.assertIn("Late content", tree_text(await driver._tree(bound, {})))

    async def test_untrusted_toolkits_are_read_completely(self):
        objects = form()
        driver, bound = driver_for(objects)
        driver.toolkits[BUS] = "qt"
        await driver._tree(bound, {})
        objects["/doc"]["children"].append("/silent")
        objects["/silent"] = {"role": "heading", "name": "No event"}
        self.assertIn("No event", tree_text(await driver._tree(bound, {})))

    async def test_virtual_containers_are_probed_not_enumerated(self):
        cells = {
            f"/c{r}{c}": {
                "role": "table cell",
                "name": f"{'AB'[c]}{r + 1}",
                "text": "7" if (r, c) == (0, 0) else "",
                "extents": (c * 80, 100 + r * 20, 80, 20),
            }
            for r in range(3)
            for c in range(2)
        }
        objects = {
            "/f": {
                "role": "frame",
                "name": "Sheet",
                "children": ["/sheet"],
                "extents": (0, 0, 800, 600),
            },
            "/sheet": {
                "role": "table",
                "children": list(cells),
                "count": 1073741824,
                "extents": (0, 100, 160, 60),
                "states": ["enabled", "visible", "showing", "manages_descendants"],
            },
            **cells,
        }
        driver, bound = driver_for(objects)
        original = driver.atspi.call

        def call(
            bus_name, path, interface, method, args=None, signature=None, timeout=3000
        ):
            if path == "/sheet" and method == "GetChildren":
                raise AssertionError("a huge virtual container must not be enumerated")
            return original(bus_name, path, interface, method, args, signature, timeout)

        driver.atspi.call = call
        text = tree_text(await driver._tree(bound, {}))
        self.assertIn("table [visible part: 1 of 1073741824 children]", text)
        self.assertIn("table cell A1, Value: 7", text)
        self.assertNotIn("B2", text)
