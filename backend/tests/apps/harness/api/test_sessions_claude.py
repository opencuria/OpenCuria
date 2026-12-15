"""REST lifecycle contracts for Claude-backed harness sessions."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async
from django.test import AsyncClient

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.api import common as harness_api
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import (
    DEFAULT_START_RUN_OPTIONS,
    NewSession,
    StartRunOptions,
)
from apps.harness.engines.connections import EngineConnectionService
from apps.harness.engines.runs import HarnessRunService
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.base import Usage
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.services import HarnessService
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.runners.factories import create_workspace
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)


class _FakeClaudeEngine:
    """Exercise the engine callbacks without invoking Claude or a remote API."""

    def __init__(
        self, *, kwargs: dict[str, Any], registry: _FakeEngineRegistry
    ) -> None:
        self.kwargs = kwargs
        self.registry = registry

    async def run(self, prompt, agent, model, mode, opts):
        self.registry.prompts.append(prompt)
        lease = {"lease_id": str(uuid.uuid4()), "epoch": "api-test-epoch"}
        external_id = self.kwargs["external_session_id"] or str(uuid.uuid4())
        answer = f"fake Claude answer: {prompt}"
        try:
            await self.kwargs["on_owner"](lease, "reserved")
            await self.kwargs["on_binding"](
                external_id,
                {"harness_id": "claude", "model": model, "mode": mode},
            )
            await self.kwargs["emit"](
                {"type": "part_updated", "step": 1, "delta": {"text": answer}}
            )
            from apps.harness.contracts.engine import RunResult

            return RunResult(
                output=answer,
                steps=1,
                usage=Usage(3, 2, 5, 0.01),
                cost=0.01,
                finish_reason="stop",
                metadata={"harness_id": "claude", "external_session_id": external_id},
            )
        finally:
            await self.kwargs["on_owner"](lease, "released")


class _CompletedRunHarnessService(HarnessService):
    """Await injected engine tasks so Django's per-request loop stays alive."""

    async def start_run(
        self,
        session,
        prompt,
        options: StartRunOptions = DEFAULT_START_RUN_OPTIONS,
    ):
        assistant = await super().start_run(session, prompt, options)
        task = self.run_registry.get_task(str(session.id))
        if task is not None:
            await task
        return assistant


class _FakeEngineRegistry:
    def __init__(self) -> None:
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.prompts: list[str] = []

    def create(self, harness_id: str, **kwargs: Any) -> _FakeClaudeEngine:
        self.created.append((harness_id, kwargs))
        return _FakeClaudeEngine(kwargs=kwargs, registry=self)


async def _drop_emit(_event: str, _data: dict[str, Any]) -> None:
    return None


async def _fake_accessor(workspace_id: str) -> FakeAccessor:
    return FakeAccessor(workspace_id)


class _ClaudeApiClient(AsyncClient):
    """Async test client carrying the API-key headers of its owner."""

    def __init__(self, claude_headers: dict[str, str]) -> None:
        super().__init__()
        self.claude_headers = claude_headers


def _api_key(
    user, organization_id: uuid.UUID, permissions=None
) -> tuple[_ClaudeApiClient, str]:
    token = generate_api_token()
    APIKey.objects.create(
        user=user,
        name=f"claude-contract-{uuid.uuid4().hex[:8]}",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=permissions
        or [
            APIKeyPermission.HARNESS_RUN.value,
            APIKeyPermission.HARNESS_READ.value,
            APIKeyPermission.HARNESS_PERMISSIONS.value,
        ],
    )
    client = _ClaudeApiClient(
        {"X-API-Key": token, "X-Organization-Id": str(organization_id)}
    )
    return client, token


