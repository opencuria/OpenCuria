"""How ingresses name the workspace process a request goes to."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProcessAddress:
    """A persistent process of a workspace and, optionally, one of its ports."""

    #: Process name, matched case-insensitively.
    name: str
    #: Workspace port; None for the lowest port the process listens on.
    port: int | None = None
