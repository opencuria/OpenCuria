"""Fixtures for Computer Use and desktop tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from apps.harness.tests.computer_use.lease_support import DesktopWorld


@pytest.fixture
async def desktop_workspace() -> AsyncIterator[DesktopWorld]:
    world = DesktopWorld.create()
    yield world
    await world.aclose()
