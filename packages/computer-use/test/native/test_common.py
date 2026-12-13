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
        assert common.clean_text(f"Save{common.OBJECT}  as\n file") == "Save as file"
        assert common.clean_text("  a\n\n b\xa0 ", multiline=True) == "a\n\n b"
        assert common.clean_text(None) == ""
        assert common.clean_text(0) == ""
        assert common.clean_text(42) == "42"

    def test_short_keeps_short_text_and_counts_cut_text(self):
        assert common.shorten("abc", limit=3) == "abc"
        assert common.shorten("abcdef", limit=3) == "abc… (6 chars)"

    def test_number_prints_numbers_compactly_and_keeps_other_values(self):
        assert common.format_number("2.50") == "2.5"
        assert common.format_number(3) == "3"
        assert common.format_number(None) == "None"
        assert common.format_number("n/a") == "n/a"


class StateTests(unittest.TestCase):
    def test_states_join_both_words_of_a_get_state_reply(self):
        reply = [bits("focused", "required")]
        states = common.state_bits(reply)
        assert common.has_state(states, "focused")
        assert common.has_state(states, "required")
        assert not common.has_state(states, "checked")
        assert common.state_bits([[5]]) == 5

    def test_failed_or_empty_replies_have_no_states(self):
        assert common.state_bits(RuntimeError("gone")) == 0
        assert common.state_bits(None) == 0
        assert common.state_bits([]) == 0


class RoleTests(unittest.TestCase):
    def test_roles_get_one_name_across_toolkits(self):
        gtk4, shared = next(iter(common.GTK4_ROLES.items()))
        assert common.role_name(gtk4) == shared
        assert common.role_name("push button") == "push button"
        assert common.role_name("") == "unknown"
        assert common.role_name(None) == "unknown"


class ReplyTests(unittest.TestCase):
    def test_ok_rejects_missing_and_failed_replies(self):
        assert common.answered(0)
        assert common.answered("")
        assert not common.answered(None)
        assert not common.answered(RuntimeError("timeout"))

    def test_driver_errors_carry_their_code(self):
        error = common.DriverError("NO_ELEMENT", "Element 3 is gone")
        assert (error.code, str(error)) == ("NO_ELEMENT", "Element 3 is gone")

    def test_bound_windows_get_a_unique_identity(self):
        first = common.BoundWindow(object())
        second = common.BoundWindow(object())
        assert first.identity != second.identity
        assert first.transform == (0.0, 0.0, 1.0, 1.0)
        assert first.refs == {}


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
        assert (value, seen) == (7, "request")
        assert call_thread != loop_thread


class AffixTests(unittest.TestCase):
    def test_affixes_are_removed_once_and_only_where_present(self):
        assert common.without_prefix("_NET_A_B", "_NET_") == "A_B"
        assert common.without_prefix("A_NET_", "_NET_") == "A_NET_"
        assert common.without_prefix("abc", "") == "abc"
        assert common.without_suffix("a.desktop", ".desktop") == "a"
        assert common.without_suffix(".desktop.x", ".desktop") == ".desktop.x"
        assert common.without_suffix("abc", "") == "abc"
