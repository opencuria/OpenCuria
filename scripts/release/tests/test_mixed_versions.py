"""Tests for running the programs of earlier releases with this code.

A shell script takes the place of pytest and starts the earlier runner's interpreter;
the clone, its releases and a new virtual environment are real.
"""

import hashlib
import zipfile
from pathlib import Path

import pytest

from release import mixed_versions
from release.tests.conftest import git, release

PASSED = '<testsuite><testcase classname="t" name="a"/></testsuite>'
SKIPPED = (
    '<testsuite><testcase classname="t" name="a">'
    '<skipped message="no redis-server"/></testcase></testsuite>'
)
PYTEST = """#!/bin/sh
echo "tests run in $(pwd)"
for argument; do
  case "$argument" in --junitxml=*) report=${argument#*=} ;; esac
done
cat "$OLDER_RELEASE/runner/program" >>started
"$OLDER_RELEASE/runner/.venv/bin/python" -c 'print("with its own packages")' >>started
[ ! -f "$OLDER_RELEASE/runner/requirements.lock" ] ||
  "$OLDER_RELEASE/runner/.venv/bin/python" -c 'import exact' || exit 1
echo "$OLDER_RELEASE" >>folders
"""
CURRENT = """#!/bin/sh
echo "with the packages of this code"
"""


@pytest.fixture
def project(clone, monkeypatch):
    """Return the clone with both projects; the runner's program names its release."""
    monkeypatch.setattr(mixed_versions, "Git", lambda: clone)
    (clone.root / ".gitignore").write_text(".venv\n")
    (clone.root / "compatibility.toml").write_text("hauptversion = 1\n")
    for name in ("backend", "runner"):
        folder = clone.root / name
        (folder / ".venv" / "bin").mkdir(parents=True)
        (folder / "requirements.txt").write_text("# none\n")
        (folder / "requirements-dev.txt").write_text("-r requirements.txt\n")
        (folder / "constraints.txt").write_text("")
    program(clone, "1.0")
    script(clone, "runner", CURRENT)
    judge(clone)
    return clone


def script(clone, name, text):
    path = clone.root / name / ".venv" / "bin" / "python"
    path.write_text(text)
    path.chmod(0o755)


def judge(clone, report=PASSED, code=0):
    """Let the tests write *report* and exit with *code*."""
    ending = f"echo '{report}' >\"$report\"\nexit {code}\n"
    script(clone, "backend", PYTEST + ending)


def program(clone, text):
    (clone.root / "runner" / "program").write_text(f"{text} ")
    git(clone.root, "add", "-A")
    git(clone.root, "commit", "-q", "-m", text)


def started(clone):
    return (clone.root / "backend" / "started").read_text().splitlines()


def test_the_first_and_the_last_release_run_with_this_code(project, capfd):
    release(project, "1.0")
    program(project, "1.1")
    release(project, "1.1")
    program(project, "this commit")

    assert mixed_versions.main([]) == 0

    assert started(project) == [
        "1.0 with the packages of this code",
        "1.1 with the packages of this code",
    ]
    shown = capfd.readouterr().out
    assert shown.count(f"tests run in {project.root / 'backend'}\n") == 2
    assert "The runner and the worker of 1.0 work with this code" in shown


def test_before_the_first_release_the_commit_takes_its_place(project, capfd):
    assert mixed_versions.main([]) == 0

    assert started(project) == ["1.0 with the packages of this code"]
    assert "::notice::There is no release of main yet" in capfd.readouterr().out


def test_any_commit_can_be_checked(project):
    release(project, "1.0")
    program(project, "a change")
    program(project, "this commit")

    assert mixed_versions.main(["--base", "HEAD~1"]) == 0

    assert started(project) == ["a change with the packages of this code"]


def test_a_release_that_needs_other_packages_gets_them(project):
    release(project, "1.0")
    (project.root / "runner" / "constraints.txt").write_text("# newer\n")
    program(project, "this commit")

    assert mixed_versions.main([]) == 0

    assert started(project) == ["1.0 with its own packages"]


def package(folder):
    """Put a package into *folder* and return its line for a lock."""
    path = folder / "exact-1.0-py3-none-any.whl"
    files = {
        "exact.py": "",
        "exact-1.0.dist-info/METADATA": "Metadata-Version: 2.1\nName: exact\nVersion: 1.0\n",
        "exact-1.0.dist-info/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        "exact-1.0.dist-info/RECORD": "",
    }
    with zipfile.ZipFile(path, "w") as wheel:
        for name, text in files.items():
            wheel.writestr(name, text)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"./{path.name} --hash=sha256:{digest}\n"


@pytest.mark.parametrize("is_intact", [True, False])
def test_a_release_gets_exactly_the_packages_its_hosts_have(project, is_intact):
    runner = project.root / "runner"
    line = package(runner)
    if not is_intact:
        line = line[:-9] + "00000000\n"
    (runner / "requirements.lock").write_text(line)
    program(project, "with a lock")
    release(project, "1.0")
    (runner / "requirements.lock").write_text("# newer\n")
    program(project, "this commit")

    assert mixed_versions.main([]) == (0 if is_intact else 1)

    if is_intact:
        assert started(project) == ["with a lock with its own packages"]


@pytest.mark.parametrize(
    ("report", "code", "problem"),
    [
        (PASSED, 1, "The runner or worker of 1.0 fails with this code"),
        (SKIPPED, 0, "Tests with 1.0 were skipped: no redis-server"),
    ],
)
def test_a_failed_or_skipped_test_fails_the_check(
    project, capfd, report, code, problem
):
    release(project, "1.0")
    judge(project, report, code)

    assert mixed_versions.main([]) == 1

    assert f"::error::{problem}" in capfd.readouterr().out
    folder = (project.root / "backend" / "folders").read_text().strip()
    assert folder
    assert not Path(folder).exists()
