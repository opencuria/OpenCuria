"""The number of a release, claimed before its images are built.

A draft release holds the number: nobody sees it, and whoever claims next counts
it. The draft that was created first wins when two runs take the same number at
once, and a repeated run finds the draft of its commit again.
"""

from __future__ import annotations

from release.project import Project, State, commit_line
from release.tools import ReleaseError, notice, say
from release.versions import Channel, Version, next_version

_TRIES = 5
_SUBJECT_LENGTH = 200


def _notes(project: Project, state: State, channel: Channel, commit: str) -> str:
    """Return the notes of a release: the changes since the one before it."""
    previous = state.newest(channel)
    since = state.tags.get(previous) if previous else None
    subjects = project.git.subjects(since, commit)
    # A name after an @ would notify whoever has it.
    changes = [f"- {s[:_SUBJECT_LENGTH]}".replace("@", "@\u200b") for s in subjects]
    title = f"### Changes since {previous}" if previous else "### Changes"
    return "\n".join([commit_line(commit), "", title, "", *changes, ""])


def claim(
    project: Project, channel: Channel, major: int, commit: str
) -> Version | None:
    """Return the number of the release of *commit*, None when it needs none.

    Raises:
        ReleaseError: Other runs took every number this one tried.
    """
    for _ in range(_TRIES):
        state = State.read(project)
        own = [
            release
            for release in state.releases
            if release.version.channel == channel and state.commit_of(release) == commit
        ]
        for release in own:
            if not release.draft:
                say(f"{commit} is {release.version}, which is published")
                return release.version
        if state.is_superseded(project.git, channel, commit):
            notice(f"{channel} has a newer release than {commit}: nothing to publish")
            return None
        if own:
            say(f"{commit} becomes {own[0].version}, as claimed before")
            return own[0].version
        version = next_version(channel, major, state.taken, state.published)
        draft = project.github.create_draft(
            version, _notes(project, state, channel, commit)
        )
        rivals = [r.number for r in project.github.releases() if r.version == version]
        if min(rivals, default=draft.number) >= draft.number:
            say(f"{commit} becomes {version}")
            return version
        project.github.delete(draft)
        say(f"Another run claimed {version} first")
    raise ReleaseError("Other runs claim numbers all the time; run this job again")
