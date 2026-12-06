"""Clicking elements and setting their values (``actions.py``)."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

from driver_fixtures import driver_for, form, native, tree_text


class ActionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.objects = form()
        self.driver, self.bound = driver_for(self.objects)
        self.nodes = {
            n["name"] or n["role"]: n
            for n in (await self.driver._tree(self.bound, {}))["nodes"]
        }

    async def test_click_prefers_the_semantic_action(self):
        await self.driver._click_element(
            self.bound, self.driver._ref(self.bound, self.nodes["Save"]["id"]), {}
        )
        self.assertEqual(self.driver.atspi.actions, [("/save", 0)])

    async def test_stale_elements_are_reported(self):
        identifier = self.nodes["Save"]["id"]
        del self.objects["/save"]
        with self.assertRaises(native.common.DriverError) as caught:
            self.driver._ref(self.bound, identifier)
        self.assertEqual(caught.exception.code, "STALE_ELEMENT")

    async def test_set_value_uses_editable_text_and_verifies(self):
        self.objects["/entry"]["interfaces"] = ["Accessible", "Text", "EditableText"]
        result = await self.driver._set_value(
            self.bound,
            self.driver._ref(
                self.bound,
                self.nodes["Keywords"]["id"]
                if self.nodes["Keywords"]["role"] == "entry"
                else 0,
            ),
            "1.0.0",
        )
        self.assertEqual(result, {"value": "1.0.0"})
        self.assertEqual(self.objects["/entry"]["text"], "1.0.0")

    async def test_set_value_without_editable_text_replaces_by_keyboard(self):
        entry = next(n for n in self.nodes.values() if n["role"] == "entry")
        ref = self.driver._ref(self.bound, entry["id"])
        self.objects["/entry"]["interfaces"] = ["Accessible", "Text"]
        self.driver._focus = AsyncMock(side_effect=lambda _bound, ref: ref)
        self.driver._press = AsyncMock()

        async def paste(_bound, text):
            self.objects["/entry"]["text"] = text

        self.driver._paste_text = paste
        result = await self.driver._set_value(self.bound, ref, "neu")
        self.assertEqual(result, {"value": "neu"})
        self.driver._press.assert_any_await(self.bound, "BackSpace")

    async def test_mismatching_text_is_an_error_with_the_actual_value(self):
        entry = next(n for n in self.nodes.values() if n["role"] == "entry")
        ref = self.driver._ref(self.bound, entry["id"])
        self.objects["/entry"]["interfaces"] = ["Accessible", "Text"]
        self.driver._focus = AsyncMock(side_effect=lambda _bound, ref: ref)
        self.driver._press = AsyncMock()
        self.driver._paste_text = AsyncMock()
        self.driver._wait_text = AsyncMock(return_value="trunc")
        with self.assertRaises(native.common.DriverError) as caught:
            await self.driver._set_value(self.bound, ref, "truncated text")
        self.assertIn("'trunc'", str(caught.exception))

    async def test_boolean_values_toggle_only_when_needed(self):
        radio = next(n for n in self.nodes.values() if n["role"] == "radio button")
        ref = self.driver._ref(self.bound, radio["id"])

        async def click(_bound, _ref, _args):
            self.objects["/radio"]["states"] = [
                "enabled",
                "visible",
                "showing",
                "checked",
            ]

        self.driver._click_element = click
        self.assertEqual(
            await self.driver._set_value(self.bound, ref, True), {"checked": True}
        )
        self.driver._click_element = AsyncMock()
        self.assertEqual(
            await self.driver._set_value(self.bound, ref, True), {"checked": True}
        )
        self.driver._click_element.assert_not_awaited()

    async def test_acted_on_elements_are_reread_without_events(self):
        entry = next(n for n in self.nodes.values() if n["role"] == "entry")
        self.driver._ref(self.bound, entry["id"])
        self.objects["/entry"]["text"] = "changed silently"
        text = tree_text(await self.driver._tree(self.bound, {}))
        self.assertIn("Value: changed silently", text)
