"""Mutation score floors of the TypeScript mutation runs (Stryker).

Each Stryker config ``stryker.<target>.config.mjs`` at the repository root
writes the JSON report ``reports/mutation/<target>.json``
(mutation-testing-report-schema) for the modules of one workspace
(``TARGETS``). A mutant counts as:

- killed: Killed or Timeout;
- not scored: CompileError or RuntimeError;
- equivalent: listed in ``<workspace>/mutation-equivalents.json``; not scored.
  Only a Survived mutant can be equivalent: a NoCoverage one never ran a test;
- surviving: Survived or NoCoverage;
- a problem: Ignored. Stryker leaves a mutant out on request only (a disable
  comment, ``ignorers``, ``ignoreStatic``, excluded mutators); no config asks
  for it and a disable comment is a forbidden suppression (``suppressions``),
  so an Ignored mutant is one the score no longer sees.

Scores, floors and their ratchet are those of :mod:`repo_rules.mutation_floors`
(``mutation/<target>.json``; groups ``total`` and every mutated file, as a path
below its workspace). An equivalent is named ``<file>:<line>:<column>
<mutator>: <replacement>`` and lists its mutation (the changed lines, as
``- old`` / ``+ new``) and a one-line reason::

    {"src/api.ts:86:7 OptionalChaining: signal.aborted": {
        "mutation": ["- if (signal?.aborted) throw abortReason(signal);",
                     "+ if (signal.aborted) throw abortReason(signal);"],
        "reason": "every caller passes a signal"}}

An entry fails the check when no surviving mutant has its name, or when the
mutant now changes something else, so the list cannot outlive what it
documents; when its mutation survives at another place the problem names it.

Usage, from ``scripts/`` after ``npm run test:mutation``:
``python3 -m repo_rules.mutation_floors_ts [<target> ...] [--update]``, every
target when none is named.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from repo_rules.mutation_floors import (
    EQUIVALENTS_FILE,
    FLOORS_DIR,
    TOTAL,
    Equivalent,
    Score,
    floor_problems,
    load_equivalents,
    load_floors,
    updated,
    write_floors,
)

REPO = Path(__file__).resolve().parents[2]
REPORTS_DIR = PurePosixPath("reports/mutation")
#: The workspace whose modules each Stryker config mutates.
TARGETS = {"client": "packages/client", "webapp": "webapp", "mobile": "mobile"}
KILLED = frozenset({"Killed", "Timeout"})
SURVIVED = "Survived"
SURVIVING = frozenset({SURVIVED, "NoCoverage"})
NOT_SCORED = frozenset({"CompileError", "RuntimeError"})
IGNORED = "Ignored"


@dataclass(frozen=True)
class Mutant:
    """One mutant of a Stryker report, its file relative to the workspace."""

    file: str
    name: str
    status: str
    mutation: tuple[str, ...]


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        message = f"{what} must be a JSON object"
        raise TypeError(message)
    return cast("Mapping[str, object]", value)


def _position(location: Mapping[str, object], end: str, what: str) -> tuple[int, int]:
    point = _mapping(location.get(end), f"{what} {end}")
    line, column = point.get("line"), point.get("column")
    if not isinstance(line, int) or not isinstance(column, int):
        message = f"{what} {end}: line and column must be integers"
        raise TypeError(message)
    return line, column


def mutation_lines(
    source: str, start: tuple[int, int], end: tuple[int, int], replacement: str
) -> tuple[str, ...]:
    """Return a mutant's changed lines (``- old``, ``+ new``) in ``source``.

    ``start`` and ``end`` are Stryker's 1-based line and column of the
    replaced code; blank lines are left out and the others stripped.
    """
    lines = source.splitlines()
    original = lines[start[0] - 1 : end[0]]
    first, last = original[0], original[-1]
    mutated = first[: start[1] - 1] + replacement + last[end[1] - 1 :]
    return tuple(
        [f"- {line.strip()}" for line in original if line.strip()]
        + [f"+ {line.strip()}" for line in mutated.splitlines() if line.strip()]
    )


def _mutants_of(file: str, data: Mapping[str, object]) -> list[Mutant]:
    source = data.get("source")
    entries = data.get("mutants")
    if not isinstance(source, str) or not isinstance(entries, list):
        message = f"{file}: a report file needs its source and mutants"
        raise TypeError(message)
    mutants: list[Mutant] = []
    for entry in cast("list[object]", entries):
        mutant = _mapping(entry, f"{file} mutant")
        location = _mapping(mutant.get("location"), f"{file} location")
        start = _position(location, "start", file)
        end = _position(location, "end", file)
        replacement = str(mutant.get("replacement", ""))
        status = str(mutant.get("status"))
        flat = " ".join(replacement.split())
        name = f"{file}:{start[0]}:{start[1]} {mutant.get('mutatorName')}: {flat}"
        lines = mutation_lines(source, start, end, replacement)
        mutants.append(Mutant(file, name, status, lines))
    return mutants


def load_report(path: Path, workspace: str) -> list[Mutant]:
    """Read every mutant of a Stryker JSON report of ``workspace``'s modules."""
    report = _mapping(json.loads(path.read_text(encoding="utf-8")), str(path))
    files = _mapping(report.get("files"), f"{path} files")
    mutants: list[Mutant] = []
    for name, data in sorted(files.items()):
        file = PurePosixPath(name)
        if not file.is_relative_to(workspace):
            message = f"{path}: {name} is not below {workspace}"
            raise ValueError(message)
        relative = file.relative_to(workspace).as_posix()
        mutants.extend(_mutants_of(relative, _mapping(data, name)))
    return mutants


