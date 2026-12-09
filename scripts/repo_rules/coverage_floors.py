"""Coverage floors: a ratchet on the branch coverage of every Python package.

Each project has a committed floors file ``coverage/<project>.json``::

    {
      "package_roots": [".", "apps", "apps/harness"],
      "floors": {"total": 87, "apps": 88, "apps/accounts": 93, "apps/harness/*": 90}
    }

The input is the JSON report of coverage.py (``coverage json``, branch
coverage on) whose file paths are relative to the project. A group's coverage
is coverage.py's percentage: covered lines and branches over statements and
branches. The groups:

- ``total``: every measured file.
- ``<root>/<child>`` for every package (directory) directly below a package
  root, with every file below it; the root ``.`` names its children
  ``<child>``.
- ``<root>/*`` (``*`` for ``.``): the modules directly in a package root.

Groups without statements are not measured. The check fails for a measured
group without a floor, a floor of an unmeasured group, coverage below a floor,
and coverage more than one percentage point above a floor: raise the floor to
the measured value rounded down, so the floors only rise. ``--update`` writes
the missing floors and raises the floors coverage outgrew; it never lowers one.

Usage, from ``scripts/``: ``python3 -m repo_rules.coverage_floors <project>
<coverage.json> [--update]``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

FLOORS_DIR = Path(__file__).resolve().parent / "coverage"
TOTAL = "total"
PROJECT_ROOT = "."
#: The ratchet's slack: coverage may exceed its floor by at most this much.
SLACK_POINTS = 1


@dataclass(frozen=True)
class Counts:
    """Covered and measurable lines plus branches of one file or group."""

    covered: int
    measurable: int

    def __add__(self, other: Counts) -> Counts:
        """Return the counts of both."""
        return Counts(self.covered + other.covered, self.measurable + other.measurable)

    def floor(self) -> int:
        """Return the coverage percentage rounded down."""
        return 100 * self.covered // self.measurable

    def percent(self) -> float:
        """Return the coverage percentage."""
        return 100 * self.covered / self.measurable


@dataclass(frozen=True)
class Floors:
    """The committed floors of one project."""

    package_roots: tuple[str, ...]
    floors: dict[str, int]


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        message = f"{what} must be a JSON object"
        raise TypeError(message)
    return cast("Mapping[str, object]", value)


def _count(summary: Mapping[str, object], key: str) -> int:
    value = summary.get(key, 0)
    if not isinstance(value, int) or isinstance(value, bool):
        message = f"coverage summary field {key} must be an integer"
        raise TypeError(message)
    return value


def file_counts(report: object) -> dict[str, Counts]:
    """Return the counts per file path of a coverage.py JSON report."""
    files = _mapping(_mapping(report, "coverage report").get("files"), "files")
    counts: dict[str, Counts] = {}
    for path, entry in files.items():
        summary = _mapping(_mapping(entry, path).get("summary"), f"{path} summary")
        covered = _count(summary, "covered_lines") + _count(summary, "covered_branches")
        measurable = _count(summary, "num_statements") + _count(summary, "num_branches")
        counts[PurePosixPath(path.replace("\\", "/")).as_posix()] = Counts(
            covered, measurable
        )
    return counts


def groups_of(path: str, package_roots: Iterable[str]) -> list[str]:
    """Return the groups a project-relative file path belongs to."""
    groups = [TOTAL]
    parts = PurePosixPath(path).parts
    for root in package_roots:
        prefix = () if root == PROJECT_ROOT else PurePosixPath(root).parts
        if parts[: len(prefix)] != prefix or len(parts) <= len(prefix):
            continue
        rest = parts[len(prefix) :]
        child = rest[0] if len(rest) > 1 else "*"
        groups.append("/".join((*prefix, child)))
    return groups


def group_counts(
    counts: Mapping[str, Counts], package_roots: Iterable[str]
) -> dict[str, Counts]:
    """Return the counts of every group with measurable code."""
    roots = tuple(package_roots)
    groups: dict[str, Counts] = {}
    for path, file in counts.items():
        for group in groups_of(path, roots):
            groups[group] = groups.get(group, Counts(0, 0)) + file
    return {group: total for group, total in groups.items() if total.measurable}


def problems(measured: Mapping[str, Counts], floors: Mapping[str, int]) -> list[str]:
    """Return what keeps the measured coverage from matching its floors."""
    found: list[str] = []
    for group in sorted(measured.keys() | floors.keys()):
        counts = measured.get(group)
        floor = floors.get(group)
        if counts is None:
            found.append(f"{group}: no measured code, remove its floor")
        elif floor is None:
            found.append(
                f"{group}: no floor, add {counts.floor()} "
                f"(measured {counts.percent():.2f}%)"
            )
        elif counts.covered * 100 < floor * counts.measurable:
            found.append(
                f"{group}: {counts.percent():.2f}% is below its floor {floor}%"
            )
        elif counts.covered * 100 > (floor + SLACK_POINTS) * counts.measurable:
            found.append(
                f"{group}: {counts.percent():.2f}% is more than {SLACK_POINTS} "
                f"point above its floor {floor}%, raise the floor to "
                f"{counts.floor()}"
            )
    return found


def updated(
    measured: Mapping[str, Counts], floors: Mapping[str, int]
) -> dict[str, int]:
    """Return the floors with missing ones added, raised ones raised, none lowered."""
    return {
        group: max(floors.get(group, 0), counts.floor())
        for group, counts in sorted(measured.items())
    }


def load_floors(path: Path) -> Floors:
    """Read a committed floors file."""
    data = _mapping(json.loads(path.read_text(encoding="utf-8")), str(path))
    roots = data.get("package_roots")
    floors = _mapping(data.get("floors"), f"{path} floors")
    if not isinstance(roots, list):
        message = f"{path}: package_roots must be a list"
        raise TypeError(message)
    root_list = cast("list[object]", roots)
    if not all(isinstance(root, str) for root in root_list):
        message = f"{path}: package_roots must name directories"
        raise TypeError(message)
    return Floors(tuple(cast("list[str]", root_list)), integer_floors(floors, path))


def integer_floors(floors: Mapping[str, object], path: Path) -> dict[str, int]:
    """Return the floors of a floors file; each must be an integer."""
    values = {
        group: floor
        for group, floor in floors.items()
        if isinstance(floor, int) and not isinstance(floor, bool)
    }
    if len(values) != len(floors):
        message = f"{path}: every floor must be an integer"
        raise TypeError(message)
    return values


def write_floors(path: Path, floors: Floors) -> None:
    """Write a floors file in its committed form."""
    data = {"package_roots": list(floors.package_roots), "floors": floors.floors}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Check (or with ``--update`` ratchet) one project's floors; 1 on problems."""
    parser = argparse.ArgumentParser(description="Check the coverage floors.")
    parser.add_argument("project", help="name of coverage/<project>.json")
    parser.add_argument("report", type=Path, help="coverage.py JSON report")
    parser.add_argument("--update", action="store_true", help="add and raise floors")
    arguments = parser.parse_args(argv)
    floors_path = FLOORS_DIR / f"{arguments.project}.json"
    floors = load_floors(floors_path)
    report: object = json.loads(Path(arguments.report).read_text(encoding="utf-8"))
    measured = group_counts(file_counts(report), floors.package_roots)
    if arguments.update:
        floors = Floors(floors.package_roots, updated(measured, floors.floors))
        write_floors(floors_path, floors)
    found = problems(measured, floors.floors)
    for problem in found:
        sys.stdout.write(f"coverage {arguments.project} {problem}\n")
    sys.stdout.write(
        f"coverage {arguments.project}: {len(measured)} groups, {len(found)} problems\n"
    )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
