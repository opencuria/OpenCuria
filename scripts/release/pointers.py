"""The pointer of a channel: which release an installation should run.

``main.json`` and ``dev.json`` on the branch ``releases`` follow from the published
releases and the withdrawn versions, so they are computed anew after every change.
The withdrawn versions are kept in the pointers themselves.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable
from typing import cast

from release.git import Git
from release.github import Release
from release.project import Project, State
from release.tools import ReleaseError, say, warning
from release.trust import Trust
from release.versions import CHANNELS, Channel, Version, required

#: Whether an installation of the first version can verify the second one.
Accepts = Callable[[Version, Version], bool]

_SCHEMA = 1
_TRIES = 5


def file_name(channel: Channel) -> str:
    """Return the name of a channel's pointer."""
    return f"{channel}.json"


def compute(
    channel: Channel,
    published: Collection[Version],
    withdrawn: Collection[Version],
    accepts: Accepts,
    bringing: Collection[Version] = (),
) -> str | None:
    """Return the pointer of *channel*, None while it has no release.

    ``version`` is the newest release that was not withdrawn. ``stops`` are the
    releases every older installation passes through: the last one of each major
    version before it, and one that brings a new key along (*bringing* are those of
    dev that are known already). ``withdrawn`` lists what to leave, dev also those of
    main.
    """
    own = [version for version in published if version.channel == channel]
    if not own:
        return None
    # With every release withdrawn there is nothing better to name; installers refuse
    # a withdrawn one.
    newest = max(set(own) - set(withdrawn) or own)
    usable = {
        version
        for version in set(published) - set(withdrawn)
        if version < newest and (channel == "dev" or version.channel == "main")
    }
    stops = {
        max(v for v in usable if v.channel == "main" and v.major == major)
        for major in {v.major for v in usable if v.channel == "main"} - {newest.major}
    }
    # The dev releases that needed one may be gone (prune), their installations not. One
    # that an older release cannot verify is no stop if that gets to the newest anyway.
    # Not those of main: who needs one for its key stays published, and *bringing* also
    # has the former last ones of a major version.
    stops |= {
        stop
        for stop in bringing
        if stop in usable
        and stop.channel == "dev"
        and not any(
            accepts(older, newest) and not accepts(older, stop)
            for older in published
            if older < stop
        )
    }
    stops |= _key_stops({newest, *stops}, usable, published, accepts)
    listed = [v for v in withdrawn if channel == "dev" or v.channel == "main"]
    document = {
        "schema": _SCHEMA,
        "channel": channel,
        "version": str(newest),
        "stops": [str(version) for version in sorted(stops)],
        "withdrawn": [str(version) for version in sorted(listed)],
    }
    return json.dumps(document, indent=2) + "\n"


def _key_stops(
    goals: Collection[Version],
    usable: Collection[Version],
    published: Collection[Version],
    accepts: Accepts,
) -> set[Version]:
    """Return the stops an installation needs to be able to verify every goal.

    Whoever lacks the key that signed a release passes through the first *usable* one
    after it that has this key, and that it can verify if there is such a one. A
    withdrawn release has installations, too.
    """
    path, open_goals = set(goals), list(goals)
    while open_goals:
        goal = open_goals.pop()
        before = max((step for step in path if step < goal), default=None)
        lacking = [
            version
            for version in published
            if version < goal
            and (before is None or version >= before)
            and not accepts(version, goal)
        ]
        if not lacking:
            continue
        last = max(lacking)
        carrying = [v for v in usable if last < v < goal and accepts(v, goal)]
        if carrying:
            # The first one ends the search: every other answer takes two downloads.
            accepted = (v for v in sorted(carrying) if accepts(last, v))
            step = next(accepted, min(carrying))
            path.add(step)
            open_goals.append(step)
        elif goal.channel == "dev" or any(v.channel == "main" for v in lacking):
            warning(
                f"Installations of {last} and older cannot verify {goal}: sign the "
                f"next release with a key of {last} (release-keys/README.md)"
            )
    return path - set(goals)


def _read(git: Git, head: str | None, channel: Channel) -> dict[str, object] | None:
    text = git.read(head, file_name(channel)) if head else None
    return cast("dict[str, object]", json.loads(text)) if text else None


def pointed(git: Git, channel: Channel) -> Version | None:
    """Return the version the pointer of *channel* names, None without one."""
    pointer = _read(git, git.pointer_head(), channel)
    return required(str(pointer["version"])) if pointer else None


def named(git: Git, head: str | None, field: str) -> set[Version]:
    """Return the versions both pointers list in *field*."""
    found: set[Version] = set()
    for channel in CHANNELS:
        pointer = _read(git, head, channel) or {}
        value = pointer.get(field, [])
        names = cast("list[object]", value) if isinstance(value, list) else [value]
        found.update(required(str(name)) for name in names)
    return found


def update(
    project: Project, release: Release, withdraw: Iterable[Version] = ()
) -> None:
    """Bring both pointers up to date, and withdraw versions.

    *release* was just published or withdrawn. A pointer that changed meanwhile is
    never overwritten: both are computed again from its new state.
    """
    git = project.git
    for _ in range(_TRIES):
        head = git.pointer_head()
        state = State.read(project)
        published = {release.version: release, **state.published}
        # GitHub's list may lack what another run just published: no pointer goes back.
        for version in named(git, head, "version") - set(published):
            if (missing := project.github.published(version)) is not None:
                published[version] = missing
        trust = Trust(project, published, state.tags)
        withdrawn = named(git, head, "withdrawn") | set(withdraw)
        # Named at once, not when the key signs: by then prune may have removed every
        # release that lacks it.
        bringing = trust.bringing_keys(set(published) - withdrawn)
        bringing |= named(git, head, "stops")
        files: dict[str, str] = {}
        for channel in CHANNELS:
            text = compute(channel, published, withdrawn, trust.accepts, bringing)
            name = file_name(channel)
            if text is not None and (
                head is None or git.read(head, name) != text.strip()
            ):
                files[name] = text
        if not files:
            say("The pointers are up to date")
            return
        message = " and ".join(
            f"{name.removesuffix('.json')}: {json.loads(text)['version']}"
            for name, text in files.items()
        )
        if git.push_pointers(head, files, message):
            say(f"Pointers: {message}")
            return
        say("The pointers changed meanwhile")
    raise ReleaseError(
        "The branch of the pointers changes all the time; run this again"
    )
