"""Tests for the pointers of the channels."""

import dataclasses
import json

import pytest

from release import pointers
from release.git import Git
from release.pointers import compute
from release.tests.conftest import World, git
from release.tools import ReleaseError
from release.versions import required

ALL = ["1.0", "1.1-dev.1", "1.1", "1.57", "1.58-dev.2", "2.0-dev.1", "2.0", "2.1"]


def versions(*texts):
    return {required(text) for text in texts}


def everyone(installed, offered):
    """No key was ever replaced."""
    return True


def pointer(channel, published, withdrawn=(), accepts=everyone, bringing=()):
    text = compute(
        channel,
        versions(*published),
        versions(*withdrawn),
        accepts,
        versions(*bringing),
    )
    document = json.loads(text or "")
    assert document["schema"] == 1
    assert document["channel"] == channel
    return document["version"], document["stops"], document["withdrawn"]


@pytest.mark.parametrize(
    ("channel", "published", "withdrawn", "expected"),
    [
        ("main", ["1.0"], [], ("1.0", [], [])),
        ("main", ["1.9", "1.10", "1.11-dev.1"], [], ("1.10", [], [])),
        ("dev", ["1.0-dev.9", "1.0-dev.10"], [], ("1.0-dev.10", [], [])),
        # Every older installation passes through the last release of a major.
        ("main", ALL, [], ("2.1", ["1.57"], [])),
        ("dev", ALL, [], ("2.0-dev.1", ["1.57"], [])),
        ("main", [*ALL, "3.0"], [], ("3.0", ["1.57", "2.1"], [])),
        ("main", ALL, ["2.1"], ("2.0", ["1.57"], ["2.1"])),
        ("main", ALL, ["1.57"], ("2.1", ["1.1"], ["1.57"])),
        ("dev", ALL, ["2.0-dev.1", "1.57"], ("1.58-dev.2", [], ["1.57", "2.0-dev.1"])),
        ("main", ALL, ["2.0-dev.1"], ("2.1", ["1.57"], [])),
        # The withdrawn release was replaced meanwhile.
        ("main", ["1.0", "1.1", "1.2"], ["1.1"], ("1.2", [], ["1.1"])),
        # Nothing better exists; an installer refuses it.
        ("main", ["1.0"], ["1.0"], ("1.0", [], ["1.0"])),
    ],
)
def test_a_pointer_follows_from_the_releases(channel, published, withdrawn, expected):
    assert pointer(channel, published, withdrawn) == expected


def test_a_channel_without_a_release_has_no_pointer():
    assert compute("main", versions("1.0-dev.1"), set(), everyone) is None
    assert compute("dev", versions("1.0"), set(), everyone) is None


# -- replaced keys ----------------------------------------------------------------------


def signed(**releases):
    """Return who accepts whom: per release the key that signed it and those it has."""
    known = {
        required(name.strip("v").replace("_dev_", "-dev.").replace("_", ".")): text
        for name, text in releases.items()
    }

    def accepts(installed, offered):
        return known[offered][0] in known[installed][1:]

    return accepts


# The first letter signed the release, the others are the keys it contains.
ROTATED = {"v1_0": "aar", "v1_1": "aar", "v1_2": "rrn", "v1_3": "rrn", "v1_4": "nrn"}


@pytest.mark.parametrize(
    ("releases", "withdrawn", "expected"),
    [
        # The new key did not sign yet: everybody knows the reserve key.
        (dict(list(ROTATED.items())[:4]), [], ("1.3", [])),
        (ROTATED, [], ("1.4", ["1.2"])),
        # The release that brought the key along was withdrawn: the next one does it.
        (ROTATED, ["1.2"], ("1.4", ["1.3"])),
        # One change after the other, and across a major version.
        ({**ROTATED, "v1_5": "nnm", "v1_6": "mnm"}, [], ("1.6", ["1.2", "1.5"])),
        ({**ROTATED, "v2_0": "nnm", "v2_1": "mnm"}, [], ("2.1", ["1.2", "1.4", "2.0"])),
        ({**ROTATED, "v2_0": "rrn"}, [], ("2.0", ["1.2", "1.4"])),
    ],
)
def test_a_release_that_brings_a_new_key_is_a_stop(releases, withdrawn, expected):
    names = [name.strip("v").replace("_", ".") for name in releases]

    version, stops, _ = pointer("main", names, withdrawn, signed(**releases))

    assert (version, stops) == expected


def test_a_way_out_is_a_stop_once_the_new_key_signs_again():
    """1.1 brought it along and is withdrawn; 1.0 cannot verify 1.2 but 1.3."""
    releases = {"v1_0": "aar", "v1_1": "rrn", "v1_2": "nrn", "v1_3": "rrn"}
    signs_again = {**releases, "v1_4": "nrn"}

    for found, stops in ((releases, []), (signs_again, ["1.3"])):
        names = [name.strip("v").replace("_", ".") for name in found]
        assert pointer("main", names, ["1.1"], signed(**found))[1] == stops


def test_a_stop_of_dev_may_be_a_dev_release_but_one_of_main_never():
    releases = {
        "v1_0": "aar",
        "v1_1_dev_1": "aar",
        "v1_1_dev_2": "rrn",
        "v1_1": "rrn",
        "v1_2_dev_1": "nrn",
        "v1_2": "nrn",
    }
    names = ["1.0", "1.1-dev.1", "1.1-dev.2", "1.1", "1.2-dev.1", "1.2"]

    assert pointer("dev", names, [], signed(**releases))[1] == ["1.1-dev.2"]
    assert pointer("main", names, [], signed(**releases))[1] == ["1.1"]


