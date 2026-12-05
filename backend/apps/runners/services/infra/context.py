"""The process infrastructure every runner domain service talks through."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.runners.services.session_state import InteractiveSessionState

from .frontend_bus import FrontendBusService
from .ownership import OwnershipService
from .runner_transport import RunnerTransportService
from .session_store import SessionStoreService

if TYPE_CHECKING:
    from apps.runners.services.ports import HarnessGateway


@dataclass(frozen=True)
class RunnerInfra:
    """Channels, registries and the harness port of one runner service graph."""

    frontend_bus: FrontendBusService
    ownership: OwnershipService
    runner_transport: RunnerTransportService
    session_store: SessionStoreService
    state: InteractiveSessionState
    harness: Callable[[], HarnessGateway]
