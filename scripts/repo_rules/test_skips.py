"""Skipped tests of a CI test job: only those the job expects to skip.

A test that skips itself where a tool or service is missing keeps a local run
green, but in CI the same skip means the job image lost what the test needs
(redis-server, ffmpeg, Node, the Codex runtime, qemu-img, ...), and the job
would pass with the test never run. After its pytest run, each Python test job
checks its JUnit report (``--junitxml``): every skip must match a reason this
module expects for the project, each with why CI lacks it. The backend's
PostgreSQL-only tests skip in the main job (SQLite); they must lie in
``POSTGRESQL_FILES``, the files the PostgreSQL job runs (``ci.yml`` lists the
same files, which a tree test checks), so none of them runs nowhere.

Usage, from ``scripts/``: ``python3 -m repo_rules.test_skips <project>
<JUnit report>``.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Expected:
    """A skip reason a CI job may report, and why the job lacks what it needs."""

    pattern: str
    why: str


@dataclass(frozen=True)
class Skip:
    """A skipped test of a JUnit report: its module path, name and message."""

    module: str
    name: str
    message: str


#: Skips that mean "PostgreSQL only": the PostgreSQL job runs these tests.
POSTGRESQL = re.compile(r"postgres|row lock", re.IGNORECASE)
#: The backend test files the PostgreSQL job runs (ci.yml, test-backend-postgresql).
POSTGRESQL_FILES = (
    "tests/apps/scheduled_tasks/repositories/test_tasks_postgres_concurrency.py",
    "tests/apps/runners/repositories/test_locking_postgres_concurrency.py",
    "tests/apps/runners/repositories/test_workspaces.py",
    "tests/apps/runners/services/test_disposition.py",
    "tests/apps/harness/repositories/test_messages_fork_copy.py",
    "tests/apps/credentials/oauth/test_repositories.py",
    "tests/apps/organizations/services/test_invitations_postgres_concurrency.py",
    "tests/apps/notifications/migrations/test_0003_activity_reconcile.py",
    "tests/common/postgresql/test_base.py",
)
#: Skips the backend's main test job expects.
BACKEND_SKIPS = (
    Expected(
        r"postgres|row lock",
        "the main job tests on SQLite; the PostgreSQL job runs these files",
    ),
)
#: Skips the runner's test job expects.
RUNNER_SKIPS = (
    Expected(
        r"^set (CUA_TEST_NODE_ARCHIVE|CLAUDE_TEST_BINARY|CLAUDE_TEST_RELEASE_MANIFEST) ",
        "release archives and binaries the job does not download",
    ),
    Expected(
        r"^official (Windows )?package not available locally$",
        "the official Codex packages are not downloaded",
    ),
    Expected(r"^Real display test needs Xvfb", "the job has no X server"),
    Expected(
        r"^missing live X11 integration tools: ",
        "the job installs no X server (Xvnc) or X11 clipboard clients",
    ),
    Expected(r"^Python tkinter is unavailable$", "the job's Python has no tkinter"),
    Expected(
        r"^needs (root and unshare|nft|CAP_NET_ADMIN and ss)$",
        "the job runs unprivileged, without network namespaces or nftables",
    ),
)
EXPECTED: Mapping[str, tuple[Expected, ...]] = {
    "backend": BACKEND_SKIPS,
    "runner": RUNNER_SKIPS,
    "push-proxy": (),
}


_CASE = re.compile(
    r"<testcase\b(?P<attributes>[^>]*?)(?:/>|>(?P<body>.*?)</testcase>)", re.S
)
_SKIPPED = re.compile(r"<skipped\b[^>]*?\bmessage=\"(?P<message>[^\"]*)\"")


def _attribute(attributes: str, name: str) -> str:
    match = re.search(rf'\b{name}="(?P<value>[^"]*)"', attributes)
    return html.unescape(match.group("value")) if match else ""


def skips(report: str) -> list[Skip]:
    """Return the skipped tests of a pytest JUnit XML report.

    The report is pytest's own (one ``testcase`` element per test, attribute
    values escaped), read with expressions instead of an XML parser.
    """
    found: list[Skip] = []
    for case in _CASE.finditer(report):
        skipped = _SKIPPED.search(case.group("body") or "")
        if skipped is not None:
            message = html.unescape(skipped.group("message"))
            found.append(
                Skip(
                    _attribute(case.group("attributes"), "classname"),
                    _attribute(case.group("attributes"), "name"),
                    message.removeprefix("Skipped: ").strip(),
                )
            )
    return found


def _postgresql_file(module: str, files: Iterable[str]) -> bool:
    """Whether a JUnit classname (``tests.apps.x.test_y[.Class]``) is in *files*."""
    return any(
        module == dotted or module.startswith(f"{dotted}.")
        for dotted in (file.removesuffix(".py").replace("/", ".") for file in files)
    )


def skip_problems(
    project: str,
    found: Iterable[Skip],
    expected: Mapping[str, tuple[Expected, ...]] = EXPECTED,
    postgresql_files: Sequence[str] = POSTGRESQL_FILES,
) -> list[str]:
    """Return every skip the project's CI job does not expect."""
    problems: list[str] = []
    for skip in found:
        where = f"{project}: {skip.module}::{skip.name} skipped ({skip.message!r})"
        if not any(
            re.search(e.pattern, skip.message, re.IGNORECASE) for e in expected[project]
        ):
            problems.append(f"{where}: CI must run it; install what it needs")
        elif (
            project == "backend"
            and POSTGRESQL.search(skip.message)
            and not _postgresql_file(skip.module, postgresql_files)
        ):
            problems.append(
                f"{where}: PostgreSQL-only, but the PostgreSQL job does not run its "
                "file; add it to POSTGRESQL_FILES and ci.yml"
            )
    return problems


_CI_FILES = re.compile(
    r"--ds=tests\.support\.settings_postgresql\s*\n(?P<files>(?:\s+tests/\S+\.py\s*\n)+)"
)


def workflow_problems(workflow: str) -> list[str]:
    """Return how ci.yml's PostgreSQL job files differ from ``POSTGRESQL_FILES``."""
    match = _CI_FILES.search(workflow)
    listed = match.group("files").split() if match else []
    if listed == list(POSTGRESQL_FILES):
        return []
    return [
        (
            "ci.yml: the PostgreSQL job must run exactly test_skips.POSTGRESQL_FILES "
            f"(it runs {listed})"
        )
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """Check one JUnit report against its project's expected skips."""
    parser = argparse.ArgumentParser(description="Check the skips of a CI test job.")
    parser.add_argument("project", choices=sorted(EXPECTED))
    parser.add_argument("report", type=Path)
    arguments = parser.parse_args(argv)
    report = Path(arguments.report).read_text(encoding="utf-8")
    found = skips(report)
    problems = skip_problems(str(arguments.project), found)
    for problem in problems:
        sys.stdout.write(f"{problem}\n")
    sys.stdout.write(
        f"skips {arguments.project}: {len(found)} skipped, {len(problems)} problems\n"
    )
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
