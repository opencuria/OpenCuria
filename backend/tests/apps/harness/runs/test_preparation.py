"""Tests for provider, skill, ancestry and engine validation before run admission."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import fields
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from structlog.testing import capture_logs

from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.contracts.runs import ProviderCheck, StartRunOptions
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.run_recovery import RunRecoveryRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.preparation import (
    PreparedRun,
    RunPreparation,
    RunPreparationPorts,
)
from apps.plugins.services.skill_documents import SkillPackage
from common.exceptions import AuthenticationError, ConflictError
from tests.apps.harness.support.helpers import acreate_session

OWNER = 42
_NO_ATTEMPT = Mock(repository=SimpleNamespace(get_open_for_session=lambda _: None))


def _package(skill_id: str) -> SkillPackage:
    return SkillPackage(markdown=f"---\nname: {skill_id}\n---\nbody of {skill_id}")


class Ports:
    """Port doubles with a working default for every collaborator."""

    def __init__(self, **overrides: Any) -> None:
        self.values: dict[str, Any] = {
            field.name: Mock() for field in fields(RunPreparationPorts)
        }
        self.values.update(
            accessor_factory=None,
            capture_provider_account_ids=Mock(return_value={"openrouter": "acc-1"}),
            provider_turn_context=Mock(return_value={}),
            user_abort_requested=Mock(return_value=False),
            sessions=HarnessSessionRepository,
            validate_provider_for_run=Mock(return_value="openrouter/model-a"),
            run_service_for_engine=lambda: _NO_ATTEMPT,
        )
        self.values["skills"].normalize_ids.side_effect = list
        self.values["skills"].resolve_bodies.side_effect = lambda ids, **_: [
            _package(skill_id) for skill_id in ids
        ]
        self.values.update(overrides)

    def __getattr__(self, name: str) -> Any:
        return self.values[name]

    def preparation(self) -> RunPreparation:
        return RunPreparation(RunPreparationPorts(**self.values))

    async def prepare(
        self, session: HarnessSession, prompt: str = "hi", **options: Any
    ) -> PreparedRun:
        """Prepare with a given depth limit (the organization default reads the DB)."""
        options.setdefault("max_depth", 5)
        return await self.preparation().prepare(
            session, prompt, StartRunOptions(**options)
        )


def _session(**fields_: Any) -> HarnessSession:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "workspace_id": uuid.uuid4(),
        "organization_id": uuid.uuid4(),
        "harness_id": "native",
        "created_by_id": OWNER,
        "parent_id": None,
        "status": "idle",
        "mode": "build",
        "agent_name": "build",
        "model": "openrouter/model-a",
        "reasoning_effort": "",
    }
    values.update(fields_)
    return HarnessSession(**values)


@pytest.mark.parametrize("recovered", [False, True])
async def test_startup_recovery_uses_same_local_reconciliation_port(recovered):
    attempt = SimpleNamespace(lease_id=None, assistant_message_id=uuid.uuid4())
    run_service = Mock(
        repository=SimpleNamespace(get_open_for_session=lambda _: attempt),
        prepare_session=AsyncMock(return_value=True),
    )
    if not recovered:
        run_service.prepare_session.side_effect = ConflictError("cleanup pending")
    reconcile = Mock()
    ports = Ports(
        reconcile_recovered_run=reconcile,
        run_service_for_engine=lambda: run_service,
        sessions=SimpleNamespace(get_depth=lambda _: 0),
        validate_provider_for_run=Mock(return_value="openai/gpt"),
    )
    preparation = ports.preparation()
    session = _session(harness_id="codex", model="openai/gpt")
    if recovered:
        prepared = await preparation.prepare(
            session,
            "prompt",
            StartRunOptions(user_id=42, account_ids={}, max_depth=3),
        )
        assert prepared.session is session
        reconcile.assert_called_once_with(session.id, attempt.assistant_message_id)
    else:
        with pytest.raises(ConflictError, match="cleanup pending"):
            await preparation.prepare(
                session,
                "prompt",
                StartRunOptions(user_id=42, account_ids={}, max_depth=3),
            )
        reconcile.assert_not_called()


@pytest.mark.parametrize("prompt", ["", "   \n"])
async def test_an_empty_prompt_is_refused_before_anything_runs(prompt) -> None:
    ports = Ports()

    with pytest.raises(ValueError, match="prompt must not be empty"):
        await ports.prepare(_session(), prompt, user_id=OWNER)

    ports.remember_run.assert_not_called()


@pytest.mark.django_db(transaction=True)
async def test_a_native_run_captures_accounts_skills_depth_and_model(
    harness_workspace,
) -> None:
    session = await acreate_session(harness_workspace, model="openrouter/model-a")
    ports = Ports()

    prepared = await ports.preparation().prepare(
        session,
        "hello",
        StartRunOptions(user_id=OWNER, workspace_id="ws-1", skill_ids=["s1"]),
    )

    assert prepared.session.id == session.id
    assert (prepared.prompt, prepared.key, prepared.engine_id) == (
        "hello",
        str(session.id),
        "native",
    )
    assert prepared.org_id == session.organization_id
    assert (prepared.workspace_id, prepared.run_user_id, prepared.scheduled) == (
        "ws-1",
        OWNER,
        False,
    )
    assert prepared.account_ids == {"openrouter": "acc-1"}
    ports.capture_provider_account_ids.assert_called_once_with(
        session.organization_id, OWNER
    )
    assert (prepared.depth, prepared.max_depth) == (0, DEFAULT_MAX_DEPTH)
    assert prepared.skills == MessageSkills(("s1",), (_package("s1"),))
    assert (prepared.resolved_model, prepared.resolved_provider) == (
        "openrouter/model-a",
        "openrouter",
    )
    assert prepared.inherited_context == {}
    ports.remember_run.assert_called_once_with(session)
    ports.workspace_admission.ensure_interactions_available.assert_called_once_with(
        session.workspace_id
    )
    ports.validate_provider_for_run.assert_called_once_with(
        session.organization_id,
        prepared.session,
        ProviderCheck(user_id=OWNER, account_ids={"openrouter": "acc-1"}),
    )


@pytest.mark.django_db(transaction=True)
async def test_a_stale_busy_session_is_reset_to_idle(harness_workspace) -> None:
    session = await acreate_session(harness_workspace, model="openrouter/model-a")
    await HarnessSession.objects.filter(id=session.id).aupdate(status="busy")
    await session.arefresh_from_db()

    with capture_logs() as logs:
        prepared = await Ports(
            release_stale_busy=RunRecoveryRepository.release_stale_busy
        ).prepare(session, "hi", user_id=OWNER)

    assert prepared.session.status == "idle"
    assert (await HarnessSession.objects.aget(id=session.id)).status == "idle"
    assert [(log["event"], log["status"]) for log in logs] == [
        ("harness_stale_busy_reset", "busy")
    ]


async def test_a_pending_parent_stop_refuses_the_run() -> None:
    ports = Ports(user_abort_requested=Mock(return_value=True))
    session = _session()

    with pytest.raises(asyncio.CancelledError):
        await ports.prepare(session, "hi", user_id=OWNER)

    ports.forget_run.assert_called_once_with(str(session.id))
    ports.workspace_admission.ensure_interactions_available.assert_not_called()


@pytest.mark.parametrize("engine", ["claude", "codex"])
@pytest.mark.parametrize("user_id", [None, OWNER + 1])
async def test_external_engines_run_only_for_the_session_owner(engine, user_id) -> None:
    ports = Ports()

    with pytest.raises(AuthenticationError, match="Only the session owner"):
        await ports.prepare(_session(harness_id=engine), "hi", user_id=user_id)

    ports.remember_run.assert_not_called()


def _inheriting(owner: object) -> Ports:
    """Ports of a subagent whose root turn captured *owner*'s accounts."""
    context = {
        "provider_turn_id": str(uuid.uuid4()),
        "initiated_by_id": owner,
        "account_ids": {"openrouter": "root-acc"},
    }
    return Ports(
        provider_turn_context=Mock(return_value=context),
        sessions=SimpleNamespace(get_depth=lambda _: 1),
    )


