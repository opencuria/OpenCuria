"""Shared driver helpers: text cleanup, states, roles and replies (``common.py``)."""

from __future__ import annotations

import asyncio
import contextvars
import threading
import unittest

from driver_fixtures import bits, native

common = native.common


class TextTests(unittest.TestCase):
    def test_clean_drops_object_placeholders_and_extra_whitespace(self):
        self.assertEqual(
            common._clean(f"Save{common.OBJECT}  as\n file"), "Save as file"
        )
        self.assertEqual(common._clean("  a\n\n b  ", multiline=True), "a\n\n b")
        self.assertEqual(common._clean(None), "")
        self.assertEqual(common._clean(0), "")
        self.assertEqual(common._clean(42), "42")

    def test_short_keeps_short_text_and_counts_cut_text(self):
        self.assertEqual(common._short("abc", limit=3), "abc")
        self.assertEqual(common._short("abcdef", limit=3), "abc… (6 chars)")

    def test_number_prints_numbers_compactly_and_keeps_other_values(self):
        self.assertEqual(common._number("2.50"), "2.5")
        self.assertEqual(common._number(3), "3")
        self.assertEqual(common._number(None), "None")
        self.assertEqual(common._number("n/a"), "n/a")


class StateTests(unittest.TestCase):
    def test_states_join_both_words_of_a_get_state_reply(self):
        reply = [bits("focused", "required")]
        states = common._states(reply)
        self.assertTrue(common._has(states, "focused"))
        self.assertTrue(common._has(states, "required"))
        self.assertFalse(common._has(states, "checked"))
        self.assertEqual(common._states([[5]]), 5)

    def test_failed_or_empty_replies_have_no_states(self):
        self.assertEqual(common._states(RuntimeError("gone")), 0)
        self.assertEqual(common._states(None), 0)
        self.assertEqual(common._states([]), 0)


class RoleTests(unittest.TestCase):
    def test_roles_get_one_name_across_toolkits(self):
        gtk4, shared = next(iter(common.GTK4_ROLES.items()))
        self.assertEqual(common._role(gtk4), shared)
        self.assertEqual(common._role("push button"), "push button")
        self.assertEqual(common._role(""), "unknown")
        self.assertEqual(common._role(None), "unknown")


class ReplyTests(unittest.TestCase):
    def test_ok_rejects_missing_and_failed_replies(self):
        self.assertTrue(common._ok(0))
        self.assertTrue(common._ok(""))
        self.assertFalse(common._ok(None))
        self.assertFalse(common._ok(RuntimeError("timeout")))

    def test_driver_errors_carry_their_code(self):
        error = common.DriverError("NO_ELEMENT", "Element 3 is gone")
        self.assertEqual((error.code, str(error)), ("NO_ELEMENT", "Element 3 is gone"))

    def test_bound_windows_get_a_unique_identity(self):
        first = common.BoundWindow(object())
        second = common.BoundWindow(object())
        self.assertNotEqual(first.identity, second.identity)
        self.assertEqual(first.transform, (0.0, 0.0, 1.0, 1.0))
        self.assertEqual(first.refs, {})


if __name__ == "__main__":
    unittest.main()


class InThreadTests(unittest.TestCase):
    def test_blocking_calls_run_off_the_loop_with_the_callers_context(self):
        bound = contextvars.ContextVar("bound")

        def call(value):
            return value, bound.get(), threading.get_ident()

        async def main():
            bound.set("request")
            return threading.get_ident(), await common.in_thread(call, 7)

        loop_thread, (value, seen, call_thread) = asyncio.run(main())
        self.assertEqual((value, seen), (7, "request"))
        self.assertNotEqual(call_thread, loop_thread)


class AffixTests(unittest.TestCase):
    def test_affixes_are_removed_once_and_only_where_present(self):
        self.assertEqual(common.without_prefix("_NET_A_B", "_NET_"), "A_B")
        self.assertEqual(common.without_prefix("A_NET_", "_NET_"), "A_NET_")
        self.assertEqual(common.without_prefix("abc", ""), "abc")
        self.assertEqual(common.without_suffix("a.desktop", ".desktop"), "a")
        self.assertEqual(common.without_suffix(".desktop.x", ".desktop"), ".desktop.x")
        self.assertEqual(common.without_suffix("abc", ""), "abc")
