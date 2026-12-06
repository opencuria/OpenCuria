"""Element text, on-screen geometry, scrolling and focus (``elements.py``)."""

from __future__ import annotations

import unittest

from driver_fixtures import BUS, driver_for, native


class ElementTests(unittest.IsolatedAsyncioTestCase):
    def test_gtk_screen_positions_off_by_the_window_frame_are_corrected(self):
        objects = {
            "/f": {"role": "frame", "name": "Doc"},
            # LibreOffice: screen position from the frame's outer corner (y 28)
            # instead of its content (y 56); the window-relative one is right.
            "/b": {
                "role": "toggle button",
                "extents": (645, 97, 33, 35),
                "window_extents": (645, 69, 33, 35),
            },
        }
        driver, bound = driver_for(objects)
        driver.toolkits[BUS] = "gtk"
        driver._geometry = lambda _window: (0, 56, 1920, 1024)
        driver._in_popup = lambda _bound, _x, _y: False
        ref = native.common.Ref(BUS, "/b", "toggle button", "")
        self.assertEqual(driver._extents(ref, bound), (645, 125, 33, 35))
        # Elements of popup windows keep their screen position.
        driver._in_popup = lambda _bound, _x, _y: True
        self.assertEqual(driver._extents(ref, bound), (645, 97, 33, 35))
        # Other toolkits are trusted.
        driver.toolkits[BUS] = "qt"
        driver._in_popup = lambda _bound, _x, _y: False
        self.assertEqual(driver._extents(ref, bound), (645, 97, 33, 35))

    async def test_a_field_replaced_on_focus_is_followed_to_its_successor(self):
        editable = ["enabled", "visible", "focusable", "editable"]
        objects = {
            "/f": {"role": "frame", "name": "Wiki", "children": ["/search"]},
            "/search": {"role": "entry", "name": "Search", "states": editable},
            "/combo": {
                "role": "combo box",
                "name": "Search",
                "states": [*editable, "showing", "focused"],
            },
        }
        driver, bound = driver_for(objects)
        bus = driver.atspi
        original = bus.call

        def call(bus_name, path, interface, method, *rest, **options):
            if method == "GrabFocus":
                # Chromium: the search box becomes a combo box object.
                bus.focused[BUS] = "/combo"
                return (True,)
            return original(bus_name, path, interface, method, *rest, **options)

        bus.call = call
        ref = await driver._focus(
            bound, native.common.Ref(BUS, "/search", "entry", "Search")
        )
        self.assertEqual((ref.path, ref.role), ("/combo", "combo box"))

    async def test_rows_without_scroll_to_are_wheeled_into_view(self):
        objects = {
            "/f": {"role": "frame", "name": "Files", "children": ["/cell"]},
            # GTK tree views report rows below the view but cannot ScrollTo.
            "/cell": {
                "role": "table cell",
                "name": "hallo.txt",
                "extents": (10, 900, 100, 20),
            },
        }
        driver, bound = driver_for(objects)
        wheel = []

        async def click(_bound, x, y, button):
            wheel.append(button)
            cell = objects["/cell"]["extents"]
            objects["/cell"]["extents"] = (cell[0], cell[1] - 60, *cell[2:])

        driver._click = click
        center = await driver._bring_into_view(
            bound, native.common.Ref(BUS, "/cell", "table cell", "")
        )
        self.assertIsNotNone(center)
        self.assertLess(center[1], 600)
        self.assertEqual(set(wheel), {5})

    def test_password_masks_confirm_the_typed_length(self):
        same = native.driver.LinuxDriver._same
        self.assertTrue(same("••••••", "secret"))
        self.assertFalse(same("•••••", "secret"))
        self.assertTrue(same("abc", "abc"))

    def test_rich_text_roots_read_their_paragraphs(self):
        objects = {
            "/editor": {
                "role": "section",
                "text": "\ufffc\ufffc",
                "children": ["/p1", "/p2"],
            },
            "/p1": {"role": "paragraph", "text": "Zeile 1"},
            "/p2": {"role": "paragraph", "text": "Zeile 2 🚀"},
        }
        driver, _ = driver_for(objects)
        self.assertEqual(
            driver._text(native.common.Ref(BUS, "/editor", "section", "")),
            "Zeile 1\nZeile 2 🚀",
        )
