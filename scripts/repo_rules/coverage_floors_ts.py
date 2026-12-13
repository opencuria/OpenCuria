"""Coverage floors of the TypeScript test runs: the Python ratchet, per metric.

Every Vitest and Jest run that measures coverage (V8) has a committed floors
file ``coverage/<run>.json`` in the format and with the policy of
:mod:`repo_rules.coverage_floors`; a floor's name is ``<group>:<metric>``::

    {
      "package_roots": ["src"],
      "floors": {"total:branches": 80, "total:lines": 91, "src/lib:lines": 95}
    }

The metrics are Istanbul's branches, functions, lines and statements. The
input is the run's ``json-summary`` report (``coverage-summary.json``), whose
file paths are absolute; they count relative to the run's workspace. Groups
are those of coverage_floors (``total``, one per directory below a package
root, ``<root>/*`` for the modules directly in a root), and a group without
anything to measure for a metric has no floor for it. A metric of a group
below its floor fails, more than one point above it fails with the floor to
raise it to, and floors without measured code or measured code without a
floor fail too. ``--update`` adds missing floors and raises outgrown ones; it
never lowers one.

The two mobile runners (Vitest for logic, Jest for the React Native UI) test
one source tree, so each measures only the files its tests load. Together
they must load every module the test layout rule asks a test for
(``test_layout_ts.needs_test``): a module no test loads fails, unless
``UNLOADED`` names it with the reason no run can load it.

Usage, from ``scripts/`` after the runs (``npm run test:coverage``):
``python3 -m repo_rules.coverage_floors_ts [<run> ...] [--update]``, every
run of ``RUNS`` when none is named.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from repo_rules import test_layout_ts
from repo_rules.coverage_floors import (
    FLOORS_DIR,
    Counts,
    Floors,
    group_counts,
    load_floors,
    problems,
    updated,
    write_floors,
)
from repo_rules.repository import read_text, tracked_files

REPO = Path(__file__).resolve().parents[2]
METRICS = ("branches", "functions", "lines", "statements")
SUMMARY = "coverage-summary.json"
TOTAL_KEY = "total"
#: The modules V8 coverage measures: TypeScript, JavaScript and Vue.
_MEASURABLE = re.compile(r"\.(?:ts|tsx|mts|cts|vue|js|jsx|mjs|cjs)$")


@dataclass(frozen=True)
class Run:
    """A test run with coverage: its workspace and its report directory."""

    workspace: str
    reports: str

    def summary(self, repo: Path) -> Path:
        """Return the run's json-summary report."""
        return repo / self.workspace / self.reports / SUMMARY


#: Every TypeScript run with coverage, by floors file name. Mobile has two
#: runners (Vitest for logic, Jest for React Native UI) with one report each.
RUNS: dict[str, Run] = {
    "chat-core": Run("packages/chat-core", "coverage"),
    "client": Run("packages/client", "coverage"),
    "computer-use": Run("packages/computer-use", "coverage"),
    "mobile-logic": Run("mobile", "coverage/logic"),
    "mobile-ui": Run("mobile", "coverage/ui"),
    "webapp": Run("webapp", "coverage"),
}

#: Runs that test one workspace's modules between them, each measuring only
#: the files its tests load.
SHARED: dict[str, tuple[str, ...]] = {"mobile": ("mobile-logic", "mobile-ui")}


@dataclass(frozen=True)
class Unloaded:
    """A module with logic that no run can load, and why."""

    path: str
    reason: str


UNLOADED: tuple[Unloaded, ...] = (
    Unloaded(
        "mobile/modules/opencuria-app-runtime/inspector/app-inspector.js",
        "The script published apps run, shipped as an Android asset: "
        "src/apps/app-inspector.test.ts evaluates its text in a sandbox.",
    ),
)


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        message = f"{what} must be a JSON object"
        raise TypeError(message)
    return cast("Mapping[str, object]", value)


def _count(metric: Mapping[str, object], key: str, what: str) -> int:
    value = metric.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        message = f"{what} needs an integer {key} count"
        raise TypeError(message)
    return value


def _counts(summary: Mapping[str, object], path: str, metric: str) -> Counts:
    what = f"{path} {metric}"
    counts = _mapping(summary.get(metric), what)
    return Counts(_count(counts, "covered", what), _count(counts, "total", what))


def _relative(path: str, workspace: Path) -> str:
    absolute = PurePosixPath(path.replace("\\", "/"))
    root = PurePosixPath(workspace.as_posix())
    if not absolute.is_relative_to(root):
        message = f"{path} lies outside the run's workspace {workspace}"
        raise ValueError(message)
    return absolute.relative_to(root).as_posix()


