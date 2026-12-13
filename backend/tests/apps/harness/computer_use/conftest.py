"""Fixtures for Computer Use and desktop tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld


@pytest.fixture
async def desktop_workspace() -> AsyncIterator[DesktopWorld]:
    world = DesktopWorld.create()
    yield world
    await world.aclose()
