"""Tests for removing old dev releases with their images."""

from datetime import UTC, datetime, timedelta

import pytest

from release import prune as module
from release.claim import claim
from release.prune import prune
from release.publish import publish
from release.registry import IMAGES
from release.tests.conftest import resume
from release.tests.fakes import CutError, digest_of
from release.tools import ReleaseError
from release.versions import required
from release.withdraw import withdraw


@pytest.fixture(scope="module")
def prepared(prepare):
    """Publish dev and main releases."""

    def steps(world):
        for channel in ("dev", "dev", "main", "dev", "dev", "dev"):
            world.release(channel)
        list_tags(world)

    return prepare(steps)


@pytest.fixture
def releases(prepared, tmp_path, monkeypatch):
    """Start from them; only the newest two dev releases may stay."""
    monkeypatch.setattr(module, "KEPT", 2)
    return resume(prepared, tmp_path / "world", monkeypatch)


def list_tags(world):
    """Let GitHub's packages list the tags the registry knows."""
    for name in IMAGES:
        for package in world.github.packages[name].values():
            package["metadata"]["container"]["tags"] = [
                reference.partition(":")[2]
                for reference, digest in world.registry.tags.items()
                if reference.startswith(f"{name}:") and digest == package["name"]
            ]


def aged(world, days=60):
    """Let every image be as old as that."""
    then = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for packages in world.github.packages.values():
        for package in packages.values():
            package["updated_at"] = then


def held(world, name):
    """Return the versions a package still holds, and how many manifests."""
    packages = world.github.packages[name].values()
    tags = {tag for p in packages for tag in p["metadata"]["container"]["tags"]}
    return {tag for tag in tags if required_or_none(tag)}, len(packages)


def required_or_none(tag):
    return module.Version.parse(tag)


def assert_pruned(world):
    kept = {"1.0", "1.1-dev.2", "1.1-dev.3"}
    assert {tag.removeprefix("v") for tag in world.visible()} == kept
    assert {str(version) for version in world.project.git.released()} == kept
    for name in IMAGES:
        # An index and two platforms per release.
        assert held(world, name) == (kept, 3 * len(kept))
    assert world.pointer("dev")["version"] == "1.1-dev.3"


def test_the_newest_dev_releases_and_every_main_release_stay(releases):
    prune(releases.project)

    assert_pruned(releases)


def test_repeating_it_changes_nothing(releases):
    prune(releases.project)
    releases.programs.changes.clear()

    prune(releases.project)

    assert releases.programs.changes == []


# Three releases go: each the release, its tag and three manifests of three images.
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("number", [0, 1, 2, 5, 6, 7, 8, 9, 14, 32])
def test_an_interrupted_run_is_finished_by_the_next(releases, number, after):
    releases.programs.changes.clear()
    releases.programs.cut_at, releases.programs.cut_after = number, after

    with pytest.raises(CutError):
        prune(releases.project)
    releases.programs.cut_at = None
    # Without its index a part is one of the untagged images that go later.
    aged(releases)
    prune(releases.project)

    assert_pruned(releases)


def test_without_dev_releases_nothing_happens(world):
    world.release("main")
    world.programs.changes.clear()

    prune(world.project)

    assert world.programs.changes == []


def test_the_release_the_pointer_names_stays_however_old(releases):
    for number in (2, 3):
        withdraw(releases.project, required(f"1.1-dev.{number}"), "Broken")

    prune(releases.project)

    assert "v1.1-dev.1" in releases.visible()
    assert "v1.0-dev.2" not in releases.visible()


def test_drafts_of_overtaken_runs_go_and_a_running_release_stays(releases):
    old = releases.commit()
    claim(releases.project, "dev", 1, old)
    releases.project.git.push_tag(required("1.1-dev.4"), old)
    releases.release("dev")
    claim(releases.project, "dev", 1, releases.commit())
    claim(releases.project, "main", 1, releases.commit())
    list_tags(releases)

    prune(releases.project)

    drafts = [r["tag_name"] for r in releases.github.releases.values() if r["draft"]]
    assert drafts == ["v1.1-dev.6", "v1.1"]
    assert required("1.1-dev.4") not in releases.project.git.released()


def test_an_image_that_says_it_is_something_else_stays(releases, capsys):
    digest = releases.registry.tags["backend:1.0-dev.1"]
    labels = releases.registry.images[digest]["labels"]
    labels["org.opencontainers.image.version"] = "1.0"

    prune(releases.project)

    assert "1.0-dev.1" in held(releases, "backend")[0]
    assert "1.0-dev.1" not in held(releases, "webapp")[0]
    assert "::warning::backend@" in capsys.readouterr().out


def test_an_image_another_tag_needs_stays(releases):
    releases.registry.tags["webapp:latest"] = releases.registry.tags["webapp:1.0-dev.2"]
    list_tags(releases)

    prune(releases.project)

    assert "1.0-dev.2" in held(releases, "webapp")[0]
    assert "1.0-dev.2" not in held(releases, "backend")[0]


def test_an_image_with_another_tag_is_not_ours_to_delete(releases):
    digest = releases.registry.push("backend", "0.0-local", "before releases")
    foreign = releases.github.package("backend", digest, ["abcdef0"])
    aged(releases)

    prune(releases.project)

    assert foreign in releases.github.packages["backend"]


