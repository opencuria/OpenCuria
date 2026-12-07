"""Change events and pipelined requests on the accessibility bus (``atspi.py``)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from driver_fixtures import native

AtspiBus = native.atspi.AtspiBus


class Reply:
    def __init__(self, value):
        self.value = value

    def unpack(self):
        return self.value


class FakeConnection:
    """Answers each call at once; `fail` names methods that raise."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.calls = []
        self.subscribed = []
        self.unsubscribed = []

    def call(self, bus, path, interface, method, variant, *rest):
        callback, index = rest[-2], rest[-1]
        self.calls.append((method, variant))
        callback(self, (method, index), index)

    def call_finish(self, result):
        method, index = result
        if method in self.fail:
            raise RuntimeError(f"{method} failed")
        return Reply((method, index))

    def call_sync(self, bus, path, interface, method, *_):
        if method in self.fail:
            raise RuntimeError(f"{method} failed")
        return Reply((4242,))

    def signal_subscribe(self, *args):
        self.subscribed.append(args[1])
        return len(self.subscribed)

    def signal_unsubscribe(self, subscription):
        self.unsubscribed.append(subscription)


def bus(connection=None):
    """An AtspiBus over `connection` without a real D-Bus."""
    instance = AtspiBus.__new__(AtspiBus)
    instance.connection = connection or FakeConnection()
    instance.Gio = SimpleNamespace(
        DBusCallFlags=SimpleNamespace(NONE=0), DBusSignalFlags=SimpleNamespace(NONE=0)
    )
    instance.GLib = SimpleNamespace(Variant=lambda signature, args: (signature, args))
    instance.context = Mock(pending=Mock(return_value=False))
    instance.activity = {}
    instance.changes = {}
    instance.focused = {}
    instance.last_event = 0.0
    instance.subscriptions = []
    instance.listening = False
    instance.pids = {}
    return instance


def state(detail, value):
    return Reply((detail, value))


class EventTests(unittest.TestCase):
    def test_events_record_structure_and_property_changes_per_application(self):
        atspi = bus()
        atspi._event(None, ":1.5", "/a", "", "ChildrenChanged")
        atspi._event(None, ":1.5", "/b", "", "PropertyChange")
        atspi._event(None, ":1.5", "/doc", "", "LoadComplete")
        changes = atspi.take(":1.5")
        self.assertIn("/a", changes["structure"])
        self.assertIn("/b", changes["props"])
        self.assertEqual(changes["documents"], {"/doc"})
        self.assertGreater(atspi.activity[":1.5"], 0)
        self.assertEqual(atspi.take(":1.5")["structure"], set())

    def test_state_changes_track_focus_dead_objects_and_finished_loads(self):
        atspi = bus()
        atspi._event(None, ":1.5", "/entry", "", "StateChanged", state("focused", 1))
        atspi._event(None, ":1.5", "/old", "", "StateChanged", state("defunct", 1))
        atspi._event(None, ":1.5", "/doc", "", "StateChanged", state("busy", 0))
        atspi._event(None, ":1.5", "/x", "", "StateChanged", state("focused", 0))
        self.assertEqual(atspi.focused[":1.5"], "/entry")
        changes = atspi.take(":1.5")
        self.assertEqual(changes["defunct"], {"/old"})
        self.assertIn("/doc", changes["structure"])

    def test_too_many_changes_overflow_into_a_full_reread(self):
        atspi = bus()
        for index in range(4002):
            atspi._event(None, ":1.5", f"/n{index}", "", "PropertyChange")
        changes = atspi.take(":1.5")
        self.assertTrue(changes["overflow"])
        self.assertLessEqual(len(changes["props"]), 4001)


class RequestTests(unittest.TestCase):
    def test_many_returns_each_answer_and_failure_in_order(self):
        atspi = bus(FakeConnection(fail={"GetName"}))
        results = atspi.many(
            [
                (":1.5", "/a", "i", "GetRole", None, None),
                (":1.5", "/b", "i", "GetName", ("x",), "(s)"),
            ]
        )
        self.assertEqual(results[0], ("GetRole", 0))
        self.assertIsInstance(results[1], RuntimeError)
        self.assertEqual(atspi.connection.calls[1], ("GetName", ("(s)", ("x",))))

    def test_listening_subscribes_and_registers_every_event_once(self):
        atspi = bus()
        atspi.listen()
        atspi.listen()
        connection = atspi.connection
        self.assertEqual(len(connection.subscribed), 3)
        self.assertEqual(
            [call for call in connection.calls if call[0] == "RegisterEvent"],
            [
                ("RegisterEvent", ("(sass)", (event, [], "")))
                for event in AtspiBus.EVENTS
            ],
        )
        atspi.unlisten()
        atspi.unlisten()
        self.assertEqual(connection.unsubscribed, [1, 2, 3])
        self.assertEqual(
            sum(call[0] == "DeregisterEvent" for call in connection.calls),
            len(AtspiBus.EVENTS),
        )
        self.assertFalse(atspi.listening)

    def test_process_ids_are_cached_and_hidden_ones_are_none(self):
        atspi = bus()
        self.assertEqual(atspi.pid(":1.5"), 4242)
        atspi.connection.fail.add("GetConnectionUnixProcessID")
        self.assertEqual(atspi.pid(":1.5"), 4242)
        self.assertIsNone(atspi.pid(":1.6"))
        atspi.connection.fail.clear()
        self.assertIsNone(atspi.pid(":1.6"))


if __name__ == "__main__":
    unittest.main()
