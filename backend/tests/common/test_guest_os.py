"""Tests for the guest operating system vocabulary."""

from __future__ import annotations

import pytest

from common.guest_os import LINUX, WINDOWS, normalize_guest_os


def test_windows_stays_windows() -> None:
    """The one non-default value is kept."""
    assert normalize_guest_os("windows") == WINDOWS


@pytest.mark.parametrize("value", ["linux", None, "", "Windows", "macos", "win"])
def test_missing_or_unknown_values_mean_linux(value: str | None) -> None:
    """Anything but the exact value windows is Linux."""
    assert normalize_guest_os(value) == LINUX
