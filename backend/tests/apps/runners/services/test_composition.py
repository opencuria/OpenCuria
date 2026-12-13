"""The runner composition root: one service graph per process, shared state inside."""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

from apps.runners.services import composition
from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.infra import harness_gateway
from apps.runners.services.ports import RunnerRepositories
from apps.runners.services.session_state import InteractiveSessionState


def _gateway(answer: dict[str, object]) -> Mock:
    gateway = Mock()
    gateway.desktop_action = AsyncMock(return_value=answer)
    return gateway


def test_domain_services_share_one_interactive_state_per_root():
    first, second = RunnerService(), RunnerService()
    state = first.ownership.state
    assert isinstance(state, InteractiveSessionState)
    assert first.session_store.state is state
    first.session_store.state.desktop_runners["w"] = "r"
    assert second.ownership.state.desktop_runners == {}


def test_injected_repositories_are_used_by_every_domain():
    class Repositories(RunnerRepositories):
        pass

    repositories = Repositories()
    service = RunnerService(repositories=repositories)
    assert service.workspaces is repositories.workspaces
    assert service.runners is repositories.runners
    assert service.frontend_bus.workspaces is repositories.workspaces


async def test_desktop_actions_go_to_the_injected_harness_gateway():
    gateway = _gateway({"ok": True})
    service = RunnerService(harness_gateway=gateway)
    answer = await service._desktop_action("w", "screenshot", {"scale": 1})
    assert answer == {"ok": True}
    gateway.desktop_action.assert_awaited_once_with(
        service, "w", "screenshot", {"scale": 1}
    )


async def test_without_injection_the_registered_gateway_answers(monkeypatch):
    registered = _gateway({"registered": True})
    monkeypatch.setattr(harness_gateway, "get_harness_gateway", lambda: registered)
    monkeypatch.setattr(composition, "get_harness_gateway", lambda: registered)
    service = RunnerService()
    assert await service._desktop_action("w", "click", {}) == {"registered": True}


def test_unknown_results_are_not_acknowledged():
    assert not RunnerService().apply_operation_result("r", "workspace:unknown", {})


def test_the_process_root_is_created_once_with_the_socket_server(monkeypatch):
    server = AsyncMock()
    monkeypatch.setattr(composition, "_root", composition._ProcessRoot())
    monkeypatch.setattr(composition, "get_sio_server", lambda: server)
    root = get_runner_service()
    assert get_runner_service() is root
    assert root.runner_transport.sio is server


def test_git_and_process_replies_find_the_waiters_of_one_registry():
    service = RunnerService()
    assert service.process_rpc.rpc_registry is service.rpc_registry
    assert service.git_operations.rpc_registry is service.rpc_registry
    assert RunnerService().rpc_registry is not service.rpc_registry
