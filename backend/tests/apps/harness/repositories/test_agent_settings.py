"""Tests for persisting provider, agent, desktop and recent-model settings."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.contracts.agent_settings import AgentModelChoice, RecentModelUse
from apps.harness.models.agent_settings import RecentModel
from apps.harness.repositories.agent_settings import (
    AgentConfigRepository,
    ComputerUseConfigRepository,
    ProviderConfigRepository,
    RecentModelRepository,
    SubagentConfigRepository,
)
from apps.organizations.models import Organization
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_provider_config_updates_only_given_fields(organization) -> None:
    assert ProviderConfigRepository.get_by_org(organization.id) is None
    config = ProviderConfigRepository.create(
        organization_id=organization.id, small_model="mini", speech_model="whisper"
    )
    assert ProviderConfigRepository.get_by_id(config.id) == config
    ProviderConfigRepository.update(config, small_effort="low", speech_model="")
    stored = ProviderConfigRepository.get_by_org(organization.id)
    assert stored is not None
    assert (stored.small_model, stored.small_effort, stored.speech_model) == (
        "mini",
        "low",
        "",
    )
    ProviderConfigRepository.update(config, voice_cleanup_model="clean")
    stored.refresh_from_db()
    assert (stored.voice_cleanup_model, stored.small_effort) == ("clean", "low")
    ProviderConfigRepository.update(config, small_effort="", small_model="")
    stored.refresh_from_db()
    assert (stored.small_model, stored.small_effort) == ("", "")


def test_agent_configs_upsert_per_agent(organization) -> None:
    first = AgentConfigRepository.upsert(
        organization.id, "plan", AgentModelChoice(model="a", effort="high")
    )
    again = AgentConfigRepository.upsert(
        organization.id,
        "plan",
        AgentModelChoice(inherit_model=True, effort_strategy="inherit"),
    )
    AgentConfigRepository.upsert(organization.id, "build", AgentModelChoice(model="b"))
    assert again.id == first.id
    assert (again.model, again.effort, again.inherit_model) == ("", "", True)
    assert again.effort_strategy == "inherit"
    assert [c.agent for c in AgentConfigRepository.list_by_org(organization.id)] == [
        "build",
        "plan",
    ]
    assert AgentConfigRepository.get_by_org_agent(organization.id, "plan") == again
    assert AgentConfigRepository.get_by_org_agent(organization.id, "explore") is None


def test_computer_use_config_updates_only_given_fields(organization) -> None:
    assert ComputerUseConfigRepository.get_by_org(organization.id) is None
    config = ComputerUseConfigRepository.create(
        organization_id=organization.id, max_steps=30
    )
    ComputerUseConfigRepository.update(config, enable_recording=True)
    stored = ComputerUseConfigRepository.get_by_org(organization.id)
    assert stored is not None
    assert (stored.max_steps, stored.enable_recording) == (30, True)


def test_subagent_depth_upserts_one_row(organization) -> None:
    assert SubagentConfigRepository.get_by_org(organization.id) is None
    first = SubagentConfigRepository.upsert(organization.id, 3)
    second = SubagentConfigRepository.upsert(organization.id, 5)
    assert second.id == first.id
    stored = SubagentConfigRepository.get_by_org(organization.id)
    assert stored is not None
    assert stored.max_depth == 5


@pytest.fixture
def user():
    return create_user(f"recent-repo-{uuid.uuid4().hex[:8]}@example.com", "secret")


def test_recent_models_normalize_and_bump_their_selection(organization, user) -> None:
    assert (
        RecentModelRepository.record_usage(
            organization.id, user.id, RecentModelUse(model="  ")
        )
        is None
    )
    first = RecentModelRepository.record_usage(
        organization.id,
        user.id,
        RecentModelUse(model=" openrouter/a ", effort=" HIGH ", harness_id="claude"),
    )
    assert first is not None
    assert (first.model, first.effort, first.harness_id) == (
        "openrouter/a",
        "high",
        "claude",
    )
    RecentModelRepository.record_usage(
        organization.id, user.id, RecentModelUse(model="openrouter/b")
    )
    again = RecentModelRepository.record_usage(
        organization.id, user.id, RecentModelUse(model="openrouter/a", mode="plan")
    )
    assert again is not None
    assert again.id == first.id
    assert (again.effort, again.mode, again.harness_id) == ("", "plan", "native")
    rows = RecentModelRepository.list_by_user(organization.id, user.id)
    assert [row.model for row in rows] == ["openrouter/a", "openrouter/b"]


def test_recent_models_are_bounded_per_user_and_org(organization, user) -> None:
    other_org = Organization.objects.create(
        name="Other", slug=f"other-{uuid.uuid4().hex[:10]}"
    )
    RecentModelRepository.record_usage(
        other_org.id, user.id, RecentModelUse(model="elsewhere")
    )
    long_model = "x" * 300
    RecentModelRepository.record_usage(
        organization.id, user.id, RecentModelUse(model=long_model, effort="e" * 80)
    )
    for index in range(RecentModelRepository.MAX_ENTRIES):
        RecentModelRepository.record_usage(
            organization.id, user.id, RecentModelUse(model=f"m-{index}")
        )
    rows = RecentModelRepository.list_by_user(organization.id, user.id)
    assert len(rows) == RecentModelRepository.MAX_ENTRIES
    assert long_model[:255] not in {row.model for row in rows}
    # Overflow rows are deleted, not only hidden.
    owned = RecentModel.objects.filter(organization=organization, user=user)
    assert owned.count() == RecentModelRepository.MAX_ENTRIES
    assert [
        row.model for row in RecentModelRepository.list_by_user(other_org.id, user.id)
    ] == ["elsewhere"]
    stored = RecentModelRepository.record_usage(
        organization.id, user.id, RecentModelUse(model=long_model, effort="e" * 80)
    )
    assert stored is not None
    assert (len(stored.model), len(stored.effort)) == (255, 50)
