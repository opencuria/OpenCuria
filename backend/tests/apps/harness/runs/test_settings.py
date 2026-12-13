"""Stored engine settings of unattended runs: normalized and checked for the owner."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from apps.harness.engines.service import EngineCatalogService
from apps.harness.models.sessions import HarnessSession
from apps.harness.runs.settings import RunSettingsService
from common.exceptions import AuthenticationError, NotFoundError

CLAUDE_RESOLVE = "apps.harness.engines.connections.EngineConnectionService.resolve"


ORGANIZATION = uuid.UUID("3f9b1c2d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
WORKSPACE = uuid.UUID("7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d")


def _validate(
    service: RunSettingsService,
    harness_id: str,
    *,
    model: str = "",
    effort: str = "",
) -> tuple[str, str]:
    """Validate a model and effort selection (Auto by default) for owner 7."""
    return service.validate_scheduled(
        organization_id=ORGANIZATION,
        owner_id=7,
        workspace_id=WORKSPACE,
        mode="plan",
        harness_id=harness_id,
        model=model,
        reasoning_effort=effort,
        skill_ids=["skill-1"],
    )


def _unused_harness():
    pytest.fail("Only native settings consult the harness provider check")


@pytest.mark.parametrize("value", [None, 3, "", "opencode"])
def test_unknown_harness_ids_are_rejected(value):
    with pytest.raises(ValueError, match="harness_id must be native, claude or codex"):
        RunSettingsService.normalize_harness_id(value)


def test_unknown_engines_are_never_validated_as_claude(monkeypatch):
    resolved = []
    monkeypatch.setattr(CLAUDE_RESOLVE, lambda *args: resolved.append(args))

    with pytest.raises(ValueError, match="harness_id"):
        _validate(RunSettingsService(harness=_unused_harness), "opencode")
    assert resolved == []


def test_claude_defaults_need_only_the_owners_authorization(monkeypatch):
    resolved = []

    def resolve(self, organization_id, user_id):
        resolved.append(user_id)
        return SimpleNamespace(auth_type="api_token", token="secret")

    monkeypatch.setattr(CLAUDE_RESOLVE, resolve)

    settings = _validate(RunSettingsService(harness=_unused_harness), "claude")

    assert settings == ("sonnet", "high")
    assert resolved == [7]


@pytest.mark.parametrize(
    ("value", "engine"), [(" Claude ", "claude"), ("CODEX", "codex")]
)
def test_harness_ids_are_trimmed_and_lowercased(value: str, engine: str) -> None:
    assert RunSettingsService.normalize_harness_id(value) == engine


class Readiness:
    """Records the session a native readiness check receives."""

    def __init__(self, error: Exception | None = None) -> None:
        self.checked: list[tuple[uuid.UUID, HarnessSession]] = []
        self.error = error

    def validate_provider_for_run(
        self, organization_id: uuid.UUID, session: HarnessSession
    ) -> str:
        self.checked.append((organization_id, session))
        if self.error is not None:
            raise self.error
        return session.model


def test_native_settings_are_checked_as_the_owner_would_run_them() -> None:
    readiness = Readiness()

    settings = _validate(
        RunSettingsService(harness=lambda: readiness),
        "native",
        model=" openai/gpt-6 ",
        effort=" HIGH ",
    )

    assert settings == ("openai/gpt-6", "high")
    ((organization_id, session),) = readiness.checked
    assert organization_id == ORGANIZATION
    assert (session.workspace_id, session.organization_id) == (WORKSPACE, ORGANIZATION)
    assert session.created_by_id == 7
    assert (session.mode, session.agent_name) == ("plan", "plan")
    assert (session.model, session.reasoning_effort) == ("openai/gpt-6", "high")
    assert session.skill_ids == ["skill-1"]


def test_native_settings_refuse_unknown_efforts_and_unready_providers() -> None:
    with pytest.raises(ValueError, match="Invalid reasoning_effort"):
        _validate(RunSettingsService(harness=_unused_harness), "native", effort="huge")
    unready = Readiness(NotFoundError("ProviderAccount", "openai"))
    with pytest.raises(NotFoundError):
        _validate(RunSettingsService(harness=lambda: unready), "native")


def test_codex_settings_come_from_the_owners_catalog(monkeypatch) -> None:
    seen: list[tuple[object, ...]] = []

    def validate(self, organization_id, user_id, model, effort, **_scope):
        seen.append((organization_id, user_id, model, effort))
        return "chatgpt/gpt-6.1-sol", "ultra"

    monkeypatch.setattr(EngineCatalogService, "validate_codex_config", validate)

    settings = _validate(
        RunSettingsService(harness=_unused_harness),
        "codex",
        model=" gpt ",
        effort=" x ",
    )

    assert settings == ("chatgpt/gpt-6.1-sol", "ultra")
    assert seen == [(ORGANIZATION, 7, "gpt", "x")]


@pytest.mark.parametrize(
    "error", [AuthenticationError("expired"), NotFoundError("ProviderAccount", "x")]
)
def test_codex_settings_need_a_personal_account(monkeypatch, error) -> None:
    def validate(self, *args, **kwargs):
        raise error

    monkeypatch.setattr(EngineCatalogService, "validate_codex_config", validate)

    with pytest.raises(ValueError, match="personal ChatGPT or OpenRouter account"):
        _validate(RunSettingsService(harness=_unused_harness), "codex")


def test_claude_settings_need_the_owners_authorization(monkeypatch) -> None:
    def resolve(self, organization_id, user_id):
        raise NotFoundError("EngineConnection", "claude")

    monkeypatch.setattr(CLAUDE_RESOLVE, resolve)

    with pytest.raises(ValueError, match="personal Claude authorization"):
        _validate(RunSettingsService(harness=_unused_harness), "claude")
