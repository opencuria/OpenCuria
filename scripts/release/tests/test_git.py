"""Tests against a real repository and its remote."""

import pytest

from release.git import Git
from release.tests.conftest import git
from release.tools import ReleaseError
from release.versions import required


def test_released_versions_are_the_version_tags_of_the_remote(world):
    first, second = world.head, world.commit()
    git(world.root, "tag", "v9.9")
    git(world.root, "push", "-q", "origin", f"{first}:refs/tags/v1.0")
    git(world.root, "push", "-q", "origin", f"{first}:refs/tags/testflight-dev")
    git(world.root, "tag", "-a", "v1.1", "-m", "Annotated", second)
    git(world.root, "push", "-q", "origin", "v1.1")

    assert world.project.git.released() == {
        required("1.0"): first,
        required("1.1"): second,
    }


def test_a_tag_is_pushed_once_and_never_moved(world):
    repository, version, first = world.project.git, required("1.0"), world.head
    repository.push_tag(version, first)
    repository.push_tag(version, first)

    with pytest.raises(ReleaseError, match="push"):
        repository.push_tag(version, world.commit())
    assert repository.released() == {version: first}


def test_deleting_a_tag_can_be_repeated(world):
    repository, version = world.project.git, required("1.0-dev.1")
    repository.push_tag(version, world.head)

    repository.delete_tag(version)
    repository.delete_tag(version)

    assert repository.released() == {}


def test_ancestors_and_the_subjects_between_commits(world):
    repository, first = world.project.git, world.head
    second = world.commit("Second")
    third = world.commit("Third")

    assert repository.is_ancestor(first, third)
    assert not repository.is_ancestor(third, first)
    assert not repository.is_ancestor(first, "0" * 40)
    assert repository.subjects(first, third) == ["Third", "Second"]
    assert repository.subjects(second, third) == ["Third"]
    assert repository.subjects(None, second) == ["Second", "First"]
    assert repository.subjects("0" * 40, second) == ["Second", "First"]
    assert repository.commit("HEAD~2") == first


def test_files_of_a_commit_and_of_the_missing_branch(world):
    repository = world.project.git

    assert "services:" in (repository.read(world.head, "compose.yml") or "")
    assert repository.read(world.head, "nothing.yml") is None
    keys = repository.files(world.head, "release-keys")
    assert list(keys) == ["release-keys/active.pem", "release-keys/reserve.pem"]
    assert git(world.root, "show", keys["release-keys/active.pem"]).startswith("-----")
    assert repository.files(world.head, "nothing") == {}
    assert repository.pointer_head() is None


def test_commits_the_clone_lacks_are_fetched(world, tmp_path):
    first, second = world.commit(), world.commit()
    argv = [
        "clone",
        "-q",
        "--depth",
        "1",
        f"file://{world.origin}",
        str(tmp_path / "x"),
    ]
    git(tmp_path, *argv)
    shallow = Git(tmp_path / "x")
    assert shallow.read(first, "compose.yml") is None

    shallow.fetch_commits([first, second])

    assert "services:" in (shallow.read(first, "compose.yml") or "")
    git(shallow.root, "remote", "remove", "origin")
    shallow.fetch_commits([first, second])


def test_an_unreachable_remote_is_an_error_and_not_an_empty_answer(world):
    git(world.root, "remote", "set-url", "origin", str(world.folder / "gone.git"))

    for question in (world.project.git.released, world.project.git.pointer_head):
        with pytest.raises(ReleaseError, match="ls-remote"):
            question()


def test_pointers_are_refused_when_the_branch_moved(world):
    repository = world.project.git
    assert repository.push_pointers(None, {"main.json": "1"}, "First")
    head = repository.pointer_head()
    assert repository.push_pointers(head, {"dev.json": "2"}, "Second")

    assert not repository.push_pointers(head, {"main.json": "3"}, "Late")
    assert not repository.push_pointers(None, {"main.json": "3"}, "Later")

    current = repository.pointer_head()
    assert repository.read(current, "main.json") == "1"
    assert repository.read(current, "dev.json") == "2"


def test_pointers_that_cannot_be_pushed_are_an_error(world):
    repository = world.project.git
    hook = world.origin / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho read-only >&2\nexit 1\n")
    hook.chmod(0o755)

    with pytest.raises(ReleaseError, match="read-only"):
        repository.push_pointers(None, {"main.json": "1"}, "First")
