"""The control interface contract: start, stop, and the service it drives."""

from __future__ import annotations

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.base import Interface
from src.interfaces.websocket.interface import WebSocketInterface
from src.service import WorkspaceService
from tests.support.interface import make_interface
from tests.support.runtime import FakeRuntime


class _Recorder(Interface):
    def __init__(self, service: WorkspaceService) -> None:
        super().__init__(service)
        self.calls: list[str] = []

    @override
    async def start(self) -> None:
        self.calls.append("start")

    @override
    async def stop(self) -> None:
        self.calls.append("stop")

    def service(self) -> WorkspaceService:
        return self._service


class _StartOnly(Interface):
    @override
    async def start(self) -> None:
        """Starts, but cannot be stopped."""


@pytest.fixture
def service(tmp_path) -> WorkspaceService:
    return WorkspaceService(FakeRuntime(), RunnerSettings(state_dir=str(tmp_path)))


async def test_an_interface_drives_the_service_it_was_given(service):
    interface = _Recorder(service)
    await interface.start()
    await interface.stop()

    assert interface.service() is service
    assert interface.calls == ["start", "stop"]


@pytest.mark.parametrize(
    ("incomplete", "missing"), [(Interface, "start"), (_StartOnly, "stop")]
)
def test_an_interface_must_implement_start_and_stop(service, incomplete, missing):
    kind: type[Interface] = incomplete

    with pytest.raises(TypeError, match=f"abstract method.*{missing}"):
        kind(service)


def test_the_runner_serves_the_websocket_interface(service, tmp_path):
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))

    assert isinstance(interface, WebSocketInterface)
    assert isinstance(interface, Interface)
