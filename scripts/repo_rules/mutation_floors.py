"""Mutation score floors: a ratchet on the mutants the tests of a project kill.

``mutmut run`` (configured in ``<project>/pyproject.toml``, ``[tool.mutmut]``)
writes one ``<file>.meta`` per mutated module below its ``mutants_dir``
(``<project>/mutants`` unless configured; pass another one with
``--mutants-dir``) with the exit code of every mutant's test run. A mutant
counts as:

- killed: its tests failed (or timed out, or the type checker refused it);
- skipped: mutmut skipped it; not scored;
- equivalent: listed in ``<project>/mutation-equivalents.json`` because no test
  can tell it from the original; not scored. Only a plain survivor (its tests
  ran and passed) can be equivalent: a mutant without tests, a suspicious one
  or a crash is no evidence;
- surviving: everything else (survived, no tests, suspicious, crashed).

The score of a group is killed over scored mutants. The groups are ``total``
and every mutated module (its path below the project). Each project has a
committed floors file ``mutation/<project>.json``::

    {"floors": {"total": 100, "push_proxy/handles.py": 100}}

The check fails for an unfinished run, a scored group without a floor, a floor
of a group without scored mutants, a score below its floor and a score more
than one point above it (raise the floor to the score rounded down, so floors
only rise). ``--update`` adds missing floors and raises outgrown ones.

The equivalents file maps a mutant name to its mutation (the changed lines of
the mutant's function, as ``- old`` / ``+ new``) and a one-line reason::

    {"push_proxy.ratelimit.x_client_key__mutmut_6": {
        "mutation": ["- return str(...(ip, 64), strict=False))",
                     "+ return str(...(ip, 64), strict=None))"],
        "reason": "strict is only tested for truth; None is false like False"}}

An entry fails the check when its mutant no longer exists, was killed, or now
changes something else (mutmut numbers the mutants of a function anew when the
function changes), so the list cannot outlive what it documents.

A score only covers what mutmut mutated: the check also fails for code with
logic in a mutated module that mutmut never mutates (``repo_rules.mutation_skips``;
run mutmut through ``repo_rules.mutmut_launcher``, which mutates decorated
functions too).

Usage, from ``scripts/``: ``python3 -m repo_rules.mutation_floors <project>
<project directory> [--mutants-dir <dir below it>] [--update]``.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from repo_rules import mutation_skips
from repo_rules.coverage_floors import integer_floors

FLOORS_DIR = Path(__file__).resolve().parent / "mutation"
EQUIVALENTS_FILE = "mutation-equivalents.json"
MUTANTS_DIR = "mutants"
TOTAL = "total"
#: The ratchet's slack: a score may exceed its floor by at most this much.
SLACK_POINTS = 1
#: mutmut's exit codes (mutmut.stats.status_by_exit_code); others are surviving.
KILLED_CODES = frozenset({1, 3, 24, -24, 36, 37, 152, 255})
SKIPPED_CODES = frozenset({34})
UNFINISHED_CODES = frozenset({2})
#: A mutant whose tests ran and passed.
SURVIVED_CODE = 0
SPANS_VERSION = 1
#: A function's span in a ``.spans`` file: its first and last line.
SPAN_FIELDS = ("start", "end")


@dataclass(frozen=True)
class Score:
    """Killed and scored mutants of one module or group."""

    killed: int
    scored: int

    def __add__(self, other: Score) -> Score:
        """Return the counts of both."""
        return Score(self.killed + other.killed, self.scored + other.scored)

    def floor(self) -> int:
        """Return the score rounded down."""
        return 100 * self.killed // self.scored

    def percent(self) -> float:
        """Return the score in percent."""
        return 100 * self.killed / self.scored


@dataclass(frozen=True)
class Equivalent:
    """A documented equivalent mutant."""

    mutation: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Run:
    """The results of one mutmut run: exit code per mutant and module."""

    codes: dict[str, dict[str, int | None]]

    def module_of(self, mutant: str) -> str | None:
        """Return the module (path) whose results name *mutant*."""
        for module, codes in self.codes.items():
            if mutant in codes:
                return module
        return None


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        message = f"{what} must be a JSON object"
        raise TypeError(message)
    return cast("Mapping[str, object]", value)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _exit_code(value: object, mutant: str) -> int | None:
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    message = f"{mutant}: exit code must be an integer or null"
    raise TypeError(message)


def load_run(mutants: Path) -> Run:
    """Read the exit code of every mutant from mutmut's ``*.py.meta`` files."""
    codes: dict[str, dict[str, int | None]] = {}
    for meta in sorted(mutants.rglob("*.py.meta")):
        module = meta.relative_to(mutants).as_posix().removesuffix(".meta")
        data = _mapping(_read_json(meta), str(meta))
        by_key = _mapping(data.get("exit_code_by_key"), f"{meta} exit_code_by_key")
        codes[module] = {key: _exit_code(code, key) for key, code in by_key.items()}
    return Run(codes)


