"""Characterize saved session settings, validation and workspace capture fences."""

from __future__ import annotations

import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.settings import SessionSettingsService
from apps.plugins.services.plugins import (
    PluginComponents,
    PluginDraft,
    PluginEditor,
    PluginService,
)
from apps.runners.models.workspaces import Workspace
from common.exceptions import ConflictError
from tests.apps.harness.support.helpers import (
    acreate_session,
    make_service,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def session(harness_workspace: Workspace) -> HarnessSession:
    """Persist a session without constructing a provider or starting a run."""
    return HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="Original title",
        model="original-model",
        reasoning_effort="high",
    )


@pytest.mark.parametrize(
    ("action", "value", "field", "expected"),
    [
        ("set_model", "  selected-model  ", "model", "selected-model"),
        ("set_model", "  ", "model", ""),
        ("set_reasoning_effort", " LOW ", "reasoning_effort", "low"),
        ("set_reasoning_effort", "  ", "reasoning_effort", ""),
    ],
)
def test_native_settings_normalize_and_persist_without_feed_events(
    session: HarnessSession,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    value: str,
    field: str,
    expected: str,
) -> None:
    """Model and effort affect later runs without publishing a feed change."""
    service = SessionSettingsService()
    notifications = []
    monkeypatch.setattr(service.events, "emit_sync", notifications.append)

    updated = getattr(service, action)(session.id, value)

    assert getattr(updated, field) == expected
    session.refresh_from_db()
    assert getattr(session, field) == expected
    assert notifications == []


@pytest.mark.parametrize("is_child", [False, True])
def test_rename_persists_before_notifying_only_roots(
    session: HarnessSession, monkeypatch: pytest.MonkeyPatch, is_child: bool
) -> None:
    """Renames trim whitespace and invalidate the feed only for root sessions."""
    if is_child:
        session = HarnessSessionRepository.create(
            workspace_id=session.workspace_id,
            organization_id=session.organization_id,
            parent_id=session.id,
        )
    service = SessionSettingsService()
    notifications = []

    def notify(workspace_id: uuid.UUID) -> None:
        session.refresh_from_db()
        assert session.title == "New title"
        notifications.append(workspace_id)

    renamed: list[uuid.UUID] = []
    monkeypatch.setattr(service.events, "emit_sync", notify)
    monkeypatch.setattr(service.events, "renamed", renamed.append)
    updated = service.update_title(session.id, "  New title  ")

    assert updated.title == "New title"
    assert notifications == ([] if is_child else [session.workspace_id])
    assert renamed == ([] if is_child else [session.id])


@pytest.mark.parametrize(
    ("action", "value", "error"),
    [
        ("set_reasoning_effort", "invalid", "Invalid reasoning_effort"),
        ("update_title", "  ", "title must not be empty"),
    ],
)
def test_invalid_setting_keeps_persistence_and_notifications(
    session: HarnessSession,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    value: str,
    error: str,
) -> None:
    """Validation failures leave the saved session and feed untouched."""
    service = SessionSettingsService()
    notifications = []
    monkeypatch.setattr(service.events, "emit_sync", notifications.append)
    with pytest.raises(ValueError, match=error):
        getattr(service, action)(session.id, value)
    session.refresh_from_db()
    assert session.title == "Original title"
    assert session.reasoning_effort == "high"
    assert notifications == []


def test_skill_selection_validates_visibility_and_keeps_order(
    session: HarnessSession, harness_workspace: Workspace
) -> None:
    """Only usable plugin skills can replace the selection; clearing stays valid."""
    owner = harness_workspace.created_by
    plugins = PluginService()
    personal = plugins.create_plugin(
        PluginEditor(session.organization_id, owner),
        PluginDraft(name="Mine"),
        PluginComponents(
            skills=[
                {"name": "First", "body": "First body"},
                {"name": "Second", "body": "Second body"},
            ]
        ),
    )
    first, second = (skill["id"] for skill in personal["skills"])
    unreleased = plugins.create_plugin(
        PluginEditor(session.organization_id, owner, admin=True),
        PluginDraft(name="Team", scope="organization"),
        PluginComponents(skills=[{"name": "Team", "body": "Team body"}]),
    )["skills"][0]["id"]
    service = SessionSettingsService()

    def update(skill_ids: list[str]) -> HarnessSession:
        return service.update_skill_ids(
            session.id,
            skill_ids,
            user_id=owner.id,
            organization_id=session.organization_id,
        )

    updated = update([f" {second} ", str(first), str(second), ""])
    assert updated.skill_ids == [str(second), str(first)]
    for missing in (uuid.uuid4(), unreleased):
        with pytest.raises(ValueError, match="not found or not accessible"):
            update([str(missing)])
    with pytest.raises(ValueError, match="Invalid skill_id"):
        update(["invalid"])
    session.refresh_from_db()
    assert session.skill_ids == [str(second), str(first)]

    assert update([]).skill_ids == []
    session.refresh_from_db()
    assert session.skill_ids == []


def test_skill_selection_cannot_bypass_capture_fence(
    session: HarnessSession, harness_workspace: Workspace
) -> None:
    """Even clearing selected skills checks the workspace fence first."""
    Workspace.objects.filter(id=session.workspace_id).update(
        active_operation="capturing_image"
    )
    with pytest.raises(ConflictError):
        SessionSettingsService().update_skill_ids(
            session.id,
            [],
            user_id=harness_workspace.created_by_id,
            organization_id=session.organization_id,
        )


@pytest.mark.parametrize(
    ("action", "value", "field", "expected"),
    [
        ("set_model", " OPUS ", "model", "opus"),
        ("set_reasoning_effort", " MAX ", "reasoning_effort", "max"),
        ("set_reasoning_effort", "", "reasoning_effort", "high"),
    ],
)
def test_claude_settings_use_engine_normalization(
    session: HarnessSession, action: str, value: str, field: str, expected: str
) -> None:
    """Claude aliases and default effort retain their engine-specific rules."""
    session.harness_id = "claude"
    session.save(update_fields=["harness_id"])
    updated = getattr(SessionSettingsService(), action)(session.id, value)
    assert getattr(updated, field) == expected
    session.refresh_from_db()
    assert getattr(session, field) == expected


@pytest.mark.parametrize(
    ("action", "value", "error"),
    [
        ("set_model", "", "Claude model must not be empty"),
        ("set_model", "other/model", "Invalid Claude model"),
        ("set_reasoning_effort", "ultra", "Invalid Claude reasoning effort"),
    ],
)
def test_invalid_claude_settings_do_not_mutate_session(
    session: HarnessSession, action: str, value: str, error: str
) -> None:
    """Unsupported models/efforts cannot replace stored settings."""
    session.harness_id = "claude"
    session.save(update_fields=["harness_id"])
    with pytest.raises(ValueError, match=error):
        getattr(SessionSettingsService(), action)(session.id, value)
    session.refresh_from_db()
    assert session.model == "original-model"
    assert session.reasoning_effort == "high"


@pytest.mark.django_db(transaction=True)
async def test_set_mode_aligns_agent_name(harness_workspace) -> None:
    """set_mode(plan) also sets agent_name to plan."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    assert session.agent_name == "build"
    updated = await sync_to_async(service.session_settings.set_mode)(session.id, "plan")
    assert updated.mode == "plan"
    assert updated.agent_name == "plan"