@pytest.fixture
def claude_api_setup(db, monkeypatch):
    """Install real personal credentials and an injected, deterministic engine."""

    from apps.organizations.models import Membership, MembershipRole, Organization
    from apps.runners.enums import RunnerStatus
    from apps.runners.models.runners import Runner
    from common.workspace_lifecycle import WorkspaceStatus

    org = Organization.objects.create(
        name=f"Claude Harness API {uuid.uuid4().hex[:8]}",
        slug=f"claude-harness-api-{uuid.uuid4().hex[:10]}",
    )
    owner = create_user(
        f"claude-harness-api-{uuid.uuid4().hex[:8]}@example.com", "secret"
    )
    stranger = create_user(
        f"claude-harness-api-other-{uuid.uuid4().hex[:8]}@example.com", "secret"
    )
    Membership.objects.create(user=owner, organization=org, role=MembershipRole.MEMBER)
    Membership.objects.create(
        user=stranger, organization=org, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        name="claude-harness-api-runner",
        api_token_hash=hash_token(f"claude-harness-api-{uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"claude-harness-api-{uuid.uuid4().hex[:8]}",
        organization=org,
    )
    owned = create_workspace(
        runner=runner,
        name="Claude API Owned",
        status=WorkspaceStatus.RUNNING,
        created_by=owner,
    )
    data = {"org": org, "owner": owner, "stranger": stranger, "owned": owned}
    connections = EngineConnectionService()
    provider_accounts = ProviderAccountService()
    owner_connection = provider_accounts.save_account(
        organization_id=org.id,
        user=owner,
        provider="claude-agent",
        payload={
            "auth_type": "api_token",
            "token": "rest-personal-claude-secret-do-not-return",
            "label": "REST test Claude",
        },
    )
    registry = _FakeEngineRegistry()
    service = _CompletedRunHarnessService(
        emit=_drop_emit,
        accessor_factory=_fake_accessor,
        engine_registry=registry,
        engine_connections=connections,
        run_service=HarnessRunService(),
    )
    monkeypatch.setattr(harness_api, "resolve_harness_service", lambda: service)
    client, _token = _api_key(owner, org.id)
    return {
        **data,
        "client": client,
        "connection": owner_connection,
        "provider_accounts": provider_accounts,
        "service": service,
        "registry": registry,
    }


async def _wait_for_completed_messages(
    service: HarnessService, session_id: uuid.UUID
) -> list[HarnessMessage]:
    """Wait for background Claude runs to persist their completed assistant rows."""

    async def read_messages():
        return await sync_to_async(HarnessMessageRepository.list_for_session)(
            session_id
        )

    for _ in range(1000):
        messages = await read_messages()
        assistants = [message for message in messages if message.role == "assistant"]
        if (
            assistants
            and len(assistants) == len([m for m in messages if m.role == "user"])
            and all(message.completed_at is not None for message in assistants)
        ):
            task = service.run_registry.get_task(str(session_id))
            if task is not None and not task.done():
                await task
            return await read_messages()
        task = service.run_registry.get_task(str(session_id))
        if task is not None and task.done():
            await task
        await asyncio.sleep(0.01)
    pytest.fail("Injected Claude run did not finish within 10 seconds")


async def test_rest_create_followup_and_read_projections_keep_claude_engine(
    claude_api_setup,
):
    data = claude_api_setup
    client = data["client"]
    service = data["service"]
    secret = "rest-personal-claude-secret-do-not-return"
    create = await client.post(
        f"/api/v1/workspaces/{data['owned'].id}/harness/sessions/",
        data=json.dumps(
            {
                "prompt": "first API turn",
                "harness_id": "claude",
                "connection_id": str(data["connection"].id),
            }
        ),
        content_type="application/json",
        headers=client.claude_headers,
    )
    assert create.status_code == 201, create.content[:500]
    created = create.json()
    session_id = uuid.UUID(created["id"])
    assert created["harness_id"] == "claude"
    assert "connection_id" not in created
    assert secret not in create.content.decode()

    await _wait_for_completed_messages(service, session_id)
    session = await sync_to_async(HarnessSession.objects.get)(id=session_id)
    assert session.harness_id == "claude"
    assert session.created_by_id == data["owner"].id

    listed = await client.get(
        f"/api/v1/workspaces/{data['owned'].id}/harness/sessions/",
        headers=client.claude_headers,
    )
    assert listed.status_code == 200, listed.content[:500]
    assert (
        next(row for row in listed.json() if row["id"] == str(session_id))["harness_id"]
        == "claude"
    )

    conversations = await client.get(
        "/api/v1/harness/conversations/", headers=client.claude_headers
    )
    assert conversations.status_code == 200, conversations.content[:500]
    conversation = next(
        row for row in conversations.json() if row["session_id"] == str(session_id)
    )
    assert conversation["harness_id"] == "claude"

    timeline = await client.get(
        f"/api/v1/harness/sessions/{session_id}/timeline",
        headers=client.claude_headers,
    )
    assert timeline.status_code == 200, timeline.content[:500]
    first_messages = timeline.json()["messages"]
    assert [message["role"] for message in first_messages] == ["user", "assistant"]
    assert all(message["harness_id"] == "claude" for message in first_messages)
    assert all(message["id"] for message in first_messages)
    assert first_messages[1]["completed_at"] is not None

    # No harness selector is sent on follow-up; the persisted session engine wins.
    followup = await client.post(
        f"/api/v1/harness/sessions/{session_id}/message",
        data=json.dumps({"prompt": "second API turn"}),
        content_type="application/json",
        headers=client.claude_headers,
    )
    assert followup.status_code == 202, followup.content[:500]
    assert followup.json()["harness_id"] == "claude"
    messages = await _wait_for_completed_messages(service, session_id)
    await sync_to_async(session.refresh_from_db)()
    assert session.cost == pytest.approx(0.02)
    assert session.tokens == {"prompt": 6, "completion": 4, "total": 10}
    assert data["registry"].created[1][1]["external_session_id"] == (
        session.external_session_id
    )
    assert [message.content for message in messages if message.role == "user"] == [
        "first API turn",
        "second API turn",
    ]
    assert [engine for engine, _kwargs in data["registry"].created] == [
        "claude",
        "claude",
    ]
    assert data["registry"].prompts == ["first API turn", "second API turn"]
    assert all(
        kwargs["auth_env"] == {"ANTHROPIC_API_KEY": secret}
        for _engine, kwargs in data["registry"].created
    )
    # The in-memory fake receives the secret only in its server-side auth env;
    # it must never appear in any public API projection.
    for response in (listed, conversations, timeline, followup):
        assert secret not in response.content.decode()
        assert "connection_id" not in response.content.decode()


@pytest.mark.parametrize("aborted", [False, True])
async def test_claude_admission_failure_finalizes_the_owned_attempt(
    claude_api_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, aborted: bool
) -> None:
    """A failure before engine execution releases the durable attempt and turn."""
    data = claude_api_setup
    service = data["service"]
    session = service.create_session(
        NewSession(
            workspace_id=data["owned"].id,
            organization_id=data["org"].id,
            prompt="fail before execution",
            harness_id="claude",
            user_id=data["owner"].id,
        ),
    )

    def fail_before_execution(**_kwargs: Any) -> None:
        if aborted:
            service.run_registry.request_abort(str(session.id))
            raise asyncio.CancelledError()
        raise RuntimeError("private admission failure")

    monkeypatch.setattr(service, "execute_run", fail_before_execution)
    expected = asyncio.CancelledError if aborted else RuntimeError
    with pytest.raises(expected):
        await service.start_run(
            session, "fail before execution", StartRunOptions(user_id=data["owner"].id)
        )

    attempt = HarnessRunRepository.model.objects.get(session=session)
    session.refresh_from_db()
    assistant = attempt.assistant_message
    assert attempt.status == ("interrupted" if aborted else "error")
    assert attempt.error == "Engine run failed."
    assert attempt.completed_at is not None
    assert attempt.lease_id is None
    assert assistant.finish == ("aborted" if aborted else "error")
    assert assistant.error == ("aborted by user" if aborted else "Run admission failed")
    assert assistant.completed_at is not None
    assert session.status == "idle"
    assert HarnessRunRepository.get_open_for_session(session.id) is None
    assert data["registry"].created == []


@pytest.mark.parametrize(
    ("gate", "route_suffix", "payload", "resolver_name"),
    [
        ("permission", "permissions", {"response": "once"}, "resolve_permission"),
        (
            "question",
            "questions",
            {"answers": [["continue"]], "reject": False},
            "resolve_question",
        ),
    ],
)
async def test_rest_claude_gate_resolution_is_restricted_to_session_owner(
    claude_api_setup, monkeypatch, gate, route_suffix, payload, resolver_name
):
    data = claude_api_setup
    stranger_connection = data["provider_accounts"].save_account(
        organization_id=data["org"].id,
        user=data["stranger"],
        provider="claude-agent",
        payload={
            "auth_type": "api_token",
            "token": "stranger-personal-claude-secret",
            "label": "Stranger Claude",
        },
    )
    stranger_session = await sync_to_async(data["service"].create_session)(
        NewSession(
            workspace_id=data["owned"].id,
            organization_id=data["org"].id,
            prompt=f"owner-only {gate}",
            harness_id="claude",
            connection_id=stranger_connection.id,
            user_id=data["stranger"].id,
        ),
    )
    resolver = AsyncMock()
    monkeypatch.setattr(data["service"].interactions, resolver_name, resolver)
    monkeypatch.setattr(
        harness_api,
        "usable_workspace_id",
        lambda _request, _org_id, _workspace_id: data["owned"].id,
    )
    gate_id = uuid.uuid4()
    response = await data["client"].post(
        f"/api/v1/harness/sessions/{stranger_session.id}/{route_suffix}/{gate_id}",
        data=json.dumps(payload),
        content_type="application/json",
        headers=data["client"].claude_headers,
    )
    assert response.status_code == 403, response.content[:500]
    resolver.assert_not_awaited()


@pytest.mark.parametrize("action", ["delete", "abort"])
async def test_rest_claude_conflicts_preserve_closing_run_and_session(
    claude_api_setup, action: str
):
    """Closing engine attempts surface as HTTP 409 without erasing evidence."""
    data = claude_api_setup
    service = data["service"]
    client = data["client"]
    session = await sync_to_async(service.create_session)(
        NewSession(
            workspace_id=data["owned"].id,
            organization_id=data["org"].id,
            prompt="active session must survive",
            harness_id="claude",
            connection_id=data["connection"].id,
            user_id=data["owner"].id,
        ),
    )
    await sync_to_async(HarnessSession.objects.filter(id=session.id).update)(
        status=HarnessSessionStatus.BUSY
    )
    assistant = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id,
        role="assistant",
        model="sonnet",
    )
    assistant.harness_id = "claude"
    await sync_to_async(assistant.save)(update_fields=["harness_id"])
    run = await sync_to_async(HarnessRunRepository.create_attempt)(
        session_id=session.id,
        assistant_message_id=assistant.id,
        user_id=data["owner"].id,
        harness_id="claude",
    )
    await sync_to_async(HarnessRunRepository.model.objects.filter(id=run.id).update)(
        status=HarnessRunStatus.CLOSING,
        lease_id=uuid.uuid4(),
        lease_epoch="api-closing-epoch",
    )
    # A CLOSING attempt with a runner lease must not be erased unless release
    # has been confirmed. Remove the fake accessor to exercise this fail-closed
    # recovery path rather than letting the fixture silently release the lease.
    service.accessor_factory = None
    persisted_session = await sync_to_async(HarnessSession.objects.get)(id=session.id)
    persisted_run = await sync_to_async(HarnessRunRepository.get_by_id)(run.id)
    assert persisted_session.harness_id == "claude"
    assert persisted_run is not None
    assert persisted_run.status == HarnessRunStatus.CLOSING
    assert persisted_run.lease_id is not None

    url = f"/api/v1/harness/sessions/{session.id}"
    if action == "delete":
        response = await client.delete(url, headers=client.claude_headers)
    else:
        response = await client.post(f"{url}/abort", headers=client.claude_headers)

    assert response.status_code == 409, response.content[:500]
    assert response.json()["code"] == "conflict"
    saved_session = await sync_to_async(HarnessSession.objects.get)(id=session.id)
    saved_run = await sync_to_async(HarnessRunRepository.get_by_id)(run.id)
    assert saved_session.status == HarnessSessionStatus.BUSY
    assert saved_run is not None
    assert saved_run.status == HarnessRunStatus.CLOSING


async def test_rest_claude_create_rejects_invalid_engine_without_session(
    claude_api_setup,
):
    data = claude_api_setup
    count_before = await sync_to_async(HarnessSession.objects.count)()
    response = await data["client"].post(
        f"/api/v1/workspaces/{data['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "unknown engine", "harness_id": "not-an-engine"}),
        content_type="application/json",
        headers=data["client"].claude_headers,
    )
    assert response.status_code == 400, response.content[:500]
    assert await sync_to_async(HarnessSession.objects.count)() == count_before
    assert "rest-personal-claude-secret-do-not-return" not in response.content.decode()
