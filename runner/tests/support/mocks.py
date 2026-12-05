"""Narrowing of the mocks tests install over typed attributes."""

from __future__ import annotations

from unittest.mock import AsyncMock


def mocked(value: object) -> AsyncMock:
    """Return *value*, an ``AsyncMock`` a test installed over a typed method."""
    assert isinstance(value, AsyncMock)
    return value
