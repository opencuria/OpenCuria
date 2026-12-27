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
