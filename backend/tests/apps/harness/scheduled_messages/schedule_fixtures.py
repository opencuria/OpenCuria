"""A scheduling owner with a chat and a recording harness delivery double."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Self

from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.sessions import HarnessSession
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_workspace


def scheduling_setup() -> SimpleNamespace:
    """Org, owner, stranger and an owned running workspace with one chat."""
    org = Organization.objects.create(
        name=f"Schedule {uuid.uuid4().hex[:6]}",
        slug=f"schedule-{uuid.uuid4().hex[:10]}",
    )
    owner = create_user(f"s-owner-{uuid.uuid4().hex[:6]}@example.com", "secret")
    stranger = create_user(f"s-stranger-{uuid.uuid4().hex[:6]}@example.com", "secret")
    for user in (owner, stranger):
        Membership.objects.create(
            user=user, organization=org, role=MembershipRole.MEMBER
        )
    runner = Runner.objects.create(
        name="schedule-runner",
        api_token_hash=hash_token(f"schedule-{uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"schedule-{uuid.uuid4().hex[:8]}",
        organization=org,
    )
    workspace = create_workspace(
        runner=runner, name="Owned", status=WorkspaceStatus.RUNNING, created_by=owner
    )
    session = HarnessSession.objects.create(
        workspace=workspace, organization_id=org.id, created_by=owner, title="Chat"
    )
    return SimpleNamespace(
        org=org, owner=owner, stranger=stranger, workspace=workspace, session=session
    )


class FakeDelivery:
    """Harness facade double: records steers and starts."""

    def __init__(
        self,
        *,
        running: bool = False,
        steer_error=None,
        start_error=None,
        taken: bool = False,
    ):
        self.running = running
        self.steer_error = steer_error
        self.start_error = start_error
        self.taken = taken
        self.message_ids: list[uuid.UUID] = []
        self.steers: list[tuple[str, int | None]] = []
        self.steered_skills: list[list[str] | None] = []
        self.starts: list[tuple[HarnessSession, str, StartRunOptions]] = []

    def for_message(self, client_message_id: uuid.UUID, /) -> Self:
        self.message_ids.append(client_message_id)
        return self

    def is_message_taken(self, session_id: uuid.UUID, /) -> bool:
        return self.taken

    def is_running(self, session_id: uuid.UUID) -> bool:
        return self.running

    async def steer_run(self, session, prompt, *, user_id=None, skill_ids=None):
        if self.steer_error is not None:
            error, self.steer_error = self.steer_error, None
            raise error
        self.steers.append((prompt, user_id))
        self.steered_skills.append(skill_ids)

    async def start_run(self, session, prompt, options):
        if self.start_error is not None:
            error, self.start_error = self.start_error, None
            raise error
        self.starts.append((session, prompt, options))
