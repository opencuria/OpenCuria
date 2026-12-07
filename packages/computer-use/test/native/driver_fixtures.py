"""Shared fakes for the dependency-free tests of the native AT-SPI driver."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def load_driver() -> SimpleNamespace:
    """Load the driver modules without a display or optional native packages."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "native"))
    dependencies = {name: MagicMock() for name in ("structlog", "PIL", "Xlib")}
    with patch.dict(sys.modules, dependencies):
        return SimpleNamespace(
            **{
                name: importlib.import_module(name)
                for name in (
                    "atspi",
                    "common",
                    "driver",
                    "input_events",
                    "linux",
                    "observation",
                    "windows",
                )
            }
        )


native = load_driver()
BUS = ":1.5"
ROOT = native.common.ROOT


def bits(*names: str) -> list[int]:
    """Encode AT-SPI state names as the two 32-bit words GetState returns."""
    value = 0
    for name in names:
        value |= 1 << native.common.STATES[name]
    return [value & 0xFFFFFFFF, value >> 32]


class FakeBus:
    """An in-memory AT-SPI application tree with the driver's call surface."""

    def __init__(
        self, objects: dict[str, dict], frames: list[str], pid: int = 42
    ) -> None:
        self.objects = objects
        self.frames = frames
        self.process = pid
        self.listening = True
        self.activity: dict[str, float] = {}
        self.changes: dict[str, dict] = {}
        self.focused: dict[str, str] = {}
        self.actions: list[tuple[str, int]] = []
        self.calls = 0

    def pump(self) -> None:
        pass

    def take(self, bus: str) -> dict:
        return self.changes.pop(bus, None) or {
            "structure": set(),
            "props": set(),
            "documents": set(),
            "overflow": False,
        }

    def change(self, path: str, kind: str = "structure") -> None:
        """Record an AT-SPI event for ``path`` as the event listener would."""
        entry = self.changes.setdefault(
            BUS,
            {"structure": set(), "props": set(), "documents": set(), "overflow": False},
        )
        entry[kind].add(path)

    def pid(self, bus: str) -> int:
        return self.process

    def get(self, bus, path, interface, name):
        properties = native.common.PROPERTIES
        return self.call(bus, path, properties, "Get", (interface, name))[0]

    def call(
        self, bus, path, interface, method, args=None, signature=None, timeout=3000
    ):
        self.calls += 1
        if path == ROOT and bus == native.common.REGISTRY:
            return ([(BUS, ROOT)],)
        if path == ROOT:
            if method == "GetChildren":
                return ([(BUS, frame) for frame in self.frames],)
            if method == "Get" and args[1] == "ToolkitName":
                return ("GTK",)
        node = self.objects.get(path)
        if node is None:
            raise RuntimeError(
                "GDBus.Error:org.freedesktop.DBus.Error.UnknownObject: gone"
            )
        if method == "GetChildren":
            return ([(BUS, child) for child in node.get("children", [])],)
        if method == "GetRoleName":
            return (node.get("role", "panel"),)
        if method == "GetState":
            return (bits(*node.get("states", ["enabled", "visible", "showing"])),)
        if method == "GetAttributes":
            return ({},)
        if method == "GetInterfaces":
            derived = (
                ["Accessible"]
                + (["Action"] if "actions" in node else [])
                + (["Text"] if "text" in node else [])
            )
            return (
                [f"org.a11y.atspi.{name}" for name in node.get("interfaces", derived)],
            )
        if method == "GetRelationSet":
            return (
                [
                    (
                        native.common.LABELLED_BY,
                        [(BUS, label) for label in node.get("labels", [])],
                    )
                ],
            )
        if method == "GetExtents":
            if args[0] == native.common.WINDOW and "window_extents" in node:
                return (node["window_extents"],)
            return (node.get("extents", (0, 0, 0, 0)),)
        if method == "GetAccessibleAtPoint":
            px, py = args[0], args[1]
            for child in node.get("children", []):
                cx, cy, cw, ch = self.objects[child].get("extents", (0, 0, 0, 0))
                if cx <= px < cx + cw and cy <= py < cy + ch:
                    return ((BUS, child),)
            return ((BUS, "/org/a11y/atspi/null"),)
        if method == "GetName":
            actions = node.get("actions", [])
            if args[0] >= len(actions):
                raise RuntimeError("no such action")
            return (actions[args[0]],)
        if method == "DoAction":
            self.actions.append((path, args[0]))
            return (True,)
        if method == "GetText":
            return (node.get("text", "")[args[0] : args[1]],)
        if method == "SetTextContents":
            node["text"] = args[0]
            return (True,)
        if method == "Get":
            name = args[1]
            if name == "Name":
                return (node.get("name", ""),)
            if name == "ChildCount":
                return (node.get("count", len(node.get("children", []))),)
            if name == "Description":
                return (node.get("description", ""),)
            if name == "NActions":
                if "actions" not in node:
                    raise RuntimeError("no action interface")
                return (len(node["actions"]),)
            if name == "CharacterCount":
                if "text" not in node:
                    raise RuntimeError("no text interface")
                return (len(node["text"]),)
            if name in node.get("numbers", {}):
                return (node["numbers"][name],)
        raise RuntimeError(f"unsupported {method} {args}")

    def many(self, requests, timeout=3000):
        results = []
        for bus, path, interface, method, args, signature in requests:
            try:
                results.append(self.call(bus, path, interface, method, args, signature))
            except Exception as exc:  # noqa: BLE001 -- mirrors the real batch API
                results.append(exc)
        return results