def test_a_stop_of_dev_stays_when_the_releases_that_needed_it_are_gone():
    accepts = signed(v1_0_dev_6="rrn", v1_0_dev_7="nrn", v1_0="nrn")
    names = ["1.0-dev.6", "1.0-dev.7"]

    assert pointer("dev", names, [], accepts)[1] == []
    assert pointer("dev", names, [], accepts, ["1.0-dev.6"])[1] == ["1.0-dev.6"]
    # Not one that is gone or withdrawn itself, and never on main.
    assert pointer("dev", names, [], accepts, ["1.0-dev.5"])[1] == []
    assert pointer("dev", names, ["1.0-dev.6"], accepts, ["1.0-dev.6"])[1] == []
    assert pointer("main", [*names, "1.0"], [], accepts, ["1.0-dev.6"])[1] == []
    # Nor what was the last release of a major version until the next one came.
    names = ["1.0", "1.1", "2.0-dev.1"]
    assert pointer("dev", names, bringing=["1.0"])[1] == ["1.1"]


def test_installations_without_a_way_are_named(capsys):
    """The only release that brought the key along is withdrawn."""
    releases = {"v1_0": "aar", "v1_1": "rrn", "v1_2": "nrn"}

    found = pointer("main", ["1.0", "1.1", "1.2"], ["1.1"], signed(**releases))

    assert found == ("1.2", [], ["1.1"])
    assert "::warning::Installations of 1.0 and older cannot verify 1.2" in (
        capsys.readouterr().out
    )


# -- the branch ---------------------------------------------------------------------------


def published(world, name):
    """Return a published release."""
    release = world.project.github.published(required(name))
    assert release is not None
    return release


def test_the_first_update_creates_the_branch_and_the_next_one_continues_it(world):
    repository = world.project.git
    world.release("main")
    first = git(world.origin, "rev-parse", "releases")
    world.release("dev")

    assert git(world.origin, "rev-parse", "releases^") == first
    assert git(world.origin, "ls-tree", "--name-only", "releases").split() == [
        "dev.json",
        "main.json",
    ]
    pointers.update(world.project, published(world, "1.0"), versions("1.0"))
    assert world.pointer("main")["withdrawn"] == ["1.0"]
    assert world.pointer("dev")["withdrawn"] == ["1.0"]
    assert git(world.origin, "log", "-1", "--format=%s", "releases") == (
        "main: 1.0 and dev: 1.1-dev.1"
    )
    assert pointers.pointed(repository, "dev") == required("1.1-dev.1")


def test_a_pointer_that_is_up_to_date_is_left_alone(world):
    world.release("main")
    before = git(world.origin, "rev-parse", "releases")

    pointers.update(world.project, published(world, "1.0"))

    assert git(world.origin, "rev-parse", "releases") == before


def test_a_withdrawn_version_stays_withdrawn(world):
    world.release("main")
    world.release("main")
    pointers.update(world.project, published(world, "1.1"), versions("1.1"))
    world.release("main")

    assert world.pointer("main") == {
        "schema": 1,
        "channel": "main",
        "version": "1.2",
        "stops": [],
        "withdrawn": ["1.1"],
    }


@pytest.mark.parametrize("lagging", [False, True], ids=["in time", "lagging"])
def test_a_pointer_never_goes_back_to_a_release_that_was_overtaken(world, lagging):
    """GitHub's list still lacks what another run published."""
    world.release("main")
    world.release("dev")
    world.release("dev")
    before = list(world.github.releases.values())
    world.release("main")
    if lagging:
        world.github.listed = before

    broken = published(world, "1.1-dev.2")
    pointers.update(world.project, broken, versions("1.1-dev.2"))

    assert world.pointer("main")["version"] == "1.1"
    assert world.pointer("dev")["version"] == "1.1-dev.1"


def test_a_release_that_was_deleted_by_hand_is_no_longer_named(world):
    world.release("main")
    world.release("main")
    number = next(
        n for n, r in world.github.releases.items() if r["tag_name"] == "v1.1"
    )
    del world.github.releases[number]

    pointers.update(world.project, published(world, "1.0"))

    assert world.pointer("main")["version"] == "1.0"


class Racing(Git):
    """Another run publishes a release before every push of this one."""

    races = 0
    world: World

    def push_pointers(self, head, files, message):
        if type(self).races > 0:
            type(self).races -= 1
            self.world.release("main")
            other = self.pointer_head()
            super().push_pointers(other, {"note.txt": f"{self.races}"}, "Other")
        return super().push_pointers(head, files, message)


@pytest.fixture
def racing(world, monkeypatch):
    """Return a project whose pointers another run changes at the same time."""
    monkeypatch.setattr(Racing, "world", world, raising=False)
    world.release("main")
    world.release("main")
    return dataclasses.replace(world.project, git=Racing(world.root))


def test_a_change_of_another_run_is_kept(world, racing, monkeypatch):
    monkeypatch.setattr(Racing, "races", 1)

    pointers.update(racing, published(world, "1.0"), versions("1.0"))

    assert world.pointer("main")["version"] == "1.2"
    assert world.pointer("main")["withdrawn"] == ["1.0"]
    assert "note.txt" in git(world.origin, "ls-tree", "--name-only", "releases")


def test_endless_changes_by_others_end_with_an_error(world, racing, monkeypatch):
    monkeypatch.setattr(Racing, "races", 99)

    with pytest.raises(ReleaseError, match="changes all the time"):
        pointers.update(racing, published(world, "1.0"), versions("1.0"))
