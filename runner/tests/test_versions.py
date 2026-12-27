"""Versions: their grammar, their order and installations without a release."""

from __future__ import annotations

import random

import pytest

from src.versions import Version, runner_version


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


def test_a_version_names_its_parts() -> None:
    version = Version.parse("1.44-dev.17\n")
    assert (version.major, version.minor, version.preview) == (1, 44, 17)
    assert not version.is_development
    assert Version.parse("1.44").preview is None


@pytest.mark.parametrize(
    "text", ["", "1", "v1.2", "1.2.3", "01.2", "1.2-dev", "1.2-dev.", "1.2-rc.1", "x"]
)
def test_anything_else_is_a_development_installation(text) -> None:
    version = Version.parse(text)
    assert version.is_development
    assert version == Version.parse("0.0-local")
    assert str(version) == "0.0-local"


def test_the_runner_reads_the_version_its_release_was_built_with(tmp_path) -> None:
    file = tmp_path / "VERSION"
    assert runner_version(file).is_development
    file.write_text("1.43\n")
    assert str(runner_version(file)) == "1.43"
    file.write_bytes(b"\xff\xfe1.43")
    assert runner_version(file).is_development
