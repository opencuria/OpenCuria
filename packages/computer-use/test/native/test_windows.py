"""X11 window inventory and the bound window (``windows.py``)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from driver_fixtures import native

windows = native.windows
DriverError = native.common.DriverError
Mixin = windows.WindowMixin


class FakeWindow:
    """An X window with properties, a parent and WM hints."""

    def __init__(self, identifier, *, properties=None, parent=None, **hints):
        self.id = identifier
        self.properties = properties or {}
        self.parent = parent
        self.hints = hints

    def get_full_property(self, atom, _type):
        value = self.properties.get(atom)
        return SimpleNamespace(value=value) if value is not None else None

    def get_geometry(self):
        return SimpleNamespace(width=self.hints.get("width", 400), height=300)

    def get_wm_name(self):
        return self.hints.get("wm_name")

    def get_wm_class(self):
        return self.hints.get("wm_class")

    def get_wm_transient_for(self):
        return self.hints.get("transient")

    def query_tree(self):
        return SimpleNamespace(parent=self.parent)


#: Atoms that are property values; property names stay their own atoms.
ATOMS = {"_NET_WM_STATE_MODAL": 101, "_NET_WM_WINDOW_TYPE_DIALOG": 102}


def driver(active=None):
    """A driver over a fake X root."""
    root = FakeWindow(1, properties={"_NET_ACTIVE_WINDOW": active})
    root.translate_coords = lambda _window, x, y: SimpleNamespace(x=x + 10, y=y + 20)
    connection = SimpleNamespace(
        intern_atom=lambda name: ATOMS.get(name, name),
        get_atom_name=lambda atom: {v: k for k, v in ATOMS.items()}[atom],
        create_resource_object=lambda _kind, identifier: FakeWindow(identifier),
    )
    return SimpleNamespace(root=root, connection=connection, windows={})


def call(method, target, *args):
    """Run a mixin method on a fake driver, its helpers bound to the same driver."""
    for name in ("_property", "_geometry", "_metadata", "_focused"):
        setattr(target, name, getattr(Mixin, name).__get__(target))
    return getattr(Mixin, method)(target, *args)


class MetadataTests(unittest.TestCase):
    def test_reads_title_app_pid_geometry_and_parent(self):
        window = FakeWindow(
            5,
            properties={"_NET_WM_NAME": "Notes – gedit".encode(), "_NET_WM_PID": [42]},
            wm_class=("gedit", "Gedit"),
            transient=SimpleNamespace(id=4),
        )
        self.assertEqual(
            call("_metadata", driver(active=[5]), window),
            {
                "id": 5, "title": "Notes – gedit", "app": "Gedit", "pid": 42,
                "x": 10, "y": 20, "width": 400, "height": 300,
                "focused": True, "transient_for": 4,
            },
        )  # fmt: skip

    def test_falls_back_to_the_wm_name_and_an_x11_app_id(self):
        metadata = call(
            "_metadata", driver(active=[9]), FakeWindow(6, wm_name="Untitled")
        )
        self.assertEqual(
            (metadata["title"], metadata["app"], metadata["pid"]),
            ("Untitled", "x11:6", None),
        )
        self.assertEqual(
            (metadata["focused"], metadata["transient_for"]), (False, None)
        )

    def test_public_window_drops_driver_fields_and_names_type_and_modality(self):
        target = driver()
        call("_property", target, target.root, "x")
        target.connection.create_resource_object = lambda _kind, identifier: FakeWindow(
            identifier,
            properties={
                "_NET_WM_STATE": [101],
                "_NET_WM_WINDOW_TYPE": [102],
            },
        )
        public = Mixin._public_window(
            target, {"id": 5, "pid": 42, "title": "", "transient_for": None, "app": "a"}
        )
        self.assertEqual(
            public, {"id": 5, "app": "a", "modal": True, "window_type": "dialog"}
        )
        plain = driver()
        call("_property", plain, plain.root, "x")
        self.assertEqual(
            Mixin._public_window(
                plain, {"id": 6, "pid": 1, "title": "T", "transient_for": 5, "app": "b"}
            ),
            {"id": 6, "app": "b", "title": "T", "transient_for": 5, "modal": False, "window_type": "normal"},
        )  # fmt: skip


class BoundTests(unittest.TestCase):
    def setUp(self):
        self.x_error = type("XError", (Exception,), {})
        patcher = patch.object(windows.error, "XError", self.x_error)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_window_must_be_bound_with_its_identity_and_visible(self):
        target = driver()
        target.connection.pending_events = lambda: False
        bound = native.common.BoundWindow(Mock())
        bound.window.get_attributes.return_value = SimpleNamespace(
            map_state=windows.X.IsViewable
        )
        target.windows[5] = bound
        self.assertIs(
            Mixin._bound(target, {"windowId": 5, "identity": bound.identity}), bound
        )
        for args in ({"windowId": 5, "identity": "other"}, {"windowId": 6}):
            with self.subTest(args=args), self.assertRaises(DriverError) as raised:
                Mixin._bound(target, args)
            self.assertEqual(raised.exception.code, "WINDOW_CLOSED")
        bound.window.get_attributes.return_value = SimpleNamespace(map_state="unmapped")
        with self.assertRaises(DriverError) as hidden:
            Mixin._bound(target, {"windowId": 5, "identity": bound.identity})
        self.assertIn("not visible", str(hidden.exception))

    def test_a_closed_window_is_forgotten(self):
        target = driver()
        target.connection.pending_events = lambda: False
        bound = native.common.BoundWindow(Mock())
        x_error = type("XError", (Exception,), {})
        bound.window.get_attributes.side_effect = x_error()
        target.windows[5] = bound
        with (
            patch.object(windows.error, "XError", x_error),
            self.assertRaises(DriverError),
        ):
            Mixin._bound(target, {"windowId": 5, "identity": bound.identity})
        self.assertNotIn(5, target.windows)


class GeometryTests(unittest.TestCase):
    def test_gtk4_content_starts_inside_the_client_side_shadow(self):
        target = driver()
        shadowed = FakeWindow(5, properties={"_GTK_FRAME_EXTENTS": [8, 8, 6, 10]})
        self.assertEqual(call("_content_origin", target, shadowed), (18, 26))
        self.assertEqual(call("_content_origin", target, FakeWindow(6)), (10, 20))

    def test_the_toplevel_is_the_root_child_holding_the_window(self):
        target = driver()
        frame = FakeWindow(3, parent=target.root)
        inner = FakeWindow(4, parent=frame)
        self.assertIs(Mixin._toplevel(target, inner), frame)

    def test_plain_executables_name_single_word_commands_only(self):
        def desktop(command):
            return SimpleNamespace(get_commandline=lambda: command)

        self.assertEqual(Mixin._plain_executable(desktop("/usr/bin/GEdit %U")), "gedit")
        self.assertEqual(
            Mixin._plain_executable(desktop("xfce4-panel --preferences")), ""
        )
        self.assertEqual(Mixin._plain_executable(desktop(None)), "")


if __name__ == "__main__":
    unittest.main()
