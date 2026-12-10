"""Minimal stubs for vulture.core, covering what the backend's dead-code test uses."""

from collections.abc import Sequence
from pathlib import Path

class Item:
    name: str
    typ: str
    filename: Path
    first_lineno: int
    last_lineno: int
    message: str
    confidence: int

class Vulture:
    def __init__(
        self,
        verbose: bool = False,
        ignore_names: Sequence[str] | None = None,
        ignore_decorators: Sequence[str] | None = None,
    ) -> None: ...
    def scavenge(
        self, paths: Sequence[str], exclude: Sequence[str] | None = None
    ) -> None: ...
    def get_unused_code(
        self, min_confidence: int = 0, sort_by_size: bool = False
    ) -> list[Item]: ...
