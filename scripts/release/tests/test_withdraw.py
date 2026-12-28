"""Tests for withdrawing a release."""

import pytest

from release.project import State
from release.registry import IMAGES
from release.tests.conftest import resume
from release.tests.fakes import CutError
from release.tools import ReleaseError
from release.versions import required
from release.withdraw import withdraw


@pytest.fixture(scope="module")
def prepared(prepare):
    """Publish two releases."""
    return prepare(lambda world: [world.release("main"), world.release("main")])


def notes(world, version):
    return world.visible()[f"v{version}"]["body"]


def test_the_release_before_it_takes_its_place(world, capsys):
    for _ in range(3):
        world.release("main")
    world.release("dev")

    withdraw(world.project, required("1.2"), "Loses\ndata, says @somebody")

    assert world.pointer("main")["version"] == "1.1"
    assert world.pointer("main")["withdrawn"] == ["1.2"]
    assert world.pointer("dev")["withdrawn"] == ["1.2"]
    for name in IMAGES:
        assert world.tagged(name, "latest") == world.tagged(name, "main") == "1.1"
        assert world.tagged(name, "1.2") == "1.2"
        assert world.tagged(name, "dev") == "1.3-dev.1"
    assert world.latest == "v1.1"
    assert "> **Withdrawn:** Loses data, says @\u200bsomebody" in notes(world, "1.2")
    assert notes(world, "1.2").startswith("<!-- commit ")
    assert "Withdrew 1.2; main is 1.1" in capsys.readouterr().out


def test_an_older_release_is_withdrawn_without_moving_the_channel(world):
    for _ in range(3):
        world.release("main")

    withdraw(world.project, required("1.0"), "Broken")

    assert world.pointer("main")["version"] == "1.2"
    assert world.pointer("main")["withdrawn"] == ["1.0"]
    assert world.tagged("backend", "latest") == "1.2"


def test_repeating_it_changes_nothing(world):
    world.release("dev")
    world.release("dev")
    withdraw(world.project, required("1.0-dev.2"), "Broken")
    before = notes(world, "1.0-dev.2"), world.pointer("dev"), world.registry.tags.copy()

    withdraw(world.project, required("1.0-dev.2"), "Another reason")

    assert before == (
        notes(world, "1.0-dev.2"),
        world.pointer("dev"),
        world.registry.tags,
    )
    assert world.github.latest is None


def test_the_next_release_replaces_it_and_never_takes_its_number(world):
    world.release("main")
    world.release("main")
    withdraw(world.project, required("1.1"), "Broken")

    assert world.release("main") == required("1.2")
    assert world.pointer("main")["version"] == "1.2"
    assert world.pointer("main")["withdrawn"] == ["1.1"]


def test_a_withdrawal_never_takes_back_a_release_its_list_lacks(world):
    """The job ends right after it changed the pointers, which nobody repairs then."""
    for channel in ("main", "dev", "dev"):
        world.release(channel)
    before = list(world.github.releases.values())
    world.release("main")
    world.github.listed = before
    world.programs.cut_after = True
    world.programs.cut_at = len(world.programs.changes)

    with pytest.raises(CutError):
        withdraw(world.project, required("1.1-dev.2"), "Broken")

    assert world.pointer("main")["version"] == "1.1"
    assert world.pointer("dev")["version"] == "1.1-dev.1"


def test_the_only_release_stays_named_but_is_withdrawn(world, capsys):
    world.release("main")

    withdraw(world.project, required("1.0"), "Broken")

    assert world.pointer("main")["version"] == "1.0"
    assert world.pointer("main")["withdrawn"] == ["1.0"]
    assert "::warning::1.0 is the only release of main" in capsys.readouterr().out


@pytest.mark.parametrize("version", ["1.7", "1.1"])
def test_only_published_releases_are_withdrawn(world, version):
    world.release("main")
    world.project.github.create_draft(required("1.1"), "")

    with pytest.raises(ReleaseError, match="is not a published release"):
        withdraw(world.project, required(version), "Broken")
    assert world.pointer("main")["withdrawn"] == []


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("number", range(6))
def test_an_interrupted_withdrawal_is_finished_by_the_next(
    prepared, tmp_path, monkeypatch, number, after
):
    world = resume(prepared, tmp_path / "world", monkeypatch)
    world.programs.cut_at, world.programs.cut_after = number, after

    with pytest.raises(CutError):
        withdraw(world.project, required("1.1"), "Broken")
    world.programs.cut_at = None
    withdraw(world.project, required("1.1"), "Broken")

    assert world.pointer("main")["version"] == "1.0"
    assert world.tagged("backend", "latest") == "1.0"
    assert notes(world, "1.1").count("**Withdrawn:**") == 1
    assert world.latest == "v1.0"


def test_a_release_published_meanwhile_wins(world, monkeypatch):
    """The withdrawal moves the image tags back while CI publishes the next one."""
    world.release("main")
    world.release("main")
    tag, tagged = type(world.project.registry).tag, []

    def racing(self, image, source, names):
        if not tagged:
            tagged.append(image)
            world.release("main")
        tag(self, image, source, names)

    monkeypatch.setattr(type(world.project.registry), "tag", racing)

    withdraw(world.project, required("1.1"), "Broken")

    assert world.pointer("main")["version"] == "1.2"
    assert world.pointer("main")["withdrawn"] == ["1.1"]
    assert {world.tagged(name, "latest") for name in IMAGES} == {"1.2"}
    assert State.read(world.project).newest("main") == required("1.2")
