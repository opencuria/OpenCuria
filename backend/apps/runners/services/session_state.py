"""Instance-owned routing state shared by desktop/session collaborators."""

from dataclasses import dataclass, field
from typing import TypeAlias

from common.generated.realtime_runner import JsonObject

#: The runner's normalized desktop state (port, guest IP, holders, fence).
DesktopInfo: TypeAlias = JsonObject
#: Runner id, epoch, generation and whether that desktop incarnation is active.
DesktopIncarnation: TypeAlias = tuple[str, str, int, bool]


@dataclass
class TerminalStart:
    """Who requested a terminal whose runner confirmation is still pending."""

    workspace_id: str
    user_id: str | None
    client_id: str | None
    requested_at: float


@dataclass
class TerminalRoute:
    """One runner PTY and the frontend connections that keep it attached.

    A terminal lives while at least one owner stays connected and subscribed
    to its workspace; the runner closes it once lease renewals stop.
    """

    workspace_id: str
    runner_id: str | None
    owners: set[str] = field(default_factory=set[str])
    #: The member who started it; only their clients see and drive it.
    user_id: str | None = None


@dataclass
class InteractiveSessionState:
    """Per-RunnerService terminal routes and generation-fenced desktop state."""

    terminals: dict[str, TerminalRoute] = field(
        default_factory=dict[str, TerminalRoute]
    )
    terminal_starts: dict[str, TerminalStart] = field(
        default_factory=dict[str, TerminalStart]
    )
    desktops: dict[str, DesktopInfo] = field(default_factory=dict[str, DesktopInfo])
    desktop_runners: dict[str, str] = field(default_factory=dict[str, str])
    desktop_versions: dict[str, DesktopIncarnation] = field(
        default_factory=dict[str, DesktopIncarnation]
    )
    runner_epochs: dict[str, str] = field(default_factory=dict[str, str])
