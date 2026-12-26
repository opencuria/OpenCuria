"""Session skills, session CRUD, title agent and child task sessions."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import replace

import pytest

from apps.accounts.models import APIKeyPermission
from apps.harness.access.base import MissingAccessor
from apps.harness.api import common as harness_api
from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.plugins.models import OrgPluginActivation, Plugin, PluginSkill
from tests.apps.harness.support.fakes import FakeProvider, drop_emit, text_step
from tests.apps.harness.support.helpers import api_client, attach_run_context
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(sessions_api, conversations_api)

READ = [APIKeyPermission.HARNESS_READ.value]
RUN = [APIKeyPermission.HARNESS_RUN.value]


def _plugin_skill(*, name: str, body: str, owner=None, organization=None):
    """Create a skill in a personal plugin or a released organization plugin."""
    plugin = Plugin.objects.create(
        name=f"{name} plugin",
        slug=f"plugin-{uuid.uuid4().hex[:8]}",
        owner=owner,
        organization=organization,
    )
    if organization is not None:
        OrgPluginActivation.objects.create(organization=organization, plugin=plugin)
    return PluginSkill.objects.create(
        plugin=plugin, name=name, slug=f"skill-{uuid.uuid4().hex[:8]}", body=body
    )


@pytest.fixture
def session_setup(api_setup):
    """Org, users, workspace, and skills for session tests."""
    org, owner, stranger = (api_setup[key] for key in ("org", "owner", "stranger"))
    org_skill = _plugin_skill(
        name="Org Skill", body="Always use type hints.", organization=org
    )
    personal_skill = _plugin_skill(name="Personal", body="Prefer pytest.", owner=owner)
    foreign_skill = _plugin_skill(name="Foreign", body="secret", owner=stranger)
    return {
        **api_setup,
        "org_skill": org_skill,
        "personal_skill": personal_skill,
        "foreign_skill": foreign_skill,
    }


def test_create_session_invalid_skill_is_400(session_setup, fake_harness_service):
    """POST with an inaccessible skill_id returns 400 and leaves no chat."""
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=RUN
    )
    response = client.post(
        f"/api/v1/workspaces/{session_setup['owned'].id}/harness/sessions/",
        data=json.dumps(
            {
                "prompt": "hello",
                "skill_ids": [str(session_setup["foreign_skill"].id)],
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 400
    assert not HarnessSession.objects.exists()


def test_timeline_returns_per_message_skill_ids(session_setup, fake_harness_service):
    """Timeline echoes the per-turn skill snapshot on each user message."""
    from apps.harness.repositories.messages import HarnessMessageRepository

    org_skill_id = str(session_setup["org_skill"].id)
    personal_skill_id = str(session_setup["personal_skill"].id)
    owner = session_setup["owner"]
    org = session_setup["org"]
    client = api_client(user=owner, org=org, permissions=RUN)
    response = client.post(
        f"/api/v1/workspaces/{session_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "first", "skill_ids": [org_skill_id]}),
        content_type="application/json",
    )
    assert response.status_code == 201, response.content[:500]
    session_id = response.json()["id"]
    session = ConversationService().get_session(session_id)
    messages = HarnessMessageRepository.list_for_session(session.id)
    assert [row.role for row in messages] == ["user", "assistant"]
    assert list(messages[0].skill_ids or []) == [org_skill_id]
    assert list(messages[1].skill_ids or []) == []

    read_client = api_client(user=owner, org=org, permissions=READ)
    timeline_response = read_client.get(
        f"/api/v1/harness/sessions/{session_id}/timeline"
    )
    assert timeline_response.status_code == 200, timeline_response.content[:500]
    payload = timeline_response.json()
    by_role = {row["role"]: row for row in payload["messages"]}
    assert by_role["user"]["skill_ids"] == [org_skill_id]
    assert by_role["assistant"]["skill_ids"] == []

    # A second turn with different skills snapshots per message.
    followup = client.post(
        f"/api/v1/harness/sessions/{session_id}/message",
        data=json.dumps({"prompt": "second", "skill_ids": [personal_skill_id]}),
        content_type="application/json",
    )
    assert followup.status_code == 202, followup.content[:500]
    messages = HarnessMessageRepository.list_for_session(session.id)
    users = [row for row in messages if row.role == "user"]
    assert [list(row.skill_ids or []) for row in users] == [
        [org_skill_id],
        [personal_skill_id],
    ]


def test_a_selection_applies_only_to_its_own_message(
    session_setup, fake_harness_service
):
    """The next prompt has no skills, and one deleted since stays readable."""
    from apps.harness.repositories.messages import HarnessMessageRepository

    skill = session_setup["personal_skill"]
    skill_id = str(skill.id)
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=RUN
    )
    created = client.post(
        f"/api/v1/workspaces/{session_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "first", "skill_ids": [skill_id]}),
        content_type="application/json",
    )
    assert created.status_code == 201, created.content[:500]
    assert created.json()["skill_ids"] == []
    session_id = created.json()["id"]
    skill.delete()

    followup = client.post(
        f"/api/v1/harness/sessions/{session_id}/message",
        data=json.dumps({"prompt": "second"}),
        content_type="application/json",
    )

    assert followup.status_code == 202, followup.content[:500]
    first, second = (
        row
        for row in HarnessMessageRepository.list_for_session(session_id)
        if row.role == "user"
    )
    assert first.skill_ids == [skill_id]
    assert "Prefer pytest." in first.skill_context
    assert (second.skill_ids, second.skill_context) == ([], "")


@pytest.mark.parametrize("requested", ["deleted", "foreign_skill"])
def test_a_followup_rejects_an_unavailable_skill(
    session_setup, fake_harness_service, requested
):
    """A prompt never runs without a skill the user asked for."""
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=RUN
    )
    created = client.post(
        f"/api/v1/workspaces/{session_setup['owned'].id}/harness/sessions/",
        data=json.dumps({"prompt": "first"}),
        content_type="application/json",
    )
    assert created.status_code == 201, created.content[:500]
    if requested == "deleted":
        skill_id = str(session_setup["personal_skill"].id)
        session_setup["personal_skill"].delete()
    else:
        skill_id = str(session_setup[requested].id)

    followup = client.post(
        f"/api/v1/harness/sessions/{created.json()['id']}/message",
        data=json.dumps({"prompt": "second", "skill_ids": [skill_id]}),
        content_type="application/json",
    )
    assert followup.status_code == 400, followup.content[:500]
    assert followup.json()["detail"] == (
        f"Skill not found or not accessible: {skill_id}"
    )


async def test_fork_copies_per_message_skill_ids(session_setup, fake_harness_service):
    """Fork keeps the per-message skill snapshot of the copied prefix."""
    from apps.harness.repositories.messages import HarnessMessageRepository

    skill_id = str(session_setup["org_skill"].id)
    owner = session_setup["owner"]
    org = session_setup["org"]
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=session_setup["owned"].id,
            organization_id=org.id,
            prompt="forked",
            user_id=owner.id,
        ),
    )
    await fake_harness_service.start_run(
        session,
        "forked",
        StartRunOptions(
            organization_id=org.id,
            workspace_id=str(session_setup["owned"].id),
            user_id=owner.id,
            skill_ids=[skill_id],
        ),
    )
    source = HarnessMessageRepository.list_for_session(session.id)
    assert [row.role for row in source] == ["user", "assistant"]
    await fake_harness_service.abort_run(session.id)
    forked = await ConversationService().fork_session(session.id)
    copied = HarnessMessageRepository.list_for_session(forked.id)
    assert [row.role for row in copied] == ["user", "assistant"]
    assert list(copied[0].skill_ids or []) == [skill_id]
    assert copied[0].skill_context == source[0].skill_context != ""
    assert list(copied[1].skill_ids or []) == []


def test_patch_session_title_happy(session_setup, fake_harness_service, monkeypatch):
    """PATCH session title succeeds without resolving the live run orchestrator."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=session_setup["owned"].id,
            organization_id=session_setup["org"].id,
            prompt="rename me",
        ),
    )

    def unexpected_execution() -> None:
        pytest.fail("Renaming a saved session must not resolve agent execution")

    monkeypatch.setattr(harness_api, "resolve_harness_service", unexpected_execution)
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=RUN
    )
    response = client.patch(
        f"/api/v1/harness/sessions/{session.id}",
        data=json.dumps({"title": "Renamed chat"}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["title"] == "Renamed chat"


@pytest.mark.parametrize(
    ("workspace", "permissions", "status"),
    [("foreign", RUN, 404), ("owned", READ, 403)],
    ids=["foreign-workspace", "read-only-key"],
)
def test_patch_session_needs_run_permission_and_an_owned_session(
    session_setup, fake_harness_service, workspace, permissions, status
):
    """Read-only keys and other owners' sessions cannot rename a session."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=session_setup[workspace].id,
            organization_id=session_setup["org"].id,
            prompt="perm",
        ),
    )
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=permissions
    )
    response = client.patch(
        f"/api/v1/harness/sessions/{session.id}",
        data=json.dumps({"title": "Nope"}),
        content_type="application/json",
    )
    assert response.status_code == status


def test_delete_session_returns_204(session_setup, fake_harness_service):
    """DELETE removes the session after aborting any active run."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=session_setup["owned"].id,
            organization_id=session_setup["org"].id,
            prompt="delete me",
        ),
    )
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=RUN
    )
    response = client.delete(f"/api/v1/harness/sessions/{session.id}")
    assert response.status_code == 204
    assert not HarnessSession.objects.filter(id=session.id).exists()


