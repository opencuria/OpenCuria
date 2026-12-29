"""Tests for the numbers of releases."""

import re

import pytest

from release.tools import ReleaseError
from release.versions import Version, next_version, required
from repo_rules.repository import REPO_ROOT


def versions(*texts):
    return [required(text) for text in texts]


@pytest.mark.parametrize("text", ["1.0", "0.7", "12.345", "1.44-dev.17"])
def test_a_version_reads_as_it_is_written(text):
    version = required(text)

    assert str(version) == text
    assert Version.parse(text) == version
    assert version.tag == f"v{text}"
    assert Version.of_tag(f"v{text}") == version
    assert version.channel == ("dev" if "dev" in text else "main")


@pytest.mark.parametrize(
    "text",
    [
        *("", "1", "1.2.3", "01.2", "1.02", "1.2-dev", "1.2-dev.0", "1.2-dev.01"),
        *("1.2-rc.1", "1.2 ", "1.2\n", "-1.2", "latest", "0.0-local", "1.1234567"),
    ],
)
def test_anything_else_is_no_version(text):
    assert Version.parse(text) is None
    assert Version.of_tag(f"v{text}") is None
    with pytest.raises(ReleaseError, match="is not a version"):
        required(text)


def test_only_tags_with_a_v_are_releases():
    assert Version.of_tag("1.43") is None
    assert Version.of_tag("testflight-dev") is None


def test_the_installer_understands_every_version():
    script = (REPO_ROOT / "install.sh").read_text()
    (pattern,) = re.findall(r"^VERSION_PATTERN='\^(.+)\$'$", script, re.M)

    for text in ("1.0", "999999.999999", "1.44-dev.1", "1.44-dev.999999999"):
        assert Version.parse(text) is not None
        assert re.fullmatch(pattern, text)


def test_versions_are_ordered_by_number_and_a_dev_release_precedes_its_release():
    ordered = versions("0.9", "1.0-dev.2", "1.0-dev.10", "1.0", "1.9", "1.10-dev.1")

    assert sorted(set(ordered)) == ordered


@pytest.mark.parametrize(
    ("channel", "major", "taken", "expected"),
    [
        ("main", 1, [], "1.0"),
        ("dev", 1, [], "1.0-dev.1"),
        ("dev", 1, ["1.0-dev.1", "1.0-dev.9", "1.0-dev.10"], "1.0-dev.11"),
        ("main", 1, ["1.0-dev.10"], "1.0"),
        ("dev", 1, ["1.0-dev.10", "1.0"], "1.1-dev.1"),
        ("main", 1, ["1.0", "1.9", "1.10", "1.11-dev.3"], "1.11"),
        ("dev", 1, ["1.10", "1.11-dev.3"], "1.11-dev.4"),
        # A failed run burns its number: gaps are fine, a second use is not.
        ("main", 1, ["1.0", "1.2"], "1.3"),
        ("main", 2, ["1.57"], "2.0"),
        ("dev", 2, ["1.57", "1.58-dev.4"], "2.0-dev.1"),
        ("main", 2, ["1.57", "2.0-dev.3"], "2.0"),
        ("main", 2, ["1.57", "2.0", "2.1-dev.1"], "2.1"),
        # main still releases while dev prepares the next major version.
        ("main", 1, ["1.57", "2.0-dev.1"], "1.58"),
        ("dev", 2, ["1.57", "1.58", "2.0-dev.1"], "2.0-dev.2"),
    ],
)
def test_the_next_number_follows_every_taken_one(channel, major, taken, expected):
    numbers = versions(*taken)

    assert str(next_version(channel, major, numbers, numbers)) == expected


@pytest.mark.parametrize(
    ("channel", "major", "expected"),
    [("main", 1, "1.4"), ("dev", 1, "1.4-dev.2"), ("dev", 2, "2.0-dev.2")],
)
def test_a_number_without_a_release_is_used_up_but_decides_no_major_version(
    channel, major, expected
):
    published = versions("1.0", "1.2")
    taken = [*published, *versions("1.3", "1.4-dev.1", "2.0-dev.1", "9.0")]

    assert str(next_version(channel, major, taken, published)) == expected


@pytest.mark.parametrize(
    ("channel", "major", "published", "problem"),
    [
        ("dev", 1, ["1.57", "2.0-dev.1"], "went back from 2 to 1"),
        ("dev", 1, ["1.57", "2.0"], "went back from 2 to 1"),
        ("main", 1, ["1.57", "2.0"], "went back from 2 to 1"),
        ("dev", 3, ["1.57", "2.0-dev.1"], "3 does not follow 1"),
        ("main", 3, ["1.57"], "3 does not follow 1"),
    ],
)
def test_the_major_version_moves_one_step_at_a_time(channel, major, published, problem):
    numbers = versions(*published)

    with pytest.raises(ReleaseError, match=problem):
        next_version(channel, major, numbers, numbers)
