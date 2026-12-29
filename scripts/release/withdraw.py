"""Withdraws a published release: nobody gets it any more, its files stay.

The pointers list the version, so installations that run it are offered the next
release and no other one installs it; the image tags go back to the release the
pointer now names. Repeating it changes nothing.
"""

from __future__ import annotations

from release import pointers
from release.project import Project
from release.publish import move_channel
from release.tools import ReleaseError, say, warning
from release.versions import Version

_NOTE = "> **Withdrawn:**"


def withdraw(project: Project, version: Version, reason: str) -> None:
    """Withdraw *version* and tell why in its notes.

    Raises:
        ReleaseError: It is no published release.
    """
    release = project.github.published(version)
    if release is None:
        raise ReleaseError(f"{version} is not a published release")
    pointers.update(project, release, [version])
    current = move_channel(project, release)
    if _NOTE not in release.notes:
        line = " ".join(reason.split()).replace("@", "@\u200b")
        first, _, rest = release.notes.partition("\n")
        project.github.change(release, body=f"{first}\n\n{_NOTE} {line}\n{rest}")
    if current.version == version:
        warning(
            f"{version} is the only release of {version.channel}: new installations "
            "fail until another one is published"
        )
        return
    if version.channel == "main":
        project.github.change(current, make_latest="true")
    say(f"Withdrew {version}; {version.channel} is {current.version}")
