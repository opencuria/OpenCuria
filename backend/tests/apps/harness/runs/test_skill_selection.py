"""Tests for resolving the skills a user selected for one message."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS
from apps.harness.runs.skill_selection import (
    resolve_message_skills,
    usable_skill_ids,
)
from apps.plugins.services.skills import PluginSkillService
from common.exceptions import AuthenticationError
from tests.apps.accounts.factories import create_user
from tests.apps.harness.engines.claude.service_fixtures import personal_skill

pytestmark = pytest.mark.django_db


def _resolve(workspace: Any, skill_ids: list[str], *, user_id: int | None) -> Any:
    return resolve_message_skills(
        PluginSkillService(),
        skill_ids,
        user_id=user_id,
        organization_id=workspace.organization_id,
    )


def test_skills_keep_the_selected_order_without_repeats(harness_workspace) -> None:
    owner = harness_workspace.created_by_id
    first, second = (
        str(personal_skill(harness_workspace, name, f"{name} body.").id)
        for name in ("First", "Second")
    )

    skills = _resolve(
        harness_workspace, [f" {second} ", first, second, ""], user_id=owner
    )

    assert skills.ids == (second, first)
    assert skills.context.index("Second body.") < skills.context.index("First body.")


def test_no_selection_needs_no_user(harness_workspace) -> None:
    assert _resolve(harness_workspace, [], user_id=None) is NO_MESSAGE_SKILLS
    assert _resolve(harness_workspace, [" "], user_id=None) is NO_MESSAGE_SKILLS


def test_only_skills_the_user_may_use_are_accepted(harness_workspace) -> None:
    skill = str(personal_skill(harness_workspace, "Mine", "Private body.").id)
    stranger = create_user(f"s-{uuid.uuid4().hex[:8]}@example.com", "x")

    with pytest.raises(AuthenticationError, match="A user is required"):
        _resolve(harness_workspace, [skill], user_id=None)
    for user_id, unusable in (
        (stranger.id, skill),
        (harness_workspace.created_by_id, str(uuid.uuid4())),
    ):
        with pytest.raises(ValueError, match="not found or not accessible"):
            _resolve(harness_workspace, [unusable], user_id=user_id)
    with pytest.raises(ValueError, match="Invalid skill_id"):
        _resolve(harness_workspace, ["nope"], user_id=harness_workspace.created_by_id)


def test_a_message_that_waited_keeps_the_skills_that_still_exist(
    harness_workspace,
) -> None:
    owner = harness_workspace.created_by_id
    kept, deleted = (
        personal_skill(harness_workspace, name, "Body.") for name in ("Kept", "Gone")
    )
    selected = [str(deleted.id), str(kept.id)]
    deleted.delete()

    def usable(user_id: int | None) -> list[str]:
        return usable_skill_ids(
            PluginSkillService(),
            selected,
            user_id=user_id,
            organization_id=harness_workspace.organization_id,
        )

    assert usable(owner) == [str(kept.id)]
    assert usable(None) == []