def load_equivalents(path: Path) -> dict[str, Equivalent]:
    """Read a project's documented equivalent mutants (none without a file)."""
    if not path.exists():
        return {}
    entries = _mapping(_read_json(path), str(path))
    equivalents: dict[str, Equivalent] = {}
    for mutant, value in entries.items():
        entry = _mapping(value, f"{path} {mutant}")
        mutation = entry.get("mutation")
        reason = entry.get("reason")
        lines = cast("list[object]", mutation) if isinstance(mutation, list) else []
        if not lines or not all(isinstance(line, str) for line in lines):
            message = f"{path} {mutant}: mutation must list the changed lines"
            raise TypeError(message)
        if not isinstance(reason, str) or not reason.strip() or "\n" in reason:
            message = f"{path} {mutant}: reason must be one non-empty line"
            raise TypeError(message)
        equivalents[mutant] = Equivalent(tuple(cast("list[str]", lines)), reason)
    return equivalents


def _function_lines(
    source: list[str], spans: Mapping[str, object], name: str
) -> list[str]:
    """Return the lines of generated function *name*, named ``<function>``."""
    span = spans.get(name)
    bounds = cast("list[object]", span) if isinstance(span, list) else []
    if not all(isinstance(bound, int) for bound in bounds) or len(bounds) != len(
        SPAN_FIELDS
    ):
        message = f"no line span for {name}"
        raise KeyError(message)
    start, end = cast("list[int]", bounds)
    return [line.replace(name, "<function>") for line in source[start - 1 : end]]


def mutation_of(mutants: Path, module: str, mutant: str) -> tuple[str, ...]:
    """Return the changed lines of *mutant* against its original function."""
    spans_data = _mapping(_read_json(mutants / f"{module}.spans"), module)
    if spans_data.get("version") != SPANS_VERSION:
        message = f"{module}.spans: unknown format, expected version {SPANS_VERSION}"
        raise ValueError(message)
    spans = _mapping(spans_data.get("spans"), f"{module}.spans spans")
    source = (mutants / module).read_text(encoding="utf-8").splitlines()
    function = mutant.rpartition(".")[2]
    original = function.rpartition("__mutmut_")[0] + "__mutmut_orig"
    diff = difflib.unified_diff(
        _function_lines(source, spans, original),
        _function_lines(source, spans, function),
        n=0,
        lineterm="",
    )
    return tuple(
        f"{line[0]} {line[1:].strip()}"
        for line in diff
        if line[:1] in {"-", "+"}
        and line[:3] not in {"---", "+++"}
        and line[1:].strip()
    )


def _is_killed(code: int | None) -> bool:
    return code in KILLED_CODES


def scores(run: Run, equivalents: Mapping[str, Equivalent]) -> dict[str, Score]:
    """Return the score of ``total`` and of every module with scored mutants."""
    by_group: dict[str, Score] = {}
    for module, codes in run.codes.items():
        scored = [
            code
            for mutant, code in codes.items()
            if code not in SKIPPED_CODES and mutant not in equivalents
        ]
        if not scored:
            continue
        score = Score(sum(map(_is_killed, scored)), len(scored))
        by_group[module] = score
        by_group[TOTAL] = by_group.get(TOTAL, Score(0, 0)) + score
    return by_group


def run_problems(run: Run) -> list[str]:
    """Return the mutants mutmut did not finish."""
    return [
        f"{mutant}: not checked, the run did not finish"
        for codes in run.codes.values()
        for mutant, code in codes.items()
        if code is None or code in UNFINISHED_CODES
    ]


