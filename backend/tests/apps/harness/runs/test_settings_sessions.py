"""Session settings a native run starts from: child access, agents, effort and mode."""

from __future__ import annotations

import pytest
from asgiref.sync import sync_to_async

from apps.harness.sessions.access import SessionAccessService
from tests.apps.harness.support.helpers import (
    acreate_session,
    make_service,
)


@pytest.mark.django_db(transaction=True)
def test_session_access_rejects_user_prompts_to_child(harness_workspace) -> None:
    """Users cannot prompt subagent child sessions; root sessions stay open."""
    service, _, _ = make_service()
    parent = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="parent",
    )
    child = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="child",
        parent_id=parent.id,
    )
    SessionAccessService.require_user_promptable(parent.parent_id)
    with pytest.raises(ValueError, match="subagent"):
        SessionAccessService.require_user_promptable(child.parent_id)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("hidden_agent", ["title", "compaction"])
def test_create_session_child_rejects_hidden_agent(
    harness_workspace, hidden_agent: str
) -> None:
    """Hidden agents cannot be spawned as subagent child sessions."""
    service, _, _ = make_service()
    parent = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        prompt="parent",
    )
    with pytest.raises(ValueError, match="subagent child"):
        service.create_session(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="child",
            parent_id=parent.id,
            agent_name=hidden_agent,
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

    org_id = harness_workspace.runner.organization_id
    AgentConfigService().save_configs(
        org_id,
        [
            {"agent": "build", "model": "build-model", "effort": "high"},
            {"agent": "plan", "model": "plan-model", "effort": "low"},
        ],
    )
    service, _, _ = make_service()
    session = service.create_session(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        prompt="think hard",
        mode=agent,
        reasoning_effort=requested_effort,
    )
    assert session.reasoning_effort == expected_effort


@pytest.mark.django_db(transaction=True)
async def test_set_mode_aligns_agent_name(harness_workspace) -> None:
    """set_mode(plan) also sets agent_name to plan."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    assert session.agent_name == "build"
    updated = await sync_to_async(service.session_settings.set_mode)(session.id, "plan")
    assert updated.mode == "plan"
    assert updated.agent_name == "plan"
