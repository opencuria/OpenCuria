from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from typing_extensions import override

from apps.harness.contracts.runs import NewSession
from apps.harness.models.sessions import HarnessSession
from apps.plugins.services.skills import PluginSkillService
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.services.launcher import (
    RunConfiguration,
    ScheduledRunLauncher,
)
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from tests.apps.scheduled_tasks.launch_fixtures import (
    RunnerStub,
    StartingHarness,
    StoreStub,
)


class Repository(StoreStub):
    def __init__(self) -> None:
        self.created: dict[str, object] = {}

    @override
    def run_number(self, run):
        return 3

    @override
    def create(self, **fields):
        self.created = fields
        return ScheduledTask(**fields)

    @override
    def update_run(self, run, **fields):
        for key, value in fields.items():
            setattr(run, key, value)
        return run


class Runner(RunnerStub):
    @override
    async def touch_workspace_activity(self, workspace_id, /):
        return None


WORKSPACE_ID = uuid.uuid4()


@pytest.fixture
def allow_claude_connection(monkeypatch):
    resolved = []

    def resolve(self, organization_id, user_id, connection_id=None):
        resolved.append((organization_id, user_id, connection_id))
        return SimpleNamespace(auth_type="api_token", token="test-secret")

    monkeypatch.setattr(
        "apps.harness.engines.connections.EngineConnectionService.resolve", resolve
    )
    return resolved


def test_create_claude_schedule_normalizes_defaults_and_keeps_auth_out_of_config(
    allow_claude_connection,
):
    repo = Repository()
    service = ScheduledTaskService(repository=repo)
    org_id = uuid.uuid4()
    task = service.create(
        organization_id=org_id,
        owner_id=37,
        workspace_id=WORKSPACE_ID,
        values={
            "name": "Claude review",
            "prompt": "Review this repo",
            "harness_id": "claude",
            "recurrence": "daily",
            "local_time": "09:00",
            "timezone_name": "UTC",
        },
    )

    assert task.harness_id == "claude"
    assert task.model == "sonnet"
    assert task.reasoning_effort == "high"
    assert task.skill_ids == []
    assert allow_claude_connection == [(org_id, 37, None)]
    assert "test-secret" not in repr(repo.created)
    assert "connection_id" not in repo.created


def test_create_claude_schedule_validates_skills_and_rejects_foreign_ids(
    allow_claude_connection, monkeypatch
):
    service = ScheduledTaskService(repository=Repository())
    base = {
        "name": "Claude review",
        "prompt": "Review this repo",
        "harness_id": "claude",
        "recurrence": "daily",
        "local_time": "09:00",
        "timezone_name": "UTC",
    }

    owner_skill_id = str(uuid.uuid4())
    foreign_skill_id = str(uuid.uuid4())
    visible_for = []

    def resolve_skills(_service, skill_ids, *, user_id, organization_id):
        visible_for.append((skill_ids, user_id, organization_id))
        if foreign_skill_id in skill_ids:
            raise ValueError(f"Skill not found or not accessible: {foreign_skill_id}")
        return ["## Owner skill\\nSelected prompt context"]

    monkeypatch.setattr(PluginSkillService, "resolve_bodies", resolve_skills)

    for field, value, message in (
        ("harness_id", "unsupported", "harness_id"),
        ("model", "openrouter/anthropic/claude", "Invalid Claude model"),
        ("reasoning_effort", "turbo", "Invalid Claude reasoning effort"),
        ("skill_ids", [foreign_skill_id], "not found or not accessible"),
    ):
        with pytest.raises(ValueError, match=message):
            service.create(
                organization_id=uuid.uuid4(),
                owner_id=37,
                workspace_id=WORKSPACE_ID,
                values={**base, field: value},
            )

    org_id = uuid.uuid4()
    created = service.create(
        organization_id=org_id,
        owner_id=37,
        workspace_id=WORKSPACE_ID,
        values={**base, "skill_ids": [owner_skill_id]},
    )
    assert created.skill_ids == [owner_skill_id]
    assert visible_for[-1] == ([owner_skill_id], 37, org_id)


@pytest.mark.parametrize("name", ["Claude review", "x" * 255])
def test_claude_run_dispatch_passes_harness_and_owner_without_secret(name):
    captured: list[NewSession] = []

    class FakeHarness(StartingHarness):
        @override
        def create_session(self, request: NewSession) -> HarnessSession:
            captured.append(request)
            return super().create_session(request)

    repo = Repository()
    service = ScheduledRunLauncher(
        repository=repo, harness=FakeHarness(), runner=Runner()
    )
    task = RunConfiguration(
        id=uuid.uuid4(),
        name=name,
        workspace_id=WORKSPACE_ID,
        organization_id=uuid.uuid4(),
        owner_id=37,
        prompt="Review this repo",
        mode="build",
        model="sonnet",
        reasoning_effort="high",
        harness_id="claude",
        skill_ids=[],
    )
    run = ScheduledTaskRun(
        id=uuid.uuid4(),
        status=ScheduledTaskRun.Status.CLAIMED,
        configuration_snapshot={"harness_id": "claude"},
    )

    result = asyncio.run(
        service._create_and_start_run(task, run, service.harness_service())
    )

    assert result.status == ScheduledTaskRun.Status.RUNNING
    (request,) = captured
    assert request.harness_id == "claude"
    assert request.user_id == task.owner_id
    assert request.title == f"{name[:252]} #3"
    assert len(f"{name[:252]} #3") <= 255
    # The scheduled run uses the owner's selected Claude account.
    assert request.connection_id is None
    assert "token" not in repr(request)