async def test_subagents_use_their_root_owners_snapshot() -> None:
    ports = _inheriting(OWNER)

    prepared = await ports.prepare(_session(), "hi", user_id=None)

    assert prepared.run_user_id == OWNER
    assert prepared.account_ids == {"openrouter": "root-acc"}
    assert prepared.inherited_context["initiated_by_id"] == OWNER
    ports.capture_provider_account_ids.assert_not_called()
    assert prepared.account_ids is not prepared.inherited_context["account_ids"]


async def test_a_subagent_cannot_switch_to_another_users_accounts() -> None:
    with pytest.raises(AuthenticationError, match="inherit their owner's snapshot"):
        await _inheriting(OWNER).prepare(_session(), user_id=OWNER + 1)


async def test_a_snapshot_without_a_user_owner_runs_without_a_user() -> None:
    ports = _inheriting(None)

    prepared = await ports.prepare(_session(), "hi", user_id=OWNER)

    assert prepared.run_user_id is None


async def test_given_accounts_win_and_a_run_without_user_captures_none() -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: 0))

    given = await ports.prepare(
        _session(), "hi", user_id=OWNER, account_ids={"openai": "mine"}
    )
    anonymous = await ports.prepare(_session(), "hi", user_id=None)

    assert given.account_ids == {"openai": "mine"}
    assert anonymous.account_ids == {}
    ports.capture_provider_account_ids.assert_not_called()

    ports.capture_provider_account_ids.return_value = None
    nothing = await ports.prepare(_session(), "hi", user_id=OWNER)
    assert nothing.account_ids == {}


