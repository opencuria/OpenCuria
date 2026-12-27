"""The process infrastructure every runner domain service talks through."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.runners.services.session_state import InteractiveSessionState

from .frontend_bus import FrontendBusService
from .ownership import OwnershipService
from .preview_hosts import PreviewHosts
from .rpc_registry import RpcRegistryService
from .runner_links import RunnerLinks
from .session_store import SessionStoreService

if TYPE_CHECKING:
    from apps.runners.services.ports import HarnessGateway, RunnerTransport


@dataclass(frozen=True)
class RunnerInfra:
    """Channels, registries and the harness port of one runner service graph."""

    frontend_bus: FrontendBusService
    ownership: OwnershipService
    #: Domain services reach runners through the transport port.
    runner_transport: RunnerTransport
    runner_links: RunnerLinks
    rpc_registry: RpcRegistryService
    session_store: SessionStoreService
    preview_hosts: PreviewHosts
    state: InteractiveSessionState
    harness: Callable[[], HarnessGateway]
