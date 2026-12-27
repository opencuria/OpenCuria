"""What is kept for older versions: the register, its markers and their expiry.

``compatibility.toml`` in the root names the current major version
(``hauptversion``) and every path that only exists for older versions, one table
per entry with the boundary it serves (``grenze``), the release that replaced it
(``veraltet_seit``) and the major that removes it (``entfernen_in``); ``vertrag``
lists what of the contracts goes with it (``contracts``). Every place
that serves an entry carries its marker (``word_ban.marker``) in a comment, in
every language, and so does the test of the old path.

* A marker without an entry and an entry without a marker fail, and so does an
  area of the repository that serves an entry and does not test it.
* An entry expires with its major: the check then lists every place to clean up,
  which blocks the release. ``--major N`` tries that out ahead of time.
* More than ``MAX_ENTRIES`` entries fail: older versions stay the exception.

Usage, from ``scripts/``: ``python3 -m repo_rules.compatibility [--major <n>]``
checks the working tree and shows the open entries with age and expiry, in CI
also in the summary of the run.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tomllib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from repo_rules import scope
from repo_rules.repository import (
    REPO_ROOT,
    matches,
    read_text,
    run_program,
    tracked_files,
)
from repo_rules.word_ban import (
    ENTRY_ID,
    MARKER,
    OWN_FILES,
    REGISTER,
    REGISTER_TABLE,
)

MAX_ENTRIES = 15

#: The boundaries where two versions meet, and who is on each side.
BOUNDARIES: Mapping[str, str] = {
    "backend-runner": "a newer backend and an older runner",
    "worker-worker": "two execution workers during an update",
    "runner-broker": "a newer runner and a broker an older one started",
    "backend-mobile": "backend and app, either may be older",
    "backend-webapp": "a newer backend and an open tab",
    "push-proxy": "push proxy, servers and apps",
    "stored-data": "database, browser, phone and workspace records",
    "runner-state": "the state files of a runner",
    "installer": "an existing installation and a newer installer",
}

_FIELDS = frozenset({"grenze", "veraltet_seit", "entfernen_in"})
_CONTRACT_PARTS = "vertrag"
_RELEASE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)")
_MAJOR = re.compile(r"([1-9]\d*)\.0")

#: Source folders that count as one area, with the tests that cover them; every
#: other file belongs to its top-level folder (packages: to its package).
_INSTALLER = (
    "install.sh",
    "installer/**",
    "backend/systemd/**",
    "backend/tests/systemd/**",
    "scripts/test-install*.sh",
)
_TESTS = (
    "**/tests/**",
    "**/test/**",
    "**/*.test.ts",
    "**/*.test.tsx",
    "scripts/test-install*.sh",
)


class RegisterError(ValueError):
    """The register cannot be read; the message lists everything wrong with it."""


@dataclass(frozen=True)
class Entry:
    """A path that only exists for older versions."""

    name: str
    boundary: str
    #: The first release that no longer needs it, ``(major, minor)``.
    since: tuple[int, int]
    #: The major version that no longer has it.
    removed_in: int
    #: How the lines begin with which ``python3 -m contracts`` tells its end.
    contract_parts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Register:
    """The content of ``compatibility.toml``."""

    major: int
    entries: tuple[Entry, ...]

    @property
    def names(self) -> frozenset[str]:
        """The ids of the entries."""
        return frozenset(entry.name for entry in self.entries)


@dataclass(frozen=True)
class Spot:
    """A marker in a file."""

    name: str
    path: str
    line: int

    @property
    def is_test(self) -> bool:
        """Whether the marker names what a test covers."""
        return any(matches(self.path, pattern) for pattern in _TESTS)

    @property
    def area(self) -> str:
        """The part of the repository whose tests have to cover the place."""
        if any(matches(self.path, pattern) for pattern in _INSTALLER):
            return "installer"
        folders = self.path.split("/")
        return "/".join(folders[: 2 if folders[0] == "packages" else 1])

    def __str__(self) -> str:
        """Name the place like a compiler diagnostic."""
        return f"{self.path}:{self.line}"


def _entry(name: str, fields: Mapping[str, object], problems: list[str]) -> Entry:
    """Read one table of the register and add what is wrong with it to *problems*."""
    if not ENTRY_ID.fullmatch(name):
        problems.append(f"{name}: an id is lower case words joined by hyphens")
    if frozenset(fields) - {_CONTRACT_PARTS} != _FIELDS:
        problems.append(
            f"{name}: needs exactly {', '.join(sorted(_FIELDS))}, and {_CONTRACT_PARTS} "
            "if parts of a contract go with it"
        )
    boundary = str(fields.get("grenze"))
    if boundary not in BOUNDARIES:
        problems.append(f"{name}: grenze is one of {', '.join(sorted(BOUNDARIES))}")
    since = _RELEASE.fullmatch(str(fields.get("veraltet_seit")))
    if since is None:
        problems.append(f'{name}: veraltet_seit names a release such as "1.43"')
    removed = _MAJOR.fullmatch(str(fields.get("entfernen_in")))
    if removed is None:
        problems.append(f'{name}: entfernen_in names a major version such as "2.0"')
    parts = fields.get(_CONTRACT_PARTS, ["contracts/"])
    texts = cast("list[object]", parts) if isinstance(parts, list) else []
    if not texts or not all(str(text).startswith("contracts/") for text in texts):
        problems.append(f"{name}: {_CONTRACT_PARTS} lists beginnings of contracts/...")
    entry = Entry(
        name,
        boundary,
        (int(since[1]), int(since[2])) if since else (0, 0),
        int(removed[1]) if removed else 1,
        tuple(str(text) for text in texts) if _CONTRACT_PARTS in fields else (),
    )
    if since and removed and entry.removed_in <= entry.since[0]:
        problems.append(f"{name}: nothing is removed within a major version")
    return entry


def parse_register(text: str) -> Register:
    """Read ``compatibility.toml``.

    Raises:
        RegisterError: It is no valid register; the message names every problem.
    """
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise RegisterError(f"{REGISTER}: {error}") from error
    problems: list[str] = []
    major = document.get("hauptversion")
    if not isinstance(major, int) or isinstance(major, bool) or major < 1:
        problems.append("hauptversion is the number of the current major version")
        major = 1
    unknown = set(document) - {"hauptversion", REGISTER_TABLE}
    problems.extend(f"unknown key {key}" for key in sorted(unknown))
    tables = document.get(REGISTER_TABLE, {})
    entries: list[Entry] = []
    if not isinstance(tables, dict):
        problems.append(f"{REGISTER_TABLE} holds one table per entry")
        tables = {}
    for name, fields in cast("dict[str, object]", tables).items():
        table = cast("dict[str, object]", fields) if isinstance(fields, dict) else {}
        entries.append(_entry(name, table, problems))
    if problems:
        raise RegisterError("\n".join(f"{REGISTER}: {problem}" for problem in problems))
    return Register(major, tuple(entries))


def find_spots(texts: Mapping[str, str | None]) -> list[Spot]:
    """Return every marker of our code; documentation only describes them."""
    return [
        Spot(match["id"], path, number)
        for path, text in sorted(texts.items())
        if text
        and scope.in_scope(path)
        and path != REGISTER
        and not matches(path, OWN_FILES)
        and not path.endswith(".md")
        for number, line in enumerate(text.splitlines(), 1)
        for match in MARKER.finditer(line)
    ]


def marker_problems(register: Register, spots: Collection[Spot]) -> list[str]:
    """Return where markers, register and tests do not match."""
    problems = [
        f"{spot}: {spot.name} is not registered in {REGISTER}"
        for spot in spots
        if spot.name not in register.names
    ]
    for entry in register.entries:
        served = {s.area for s in spots if s.name == entry.name and not s.is_test}
        tested = {s.area for s in spots if s.name == entry.name and s.is_test}
        if not served:
            problems.append(
                f"{REGISTER}: no code carries the marker of {entry.name}; "
                "remove the entry with its tests"
            )
        problems.extend(
            f"{REGISTER}: {area} serves {entry.name}, but no test there carries "
            "its marker"
            for area in sorted(served - tested)
        )
    return problems


def expiry_problems(register: Register, spots: Collection[Spot]) -> list[str]:
    """Return the entries that had to go with the current major, with every place."""
    problems: list[str] = []
    for entry in register.entries:
        if entry.removed_in > register.major:
            continue
        problems.append(
            f"{REGISTER}: {entry.name} ({entry.boundary}) expired with "
            f"{entry.removed_in}.0; remove the entry and:"
        )
        problems.extend(f"  {spot}" for spot in spots if spot.name == entry.name)
    return problems


def limit_problems(register: Register) -> list[str]:
    """Return whether too much is kept for older versions."""
    count = len(register.entries)
    if count <= MAX_ENTRIES:
        return []
    return [f"{REGISTER}: {count} entries are open, at most {MAX_ENTRIES} may be"]


def problems_of(register: Register, texts: Mapping[str, str | None]) -> list[str]:
    """Return every violation of the three rules."""
    spots = find_spots(texts)
    return [
        *marker_problems(register, spots),
        *expiry_problems(register, spots),
        *limit_problems(register),
    ]


def _age(entry: Entry, releases: Mapping[tuple[int, int], date], today: date) -> str:
    """Tell for how long the entry has been replaced."""
    released = releases.get(entry.since)
    if released is None:
        return "not released yet"
    later = sum(release > entry.since for release in releases)
    return f"{(today - released).days} days, {later} releases since"


def overview(
    register: Register, releases: Mapping[tuple[int, int], date], today: date
) -> str:
    """Return the open entries as a Markdown table, the oldest first."""
    count = len(register.entries)
    title = f"### Kept for older versions: {count} of at most {MAX_ENTRIES}\n"
    if not register.entries:
        return title
    rows = [
        f"| {entry.name} | {entry.boundary} | {entry.since[0]}.{entry.since[1]} | "
        f"{_age(entry, releases, today)} | {entry.removed_in}.0 |"
        for entry in sorted(register.entries, key=lambda e: (e.since, e.name))
    ]
    head = "| Entry | Boundary | Replaced in | Age | Expires with |\n" + "|---" * 5
    return "\n".join([title, f"{head}|", *rows, ""])


def release_dates(tags: Iterable[str]) -> dict[tuple[int, int], date]:
    """Read ``v1.43 2026-12-25`` lines; other tags and previews are no releases."""
    dates: dict[tuple[int, int], date] = {}
    for line in tags:
        tag, _, day = line.partition(" ")
        match = _RELEASE.fullmatch(tag.removeprefix("v"))
        if tag.startswith("v") and match:
            dates[int(match[1]), int(match[2])] = date.fromisoformat(day.strip())
    return dates


def _released() -> dict[tuple[int, int], date]:
    """Return the main releases by their tags in the local clone."""
    git = shutil.which("git")
    if git is None:
        message = "git is required to read the releases"
        raise RuntimeError(message)
    tags = run_program(
        [
            git,
            "for-each-ref",
            "--format=%(refname:short) %(creatordate:short)",
            "refs/tags/v*",
        ]
    )
    return release_dates(tags.stdout.decode("utf-8").splitlines())


def main(argv: Sequence[str] | None = None) -> int:
    """Check the working tree and show the open entries; 1 on a violation."""
    parser = argparse.ArgumentParser(description="Check what serves older versions.")
    parser.add_argument("--major", type=int, help="try a major version out")
    major = cast("int | None", parser.parse_args(argv).major)
    text = (REPO_ROOT / REGISTER).read_text(encoding="utf-8")
    try:
        register = parse_register(text)
    except RegisterError as error:
        sys.stdout.write(f"{error}\n")
        return 1
    if major is not None:
        register = replace(register, major=major)
    today = datetime.now(UTC).date()
    table = overview(register, _released(), today)
    sys.stdout.write(f"{table}\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(f"{table}\n")
    problems = problems_of(
        register, {path: read_text(REPO_ROOT / path) for path in tracked_files()}
    )
    for problem in problems:
        sys.stdout.write(f"{problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