def test_delete_session_needs_run_not_read(session_setup, fake_harness_service):
    """harness:read alone cannot delete sessions."""
    session = fake_harness_service.create_session(
        NewSession(
            workspace_id=session_setup["owned"].id,
            organization_id=session_setup["org"].id,
            prompt="keep",
        ),
    )
    client = api_client(
        user=session_setup["owner"], org=session_setup["org"], permissions=READ
    )
    response = client.delete(f"/api/v1/harness/sessions/{session.id}")
    assert response.status_code == 403


async def test_task_resume_rejects_foreign_and_busy_child(harness_workspace) -> None:
    """Foreign task_id values error; busy children cannot be resumed."""
    from apps.harness.tools.base import ToolContext, ToolError
    from apps.harness.tools.subagents import TaskArgs

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=drop_emit,
        provider_factory=lambda _org: FakeProvider(final=text_step("child output")),
    )
    org_id = harness_workspace.organization_id
    parent = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="parent",
        agent_name="build",
        mode="build",
        model="big-model",
    )
    other = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="other",
        agent_name="build",
        mode="build",
        model="big-model",
    )
    foreign = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="foreign child",
        agent_name="general",
        mode="build",
        model="big-model",
        parent_id=other.id,
    )
    for owner in (parent, other):
        assistant = service.messages.create(
            session_id=owner.id, role="assistant", content=""
        )
        attach_run_context(service, owner, assistant)
    ctx = ToolContext(
        session_id=str(parent.id),
        workspace_id=str(harness_workspace.id),
        accessor=MissingAccessor(str(harness_workspace.id)),
        model="big-model",
        depth=0,
        max_depth=1,
    )
    with pytest.raises(ToolError, match="does not belong"):
        await service.run_subagent_tool(
            parent=parent,
            args=TaskArgs(
                description="d",
                prompt="p",
                subagent_type="general",
                task_id=str(foreign.id),
            ),
            ctx=ctx,
            subtask_id="sub-foreign",
            organization_id=org_id,
        )
    own = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="own child",
        agent_name="general",
        mode="build",
        model="big-model",
        parent_id=parent.id,
    )
    busy = asyncio.create_task(asyncio.Event().wait())
    service.run_registry.start_execution(str(own.id), busy)
    try:
        with pytest.raises(ToolError, match="still running"):
            await service.run_subagent_tool(
                parent=parent,
                args=TaskArgs(
                    description="d",
                    prompt="p",
                    subagent_type="general",
                    task_id=str(own.id),
                ),
                ctx=ctx,
                subtask_id="sub-busy",
                organization_id=org_id,
            )
    finally:
        pending = service.run_registry.get_task(str(own.id))
        service.run_registry.release_task(str(own.id))
        if pending is not None and not pending.done():
            pending.cancel()
    # Unknown task_id falls back to a fresh child (OpenCode parity).
    fresh = await service.run_subagent_tool(
        parent=parent,
        args=TaskArgs(
            description="d",
            prompt="p",
            subagent_type="general",
            task_id=str(uuid.uuid4()),
        ),
        ctx=ctx,
        subtask_id="sub-fresh",
        organization_id=org_id,
    )
    assert fresh.metadata["resumed"] is False
    assert fresh.metadata["child_session_id"] != str(own.id)
    # Child errors surface the resumable task_id (OpenCode parity): an
    # empty model with no fallback leaves no routable model.
    parent.model = ""
    parent.save(update_fields=["model", "updated_at"])
    no_model_ctx = replace(ctx, model="")
    with pytest.raises(ToolError, match=r"No model available"):
        await service.run_subagent_tool(
            parent=parent,
            args=TaskArgs(description="d", prompt="p", subagent_type="general"),
            ctx=no_model_ctx,
            subtask_id="sub-boom",
            organization_id=org_id,
        )
    assert HarnessSession.objects.filter(parent_id=parent.id).count() >= 2