def scores(
    mutants: list[Mutant], equivalents: Mapping[str, Equivalent]
) -> dict[str, Score]:
    """Return the score of ``total`` and of every file with scored mutants."""
    by_group: dict[str, Score] = {}
    for mutant in mutants:
        if mutant.status in NOT_SCORED | {IGNORED} or mutant.name in equivalents:
            continue
        score = Score(int(mutant.status in KILLED), 1)
        by_group[mutant.file] = by_group.get(mutant.file, Score(0, 0)) + score
        by_group[TOTAL] = by_group.get(TOTAL, Score(0, 0)) + score
    return by_group


def run_problems(mutants: list[Mutant]) -> list[str]:
    """Return the mutants of an unfinished run, unknown statuses and Ignored ones."""
    known = KILLED | SURVIVING | NOT_SCORED
    return [
        f"{mutant.name}: Ignored, left out of the score (a disable comment or an "
        "ignorer): remove what ignores it"
        if mutant.status == IGNORED
        else f"{mutant.name}: status {mutant.status}, the run did not finish"
        for mutant in mutants
        if mutant.status not in known
    ]


def equivalent_problems(
    mutants: list[Mutant], equivalents: Mapping[str, Equivalent]
) -> list[str]:
    """Return the equivalents list entries that no longer describe a survivor."""
    by_name = {mutant.name: mutant for mutant in mutants}
    found: list[str] = []
    for name, entry in sorted(equivalents.items()):
        mutant = by_name.get(name)
        if mutant is not None and mutant.status not in SURVIVING:
            found.append(f"{name}: listed as equivalent but {mutant.status}, remove it")
        elif mutant is not None and mutant.status != SURVIVED:
            found.append(
                f"{name}: listed as equivalent but {mutant.status}: no test ran it, "
                "so nothing shows it equivalent; cover it"
            )
        elif mutant is not None and mutant.mutation != entry.mutation:
            found.append(
                f"{name}: listed as equivalent for {list(entry.mutation)} but now "
                f"mutates {list(mutant.mutation)}, check it again"
            )
        elif mutant is None:
            moved = [
                other.name
                for other in mutants
                if other.mutation == entry.mutation and other.status in SURVIVING
            ]
            hint = f" (it survives as {', '.join(moved)})" if moved else ", remove it"
            found.append(f"{name}: listed as equivalent but no such mutant{hint}")
    return found


def survivors(
    mutants: list[Mutant], equivalents: Mapping[str, Equivalent]
) -> list[str]:
    """Return the scored mutants the tests did not kill."""
    return sorted(
        mutant.name
        for mutant in mutants
        if mutant.status in SURVIVING and mutant.name not in equivalents
    )


@dataclass(frozen=True)
class Checked:
    """What the check found for one target."""

    survivors: list[str]
    problems: list[str]
    summary: str


def check_target(target: str, *, repo: Path, floors_dir: Path, update: bool) -> Checked:
    """Check one target's report against its floors; ``update`` ratchets them."""
    workspace = TARGETS[target]
    mutants = load_report(repo / REPORTS_DIR / f"{target}.json", workspace)
    equivalents = load_equivalents(repo / workspace / EQUIVALENTS_FILE)
    measured = scores(mutants, equivalents)
    floors_path = floors_dir / f"{target}.json"
    floors = load_floors(floors_path) if floors_path.exists() else {}
    if update:
        floors = updated(measured, floors)
        write_floors(floors_path, floors)
    problems = [
        *run_problems(mutants),
        *equivalent_problems(mutants, equivalents),
        *floor_problems(measured, floors),
    ]
    total = measured.get(TOTAL)
    score = f"score {total.percent():.2f}%" if total else "no scored mutants"
    return Checked(
        survivors(mutants, equivalents),
        problems,
        f"{score}, {len(equivalents)} equivalent, {len(problems)} problems",
    )


def main(argv: list[str] | None = None) -> int:
    """Check (or with ``--update`` ratchet) the targets' floors; 1 on problems."""
    parser = argparse.ArgumentParser(description="Check the Stryker score floors.")
    parser.add_argument("targets", nargs="*", help=f"some of {', '.join(TARGETS)}")
    parser.add_argument("--update", action="store_true", help="add and raise floors")
    arguments = parser.parse_args(argv)
    targets = cast("list[str]", arguments.targets) or list(TARGETS)
    unknown = sorted(set(targets) - TARGETS.keys())
    if unknown:
        parser.error(f"unknown targets: {', '.join(unknown)}")
    failed = False
    for target in targets:
        checked = check_target(
            target, repo=REPO, floors_dir=FLOORS_DIR, update=arguments.update
        )
        for mutant in checked.survivors:
            sys.stdout.write(f"mutation {target} survivor: {mutant}\n")
        for problem in checked.problems:
            sys.stdout.write(f"mutation {target} {problem}\n")
        sys.stdout.write(f"mutation {target}: {checked.summary}\n")
        failed = failed or bool(checked.problems)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
