"""Organization agent settings and per-user recent model selections."""

from __future__ import annotations

import uuid

import pytest
from django.db import IntegrityError, transaction

from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.models.agent_settings import (
    AgentConfig,
    AgentEffortStrategy,
    ComputerUseConfig,
    RecentModel,
    SubagentConfig,
)
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_agent_configs_default_to_a_fixed_effort_and_are_unique(organization):
    config = AgentConfig.objects.create(organization=organization, agent="plan")
    assert (config.model, config.effort, config.inherit_model) == ("", "", False)
    assert config.effort_strategy == AgentEffortStrategy.FIXED
    assert str(config) == f"AgentConfig(org={organization.id}, plan)"
    AgentConfig.objects.create(organization=organization, agent="build")
    assert [c.agent for c in AgentConfig.objects.filter(organization=organization)] == [
        "build",
        "plan",
    ]
    with transaction.atomic(), pytest.raises(IntegrityError):
        AgentConfig.objects.create(organization=organization, agent="plan")


def test_computer_use_settings_have_safe_defaults_once_per_org(organization):
    config = ComputerUseConfig.objects.create(organization=organization)
    assert (config.max_steps, config.enable_recording) == (15, False)
    assert config.screenshot_max_dimension == 2400
    assert str(config) == f"ComputerUseConfig(org={organization.id})"
    with transaction.atomic(), pytest.raises(IntegrityError):
        ComputerUseConfig.objects.create(organization=organization)


def test_subagent_depth_defaults_and_is_at_least_one(organization):
    config = SubagentConfig.objects.create(organization=organization)
    assert config.max_depth == DEFAULT_MAX_DEPTH
    assert str(config) == f"SubagentConfig(org={organization.id})"
    config.max_depth = 0
    with transaction.atomic(), pytest.raises(IntegrityError):
        config.save()


def _recent(organization, user, model: str) -> RecentModel:
    return RecentModel.objects.create(organization=organization, user=user, model=model)


def test_recent_models_are_unique_per_user_and_newest_first(organization):
    user = create_user(f"recent-{uuid.uuid4().hex[:8]}@example.com", "secret")
    older = _recent(organization, user, "openrouter/a")
    newer = _recent(organization, user, "openrouter/b")
    assert (newer.harness_id, newer.mode, newer.effort) == ("native", "build", "")
    assert list(RecentModel.objects.filter(user=user)) == [newer, older]
    older.save()
    assert list(RecentModel.objects.filter(user=user)) == [older, newer]
    assert str(older) == f"RecentModel(org={organization.id}, openrouter/a)"
    with transaction.atomic(), pytest.raises(IntegrityError):
        _recent(organization, user, "openrouter/a")
    other = create_user(f"recent-{uuid.uuid4().hex[:8]}@example.com", "secret")
    _recent(organization, other, "openrouter/a")


def test_recent_models_go_with_their_user(organization):
    user = create_user(f"recent-{uuid.uuid4().hex[:8]}@example.com", "secret")
    _recent(organization, user, "openrouter/a")
    user.delete()
    assert not RecentModel.objects.filter(organization=organization).exists()
