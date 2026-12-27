"""Fixtures for the harness REST API tests."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.accounts.models import APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.services import HarnessService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.harness.api.phone_fixtures import (
    Phone,
    key_headers,
    live_worker,
    remote_service,
)
from tests.apps.harness.execution.commands_fixtures import HeldProvider
from tests.apps.harness.support.fakes import FakeProvider, drop_emit, text_step
from tests.apps.runners.factories import create_workspace


@pytest.fixture
def api_setup(db) -> dict[str, Any]:
    """An org whose two members each own one running workspace on one runner."""
    org = Organization.objects.create(
        name=f"Harness API {uuid.uuid4().hex[:6]}",
        slug=f"harness-api-{uuid.uuid4().hex[:10]}",
    )
    users = {}
    for role in ("owner", "stranger"):
        users[role] = create_user(
            f"{role}-{uuid.uuid4().hex[:8]}@example.com", "secret"
        )
        Membership.objects.create(
            user=users[role], organization=org, role=MembershipRole.MEMBER
        )
    runner = Runner.objects.create(
        name="harness-api-runner",
        api_token_hash=hash_token(f"harness-api-{uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"harness-api-{uuid.uuid4().hex[:8]}",
        organization=org,
    )
    owned, foreign = (
        create_workspace(
            runner=runner,
            name=name,
            status=WorkspaceStatus.RUNNING,
            created_by=users[role],
        )
        for name, role in (("Owned", "owner"), ("Foreign", "stranger"))
    )
    return {
        "org": org,
        "runner": runner,
        "owned": owned,
        "foreign": foreign,
        **users,
    }


@pytest.fixture
def fake_harness_service(monkeypatch):
    """Route API calls through an allow-all service with a fake provider."""
    fake = FakeProvider(final=text_step("api-answer"))
    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=drop_emit,
        provider_factory=lambda _org: fake,
    )
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    return service


class _SettlingEventLoop(asyncio.SelectorEventLoop):
    """A request loop that also settles tasks spawned while it shuts down.

    The sync test client serves every async view on its own ``asyncio.run``
    loop. Its teardown cancels the tasks alive at that moment (an agent run
    the request started), and their done callbacks spawn supervised
    follow-ups (provider-hold releases, unstarted-run finalizers) that
    ``asyncio.run`` never sees: they would stay pending on the closed loop
    and fail at garbage collection outside their context. Production loops
    outlive their requests, so these follow-ups always settle there.
    """

    @override
    async def shutdown_asyncgens(self) -> None:
        current = asyncio.current_task()
        while late := [task for task in asyncio.all_tasks(self) if task is not current]:
            for task in late:
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        await super().shutdown_asyncgens()


@pytest.fixture(autouse=True)
def request_loops_settle_late_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the test client's async views on loops that settle late tasks."""
    # asyncio.run creates its loop through asyncio.events.new_event_loop.
    monkeypatch.setattr(asyncio.events, "new_event_loop", _SettlingEventLoop)


async def _parked() -> object:
    await asyncio.Event().wait()
    return None


async def _settle(tasks: list[asyncio.Task[object]]) -> None:
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def busy_run() -> Iterator[Callable[[HarnessService, uuid.UUID], None]]:
    """Mark sessions busy with a parked run task on a private event loop.

    The task starts once, so its coroutine is awaited, and is cancelled and
    settled at teardown, so neither the coroutine nor the task leaks.
    """
    loop = asyncio.new_event_loop()
    tasks: list[asyncio.Task[object]] = []

    def start(service: HarnessService, session_id: uuid.UUID) -> None:
        task = loop.create_task(_parked())
        loop.run_until_complete(asyncio.sleep(0))
        tasks.append(task)
        service.run_registry.start_execution(str(session_id), task)

    yield start
    for task in tasks:
        task.cancel()
    loop.run_until_complete(_settle(tasks))
    loop.close()


@pytest.fixture
async def phone(
    api_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Phone]:
    """The owner's client, the API and a live worker whose provider waits."""
    provider = HeldProvider()
    remote = remote_service(provider)
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: remote)
    headers = await sync_to_async(key_headers)(
        api_setup,
        APIKeyPermission.HARNESS_READ,
        APIKeyPermission.HARNESS_RUN,
        APIKeyPermission.HARNESS_PERMISSIONS,
    )
    phone = Phone(headers, api_setup["owned"].id, provider, live_worker(provider))
    await phone.worker.start()
    yield phone
    provider.release.set()
    await phone.worker.stop()
