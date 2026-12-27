"""The commands CI runs, from ``scripts/``: ``python3 -m release <command>``.

``claim`` and ``publish`` are the jobs of ci.yml, whose backend tests ask
``migrations`` first; ``withdraw`` and ``prune`` have a workflow each. ``create-key``
is run once on a trusted computer (``release-keys/README.md``).
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import cast

from release.bases import NO_BASE, last_release, migrations
from release.claim import claim
from release.git import Git
from release.github import GitHub
from release.project import Project
from release.prune import prune
from release.publish import Build, publish, read_digests
from release.registry import Registry
from release.signatures import KEY_VARIABLE, KEYS, create_key, trusted_keys
from release.tools import ReleaseError, error, notice, say
from release.versions import CHANNELS, LOCAL_VERSION, Channel, required
from release.withdraw import withdraw
from repo_rules.compatibility import parse_register
from repo_rules.repository import REPO_ROOT
from repo_rules.word_ban import REGISTER

Options = Mapping[str, str]


def _project() -> Project:
    return Project(Git(), GitHub(os.environ["GITHUB_REPOSITORY"]), Registry())


def _channel() -> Channel:
    """Return the channel of the branch CI runs for."""
    branch = os.environ["GITHUB_REF_NAME"]
    for channel in CHANNELS:
        if branch == channel:
            return channel
    raise ReleaseError(f"The branch {branch} publishes no releases")


def _major() -> int:
    """Return the major version this code belongs to."""
    register = (REPO_ROOT / REGISTER).read_text(encoding="utf-8")
    return parse_register(register).major


def _claim(_: Options) -> None:
    """Claim a version, or explain why this build becomes no release.

    Raises:
        ReleaseError: Installations trust a key, but there is none to sign with.
    """
    channel = _channel()
    version = None
    if not trusted_keys():
        notice(
            f"No release: there is no public key in {KEYS}/ yet ({KEYS}/README.md). "
            "The images are pushed and tagged as always."
        )
    elif os.environ["HAS_SIGNING_KEY"] != "true":
        raise ReleaseError(
            f"{KEYS}/ holds public keys, but this job cannot read the secret "
            f"{KEY_VARIABLE}: nothing can be released ({KEYS}/README.md)"
        )
    else:
        version = claim(_project(), channel, _major(), os.environ["GITHUB_SHA"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"version={version or ''}\nbuild={version or LOCAL_VERSION}\n")


def _publish(options: Options) -> None:
    """Publish the claimed version, or move the image tags without one."""
    version = required(options["version"]) if options["version"] else None
    digests = read_digests(Path(options["digests"]))
    build = Build(_channel(), os.environ["GITHUB_SHA"], version, digests)
    publish(_project(), build, os.environ.get(KEY_VARIABLE, ""))


def _withdraw(options: Options) -> None:
    """Withdraw a version."""
    withdraw(_project(), required(options["version"]), options["reason"])


def _prune(_: Options) -> None:
    """Delete old dev releases and the images of failed runs."""
    prune(_project())


def _migrations(_: Options) -> None:
    """Name the migrations of the last release for the backend's tests."""
    git = Git()
    base = last_release(git)
    if base is None:
        notice(f"{NO_BASE}: every migration of this change is judged")
        return
    say(f"Migrations are compared with {base.version}")
    changed = base.version.major != _major()
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        output.write(f"RELEASED_MIGRATIONS={' '.join(migrations(git, base))}\n")
        output.write(f"MAJOR_CHANGED={str(changed).lower()}\n")


def _create_key(options: Options) -> None:
    """Create a key pair and say what to do with it."""
    private_key = Path(options["private_key"])
    public_key = create_key(options["name"], private_key)
    say(f"Public key: {public_key} (commit it)")
    say(f"Private key: {private_key} (never commit it; {KEYS}/README.md)")


COMMANDS: Mapping[str, tuple[Callable[[Options], None], Sequence[str]]] = {
    "claim": (_claim, ()),
    "publish": (_publish, ("--version", "--digests")),
    "withdraw": (_withdraw, ("--version", "--reason")),
    "prune": (_prune, ()),
    "migrations": (_migrations, ()),
    "create-key": (_create_key, ("--name", "--private-key")),
}


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command; 1 when it cannot go on."""
    parser = argparse.ArgumentParser(prog="python3 -m release", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (run, options) in COMMANDS.items():
        command = commands.add_parser(name, help=run.__doc__)
        for option in options:
            command.add_argument(option, required=True)
    parsed = cast("dict[str, str]", vars(parser.parse_args(argv)))
    try:
        COMMANDS[parsed["command"]][0](parsed)
    except ReleaseError as problem:
        error(str(problem))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