def file_counts(report: object, workspace: Path) -> dict[str, dict[str, Counts]]:
    """Return the counts per metric of every file of a json-summary report."""
    counts: dict[str, dict[str, Counts]] = {}
    for path, entry in _mapping(report, "coverage summary").items():
        if path == TOTAL_KEY:
            continue
        summary = _mapping(entry, path)
        counts[_relative(path, workspace)] = {
            metric: _counts(summary, path, metric) for metric in METRICS
        }
    return counts


def measured_groups(
    counts: Mapping[str, Mapping[str, Counts]], package_roots: tuple[str, ...]
) -> dict[str, Counts]:
    """Return the counts of every ``<group>:<metric>`` with something to measure."""
    measured: dict[str, Counts] = {}
    for metric in METRICS:
        per_file = {path: files[metric] for path, files in counts.items()}
        for group, total in group_counts(per_file, package_roots).items():
            measured[f"{group}:{metric}"] = total
    return measured


def check_run(name: str, run: Run, *, update: bool, repo: Path) -> list[str]:
    """Check (or with ``update`` ratchet) one run's floors; return its problems."""
    floors_path = FLOORS_DIR / f"{name}.json"
    floors = load_floors(floors_path)
    report_path = run.summary(repo)
    if not report_path.is_file():
        return [f"no report at {report_path}, run npm run test:coverage first"]
    report: object = json.loads(report_path.read_text(encoding="utf-8"))
    counts = file_counts(report, repo / run.workspace)
    measured = measured_groups(counts, floors.package_roots)
    if update:
        floors = Floors(floors.package_roots, updated(measured, floors.floors))
        write_floors(floors_path, floors)
    return problems(measured, floors.floors)


def measured_files(run: Run, repo: Path) -> set[str] | None:
    """Return the repository paths a run measured, or None without a report."""
    report_path = run.summary(repo)
    if not report_path.is_file():
        return None
    report: object = json.loads(report_path.read_text(encoding="utf-8"))
    return {
        f"{run.workspace}/{path}" for path in file_counts(report, repo / run.workspace)
    }


def unloaded_problems(
    workspace: str,
    measured: set[str],
    texts: Mapping[str, str | None],
    unloaded: tuple[Unloaded, ...] = UNLOADED,
) -> list[str]:
    """Return the workspace's modules with logic that no run loaded.

    ``measured`` holds the repository paths the workspace's runs measured,
    ``texts`` the tracked files; ``UNLOADED`` entries of the workspace that
    name no file, a measured one or give no reason fail too.
    """
    excused = {entry.path for entry in unloaded}
    problems = [
        f"{path}: has logic, but no test loads it"
        for path, text in sorted(texts.items())
        if path.startswith(f"{workspace}/")
        and _MEASURABLE.search(path)
        and path not in measured
        and path not in excused
        and test_layout_ts.needs_test(path, text)
    ]
    for entry in unloaded:
        if not entry.path.startswith(f"{workspace}/"):
            continue
        if not entry.reason.strip():
            problems.append(f"{entry.path}: an unloaded entry needs a reason")
        if entry.path not in texts:
            problems.append(f"{entry.path}: stale unloaded entry, no such file")
        elif entry.path in measured:
            problems.append(f"{entry.path}: a test loads it, remove its unloaded entry")
    return problems


def check_shared(workspace: str, runs: tuple[str, ...], repo: Path) -> list[str]:
    """Check that the runs of a workspace together load its modules with logic."""
    measured: set[str] = set()
    for name in runs:
        files = measured_files(RUNS[name], repo)
        if files is None:
            return [f"no report of {name}, run npm run test:coverage first"]
        measured |= files
    texts = {
        path: read_text(repo / path)
        for path in tracked_files(repo)
        if path.startswith(f"{workspace}/")
    }
    return unloaded_problems(workspace, measured, texts)


def _report(name: str, found: list[str]) -> bool:
    for problem in found:
        sys.stdout.write(f"coverage {name} {problem}\n")
    sys.stdout.write(f"coverage {name}: {len(found)} problems\n")
    return bool(found)


def main(argv: list[str] | None = None) -> int:
    """Check (or with ``--update`` ratchet) the named runs; 1 on problems."""
    parser = argparse.ArgumentParser(description="Check the TS coverage floors.")
    parser.add_argument("runs", nargs="*", help=f"runs to check: {', '.join(RUNS)}")
    parser.add_argument("--update", action="store_true", help="add and raise floors")
    arguments = parser.parse_args(argv)
    names: list[str] = arguments.runs or list(RUNS)
    unknown = sorted(set(names) - RUNS.keys())
    if unknown:
        parser.error(f"unknown runs: {', '.join(unknown)}")
    failed = False
    for name in names:
        found = check_run(name, RUNS[name], update=arguments.update, repo=REPO)
        failed = _report(name, found) or failed
    for workspace, runs in SHARED.items():
        if set(runs) <= set(names):
            failed = _report(workspace, check_shared(workspace, runs, REPO)) or failed
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
