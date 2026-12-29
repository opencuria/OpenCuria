"""Tests for claiming the number of a release."""

import pytest

from release.claim import claim
from release.tests.conftest import git
from release.tools import ReleaseError
from release.versions import required


def drafts(world):
    return [r["tag_name"] for r in world.github.releases.values() if r["draft"]]


def test_a_claim_is_an_invisible_draft_with_the_changes(world):
    first = world.release("main")
    world.commit("Fix it for @somebody <!-- commit " + "0" * 40 + " -->")
    commit = world.commit("x" * 500)

    version = claim(world.project, "main", 1, commit)

    assert (first, version) == (required("1.0"), required("1.1"))
    assert drafts(world) == ["v1.1"]
    assert list(world.visible()) == ["v1.0"]
    draft = list(world.github.releases.values())[-1]
    assert "target_commitish" not in draft
    lines = draft["body"].splitlines()
    assert lines[0] == f"<!-- commit {commit} -->"
    assert "### Changes since 1.0" in lines
    assert f"- {'x' * 200}" in lines
    assert "@somebody" not in draft["body"]


def test_a_repeated_run_keeps_its_number(world):
    commit = world.commit()

    versions = [claim(world.project, "dev", 1, commit) for _ in range(3)]

    assert versions == [required("1.0-dev.1")] * 3
    assert drafts(world) == ["v1.0-dev.1"]


def test_a_failed_run_leaves_its_number_to_nobody(world):
    claim(world.project, "main", 1, world.commit())

    assert claim(world.project, "main", 1, world.commit()) == required("1.1")
    assert claim(world.project, "dev", 1, world.commit()) == required("1.2-dev.1")


def test_main_releases_while_dev_prepares_the_next_major_version(world):
    world.release("main")
    world.release("dev", major=2)

    assert world.release("main") == required("1.1")
    assert world.release("dev", major=2) == required("2.0-dev.2")
    assert world.pointer("dev")["stops"] == ["1.1"]


def test_a_tag_without_a_release_decides_nothing(world):
    world.release("main")
    git(world.root, "push", "-q", "origin", "HEAD:refs/tags/v9.0")

    assert world.release("main") == required("1.1")
    assert world.release("dev") == required("1.2-dev.1")


def test_a_published_commit_keeps_its_version_on_every_channel(world):
    commit = world.commit()
    world.release("dev", commit)
    world.release("main", commit)

    assert claim(world.project, "main", 1, commit) == required("1.0")
    assert claim(world.project, "dev", 1, commit) == required("1.0-dev.1")
    assert drafts(world) == []


def test_a_commit_that_was_overtaken_becomes_no_release(world, capsys):
    old = world.commit()
    claim(world.project, "dev", 1, old)
    world.release("dev")

    assert claim(world.project, "dev", 1, old) is None
    assert "::notice::dev has a newer release" in capsys.readouterr().out


def test_two_runs_at_once_get_two_numbers(world):
    first, second = world.commit(), world.commit()
    won = []

    def rival():
        world.github.before_create = lambda: None
        won.append(claim(world.project, "main", 1, first))

    world.github.before_create = rival

    assert claim(world.project, "main", 1, second) == required("1.1")
    assert won == [required("1.0")]
    assert sorted(drafts(world)) == ["v1.0", "v1.1"]


def test_a_run_that_always_loses_gives_up_without_leaving_a_draft(world):
    commit, count = world.commit(), []

    def rival():
        count.append(1)
        number = world.github.number()
        tag = f"v1.{len(count) - 1}"
        fields = {
            "id": number,
            "tag_name": tag,
            "draft": True,
            "body": "",
            "assets": [],
        }
        world.github.releases[number] = fields

    world.github.before_create = rival

    with pytest.raises(ReleaseError, match="run this job again"):
        claim(world.project, "main", 1, commit)
    assert len(drafts(world)) == len(count)
