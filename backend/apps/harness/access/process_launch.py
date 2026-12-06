"""Parameter objects of the accessor's process operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .guest import HARNESS_WORKSPACE_ROOT

ProcessProfile = Literal["agent", "helper"]

#: Extra environment variables of a workspace command (``None``: none).
CommandEnv = dict[str, str] | None


@dataclass(frozen=True)
class ProcessStreamLaunch:
    """A stdio process stream to open in the workspace (``open_process``).

    ``timeout`` is the runner-side deadline of the start acknowledgement.
    ``owner`` (runner lease ``lease_id``/``epoch``) makes the stream managed.
    ``process_profile`` isolates it: agent leases default to the agent
    profile, helpers select ``helper`` explicitly and run with an empty
    environment under the same agent lease.
    """

    command: list[str]
    workdir: str = HARNESS_WORKSPACE_ROOT
    env: CommandEnv = None
    timeout: float | None = None
    owner: dict[str, str] | None = None
    process_profile: ProcessProfile | None = None


@dataclass(frozen=True)
class BackgroundProcessLaunch:
    """A detached background process to start in the workspace (``process_start``).

    ``name`` is the identity per workspace: reusing an existing name restarts
    the same application in place. ``kind="temp"`` starts a session-scoped row
    (requires ``session_id``, the owning agent session) that the harness
    cleanup hook stops when the owning run finishes; ``persistent`` rows are
    workspace-global.
    """

    command: str
    name: str = ""
    workdir: str = HARNESS_WORKSPACE_ROOT
    env: CommandEnv = None
    session_id: str | None = None
    kind: str = "persistent"
