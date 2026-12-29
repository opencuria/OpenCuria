"""Versions of OpenCuria: ``MAJOR.MINOR`` and its previews ``-dev.N``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering
from pathlib import Path

_NUMBER = r"(0|[1-9]\d*)"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}(?:-dev\.{_NUMBER})?")
#: What an installation without a release calls itself.
_LOCAL = "0.0-local"
_VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


@total_ordering
@dataclass(frozen=True)
class Version:
    """A released version, or a development installation without one."""

    major: int = 0
    minor: int = 0
    #: The number of a preview; None: the release itself.
    preview: int | None = None
    is_development: bool = False

    @classmethod
    def parse(cls, text: str) -> Version:
        """Read a version; whatever is none is a development installation."""
        match = _VERSION.fullmatch(text.strip())
        if match is None:
            return cls(is_development=True)
        major, minor, preview = match.groups()
        return cls(int(major), int(minor), None if preview is None else int(preview))

    def __str__(self) -> str:
        if self.is_development:
            return _LOCAL
        preview = "" if self.preview is None else f"-dev.{self.preview}"
        return f"{self.major}.{self.minor}{preview}"

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._order() < other._order()

    def _order(self) -> tuple[bool, int, int, bool, int]:
        return (
            not self.is_development,
            self.major,
            self.minor,
            self.preview is None,
            self.preview or 0,
        )


def runner_version(path: Path = _VERSION_FILE) -> Version:
    """Return the version of this runner's directory."""
    try:
        return Version.parse(path.read_text(encoding="utf-8", errors="replace"))
    except FileNotFoundError:
        return Version.parse(_LOCAL)