def equivalent_problems(
    run: Run, equivalents: Mapping[str, Equivalent], mutants: Path
) -> list[str]:
    """Return the equivalents list entries that no longer describe a survivor."""
    found: list[str] = []
    for mutant, entry in sorted(equivalents.items()):
        module = run.module_of(mutant)
        if module is None:
            found.append(
                f"{mutant}: listed as equivalent but no such mutant, remove it"
            )
            continue
        code = run.codes[module][mutant]
        if _is_killed(code) or code in SKIPPED_CODES:
            found.append(f"{mutant}: listed as equivalent but killed, remove it")
            continue
        if code != SURVIVED_CODE:
            found.append(
                f"{mutant}: listed as equivalent but its tests did not run and pass "
                f"(mutmut exit code {code}); only a survivor can be equivalent"
            )
            continue
        actual = mutation_of(mutants, module, mutant)
        if actual != entry.mutation:
            found.append(
                f"{mutant}: listed as equivalent for {list(entry.mutation)} but now "
                f"mutates {list(actual)}, check it again"
            )
    return found


def floor_problems(
    measured: Mapping[str, Score], floors: Mapping[str, int]
) -> list[str]:
    """Return what keeps the measured scores from matching their floors."""
    found: list[str] = []
    for group in sorted(measured.keys() | floors.keys()):
        score = measured.get(group)
        floor = floors.get(group)
        if score is None:
            found.append(f"{group}: no scored mutants, remove its floor")
        elif floor is None:
            found.append(
                f"{group}: no floor, add {score.floor()} (score {score.percent():.2f}%)"
            )
        elif score.killed * 100 < floor * score.scored:
            found.append(
                f"{group}: score {score.percent():.2f}% is below its floor {floor}%"
            )
        elif score.killed * 100 > (floor + SLACK_POINTS) * score.scored:
            found.append(
                f"{group}: score {score.percent():.2f}% is more than {SLACK_POINTS} "
                f"point above its floor {floor}%, raise the floor to {score.floor()}"
            )
    return found


def survivors(run: Run, equivalents: Mapping[str, Equivalent]) -> list[str]:
    """Return the scored mutants the tests did not kill."""
    return sorted(
        mutant
        for codes in run.codes.values()
        for mutant, code in codes.items()
        if code is not None
        and not _is_killed(code)
        and code not in SKIPPED_CODES | UNFINISHED_CODES
        and mutant not in equivalents
    )


def updated(measured: Mapping[str, Score], floors: Mapping[str, int]) -> dict[str, int]:
    """Return the floors with missing ones added, raised ones raised, none lowered."""
    return {
        group: max(floors.get(group, 0), score.floor())
        for group, score in sorted(measured.items())
    }


def load_floors(path: Path) -> dict[str, int]:
    """Read a committed floors file."""
    floors = _mapping(
        _mapping(_read_json(path), str(path)).get("floors"), f"{path} floors"
    )
    return integer_floors(floors, path)


def write_floors(path: Path, floors: Mapping[str, int]) -> None:
    """Write a floors file in its committed form."""
    text = json.dumps({"floors": dict(floors)}, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Check (or with ``--update`` ratchet) one project's floors; 1 on problems."""
    parser = argparse.ArgumentParser(description="Check the mutation score floors.")
    parser.add_argument("project", help="name of mutation/<project>.json")
    parser.add_argument("directory", type=Path, help="project directory")
    parser.add_argument(
        "--mutants-dir", default=MUTANTS_DIR, help="mutmut's mutants_dir in it"
    )
    parser.add_argument("--update", action="store_true", help="add and raise floors")
    arguments = parser.parse_args(argv)
    floors_path = FLOORS_DIR / f"{arguments.project}.json"
    floors = load_floors(floors_path)
    mutants = Path(arguments.directory) / arguments.mutants_dir
    run = load_run(mutants)
    equivalents = load_equivalents(Path(arguments.directory) / EQUIVALENTS_FILE)
    measured = scores(run, equivalents)
    if arguments.update:
        floors = updated(measured, floors)
        write_floors(floors_path, floors)
    found = [
        *run_problems(run),
        *mutation_skips.problems(Path(arguments.directory), run.codes),
        *equivalent_problems(run, equivalents, mutants),
        *floor_problems(measured, floors),
    ]
    prefix = f"mutation {arguments.project}"
    for mutant in survivors(run, equivalents):
        sys.stdout.write(f"{prefix} survivor: {mutant}\n")
    for problem in found:
        sys.stdout.write(f"{prefix} {problem}\n")
    total = measured.get(TOTAL)
    score = f"score {total.percent():.2f}%" if total else "no scored mutants"
    sys.stdout.write(
        f"{prefix}: {score}, {len(equivalents)} equivalent, "
        f"{len(measured)} groups, {len(found)} problems\n"
    )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
