"""File paths staged for upload dialogs (``files.py``)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from driver_fixtures import native, raises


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
