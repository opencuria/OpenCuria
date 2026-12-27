"""Lets the runner and the worker of earlier releases work with this backend.

``python3 -m release.mixed_versions``, from ``scripts/``: checkers see no change of
meaning, so the programs of the last release of main and of the first one of the major
run with this code. The backend's tests start them from ``OLDER_RELEASE``: a worker
``r1`` wherever a test has several (``process_fixtures.py``), and the runner in
``test_mixed_versions.py``. Until there is a release, this commit takes its place.
``--base <revision>`` takes any other commit instead.

It needs ``backend/.venv`` and ``runner/.venv``, PostgreSQL and redis-server.
"""

from __future__ import annotations

import argparse
import io
import sys
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from release.bases import partners
from release.git import Git
from release.tools import ReleaseError, error, notice, run, say
from repo_rules.compatibility import parse_register
from repo_rules.repository import run_program
from repo_rules.test_skips import skips
from repo_rules.word_ban import REGISTER

#: What is taken of a release, each with a virtual environment of its own.
PROJECTS = ("backend", "runner")
#: The backend's tests that start programs of the other release.
TESTS = (
    "tests/apps/harness/execution/test_commands_process_integration.py",
    "tests/apps/harness/repositories/test_execution_workers_processes.py",
    "tests/apps/harness/repositories/test_run_handover_processes.py",
    "tests/project/test_mixed_versions.py",
)


def _requirements(project: Path) -> dict[str, bytes]:
    """Return the files that say what a project needs."""
    files = [*project.glob("requirements*"), *project.glob("constraints.txt")]
    return {path.name: path.read_bytes() for path in files}


def unpack(git: Git, commit: str, directory: Path) -> None:
    """Unpack the projects of *commit*, each with the packages it was made for."""
    tar = run(
        ["git", "archive", "--format=tar", commit, "--", *PROJECTS], root=git.root
    )
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        archive.extractall(directory, filter="data")
    for name in PROJECTS:
        older, current = directory / name, git.root / name
        if _requirements(older) == _requirements(current):
            (older / ".venv").symlink_to(current / ".venv")
            continue
        say(f"Installing what the earlier {name} needs")
        run([sys.executable, "-m", "venv", ".venv"], root=older)
        python = str(older / ".venv" / "bin" / "python")
        install = [python, "-m", "pip", "install", "--quiet"]
        run([*install, "-r", "requirements-dev.txt"], root=older, repeat=True)
        if (older / "requirements.lock").exists():  # what its hosts installed
            lock = ["--require-hashes", "-r", "requirements.lock"]
            run([*install, *lock], root=older, repeat=True)


def check(git: Git, commit: str, name: str) -> None:
    """Run the tests with the programs of *commit*.

    Raises:
        ReleaseError: One failed, or was skipped.
    """
    backend = git.root / "backend"
    with tempfile.TemporaryDirectory(prefix="older-") as folder:
        directory = Path(folder)
        unpack(git, commit, directory)
        report = directory / "report.xml"
        pytest = [str(backend / ".venv" / "bin" / "python"), "-m", "pytest"]
        options = ["-n", "2", "-r", "fEs", f"--junitxml={report}"]
        result = run_program(
            ["env", f"OLDER_RELEASE={directory}", *pytest, *options, *TESTS],
            backend,
            shown=True,
        )
        if result.returncode != 0:
            raise ReleaseError(f"The runner or worker of {name} fails with this code")
        skipped = skips(report.read_text(encoding="utf-8"))
        if skipped:
            reasons = "; ".join(sorted({skip.message for skip in skipped}))
            raise ReleaseError(f"Tests with {name} were skipped: {reasons}")
    say(f"The runner and the worker of {name} work with this code")


def _others(git: Git, revision: str | None) -> Mapping[str, str]:
    """Return the commits to check with, by the name of their release."""
    if revision is not None:
        return {revision: git.commit(revision)}
    register = (git.root / REGISTER).read_text(encoding="utf-8")
    bases = partners(git, parse_register(register).major)
    if bases:
        return {str(base.version): base.commit for base in bases}
    notice("There is no release of main yet: this commit takes its place")
    return {"this commit": git.commit("HEAD")}


def main(argv: Sequence[str] | None = None) -> int:
    """Run the checks; 1 when one fails."""
    parser = argparse.ArgumentParser(
        prog="python3 -m release.mixed_versions", description=__doc__
    )
    parser.add_argument("--base", metavar="REVISION")
    options = cast("dict[str, str | None]", vars(parser.parse_args(argv)))
    git = Git()
    try:
        for name, commit in _others(git, options["base"]).items():
            check(git, commit, name)
    except ReleaseError as problem:
        error(str(problem))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
