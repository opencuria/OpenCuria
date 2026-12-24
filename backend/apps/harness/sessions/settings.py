"""Saved session settings and engine-specific validation, independent of live runs.

REST, MCP and run admission share this service. Repositories own persistence,
skills own visibility, and conversation events publish root feed invalidations.
"""

from __future__ import annotations

import uuid

from apps.harness.agent_settings.service import (
    AgentConfigService,
    ProviderConfigService,
)
from apps.harness.agents.definitions import normalize_mode
from apps.harness.engines.catalog import (
    DEFAULT_CLAUDE_MODEL,
    normalize_claude_effort,
    normalize_claude_model,
)
from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.engines.service import EngineCatalogService
from apps.harness.models.sessions import HarnessSession
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import AuthenticationError, NotFoundError

from .events import ConversationEvents

# Shown verbatim by web, mobile and MCP clients when a native run has no model.
MODEL_REQUIRED_MESSAGE = (
    "No model selected. Choose a model, or connect a provider under "
    "Settings → Provider & Models."
)


def _account_user(session: HarnessSession, user_id: int | None) -> int:
    """Return whose provider accounts a run uses: the caller, else the owner."""
    account_user = user_id or session.created_by_id
    if account_user is None:
        raise AuthenticationError("Active organization membership required")
    return account_user


class SessionSettingsService:
    """Validate and persist session settings without constructing agent execution."""

    def __init__(
        self,
        *,
        sessions: type[HarnessSessionRepository] | None = None,
        skills: PluginSkillService | None = None,
        events: ConversationEvents | None = None,
        workspace_admission: WorkspaceAdmissionService | None = None,
    ) -> None:
        """Inject persistence, skills, notifications and the workspace fence."""
        self.sessions = sessions or HarnessSessionRepository
        self.skills = skills or PluginSkillService()
        self.events = events or ConversationEvents()
        self.workspace_admission = workspace_admission or WorkspaceAdmissionService()

    def _editable_session(self, session_id: uuid.UUID) -> HarnessSession:
        """Load current persisted state and enforce the workspace interaction fence."""
        session = self.sessions.get_by_id(session_id)
        if session is None:
            raise NotFoundError("HarnessSession", str(session_id))
        self.workspace_admission.ensure_interactions_available(session.workspace_id)
        return session

    def set_mode(self, session_id: uuid.UUID, mode: str) -> HarnessSession:
        """Persist a mode change (plan|build) and align primary agent_name."""
        normalized = normalize_mode(mode)
        session = self._editable_session(session_id)
        updated = self.sessions.set_mode(session, normalized)
        if updated.parent_id is None:
            self.events.emit_sync(updated.workspace_id)
        return updated

    def validate_codex_config(
        self,
        session: HarnessSession,
        model: str | None,
        effort: str | None,
        *,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        """Validate the candidate without mutating model/provider binding."""
        provider = codex_provider(session.model, session.engine_state)
        return EngineCatalogService().validate_codex_config(
            session.organization_id,
            _account_user(session, user_id),
            model,
            effort,
            provider=provider,
            account_ids=account_ids,
        )

    def resolve_run_model(
        self,
        organization_id: uuid.UUID,
        session: HarnessSession,
        *,
        user_id: int | None = None,
        account_ids: dict[str, str] | None = None,
        check_native_provider: bool = True,
    ) -> str:
        """Normalize the run's model and effort in place; return the model id.

        An empty native session model (Auto) is filled from the agent config,
        whose provider must be connected for the initiating user.

        Raises:
            ValueError: When no model is selected or configured, or its
                provider is not connected.
        """
        session_model = (session.model or "").strip()
        if getattr(session, "harness_id", "native") == "codex":
            session.model, session.reasoning_effort = self.validate_codex_config(
                session,
                session_model,
                session.reasoning_effort,
                user_id=user_id,
                account_ids=account_ids,
            )
            return session.model
        if getattr(session, "harness_id", "native") == "claude":
            session.model = normalize_claude_model(
                session_model or DEFAULT_CLAUDE_MODEL
            )
            session.reasoning_effort = normalize_claude_effort(
                session.reasoning_effort or "high"
            )
            return session.model
        if not check_native_provider:
            return session_model
        config_service = ProviderConfigService()
        agent_name = (session.agent_name or session.mode or "build").strip().lower()
        agent_defaults = AgentConfigService().defaults_for(organization_id, agent_name)
        agent_model = "" if agent_defaults["inherit_model"] else agent_defaults["model"]
        model = session_model or agent_model
        if not model:
            raise ValueError(MODEL_REQUIRED_MESSAGE)
        config_service.provider_connected_for_model(
            organization_id,
            model,
            user_id=_account_user(session, user_id),
            account_ids=account_ids,
        )
        if not (session.reasoning_effort or "").strip():
            agent_effort = (
                "" if agent_defaults["inherit_model"] else agent_defaults["effort"]
            )
            session.reasoning_effort = normalize_reasoning_effort(agent_effort)
        return model

    def set_model(self, session_id: uuid.UUID, model: str) -> HarnessSession:
        """Persist a model override for subsequent runs."""
        session = self._editable_session(session_id)
        value = (model or "").strip()
        if getattr(session, "harness_id", "native") == "claude":
            value = normalize_claude_model(value)
        if getattr(session, "harness_id", "native") == "codex":
            value, default_effort = self.validate_codex_config(session, value, "")
            # Model changes within a provider remain possible when the old
            # model supported an effort (e.g. ultra) that the new one does not.
            try:
                self.validate_codex_config(session, value, session.reasoning_effort)
            except ValueError:
                session = self.sessions.set_reasoning_effort(session, default_effort)
        return self.sessions.set_model(session, value)

    def set_reasoning_effort(
        self, session_id: uuid.UUID, reasoning_effort: str
    ) -> HarnessSession:
        """Persist a reasoning-effort override for subsequent runs."""
        session = self._editable_session(session_id)
        if getattr(session, "harness_id", "native") == "claude":
            effort = normalize_claude_effort(reasoning_effort or None)
        elif getattr(session, "harness_id", "native") == "codex":
            _, effort = self.validate_codex_config(
                session, session.model, reasoning_effort
            )
        else:
            effort = normalize_reasoning_effort(reasoning_effort)
        return self.sessions.set_reasoning_effort(session, effort)

    def update_title(self, session_id: uuid.UUID, title: str) -> HarnessSession:
        """Rename a session (title only)."""
        session = self._editable_session(session_id)
        normalized = (title or "").strip()
        if not normalized:
            raise ValueError("title must not be empty")
        updated = self.sessions.set_title(session, normalized)
        if updated.parent_id is None:
            self.events.emit_sync(updated.workspace_id)
            self.events.renamed(updated.id)
        return updated

    def update_skill_ids(
        self,
        session_id: uuid.UUID,
        skill_ids: list[str],
        *,
        user_id: int,
        organization_id: uuid.UUID,
    ) -> HarnessSession:
        """Persist skill selection after validating visibility."""
        session = self._editable_session(session_id)
        normalized = PluginSkillService.normalize_ids(skill_ids)
        if normalized:
            self.skills.resolve_bodies(
                normalized,
                user_id=user_id,
                organization_id=organization_id,
            )
        return self.sessions.set_skill_ids(session, normalized)
