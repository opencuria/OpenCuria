"""How ingresses name the workspace process a request goes to."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProcessAddress:
    """A persistent process of a workspace and, optionally, one of its ports."""

    #: Process name, matched case-insensitively.
    name: str
    #: Workspace port; None for a port the process picks (see ``pages``).
    port: int | None = None
    #: Without a port: the port that serves the app's pages (web previews)
    #: instead of the lowest one (API backends of published apps).
    pages: bool = False
