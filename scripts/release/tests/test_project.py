"""Tests for the state all steps work on."""

from release.project import State, commit_line
from release.versions import required

A, B = "a" * 40, "b" * 40


def test_the_state_tells_releases_drafts_and_every_taken_number(world):
    github, repository, head = world.project.github, world.project.git, world.head
    repository.push_tag(required("1.0"), head)
    repository.push_tag(required("1.3"), head)
    github.publish(github.create_draft(required("1.0"), commit_line(A)))
    github.create_draft(required("1.1"), f"{commit_line(B)}\n\nNotes {commit_line(A)}")
    github.create_draft(required("1.2-dev.1"), f"Notes {commit_line(A)}")

    state = State.read(world.project)

    assert set(state.published) == {required("1.0")}
    assert [str(draft.version) for draft in state.drafts] == ["1.1", "1.2-dev.1"]
    assert state.taken == {required(v) for v in ("1.0", "1.1", "1.2-dev.1", "1.3")}
    # The tag of a release counts, the first line of a draft, nothing in its notes.
    commits = [state.commit_of(release) for release in state.releases]
    assert commits == [head, B, None]
    assert (state.newest("main"), state.newest("dev")) == (required("1.0"), None)


def test_a_commit_is_superseded_by_a_release_that_contains_it(world):
    first, second, third = world.head, world.commit(), world.commit()
    world.release("main", second)
    state, git = State.read(world.project), world.project.git

    assert state.is_superseded(git, "main", first)
    assert not state.is_superseded(git, "main", second)
    assert not state.is_superseded(git, "main", third)
    assert not state.is_superseded(git, "dev", first)


def test_a_release_that_is_removed_meanwhile_is_no_part_of_the_state(world):
    """``prune`` removes the release and its tag after the list was read."""
    old, new = world.release("dev"), world.release("dev")
    github, git = world.project.github, world.project.git
    world.github.listed = list(world.github.releases.values())
    github.delete(github.published(old))
    git.delete_tag(old)

    assert set(State.read(world.project).published) == {new}


def test_a_release_whose_tag_alone_is_gone_stays_in_the_state(world):
    """Somebody has to push the tag again or delete the release."""
    version = world.release("dev")
    world.project.git.delete_tag(version)

    state = State.read(world.project)

    assert (set(state.published), state.tags) == ({version}, {})
