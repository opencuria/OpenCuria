"""Resolve the skills a user selected for one message.

New prompts, edits and messages into a running turn share these rules, so a
selection means the same however the message reaches the agent.
"""

from __future__ import annotations

import uuid

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.plugins.services.skills import PluginSkillService
from common.exceptions import AuthenticationError


def resolve_message_skills(
    skills: PluginSkillService,
    skill_ids: list[str],
    *,
    user_id: int | None,
    organization_id: uuid.UUID,
) -> MessageSkills:
    """Return the skills behind *skill_ids* as *user_id* may use them.

    Raises:
        ValueError: A skill does not exist or the user may not use it.
        AuthenticationError: Skills are selected without a user.
    """
    selected = skills.normalize_ids(skill_ids)
    if not selected:
        return NO_MESSAGE_SKILLS
    if user_id is None:
        raise AuthenticationError("A user is required to validate selected skills")
    packages = skills.resolve_bodies(
        selected, user_id=user_id, organization_id=organization_id
    )
    return MessageSkills(tuple(selected), tuple(packages))


def usable_skill_ids(
    skills: PluginSkillService,
    skill_ids: list[str],
    *,
    user_id: int | None,
    organization_id: uuid.UUID,
) -> list[str]:
    """Return those of *skill_ids* that still exist for *user_id*.

    For a message nobody could send again: a skill deleted since must not lose it.
    """
    if not skill_ids or user_id is None:
        return []
    return skills.filter_available_ids(
        skill_ids, user_id=user_id, organization_id=organization_id
    )
