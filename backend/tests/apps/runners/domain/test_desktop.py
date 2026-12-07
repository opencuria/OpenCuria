"""Workspace desktop geometry: even sizes within the supported range."""

from __future__ import annotations

import pytest

from apps.runners.domain.desktop import (
    MAX_DESKTOP_HEIGHT,
    MAX_DESKTOP_WIDTH,
    MIN_DESKTOP_HEIGHT,
    MIN_DESKTOP_WIDTH,
    validate_desktop_dimension,
    validate_desktop_geometry,
)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (MIN_DESKTOP_WIDTH, MIN_DESKTOP_HEIGHT),
        (1920, 1080),
        (MAX_DESKTOP_WIDTH, MAX_DESKTOP_HEIGHT),
    ],
)
def test_even_sizes_in_range_pass(width, height):
    assert validate_desktop_geometry(width, height) == (width, height)


@pytest.mark.parametrize(
    ("value", "kind", "message"),
    [
        (1921, "width", "Width must be an even number"),
        (1081, "height", "Height must be an even number"),
        (MIN_DESKTOP_WIDTH - 2, "width", "Width must be between 800 and 3840"),
        (MAX_DESKTOP_WIDTH + 2, "width", "Width must be between 800 and 3840"),
        (MIN_DESKTOP_HEIGHT - 2, "height", "Height must be between 600 and 2160"),
        (MAX_DESKTOP_HEIGHT + 2, "height", "Height must be between 600 and 2160"),
        (1920.0, "width", "Width must be an integer"),
        ("1920", "width", "Width must be an integer"),
        (True, "height", "Height must be an integer"),
        (None, "height", "Height must be an integer"),
    ],
)
def test_odd_out_of_range_or_non_integer_sizes_are_refused(value, kind, message):
    with pytest.raises(ValueError, match=message):
        validate_desktop_dimension(value, kind=kind)


def test_a_pair_names_the_failing_side():
    with pytest.raises(ValueError, match="Height"):
        validate_desktop_geometry(1920, 601)
    with pytest.raises(ValueError, match="Width"):
        validate_desktop_geometry(801, 600)
