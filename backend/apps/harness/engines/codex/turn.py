"""What one Codex turn starts with and the resources it acquires."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from apps.harness.access.guest import GuestPlatform
from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.contracts.engine import RunResult
from apps.harness.engines.shared.session import SessionBinding

from .app_server import CodexAppServer
from .auth import AuthRefresh, CodexAuthConfiguration
from .configuration import CodexSettings
from .departure import TurnDeparture
from .protocol import CodexProtocol
from .steers import SteerFeed
from .tools import CodexToolPlan


@dataclass(frozen=True)
class CodexSession:
    """The harness session a Codex engine runs: account, thread and state."""

    #: Server-side resolved account authorization (never put into events).
    auth: CodexAuthConfiguration
    #: Re-resolves *auth* when the app-server asks for fresh ChatGPT tokens.
    refresh_auth: AuthRefresh | None = None
    #: The thread to go on with.
    binding: SessionBinding = field(default_factory=SessionBinding)
    #: Engine state stored with the session (provider, tools of the thread).
    engine_state: Mapping[str, object] | None = None
    effort: str = "low"


@dataclass(frozen=True)
class TurnLaunch:
    """Everything the app-server process of one turn starts with."""

    provider: str
    cwd: str
    native_cwd: str
    plan: CodexToolPlan
    readonly: bool
    settings: CodexSettings
    provider_name: str
    wire_model: str
    instructions: str
    content: list[dict[str, Any]]
    binary: str


@dataclass
class TurnProcess:
    """The resources one turn acquired; cleanup releases them on every exit."""

    lease: DesktopLease
    server: CodexAppServer
    rpc: CodexProtocol | None = None
    steers: SteerFeed | None = None
    departure: TurnDeparture | None = None
    error: BaseException | None = None
    result: RunResult | None = None
    callback_error: Exception | None = None


def validated_binary(artifact: Mapping[str, object] | str, guest: GuestPlatform) -> str:
    """Return the provisioned Codex executable path or fail closed."""
    binary = artifact.get("path") if isinstance(artifact, Mapping) else artifact
    if (
        not isinstance(binary, str)
        or not binary.startswith("/")
        or not binary.endswith(guest.executable_suffix)
    ):
        raise ValueError("Codex provisioner returned an invalid binary path")
    return binary
