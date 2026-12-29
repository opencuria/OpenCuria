"""Instance-owned routing state shared by desktop/session collaborators."""

from dataclasses import dataclass, field
from typing import TypeAlias

from common.generated.realtime_runner import JsonObject

#: The runner's normalized desktop state (port, guest IP, holders, fence).
DesktopInfo: TypeAlias = JsonObject
#: Runner id, epoch, generation and whether that desktop incarnation is active.
DesktopIncarnation: TypeAlias = tuple[str, str, int, bool]


@dataclass
class InteractiveSessionState:
    """Per-RunnerService, generation-fenced desktop state."""

    desktops: dict[str, DesktopInfo] = field(default_factory=dict[str, DesktopInfo])
    desktop_runners: dict[str, str] = field(default_factory=dict[str, str])
    desktop_versions: dict[str, DesktopIncarnation] = field(
        default_factory=dict[str, DesktopIncarnation]
    )
    #: Desktop epoch of each runner: the identity of its leases, kept for good.
    runner_epochs: dict[str, str] = field(default_factory=dict[str, str])
    #: Process each runner last registered with; every start is a new one.
    runner_processes: dict[str, str] = field(default_factory=dict[str, str])
    #: Session on which each runner last told this process all its desktops.
    desktop_reports: dict[str, str] = field(default_factory=dict[str, str])
