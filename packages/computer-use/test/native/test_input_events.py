"""Typed keys and clipboard pastes (``input_events.py``)."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from driver_fixtures import BUS, bits, driver_for, native


class KeyboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_type_characters_handles_xlib_map_objects_and_unmapped_symbols(self):
        driver, bound = driver_for({})
        mapping = {ord("a"): [(38, 0)], ord("A"): [(38, 1)]}
        connection = Mock()
        # Xlib answers with a one-shot iterator, not a list.
        connection.keysym_to_keycodes.side_effect = lambda keysym: iter(
            mapping.get(keysym, [])
        )
        connection.display.info = SimpleNamespace(min_keycode=8, max_keycode=12)
        connection.get_keyboard_mapping.return_value = [(1,), (1,), (0, 0), (1,), (0,)]
        driver.connection = connection
        sent = []
        driver._send_key = lambda _bound, code, pressed, state, shift=False: (
            sent.append((code, pressed, state))
        )
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            count = await driver._type_characters(bound, "aA€")
        self.assertEqual(count, 3)
        self.assertEqual(sent[0], (38, True, 0))
        self.assertEqual(sent[2], (38, True, native.input_events.X.ShiftMask))
        remapped = connection.change_keyboard_mapping.call_args_list
        self.assertEqual(remapped[0].args, (12, [(0x01000000 + ord("€"),) * 2]))
        self.assertEqual(remapped[-1].args, (12, [(0, 0)]))


class PasteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.driver = native.driver.LinuxDriver.__new__(native.driver.LinuxDriver)
        self.driver.connection = Mock()
        self.driver._press = AsyncMock()
        self.bound = native.common.BoundWindow(Mock())
        self.clipboard = Mock()
        self.clipboard.returncode = None
        self.clipboard.stdin.drain = AsyncMock()
        self.clipboard.wait = AsyncMock(return_value=0)

    async def test_paste_waits_until_new_clipboard_owner_is_ready(self):
        owners = [SimpleNamespace(id=1), SimpleNamespace(id=1), SimpleNamespace(id=2)]
        self.driver.connection.get_selection_owner.side_effect = owners
        with (
            patch.object(
                asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=self.clipboard,
            ),
            patch.object(asyncio, "sleep", new_callable=AsyncMock),
        ):
            await self.driver._paste_text(self.bound, "Unicode ä😀")
        self.driver._press.assert_awaited_once_with(self.bound, "Control_L+v")
        self.clipboard.stdin.write.assert_called_once_with("Unicode ä😀".encode())

    async def test_terminals_receive_typed_keys_instead_of_a_paste(self):
        self.bound.root = (BUS, "/f")
        self.bound.mirror = {
            "nodes": {"/t": {"role": "terminal", "states": bits("focused")[0]}}
        }
        self.driver.atspi = SimpleNamespace(focused={})
        self.driver._type_characters = AsyncMock(return_value=4)
        await self.driver._paste_text(self.bound, "ls\n")
        self.driver._type_characters.assert_awaited_once_with(self.bound, "ls\n")
        self.driver._press.assert_not_awaited()

    async def test_unacquired_clipboard_does_not_send_a_paste_shortcut(self):
        self.driver.connection.get_selection_owner.return_value = SimpleNamespace(id=1)
        with (
            patch.object(
                asyncio,
                "create_subprocess_exec",
                new_callable=AsyncMock,
                return_value=self.clipboard,
            ),
            patch.object(
                native.input_events,
                "time",
                SimpleNamespace(monotonic=Mock(side_effect=[0, 2])),
            ),
            self.assertRaises(native.common.DriverError) as error,
        ):
            await self.driver._paste_text(self.bound, "text")
        self.assertEqual(error.exception.code, "CLIPBOARD_UNAVAILABLE")
        self.driver._press.assert_not_awaited()
