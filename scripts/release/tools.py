"""The programs a release needs: git, gh, docker and openssl."""

from __future__ import annotations

import shutil
import sys
import threading
from pathlib import Path

from repo_rules.repository import REPO_ROOT, run_program
from report_python_tests import escape

#: Seconds before the second and the third try of a request that may be repeated.
PAUSES = (3.0, 10.0)


class ReleaseError(RuntimeError):
    """A step of a release that cannot go on; the message says what to do."""


def run(
    argv: list[str],
    *,
    stdin: bytes | None = None,
    root: Path = REPO_ROOT,
    repeat: bool = False,
    absent: str = "",
) -> bytes:
    """Run a program and return its output.

    With *repeat* a failure is tried again after ``PAUSES``: for reads and for
    changes that may happen twice. A failure that names *absent* is an answer:
    what was asked for does not exist (no output).

    Raises:
        ReleaseError: It is missing or failed; the message holds what it wrote to
            standard error, never *stdin*.
    """
    program = shutil.which(argv[0])
    if program is None:
        raise ReleaseError(f"{argv[0]} is not installed")
    pauses = list(PAUSES) if repeat else []
    while True:
        result = run_program([program, *argv[1:]], root, stdin)
        if result.returncode == 0:
            return result.stdout
        reason = result.stderr.decode("utf-8", "replace").strip()[-2000:]
        if absent and absent in reason:
            return b""
        failure = f"{' '.join(argv[:3])} failed: {reason or result.returncode}"
        if not pauses:
            raise ReleaseError(failure)
        say(f"{failure}\nTrying again.")
        threading.Event().wait(pauses.pop(0))


def say(text: str) -> None:
    """Tell the reader of the log what happens."""
    sys.stdout.write(f"{text}\n")
    sys.stdout.flush()


def notice(text: str) -> None:
    """Tell it on the page of the CI run, too."""
    say(f"::notice::{escape(text)}")


def warning(text: str) -> None:
    """Show a problem on the page of the CI run that does not fail it."""
    say(f"::warning::{escape(text)}")


def error(text: str) -> None:
    """Show why the CI run fails."""
    say(f"::error::{escape(text)}")