def driver_for(objects: dict[str, dict], frames: list[str] | None = None) -> tuple:
    """A driver bound to window 7 whose AT-SPI bus serves ``objects``."""
    driver = native.driver.LinuxDriver.__new__(native.driver.LinuxDriver)
    driver.atspi = FakeBus(objects, frames or ["/f"])
    driver.windows = {}
    driver.next_element = 1
    driver.touched = set()
    driver.touch_focus = False
    driver.toolkits = {}
    driver.coord_types = {}
    driver.extent_bound = None
    driver.viewport = None
    driver.dirty = False
    driver.action_at = 0.0
    driver.execution_id = "test"
    metadata = {
        "id": 7,
        "pid": 42,
        "title": "Form",
        "x": 0,
        "y": 0,
        "width": 800,
        "height": 600,
    }
    driver._metadata = lambda _window: metadata
    driver._geometry = lambda _window: (0, 0, 800, 600)
    bound = native.common.BoundWindow(SimpleNamespace(id=7))
    bound.root = (BUS, "/f")
    bound.ax_observed = True
    driver._root_for = lambda _bound: bound.root
    return driver, bound


def form() -> dict[str, dict]:
    """A web form with a labelled entry, a button, a combo box and a table."""
    return {
        "/f": {
            "role": "frame",
            "name": "Form",
            "children": ["/doc"],
            "extents": (0, 0, 800, 600),
        },
        "/doc": {
            "role": "document web",
            "name": "Page",
            "children": ["/wrap", "/combo", "/table", "/hidden"],
        },
        "/wrap": {"role": "section", "children": ["/label", "/entry", "/save"]},
        "/label": {"role": "static", "name": "Keywords"},
        "/entry": {
            "role": "entry",
            "name": "Keywords",
            "text": "old￼",
            "states": ["enabled", "visible", "showing", "editable", "focusable"],
            "actions": ["activate", "showContextMenu"],
        },
        "/save": {
            "role": "push button",
            "name": "Save",
            "actions": ["press", "showContextMenu"],
            "children": ["/save-text"],
        },
        "/save-text": {"role": "static", "name": "Save"},
        "/combo": {
            "role": "combo box",
            "name": "Language",
            "actions": ["open"],
            "states": ["enabled", "visible", "showing", "expandable", "focusable"],
            "children": ["/menu"],
        },
        "/menu": {"role": "menu", "states": ["enabled"], "children": ["/en", "/de"]},
        "/en": {
            "role": "menu item",
            "name": "English",
            "states": ["enabled", "selected"],
            "actions": ["select"],
        },
        "/de": {
            "role": "menu item",
            "name": "Deutsch",
            "states": ["enabled"],
            "actions": ["select"],
        },
        "/table": {"role": "table", "children": ["/hrow", "/row"]},
        "/hrow": {"role": "table row", "children": ["/h1", "/h2"]},
        "/h1": {"role": "column header", "name": "Question"},
        "/h2": {"role": "column header", "name": "None"},
        "/row": {"role": "table row", "children": ["/c1", "/c2"]},
        "/c1": {"role": "table cell", "name": "Violence"},
        "/c2": {"role": "table cell", "children": ["/radio"]},
        "/radio": {
            "role": "radio button",
            "states": ["enabled", "visible", "showing", "focusable"],
            "actions": ["select"],
        },
        "/hidden": {
            "role": "panel",
            "states": ["enabled"],
            "children": ["/ghost", "/kept"],
        },
        "/ghost": {"role": "push button", "name": "Unmount", "states": ["enabled"]},
        "/kept": {
            "role": "push button",
            "name": "List View",
            "states": ["enabled", "visible"],
        },
    }


def tree_text(result: dict) -> str:
    """The tree result as indented ``<id> <line>`` rows."""
    return "\n".join(
        "\t" * node["depth"] + f"{node['id']} {node['line']}"
        for node in result["nodes"]
    )