async def test_claude_needs_a_selected_claude_agent_account() -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: 0))
    session = _session(harness_id="claude")

    for accounts in ({"openrouter": "acc"}, {"claude-agent": ""}):
        with pytest.raises(AuthenticationError, match="No Claude Agent account"):
            await ports.prepare(session, "hi", user_id=OWNER, account_ids=accounts)

    prepared = await ports.prepare(
        session, "hi", user_id=OWNER, account_ids={"claude-agent": "claude-1"}
    )
    assert prepared.engine_id == "claude"
    ports.resolve_engine_auth.assert_called_once_with(
        session.organization_id, OWNER, "claude-1"
    )


@pytest.mark.parametrize("engine", ["native", "claude", "codex"])
async def test_every_engine_gets_the_skills_of_the_message(engine) -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: 0))
    session = _session(harness_id=engine)
    accounts = {"claude-agent": "c"}

    chosen = await ports.prepare(
        session, "hi", user_id=OWNER, account_ids=accounts, skill_ids=["s1", "s2"]
    )
    following = await ports.prepare(session, "hi", user_id=OWNER, account_ids=accounts)

    assert chosen.skills.ids == ("s1", "s2")
    assert "body of s1" in chosen.skills.context
    assert "body of s2" in chosen.skills.context
    # The next message starts without them: the chat remembers no selection.
    assert following.skills == NO_MESSAGE_SKILLS
    ports.skills.resolve_bodies.assert_called_once_with(
        ["s1", "s2"], user_id=OWNER, organization_id=session.organization_id
    )


async def test_an_unusable_skill_refuses_the_run() -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: 0))
    ports.skills.resolve_bodies.side_effect = ValueError("Skill not found: gone")

    with pytest.raises(ValueError, match="Skill not found: gone"):
        await ports.prepare(_session(), "hi", user_id=OWNER, skill_ids=["gone"])


