"""Desktop state and a runner service that accepts the test runner's desktop epoch."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from apps.runners.models.runners import Runner
from apps.runners.services.composition import RunnerService

EPOCH = "desktop-epoch"


def desktop_state() -> dict[str, object]:
    """A complete active desktop announcement at generation 5."""
    return {
        "port": 6901,
        "guest_ip": "10.100.0.2",
        "viewer": True,
        "computer_use": True,
        "mcp": True,
        "holder_count": 3,
        "generation": 5,
        "epoch": EPOCH,
    }


def desktop_service(runner: Runner, monkeypatch: pytest.MonkeyPatch) -> RunnerService:
    """The process-wide runner service, with *runner*'s desktop epoch registered."""
    service = RunnerService(sio_server=AsyncMock())
    service.session_store.set_runner_desktop_epoch(str(runner.id), EPOCH)
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return service
