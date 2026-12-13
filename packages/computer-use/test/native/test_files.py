"""File paths staged for upload dialogs and file drops (``files.py``)."""

from __future__ import annotations

import itertools
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import patch

from driver_fixtures import native, raises


class ScriptedTarget:
    """A drop target that answers each XDND position from a script."""

    def __init__(self, answers: list[bool | None]) -> None:
        self.answers = answers
        self.accepted: bool | None = None
        self.positions: list[int] = []
        self.pauses = 0
        self.source = SimpleNamespace(id=7)
        self.atoms = {"XdndActionCopy": 99}

    def message(self, kind: str, data: list[int]) -> None:
        assert kind == "XdndPosition"
        assert data[0] == 7
        assert data[4] == 99
        self.positions.append(data[2])

    def pump(self, until: Callable[[], bool], seconds: float) -> None:
        if seconds < 1:
            self.pauses += 1
        elif self.answers:
            self.accepted = self.answers.pop(0)

    def offer(self, seconds: float) -> bool:
        return native.files._Xdnd.offer(self, 300, 40, 5, seconds)


def position(x: int, y: int) -> int:
    return (x << 16) | y


class FileTests(unittest.TestCase):
    def test_paths_are_validated_and_staged_with_their_names(self):
        driver = native.driver.LinuxDriver
        with tempfile.TemporaryDirectory() as folder:
            first, second = Path(folder, "a.png"), Path(folder, "b c.txt")
            first.write_text("1")
            second.write_text("2")
            with raises(native.common.DriverError):
                driver._paths([str(first), f"{folder}/missing.png"])
            staged = driver._stage(driver._paths([str(first), str(second)]))
            assert sorted(p.name for p in Path(staged).iterdir()) == [
                "a.png",
                "b c.txt",
            ]
            assert Path(staged, "b c.txt").read_text() == "2"

    def test_a_drop_asks_again_until_the_page_accepts(self):
        target = ScriptedTarget([False, False, True, False])

        assert target.offer(3.0)
        assert target.positions == [
            position(300, 40),
            position(301, 40),
            position(300, 40),
        ]
        assert target.pauses == 2

    def test_a_drop_target_that_keeps_refusing_is_asked_until_the_deadline(self):
        target = ScriptedTarget([False] * 10)
        clock = itertools.count(0.0, 0.5)

        with patch.object(native.files.time, "monotonic", lambda: next(clock)):
            assert not target.offer(3.0)
        assert target.positions == [position(300, 40), position(301, 40)] * 3
        assert target.pauses == 5

    def test_a_drop_target_that_never_answers_refuses(self):
        target = ScriptedTarget([])

        assert not target.offer(0.0)
        assert target.positions == [position(300, 40)]
        assert target.pauses == 0