async def test_selected_skills_need_a_user() -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: 0))

    with pytest.raises(AuthenticationError, match="A user is required"):
        await ports.prepare(_session(), "hi", skill_ids=["s1"])


@pytest.mark.parametrize(("depth", "refused"), [(3, False), (4, True)])
async def test_the_depth_must_stay_within_the_limit(depth, refused) -> None:
    ports = Ports(sessions=SimpleNamespace(get_depth=lambda _: depth))

    if refused:
        with pytest.raises(ValueError, match="depth 4 exceeds max_depth 3"):
            await ports.prepare(_session(), "hi", user_id=OWNER, max_depth=3)
    else:
        prepared = await ports.prepare(_session(), "hi", user_id=OWNER, max_depth=3)
        assert (prepared.depth, prepared.max_depth) == (3, 3)


async def test_edit_options_keep_the_sessions_choice_before_provider_defaults() -> None:
    def fill_defaults(_org, session, _check):
        session.model = "openrouter/default"
        session.reasoning_effort = "medium"
        return "openrouter/default"

    ports = Ports(
        sessions=SimpleNamespace(get_depth=lambda _: 0),
        validate_provider_for_run=Mock(side_effect=fill_defaults),
    )

    prepared = await ports.prepare(
        _session(model="", reasoning_effort=""), "hi", user_id=OWNER
    )

    assert (prepared.edit_model, prepared.edit_effort) == ("", "")
    assert prepared.resolved_model == "openrouter/default"


async def test_an_external_attempt_with_a_lease_recovers_through_the_runner() -> None:
    attempt = SimpleNamespace(lease_id=uuid.uuid4(), assistant_message_id=uuid.uuid4())
    run_service = Mock(
        repository=SimpleNamespace(get_open_for_session=lambda _: attempt),
        prepare_session=AsyncMock(return_value=True),
    )
    accessor = object()
    accessor_factory = AsyncMock(return_value=accessor)
    ports = Ports(
        accessor_factory=accessor_factory,
        run_service_for_engine=lambda: run_service,
        sessions=SimpleNamespace(get_depth=lambda _: 0),
    )
    session = _session(harness_id="codex")

    await ports.prepare(session, "hi", user_id=OWNER)

    accessor_factory.assert_awaited_once_with(str(session.workspace_id))
    run_service.prepare_session.assert_awaited_once_with(session.id, accessor)


async def test_no_open_external_attempt_needs_no_recovery() -> None:
    run_service = Mock(
        repository=SimpleNamespace(get_open_for_session=lambda _: None),
        prepare_session=AsyncMock(),
    )
    ports = Ports(
        run_service_for_engine=lambda: run_service,
        sessions=SimpleNamespace(get_depth=lambda _: 0),
    )

    await ports.prepare(_session(harness_id="codex"), "hi", user_id=OWNER)

    run_service.prepare_session.assert_not_awaited()
    ports.reconcile_recovered_run.assert_not_called()


async def test_an_external_attempt_without_a_lease_recovers_without_the_runner() -> (
    None
):
    attempt = SimpleNamespace(lease_id=None, assistant_message_id=uuid.uuid4())
    run_service = Mock(
        repository=SimpleNamespace(get_open_for_session=lambda _: attempt),
        prepare_session=AsyncMock(return_value=True),
    )
    accessor_factory = AsyncMock()
    ports = Ports(
        accessor_factory=accessor_factory,
        run_service_for_engine=lambda: run_service,
        sessions=SimpleNamespace(get_depth=lambda _: 0),
    )
    session = _session(harness_id="claude")

    await ports.prepare(session, user_id=OWNER, account_ids={"claude-agent": "c"})

    accessor_factory.assert_not_awaited()
    run_service.prepare_session.assert_awaited_once_with(session.id, None)
    ports.reconcile_recovered_run.assert_called_once_with(
        session.id, attempt.assistant_message_id
    )
