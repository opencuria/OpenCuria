"""Fixtures of the runtime tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.support.guest import LocalGuest


@pytest.fixture
def guest(guest_control_root: Path) -> Iterator[LocalGuest]:
    """Return a guest whose launcher and brokers run in this process and its forks."""
    guest = LocalGuest(guest_control_root)
    yield guest
    guest.end()
