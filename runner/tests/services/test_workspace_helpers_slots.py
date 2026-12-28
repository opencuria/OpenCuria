"""Slots of one workspace or guest are its own."""

from __future__ import annotations

from src.services.workspace_helpers import KeyedSlots


async def test_every_key_has_slots_of_its_own() -> None:
    slots: KeyedSlots[str] = KeyedSlots(2)
    async with slots.of("slow"), slots.of("slow"):
        assert slots.of("slow").locked()
        assert not slots.of("other").locked()
    assert not slots.of("slow").locked()
