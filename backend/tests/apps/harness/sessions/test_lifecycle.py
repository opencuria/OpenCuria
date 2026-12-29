"""Tests for creating, editing and deleting harness sessions."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import DatabaseError
from structlog.testing import capture_logs

from apps.harness.agent_settings.service import AgentConfigService
from apps.harness.contracts.runs import NewSession
from apps.harness.models.sessions import HarnessSession
from apps.harness.sessions.lifecycle import SessionLifecycle
from tests.apps.harness.support.helpers import (
    make_service,
)

pytestmark = pytest.mark.django_db


def _defaults(effort: str, *, inherit_model: bool = False) -> dict[str, Any]:
    return {
        "model": "",
        "effort": effort,
        "inherit_model": inherit_model,
        "effort_strategy": "fixed",
    }


def _lifecycle() -> SessionLifecycle:
    """The session lifecycle HarnessService.create_session delegates to."""
    service, _, _ = make_service()
    return service.collaborators.session_lifecycle()


def _create(harness_workspace: Any, **fields: Any) -> HarnessSession:
    return _lifecycle().create(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.organization_id,
            prompt="hello",
            **fields,
        ),
    )


def test_native_sessions_take_the_agents_fixed_effort(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without an explicit effort the agent's configured one is used."""
    monkeypatch.setattr(
        AgentConfigService, "defaults_for", lambda self, org, agent: _defaults("high")
    )

    assert _create(harness_workspace).reasoning_effort == "high"


def test_an_explicit_effort_wins_over_the_agent_default(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request's effort is kept; the agent default is not consulted."""

    def unexpected(self: object, org: object, agent: object) -> dict[str, Any]:
        raise AssertionError("defaults are only read without an explicit effort")

    monkeypatch.setattr(AgentConfigService, "defaults_for", unexpected)

    assert _create(harness_workspace, reasoning_effort="low").reasoning_effort == "low"


def test_inherit_mode_agents_leave_the_effort_empty(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that inherits its model has no fixed effort."""
    monkeypatch.setattr(
        AgentConfigService,
        "defaults_for",
        lambda self, org, agent: _defaults("high", inherit_model=True),
    )

    assert _create(harness_workspace).reasoning_effort == ""


@pytest.mark.parametrize("error", [DatabaseError("locked"), ValueError("bad row")])
def test_unavailable_agent_defaults_fall_back_to_no_effort(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Regression (BE-2): database and value errors still mean no default."""

    def failing(self: object, org: object, agent: object) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(AgentConfigService, "defaults_for", failing)

    with capture_logs() as logs:
        session = _create(harness_workspace)

    assert session.reasoning_effort == ""
    assert "harness_agent_effort_default_unavailable" in [log["event"] for log in logs]


def test_other_agent_default_errors_fail_session_creation(
    harness_workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (BE-2): programming errors are no longer swallowed."""

    def failing(self: object, org: object, agent: object) -> dict[str, Any]:
        raise KeyError("effort")

    monkeypatch.setattr(AgentConfigService, "defaults_for", failing)
    before = HarnessSession.objects.count()

    with pytest.raises(KeyError):
        _create(harness_workspace)

    assert HarnessSession.objects.count() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("hidden_agent", ["title", "compaction"])
def test_create_session_child_rejects_hidden_agent(
    harness_workspace, hidden_agent: str
) -> None:
    """Hidden agents cannot be spawned as subagent child sessions."""
    lifecycle = _lifecycle()
    parent = lifecycle.create(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.organization_id,
            prompt="parent",
        ),
    )
    with pytest.raises(ValueError, match="subagent child"):
        lifecycle.create(
            NewSession(
                workspace_id=harness_workspace.id,
                organization_id=harness_workspace.organization_id,
                prompt="child",
                parent_id=parent.id,
                agent_name=hidden_agent,
            ),
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("agent", "requested_effort", "expected_effort"),
    [("build", "", "high"), ("plan", "", "low"), ("build", "low", "low")],
)
def test_create_session_uses_agent_effort_unless_explicit(
    harness_workspace, agent, requested_effort, expected_effort
) -> None:
    """Agent-specific defaults apply without a ProviderConfig row."""
    from apps.harness.agent_settings.service import AgentConfigService

    org_id = harness_workspace.organization_id
    AgentConfigService().save_configs(
        org_id,
        [
            {"agent": "build", "model": "build-model", "effort": "high"},
            {"agent": "plan", "model": "plan-model", "effort": "low"},
        ],
    )
    lifecycle = _lifecycle()
    session = lifecycle.create(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=org_id,
            prompt="think hard",
            mode=agent,
            reasoning_effort=requested_effort,
        ),
    )
    assert session.reasoning_effort == expected_effort


def test_a_repeated_creation_returns_the_session_as_it_is_now(
    harness_workspace: Any,
) -> None:
    """Also when the request would be refused by now, here for its engine."""
    chosen = uuid.uuid4()
    created = _create(harness_workspace, id=chosen, reasoning_effort="low")
    HarnessSession.objects.filter(id=chosen).update(title="Renamed")
    repeated = _create(harness_workspace, id=chosen, harness_id="unknown-engine")
    assert (created.id, repeated.id) == (chosen, chosen)
    assert (repeated.title, repeated.reasoning_effort) == ("Renamed", "low")
    with pytest.raises((ValueError, KeyError)):
        _create(harness_workspace, id=uuid.uuid4(), harness_id="unknown-engine")
