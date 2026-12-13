"""Shared fakes for the dependency-free tests of the native AT-SPI driver."""

from __future__ import annotations

import contextlib
import importlib
import sys
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Generic, TypeVar
from unittest.mock import MagicMock, patch

E = TypeVar("E", bound=BaseException)


def load_driver() -> SimpleNamespace:
    """Load the driver modules without a display or optional native packages."""
    sys.path.insert(0, str(Path(__file__).parents[2] / "native"))
    dependencies = {
        name: MagicMock()
        for name in ("structlog", "PIL", "Xlib", "Xlib.ext", "gi", "gi.repository")
    }
    with patch.dict(sys.modules, dependencies):
        return SimpleNamespace(
            **{
                name: importlib.import_module(name)
                for name in (
                    "atspi",
                    "common",
                    "driver",
                    "files",
                    "input_events",
                    "linux",
                    "observation",
                    "windows",
                )
            }
        )


class Raised(Generic[E]):
    """What a ``raises`` block raised."""

    def __init__(self) -> None:
        self.caught: E | None = None

    @property
    def exception(self) -> E:
        """The exception the block raised."""
        if self.caught is None:
            raise AssertionError("the block raised nothing yet")
        return self.caught


@contextlib.contextmanager
def raises(kind: type[E]) -> Generator[Raised[E], None, None]:
    """Expect *kind* from the block, like ``assertRaises`` without a test case.

    The suite runs on the standard library's unittest (the guests' Python has
    no pytest), so it has no ``pytest.raises``.
    """
    raised: Raised[E] = Raised()
    try:
        yield raised
    except kind as error:
        raised.caught = error
    else:
        raise AssertionError(f"{kind.__name__} was not raised")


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
        self, objects: dict[str, dict[str, Any]], frames: list[str], pid: int = 42
    ) -> None:
        self.objects = objects
        self.frames = frames
        self.process = pid
        self.listening = True
        self.activity: dict[str, float] = {}
        self.changes: dict[str, dict[str, Any]] = {}
        self.focused: dict[str, str] = {}
        self.actions: list[tuple[str, int]] = []
        self.calls = 0

    def pump(self) -> None:
        pass

    def take(self, bus: str) -> dict[str, Any]:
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

    def _get(self, bus, path, interface, name) -> Any:
        request = native.common.Request(
            bus, path, native.common.PROPERTIES, "Get", (interface, name), "(ss)"
        )
        return self.call(request)[0]

    def get_int(self, bus, path, interface, name):
        return int(self._get(bus, path, interface, name))

    def get_float(self, bus, path, interface, name):
        return float(self._get(bus, path, interface, name))

    def get_text(self, bus, path, interface, name):
        return str(self._get(bus, path, interface, name))

    def get_object(self, bus, path, interface, name):
        value = self._get(bus, path, interface, name)
        return (str(value[0]), str(value[1])) if value else None

    def call(self, request, timeout=3000):
        bus, path, _interface, method, args, _signature = request
        self.calls += 1
        if path == ROOT:
            answer = self._root_call(bus, method, args)
            if answer is not None:
                return answer
        node = self.objects.get(path)
        if node is None:
            raise RuntimeError(
                "GDBus.Error:org.freedesktop.DBus.Error.UnknownObject: gone"
            )
        handlers = {
            "GetChildren": self._children,
            "GetRoleName": lambda _path, node, _args: (node.get("role", "panel"),),
            "GetState": lambda _path, node, _args: (
                bits(*node.get("states", ["enabled", "visible", "showing"])),
            ),
            "GetAttributes": lambda _path, _node, _args: ({},),
            "GetInterfaces": self._interfaces,
            "GetRelationSet": self._relations,
            "GetExtents": self._extents,
            "GetAccessibleAtPoint": self._at_point,
            "GetName": self._action_name,
            "DoAction": self._do_action,
            "GetText": lambda _path, node, args: (
                node.get("text", "")[args[0] : args[1]],
            ),
            "SetTextContents": self._set_text,
            "Get": self._property,
        }
        handler = handlers.get(method)
        if handler is None:
            raise RuntimeError(f"unsupported {method} {args}")
        return handler(path, node, args)

    def _root_call(self, bus, method, args):
        """The desktop root: the registry lists this bus, the bus its frames."""
        if bus == native.common.REGISTRY:
            return ([(BUS, ROOT)],)
        if method == "GetChildren":
            return ([(BUS, frame) for frame in self.frames],)
        if method == "Get" and args[1] == "ToolkitName":
            return ("GTK",)
        return None

    def _children(self, _path, node, _args):
        return ([(BUS, child) for child in node.get("children", [])],)

    def _interfaces(self, _path, node, _args):
        derived = (
            ["Accessible"]
            + (["Action"] if "actions" in node else [])
            + (["Text"] if "text" in node else [])
        )
        return ([f"org.a11y.atspi.{name}" for name in node.get("interfaces", derived)],)

    def _relations(self, _path, node, _args):
        labels = [(BUS, label) for label in node.get("labels", [])]
        return ([(native.common.LABELLED_BY, labels)],)

    def _extents(self, _path, node, args):
        if args[0] == native.common.WINDOW and "window_extents" in node:
            return (node["window_extents"],)
        return (node.get("extents", (0, 0, 0, 0)),)

    def _at_point(self, _path, node, args):
        px, py = args[0], args[1]
        for child in node.get("children", []):
            cx, cy, cw, ch = self.objects[child].get("extents", (0, 0, 0, 0))
            if cx <= px < cx + cw and cy <= py < cy + ch:
                return ((BUS, child),)
        return ((BUS, "/org/a11y/atspi/null"),)

    def _action_name(self, _path, node, args):
        actions = node.get("actions", [])
        if args[0] >= len(actions):
            raise RuntimeError("no such action")
        return (actions[args[0]],)

    def _do_action(self, path, _node, args):
        self.actions.append((path, args[0]))
        return (True,)

    def _set_text(self, _path, node, args):
        node["text"] = args[0]
        return (True,)

    def _property(self, _path, node, args):
        name = args[1]
        if name == "NActions" and "actions" not in node:
            raise RuntimeError("no action interface")
        if name == "CharacterCount" and "text" not in node:
            raise RuntimeError("no text interface")
        values = {
            "Name": lambda: node.get("name", ""),
            "ChildCount": lambda: node.get("count", len(node.get("children", []))),
            "Description": lambda: node.get("description", ""),
            "NActions": lambda: len(node["actions"]),
            "CharacterCount": lambda: len(node["text"]),
        }
        if name in values:
            return (values[name](),)
        if name in node.get("numbers", {}):
            return (node["numbers"][name],)
        raise RuntimeError(f"unsupported Get {args}")

    def many(self, requests, timeout=3000):
        return [self._result(request) for request in requests]

    def _result(self, request):
        """One answer of a batch: the result, or the error the call raised."""
        try:
            return self.call(request)
        except Exception as exc:  # noqa: BLE001 -- mirrors the real batch API
            return exc


def driver_for(
    objects: dict[str, dict[str, Any]], frames: list[str] | None = None
) -> tuple[Any, Any]:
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

    async def root_for(_bound):
        return bound.root

    driver._root_for = root_for
    return driver, bound


def form() -> dict[str, dict[str, Any]]:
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


def tree_text(result: dict[str, Any]) -> str:
    """The tree result as indented ``<id> <line>`` rows."""
    return "\n".join(
        "\t" * node["depth"] + f"{node['id']} {node['line']}"
        for node in result["nodes"]
    )
