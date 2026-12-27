"""Waiting with a limit, failures that say what was expected and seen, and chance."""

from __future__ import annotations

import hashlib
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TypeVar

from release.tools import say
from repo_rules.repository import run_program

Found = TypeVar("Found")

#: Nobody sets it: whoever waits for it lets time pass.
CLOCK = threading.Event()


class CheckError(AssertionError):
    """Something is not as it should be; the message says what was seen instead."""


def expect(condition: object, expected: str, seen: object = "") -> None:
    """Go on only if *condition* holds.

    Raises:
        CheckError: It does not; the message names both what was *expected* and *seen*.
    """
    if not condition:
        raise CheckError(f"Expected: {expected}\nSeen: {seen or 'nothing of it'}")


def wait_for(
    expected: str,
    look: Callable[[], Found | None],
    seconds: float,
    *,
    seen: Callable[[], object] | None = None,
    every: float = 0.5,
) -> Found:
    """Return the first answer of *look* that is true.

    Raises:
        CheckError: There was none within *seconds*; *seen* says what there was instead.
    """
    deadline = time.monotonic() + seconds
    while True:
        found = look()
        if found:
            return found
        if time.monotonic() >= deadline:
            what = seen() if seen else found
            raise CheckError(
                f"Expected within {seconds:.0f} s: {expected}\nSeen: {what}"
            )
        CLOCK.wait(every)


def ask(argv: Sequence[str], *, seconds: float = 60, fails: bool = False) -> str:
    """Return the output of a program that answers a question.

    Raises:
        CheckError: It failed, unless it may (*fails*), or gave no answer in time.
    """
    try:
        result = run_program(list(argv), seconds=seconds)
    except subprocess.TimeoutExpired:
        raise CheckError(
            f"{' '.join(argv)} gave no answer in {seconds:.0f} s"
        ) from None
    if result.returncode != 0 and not fails:
        reason = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
        raise CheckError(
            f"{' '.join(argv)} failed ({result.returncode}): {reason[-1500:]}"
        )
    return result.stdout.decode("utf-8", "replace").strip()


def start(
    argv: Sequence[str], log: Path, environment: Mapping[str, str] | None = None
) -> subprocess.Popen[bytes]:
    """Start a program that writes to *log*, in a process group of its own."""
    with log.open("ab") as output:
        return subprocess.Popen(  # noqa: S603 -- fixed programs, no shell
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            env=dict(environment) if environment is not None else None,
            start_new_session=True,
        )


def tail(log: Path, lines: int = 25) -> str:
    """Return the end of a log."""
    text = log.read_text(encoding="utf-8", errors="replace")
    return f"the end of {log}:\n" + "\n".join(text.splitlines()[-lines:])


class Chance:
    """What a run leaves to chance: the same seed brings the same again."""

    def __init__(self, seed: int) -> None:
        self._seed, self._drawn = seed, 0

    def seconds(self, least: float, most: float) -> float:
        """Return a time between *least* and *most*."""
        return least + (most - least) * self._draw()

    def one_of(self, choices: Sequence[Found]) -> Found:
        """Return one of *choices*."""
        return choices[int(len(choices) * self._draw())]

    def _draw(self) -> float:
        """Return the next number from 0 up to, but not including, 1."""
        self._drawn += 1
        drawn = hashlib.sha256(f"{self._seed} {self._drawn}".encode()).digest()
        return int.from_bytes(drawn[:6]) / 2**48


class Stopwatch:
    """Says how long each part took."""

    def __init__(self) -> None:
        #: What was done and the seconds it took, in order.
        self.laps: list[tuple[str, float]] = []

    def __call__(self, name: str) -> _Lap:
        """Return a context that measures *name* and announces it."""
        return _Lap(self, name)


class _Lap:
    def __init__(self, watch: Stopwatch, name: str) -> None:
        self._watch, self._name = watch, name

    def __enter__(self) -> None:
        say(f"== {self._name}")
        self._began = time.monotonic()

    def __exit__(self, kind: object, *_: object) -> None:
        seconds = time.monotonic() - self._began
        self._watch.laps.append((self._name, seconds))
        say(f"   {'done' if kind is None else 'failed'} after {seconds:.1f} s")
