"""Desktop state, a runner service that accepts the test runner's desktop epoch
and one whose desktop input is a small lease ledger."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, Mock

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
    service.session_store.set_runner_epochs(
        str(runner.id), desktop=EPOCH, process="process-1"
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return service


class FakeInput:
    """The runner's lease ledger as far as desktop control needs it."""

    def __init__(self) -> None:
        self.lease_state = "held"
        self.owner: str | None = None
        self.busy = False
        self.calls: list[str] = []

    async def handle(self, _service, _workspace_id, action, args):
        self.calls.append(action)
        if action == "lease_status":
            return {"lease_state": self.lease_state, "epoch": "e", "revision": 1}
        if action == "input_acquire":
            if self.busy:
                return {"ok": False, "busy": True, "user_control": True}
            self.owner = args["lease_id"]
            return {"ok": True, "user_generation": 1}
        if action == "input_release":
            owned = self.owner == args["lease_id"]
            self.owner = None if owned else self.owner
            return {"ok": True, "owned": owned}
        if action == "input_status":
            return {
                "ok": True,
                "user_control": self.owner is not None or self.busy,
                "input_owner": self.owner,
            }
        raise AssertionError(f"unexpected desktop action {action}")


def input_service(
    workspace_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> tuple[RunnerService, Mock]:
    """The process-wide runner service with a :class:`FakeInput` desktop.

    Real service policy; only the runner and harness transport are replaced.
    The gateway mock carries the ledger (``ledger``) and the realtime emit
    (``emit``).
    """
    ledger = FakeInput()
    gateway = Mock(
        busy_workspace_ids=Mock(return_value=set()),
        has_busy_computeruse_session=Mock(return_value=False),
        desktop_action=AsyncMock(side_effect=ledger.handle),
    )
    gateway.ledger = ledger
    service = RunnerService(harness_gateway=gateway)
    service.runner_transport.call_runner = AsyncMock(
        return_value={"ok": True, "text": "clipboard"}
    )
    monkeypatch.setitem(
        service.session_store.state.desktops, str(workspace_id), {"computer_use": False}
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    emit = AsyncMock()
    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)
    gateway.emit = emit
    return service, gateway
