"""Versions: their grammar, their order and installations without a release."""

from __future__ import annotations

import random
from typing import Any

import pytest
from pytest_django import Settings

from common.versions import Version, installed_version


def test_versions_sort_by_number_and_previews_before_their_release() -> None:
    ordered = [
        "0.0-local",
        "0.9",
        "1.2",
        "1.43-dev.2",
        "1.43-dev.17",
        "1.43",
        "1.44-dev.0",
        "1.100",
        "2.0-dev.1",
        "2.0",
    ]
    shuffled = random.sample(ordered, len(ordered))
    assert [str(version) for version in sorted(map(Version.parse, shuffled))] == ordered


@pytest.mark.parametrize(
    "text", ["", "1", "v1.2", "1.2.3", "01.2", "1.2-dev", "1.2-dev.", "1.2-rc.1", "x"]
)
def test_anything_else_is_a_development_installation(text: str) -> None:
    version = Version.parse(text)
    assert version.is_development
    assert version == Version.parse("0.0-local")
    assert str(version) == "0.0-local"


def test_the_installation_names_its_version(settings: Settings) -> None:
    assert installed_version().is_development
    settings.OPENCURIA_VERSION = "1.44-dev.17"
    version = installed_version()
    assert (version.major, version.minor, version.preview) == (1, 44, 17)
    assert not version.is_development
    assert version != "1.44-dev.17"
    other: Any = "1.45"
    with pytest.raises(TypeError):
        _ = version < other