@pytest.fixture
def failed(world):
    """Leave the images of three runs that failed after they built them."""
    for _ in range(3):
        commit = world.commit()
        world.build("dev", commit, claim(world.project, "dev", 1, commit))
    return world


@pytest.mark.parametrize("released", [False, True], ids=["never", "released"])
def test_images_of_failed_runs_go_once_nobody_can_repeat_them(failed, released):
    versions = [failed.release("main"), failed.release("dev")] if released else []
    list_tags(failed)
    aged(failed)
    failed.build("dev", failed.head, required("1.7-dev.1"))

    prune(failed.project)

    names = {str(version) for version in versions}
    for name in IMAGES:
        # Every image is an index and two platforms; the youngest may still be needed.
        assert held(failed, name) == (names, 3 * len(names) + 3)
        for version in names:
            image = failed.registry.images[failed.registry.tags[f"{name}:{version}"]]
            left = {p["name"] for p in failed.github.packages[name].values()}
            assert set(image["parts"]) <= left


def release_untagged(world, channel):
    """Publish a release whose job fails before it tags the images."""
    commit = world.commit()
    version = claim(world.project, channel, 1, commit)
    build = world.build(channel, commit, version)
    world.programs.failing["imagetools create"] = 99
    with pytest.raises(ReleaseError, match="connection reset"):
        publish(world.project, build, world.key)
    world.programs.failing.clear()


def test_the_images_of_a_release_stay_although_its_job_never_tagged_them(world):
    release_untagged(world, "main")
    world.build("main", world.commit(), None)
    world.release("main")
    list_tags(world)
    aged(world)

    prune(world.project)

    for name in IMAGES:
        # Two releases with an index and two platforms each, not the unreleased image.
        assert held(world, name) == ({"1.1"}, 3 * 2)
    withdraw(world.project, required("1.1"), "Broken")
    assert world.tagged("backend", "latest") == "1.0"


def test_untagged_images_of_an_expired_release_go_after_it(world, monkeypatch):
    monkeypatch.setattr(module, "KEPT", 1)
    release_untagged(world, "dev")
    world.release("dev")
    list_tags(world)
    aged(world)

    prune(world.project)
    assert list(world.visible()) == ["v1.0-dev.2"]
    prune(world.project)

    for name in IMAGES:
        assert held(world, name) == ({"1.0-dev.2"}, 3)


def test_nothing_untagged_goes_while_a_tagged_image_cannot_be_read(failed, capsys):
    """One of them might be a part of it."""
    failed.github.package("backend", digest_of("unknown"), ["old"])
    aged(failed)

    prune(failed.project)

    assert len(failed.github.packages["backend"]) == 3 * 3 + 1
    assert failed.github.packages["webapp"] == {}
    assert "no untagged image is deleted" in capsys.readouterr().out


def test_an_outage_of_the_registry_deletes_nothing_untagged(failed):
    failed.release("dev")
    list_tags(failed)
    aged(failed)
    failed.programs.failing = {"imagetools inspect": 99}

    with pytest.raises(ReleaseError, match="connection reset"):
        prune(failed.project)

    assert len(failed.github.packages["backend"]) == 3 * 4


def test_a_stop_of_the_pointer_stays_however_old(releases):
    """Installations that lack a key pass through the dev release that brought it."""
    new = releases.keys(active=False, new=True)["new"]
    reserve = (releases.folder / "reserve.key").read_text()
    releases.release("dev", key=reserve)
    for _ in range(4):
        releases.release("dev", key=new)
        list_tags(releases)

        prune(releases.project)

        assert releases.pointer("dev")["stops"] == ["1.1-dev.4"]
    kept = {"v1.0", "v1.1-dev.4", "v1.1-dev.7", "v1.1-dev.8"}
    assert set(releases.visible()) == kept


def test_the_first_release_of_main_stays_the_way_to_a_key_it_brought(
    world, monkeypatch
):
    """The key signs when only the kept release shows that older ones lack it."""
    monkeypatch.setattr(module, "KEPT", 2)
    reserve = (world.folder / "reserve.key").read_text()
    world.release("dev")
    world.release("dev")
    new = world.keys(active=False, new=True)["new"]
    world.release("main", key=reserve)
    for key in (reserve, reserve, new, new):
        world.release("dev", key=key)
        list_tags(world)
        prune(world.project)

    assert world.pointer("dev")["version"] == "1.1-dev.4"
    assert world.pointer("dev")["stops"] == ["1.0"]
    kept = {"v1.0-dev.2", "v1.0", "v1.1-dev.3", "v1.1-dev.4"}
    assert set(world.visible()) == kept


def test_a_new_key_is_reached_from_releases_that_are_gone(world, monkeypatch):
    """It signs only after every release that lacks it was removed."""
    monkeypatch.setattr(module, "KEPT", 2)
    reserve = (world.folder / "reserve.key").read_text()
    world.release("dev")
    new = world.keys(active=False, new=True)["new"]
    for _ in range(3):
        world.release("dev", key=reserve)
    list_tags(world)
    prune(world.project)
    assert "v1.0-dev.1" not in world.visible()

    world.release("dev", key=new)

    assert world.pointer("dev")["version"] == "1.0-dev.5"
    assert world.pointer("dev")["stops"] == ["1.0-dev.2"]
    assert "v1.0-dev.2" in world.visible()
