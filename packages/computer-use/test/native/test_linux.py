"""Protocol error replies of the JSON-lines server (``linux.py``)."""

from __future__ import annotations

import unittest

from driver_fixtures import native


class ErrorReplyTests(unittest.TestCase):
    def test_raw_dbus_errors_become_actionable(self):
        reply = native.linux.error_reply(
            RuntimeError(
                "g-dbus-error-quark: GDBus.Error:org.freedesktop.DBus.Error."
                "UnknownObject: No such object path"
            )
        )
        self.assertEqual(reply["code"], "STALE_ELEMENT")
        # Xlib reports closed windows by error class name.
        bad_drawable = type("BadDrawable", (Exception,), {})
        self.assertEqual(
            native.linux.error_reply(bad_drawable("code = 9"))["code"], "WINDOW_CLOSED"
        )
        reply = native.linux.error_reply(
            native.common.DriverError("NOT_FOUND", "missing")
        )
        self.assertEqual((reply["code"], reply["error"]), ("NOT_FOUND", "missing"))
