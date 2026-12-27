"""Updates of the runners: begun once, followed over restarts, always over."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.organizations.models import MembershipRole
from apps.runners.domain.runner_presence import RunnerRegistration
from apps.runners.domain.runner_update import (
    NOT_RETURNED,
    REQUEST_LIFETIME,
    RETURN_TIMEOUT,
    ReportedUpdate,
)
from apps.runners.exceptions import (
    RunnerCallTimeoutError,
    RunnerNotFoundError,
    RunnerOfflineError,
)
from apps.runners.models.runners import Runner
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains import runner_updates
from common.exceptions import ConflictError
from common.realtime import user_room
from tests.apps.harness.support.helpers import poll_until
from tests.apps.runners.factories import create_member
from tests.apps.runners.support.terminals import (
    connect_runner,
    disconnect_runner,
    set_runner,
)

pytestmark = pytest.mark.django_db(transaction=True)

CAPABILITIES = ("streams.resume", "requests.replay", "runner.update")


class Host:
    """A runner that answers the call for its update."""

    def __init__(self, service: RunnerService) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer: dict[str, Any] | Exception = {"ok": True}
        self.answers = asyncio.Event()
        self.answers.set()
        transport: Any = service.runner_transport
        transport.call_runner = self._call

    async def _call(
        self, _runner: Runner, event: str, data: dict[str, Any], *, ack_timeout: float
    ) -> dict[str, Any]:
        assert (str(event), ack_timeout) == ("runner:update", 15.0)
        self.calls.append(data)
        await self.answers.wait()
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture(autouse=True)
def _version(settings) -> None:
    settings.OPENCURIA_VERSION = "1.44"


@pytest.fixture
async def host(service, runner) -> Host:
    await connect_runner(runner, *CAPABILITIES)
    await set_runner(runner, version="1.43")
    return Host(service)


@pytest.fixture
def admin(organization):
    create_member(organization)
    return create_member(organization, role=MembershipRole.ADMIN)


def events(sio_mock) -> list[tuple[str, Any, Any]]:
    """Return what the clients were told."""
    return [
        (str(call.args[0]), call.args[1], call.kwargs["to"])
        for call in sio_mock.emit.await_args_list
    ]


@pytest.fixture(autouse=True)
def _clients(sio_mock, monkeypatch) -> None:
    monkeypatch.setattr("common.realtime.get_sio_server", lambda: sio_mock)


async def shown(service: RunnerService, runner: Runner) -> Any:
    """Return the update of the runner as it is stored now."""
    await runner.arefresh_from_db()
    return service.runner_updates.status(runner)


async def test_an_update_goes_from_the_button_to_the_new_version(
    service, sio_mock, runner, host, admin
) -> None:
    started = await service.runner_updates.start(runner.id)
    assert service.runner_updates.status(started).state == "preparing"
    (call,) = host.calls
    assert call["version"] == "1.44"
    assert uuid.UUID(call["request_id"])

    record = sync_to_async(service.runner_updates.record)
    for state in ("waiting", "switching"):
        await record(runner.id, ReportedUpdate(state, "1.44"))
        assert (await shown(service, runner)).state == state
    # Every restart of the runner, and of the API, tells it anew.
    await sync_to_async(service.runner_lifecycle.register_runner)(
        runner.id,
        "runner-sid",
        RunnerRegistration(
            process_epoch="process-2",
            version="1.44",
            capabilities=CAPABILITIES,
            update=ReportedUpdate("done", "1.44"),
        ),
        desktop_epoch="d",
    )
    after = await shown(service, runner)
    assert (after.state, after.available, after.can_update) == ("done", None, False)
    told = events(sio_mock)
    assert set(map(repr, told)) == {
        repr(
            (
                "runner:update_changed",
                {"runner_id": str(runner.id)},
                [user_room(str(admin.pk))],
            )
        )
    }
    with pytest.raises(ConflictError) as refused:
        await service.runner_updates.start(runner.id)
    assert refused.value.code == "runner_up_to_date"


async def test_an_update_begins_once_however_often_it_is_asked_for(
    service, runner, host
) -> None:
    host.answers.clear()
    first = asyncio.create_task(service.runner_updates.start(runner.id))
    await poll_until(lambda: host.calls)
    second = await service.runner_updates.start(runner.id)
    assert service.runner_updates.status(second).state == "preparing"
    host.answers.set()
    await first
    await service.runner_updates.start(runner.id)
    for state in ("waiting", "preparing", "switching"):
        # Also one that somebody began on the host itself.
        await set_runner(runner, update_state=state, update_requested_at=None)
        await service.runner_updates.start(runner.id)
    assert len(host.calls) == 1


async def test_two_requests_at_once_reach_the_runner_once(
    service, runner, host
) -> None:
    await asyncio.gather(*(service.runner_updates.start(runner.id) for _ in range(4)))
    assert len(host.calls) == 1


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"ok": False, "error": "The disk is full"}, "The disk is full"),
        ({"ok": False}, "The runner did not answer"),
        ({}, "The runner did not answer"),
        (RunnerCallTimeoutError("runner:update"), "The runner did not answer"),
        (RunnerOfflineError("runner"), "is offline"),
    ],
)
async def test_a_runner_that_does_not_begin_leaves_everything_as_it_was(
    service, runner, host, answer, message
) -> None:
    await set_runner(runner, update_state="failed", update_reason="Before")
    host.answer = answer
    with pytest.raises(ConflictError, match=message):
        await service.runner_updates.start(runner.id)
    after = await shown(service, runner)
    assert (after.state, after.reason, after.can_update) == ("failed", "Before", True)


async def test_an_answer_that_comes_too_late_changes_nothing(
    service, runner, host
) -> None:
    """The runner began and said so; only its answer to the call is missing."""
    host.answers.clear()
    host.answer = RunnerCallTimeoutError("runner:update")
    asked = asyncio.create_task(service.runner_updates.start(runner.id))
    await poll_until(lambda: host.calls)
    await sync_to_async(service.runner_updates.record)(
        runner.id, ReportedUpdate("preparing", "1.44")
    )
    host.answers.set()
    with pytest.raises(ConflictError):
        await asked
    assert (await shown(service, runner)).state == "preparing"


async def test_a_request_of_an_api_process_that_died_expires(
    service, runner, host
) -> None:
    host.answers.clear()
    dying = asyncio.create_task(service.runner_updates.start(runner.id))
    await poll_until(lambda: host.calls)
    dying.cancel()
    await asyncio.wait([dying])
    assert (await shown(service, runner)).state == "preparing"
    await set_runner(runner, update_requested_at=timezone.now() - REQUEST_LIFETIME)
    after = await shown(service, runner)
    assert (after.state, after.can_update) == ("", True)
    host.answers.set()
    await service.runner_updates.start(runner.id)
    assert len(host.calls) == 2


async def test_runners_that_cannot_update_themselves_say_so(
    service, runner, host
) -> None:
    await connect_runner(runner, *CAPABILITIES[:-1])
    with pytest.raises(ConflictError) as refused:
        await service.runner_updates.start(runner.id)
    assert refused.value.code == "runner_update_unsupported"
    # LEGACY(runner-without-capabilities): it does not know the call.
    await connect_runner(runner)
    await set_runner(runner, version="")
    with pytest.raises(ConflictError) as refused:
        await service.runner_updates.start(runner.id)
    assert refused.value.code == "runner_update_unsupported"
    await disconnect_runner(runner)
    with pytest.raises(RunnerOfflineError):
        await service.runner_updates.start(runner.id)
    with pytest.raises(RunnerNotFoundError):
        await service.runner_updates.start(uuid.uuid4())
    assert not host.calls


async def test_a_runner_follows_the_backend_only_if_it_shall(
    service, runner, host
) -> None:
    await runner.arefresh_from_db()
    await service.runner_updates.follow_up(runner)
    assert not host.calls
    await sync_to_async(service.runner_updates.set_automatic)(runner.id, enabled=True)
    await runner.arefresh_from_db()
    await service.runner_updates.follow_up(runner)
    assert [call["version"] for call in host.calls] == ["1.44"]
    await sync_to_async(service.runner_updates.record)(
        runner.id, ReportedUpdate("failed", "1.44", "Broken")
    )
    await runner.arefresh_from_db()
    await service.runner_updates.follow_up(runner)
    assert len(host.calls) == 1


async def test_a_busy_host_is_asked_again_later(
    service, runner, host, monkeypatch
) -> None:
    """An installer runs there now; nobody has to press the button for that."""
    host.answer = {"ok": False, "error": "An update is already running"}
    await set_runner(runner, auto_update=True)
    await runner.arefresh_from_db()
    for _ in range(3):
        await service.runner_updates.follow_up(runner)
    assert len(host.calls) == 1
    assert (await shown(service, runner)).state == ""
    monkeypatch.setattr(runner_updates, "_RETRY_SECONDS", 0)
    service.runner_updates._retry_at.clear()
    host.answer = {"ok": True}
    await service.runner_updates.follow_up(runner)
    assert (await shown(service, runner)).state == "preparing"


async def test_an_update_whose_runner_does_not_return_fails(
    service, sio_mock, runner, host, admin
) -> None:
    now = timezone.now()
    await set_runner(
        runner,
        update_state="switching",
        update_target="1.44",
        last_heartbeat_at=now - RETURN_TIMEOUT + timedelta(minutes=1),
    )
    await disconnect_runner(runner)
    await sync_to_async(service.runner_updates.fail_unreturned)()
    assert (await shown(service, runner)).state == "switching"
    assert not events(sio_mock)

    await set_runner(runner, last_heartbeat_at=now - RETURN_TIMEOUT)
    for _ in range(2):
        await sync_to_async(service.runner_updates.fail_unreturned)()
    after = await shown(service, runner)
    assert (after.state, after.target, after.reason) == ("failed", "1.44", NOT_RETURNED)
    assert len(events(sio_mock)) == 1

    # It does come back in the end, and knows better.
    await connect_runner(runner, *CAPABILITIES)
    await sync_to_async(service.runner_updates.record)(
        runner.id, ReportedUpdate("done", "1.44")
    )
    assert (await shown(service, runner)).state == "done"


async def test_what_did_not_change_is_not_told_again(
    service, sio_mock, runner, host, admin
) -> None:
    record = sync_to_async(service.runner_updates.record)
    long = ReportedUpdate("failed", "1.44", "x" * 900)
    await record(runner.id, long)
    await record(runner.id, long)
    await sync_to_async(service.runner_updates.set_automatic)(runner.id, enabled=False)
    assert len(events(sio_mock)) == 1
    await runner.arefresh_from_db()
    assert runner.update_reason == "x" * 500
    await record(uuid.uuid4(), long)
    assert len(events(sio_mock)) == 1
