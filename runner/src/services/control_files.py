"""The files by which the installer and the runner that runs talk to each other.

``control/drain``        the installer's: start no new image build or capture
``control/status.json``  the runner's: how it is, rewritten at least every 10 s

The contract is that of ``installer/runner-switch.sh``.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = 1
#: Seconds for which a touch of the drain file counts. The installer touches it
#: again and again while it waits, and needs less for the change of the version.
#: After that it is one that an installer left behind when it died.
DRAIN_LIFETIME = 15 * 60.0


@dataclass(frozen=True)
class RunnerStatus:
    """What the installer may know about the runner."""

    version: str
    pid: int
    #: Whether the backend knows this process.
    connected: bool
    #: Image builds and captures that run.
    builds: int
    #: Whether a stop interrupts nothing that is not taken up again.
    ready_to_stop: bool
    #: Why there is no connection, for the administrator.
    error: str | None = None


class ControlFiles:
    """The control directory in the runner's state directory."""

    def __init__(self, state_dir: str | Path) -> None:
        self._directory = Path(state_dir).expanduser() / "control"

    def is_draining(self) -> bool:
        """Whether an installer waits until it can replace this process."""
        try:
            touched = (self._directory / "drain").stat().st_mtime
        except FileNotFoundError:
            return False
        # A clock that was set back must not make the file valid for longer.
        return abs(time.time() - touched) < DRAIN_LIFETIME

    def write_status(self, status: RunnerStatus) -> None:
        """Replace the status; who reads it finds the old one or the new one."""
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        document: dict[str, object] = {
            "schema": _SCHEMA,
            "version": status.version,
            "pid": status.pid,
            "connected": status.connected,
            "builds": status.builds,
            "ready_to_stop": status.ready_to_stop,
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if status.error is not None:
            document["error"] = status.error
        # It only counts while this process runs, so it need not reach the disk.
        new = self._directory / "status.json.new"
        descriptor = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(document) + "\n")
        os.replace(new, self._directory / "status.json")
