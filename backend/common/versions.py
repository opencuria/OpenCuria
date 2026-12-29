"""Versions of OpenCuria: ``MAJOR.MINOR`` and its previews ``-dev.N``."""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.conf import settings

_NUMBER = r"(0|[1-9]\d{0,8})"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}(?:-dev\.{_NUMBER})?", re.ASCII)
#: In place of a preview's number: a release follows all of its previews.
_RELEASE = 10**9


@dataclass(frozen=True, order=True)
class Version:
    """A released version; an installation without one has the number 0.0."""

    major: int = 0
    minor: int = 0
    preview: int = _RELEASE

    @classmethod
    def parse(cls, text: str) -> Version:
        """Read a version; whatever is none is a development installation."""
        match = _VERSION.fullmatch(text.strip())
        if match is None:
            return cls()
        major, minor, preview = match.groups()
        return cls(int(major), int(minor), int(preview or _RELEASE))

    @property
    def is_development(self) -> bool:
        """Whether this is an installation without a release."""
        return (self.major, self.minor) == (0, 0)

    @property
    def is_preview(self) -> bool:
        """Whether this is a build of dev, before the release it leads to."""
        return self.preview != _RELEASE

    def __str__(self) -> str:
        if self.is_development:
            return "0.0-local"
        preview = f"-dev.{self.preview}" if self.is_preview else ""
        return f"{self.major}.{self.minor}{preview}"


def installed_version() -> Version:
    """Return the version of this backend."""
    return Version.parse(settings.OPENCURIA_VERSION)
