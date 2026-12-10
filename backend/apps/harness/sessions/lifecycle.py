"""Session creation, edits and deletion across the native and external engines.

Engine-specific rules (Claude and Codex ownership, provider bindings, model and
effort normalization, hidden agents) are checked before anything is persisted.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Unpack

import structlog
from asgiref.sync import sync_to_async
from django.db import DatabaseError

from apps.harness.agent_settings.service import AgentConfigService
from apps.harness.agents.definitions import get_agent, normalize_mode
from apps.harness.contracts.runs import EditOptions, NewSessionRequest
from apps.harness.engines.catalog import (
    DEFAULT_CLAUDE_EFFORT,
    DEFAULT_CLAUDE_MODEL,
    ENGINE_IDS,
    normalize_claude_effort,
    normalize_claude_model,
)
from apps.harness.engines.claude.runtime_state import validate_claude_skills
from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.engines.service import EngineCatalogService
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import (
    EditedRunOptions,
    HarnessSessionRepository,
    SessionFields,
)
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import AuthenticationError, ConflictError, NotFoundError

from .access import SessionAccessService
from .conversations import ConversationService
from .events import ConversationEvents
from .metadata import title_from_prompt
from .settings import SessionSettingsService

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class SessionLifecyclePorts:
    """Persistence, skills, admission, run control and engine collaborators."""

    abort_run: Callable[[uuid.UUID], Awaitable[HarnessSession]]
    conversation_events: ConversationEvents
    conversations: ConversationService
    ensure_external_attempt_reconciled: Callable[..., Awaitable[bool]]
    forget_run: Callable[[str], None]
    interactions: InteractionService
    is_running: Callable[[uuid.UUID], bool]
    messages: type[HarnessMessageRepository]
    parts: type[HarnessPartRepository]
    provider_turn_context: Callable[[HarnessSession], dict[str, Any]]
    resolve_engine_auth: Callable[..., Any]
    run_registry: Any
    session_settings: SessionSettingsService
    sessions: type[HarnessSessionRepository]
    skills: PluginSkillService
    start_run: Callable[..., Awaitable[HarnessMessage]]
    workspace_admission: WorkspaceAdmissionService


_EXTERNAL_ENGINES = frozenset({"claude", "codex"})
_HIDDEN_AGENTS = frozenset({"title", "summary", "compaction"})


@dataclass
class _SessionDraft:
    """A session request while its parent scope and engine are resolved."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    prompt: str
    title: str
    mode: str
    agent_name: str
    model: str
    reasoning_effort: str
    parent_id: uuid.UUID | None
    skill_ids: list[str] | None
    user_id: int | None
    harness_id: str
    connection_id: uuid.UUID | str | None

    @classmethod
    def from_request(cls, request: NewSessionRequest) -> _SessionDraft:
        return cls(
            workspace_id=request["workspace_id"],
            organization_id=request["organization_id"],
            prompt=request["prompt"],
            title=request.get("title", ""),
            mode=request.get("mode", "build"),
            agent_name=request.get("agent_name", "build"),
            model=request.get("model", ""),
            reasoning_effort=request.get("reasoning_effort", ""),
            parent_id=request.get("parent_id"),
            skill_ids=request.get("skill_ids"),
            user_id=request.get("user_id"),
            harness_id=request.get("harness_id", "native"),
            connection_id=request.get("connection_id"),
        )


@dataclass(frozen=True)
class _EngineOptions:
    model: str
    effort: str
    codex_provider: str | None = None


def _engine_id(harness_id: str) -> str:
    engine_id = (harness_id or "native").strip().lower()
    if engine_id not in ENGINE_IDS:
        raise ValueError(f"Unknown harness engine {harness_id!r}")
    return engine_id


def _resolve_agent(draft: _SessionDraft, engine_id: str) -> tuple[str, str]:
    """Return the normalized mode and the agent the session runs.

    Root sessions: the agent follows the mode (plan|build). Child sessions
    honor a subagent agent name while keeping the parent's plan|build mode.
    """
    normalized_mode = normalize_mode(draft.mode or "build")
    requested = (draft.agent_name or "").strip().lower()
    if engine_id in _EXTERNAL_ENGINES and requested in _HIDDEN_AGENTS:
        raise ValueError(f"{engine_id} engine cannot use hidden harness agents")
    resolved_agent = normalized_mode
    if draft.parent_id is not None and requested:
        definition = get_agent(requested)
        if definition.mode == "hidden":
            raise ValueError(f"Agent '{requested}' cannot be used as a subagent child")
        if definition.mode == "subagent":
            resolved_agent = requested
    get_agent(resolved_agent)  # raises KeyError for unknown agents
    return normalized_mode, resolved_agent


def _default_effort(organization_id: uuid.UUID, agent: str) -> str:
    """Use the agent's fixed configured effort (inherit-mode leaves it empty)."""
    try:
        defaults = AgentConfigService().defaults_for(organization_id, agent)
    except (DatabaseError, ValueError):
        log.warning(
            "harness_agent_effort_default_unavailable", exc_info=True, secret_safe=True
        )
        return ""
    if defaults["inherit_model"]:
        return ""
    return normalize_reasoning_effort(defaults["effort"])


class SessionLifecycle:
    """Create, edit and delete sessions."""

    def __init__(self, ports: SessionLifecyclePorts) -> None:
        self.ports = ports

    def create(self, **request: Unpack[NewSessionRequest]) -> HarnessSession:
        """Create a session row (prompt persisted on run start)."""
        draft = _SessionDraft.from_request(request)
        self.ports.workspace_admission.ensure_interactions_available(draft.workspace_id)
        parent = (
            self._inherit_parent(draft, draft.parent_id)
            if draft.parent_id is not None
            else None
        )
        engine_id = _engine_id(draft.harness_id)
        normalized_mode, resolved_agent = _resolve_agent(draft, engine_id)
        if not draft.prompt or not draft.prompt.strip():
            raise ValueError("prompt must not be empty")
        normalized_skills = PluginSkillService.normalize_ids(draft.skill_ids)
        if normalized_skills and draft.user_id is not None:
            self.ports.skills.resolve_bodies(
                normalized_skills,
                user_id=draft.user_id,
                organization_id=draft.organization_id,
            )
        engine = self._engine_options(draft, engine_id, resolved_agent, parent)
        columns: SessionFields = {
            "workspace_id": draft.workspace_id,
            "organization_id": draft.organization_id,
            "title": draft.title or title_from_prompt(draft.prompt),
            "mode": normalized_mode,
            "agent_name": resolved_agent,
            "model": engine.model,
            "reasoning_effort": engine.effort,
            "parent_id": draft.parent_id,
            "skill_ids": normalized_skills,
        }
        if engine_id != "native":
            self._require_engine_account(draft, engine_id)
            columns.update(
                harness_id=engine_id,
                external_session_id="",
                engine_state={"provider_id": engine.codex_provider}
                if engine.codex_provider
                else {},
            )
        if draft.user_id is not None:
            columns["created_by_id"] = draft.user_id
        session = self.ports.sessions.create(**columns)
        log.info("harness_session_created", session_id=str(session.id))
        if session.parent_id is None:
            self.ports.conversation_events.emit_sync(session.workspace_id)
        return session

    def _inherit_parent(
        self, draft: _SessionDraft, parent_id: uuid.UUID
    ) -> HarnessSession:
        """Bind a child to its parent's scope; external children run as its owner."""
        parent = self.ports.conversations.get_session(parent_id)
        draft.harness_id = getattr(parent, "harness_id", "native") or "native"
        if (
            parent.workspace_id != draft.workspace_id
            or parent.organization_id != draft.organization_id
        ):
            raise ValueError(
                "Child sessions must share their parent workspace and organization"
            )
        if draft.harness_id not in _EXTERNAL_ENGINES:
            return parent
        created_by_id = getattr(parent, "created_by_id", None)
        if draft.user_id is not None and str(draft.user_id) != str(created_by_id):
            raise AuthenticationError(
                "External child sessions inherit their owner's scope"
            )
        if created_by_id is None:
            raise AuthenticationError("External child sessions require an owner")
        draft.user_id = created_by_id
        draft.connection_id = None
        if draft.harness_id == "codex":
            draft.model = draft.model or parent.model
            if draft.skill_ids is None:
                draft.skill_ids = list(parent.skill_ids or [])
        return parent

    def _engine_options(
        self,
        draft: _SessionDraft,
        engine_id: str,
        resolved_agent: str,
        parent: HarnessSession | None,
    ) -> _EngineOptions:
        """Validate and normalize the model and effort for *engine_id*."""
        model, effort = draft.model, draft.reasoning_effort
        codex_provider_id: str | None = None
        if engine_id == "codex":
            model, effort = self._codex_config(draft, parent)
            codex_provider_id = codex_provider(model)
        if engine_id == "claude":
            return _EngineOptions(
                normalize_claude_model(model or DEFAULT_CLAUDE_MODEL),
                normalize_claude_effort(effort or DEFAULT_CLAUDE_EFFORT),
            )
        if engine_id == "codex":
            return _EngineOptions((model or "").strip(), effort, codex_provider_id)
        normalized_effort = normalize_reasoning_effort(effort)
        if not normalized_effort:
            normalized_effort = _default_effort(draft.organization_id, resolved_agent)
        return _EngineOptions((model or "").strip(), normalized_effort)

    def _codex_config(
        self, draft: _SessionDraft, parent: HarnessSession | None
    ) -> tuple[str, str]:
        if draft.user_id is None:
            raise AuthenticationError("A user is required for Codex authorization")
        parent_provider = (
            codex_provider(parent.model, parent.engine_state)
            if parent is not None
            else None
        )
        inherited = self.ports.provider_turn_context(parent) if parent else {}
        return EngineCatalogService().validate_codex_config(
            draft.organization_id,
            draft.user_id,
            draft.model,
            draft.reasoning_effort,
            provider=parent_provider,
            account_ids=inherited.get("account_ids"),
        )

    @staticmethod
    def _require_engine_account(draft: _SessionDraft, engine_id: str) -> None:
        """External engines run on the owner's selected provider account."""
        if draft.user_id is None:
            raise AuthenticationError("An engine provider account is required")
        if engine_id == "codex":
            if draft.connection_id is not None:
                raise ValueError(
                    "Codex uses the selected provider account, not connection_id"
                )
            return
        accounts = ProviderAccountService()
        if draft.connection_id is not None:
            account = accounts.get_account(
                draft.organization_id, draft.user_id, draft.connection_id
            )
            if account.provider != "claude-agent":
                raise NotFoundError("ProviderAccount", str(draft.connection_id))
            return
        selected = accounts.selected_accounts(draft.organization_id, draft.user_id)
        if selected.get("claude-agent") is None:
            raise NotFoundError("ProviderAccount", str(draft.user_id))

    def available_skill_ids(
        self,
        session: HarnessSession,
        *,
        user_id: int | None,
        organization_id: uuid.UUID,
    ) -> list[str]:
        """Return the session's persisted skills that still resolve.

        Runs inherit the selection, so skills deleted since must not wedge
        every later prompt of the chat.
        """
        stored = PluginSkillService.normalize_ids(list(session.skill_ids or []))
        if not stored or user_id is None:
            return stored
        return self.ports.skills.filter_available_ids(
            stored, user_id=user_id, organization_id=organization_id
        )

    async def prepare_edit(
        self,
        session: HarnessSession,
        message_id: uuid.UUID,
        **options: Unpack[EditOptions],
    ) -> None:
        """Validate an edit's options and apply them to the unsaved *session*.

        Run admission owns the fence and commits the edit only after all
        prerequisites (including provider-turn admission) have succeeded.
        """
        engine_id = getattr(session, "harness_id", "native")
        mode = options.get("mode")
        normalized_mode = (
            normalize_mode(mode) if mode is not None and mode.strip() else None
        )
        normalized_model, normalized_effort = await self._edit_model_effort(
            session, options.get("model"), options.get("reasoning_effort")
        )
        if engine_id == "claude":
            await sync_to_async(self.ports.resolve_engine_auth)(
                session.organization_id,
                getattr(session, "created_by_id", None),
                None,
            )
        await self._validate_edit_skills(session, options)
        stored = await sync_to_async(self.ports.messages.list_for_session)(session.id)
        target = next((row for row in stored if row.id == message_id), None)
        if target is None:
            raise NotFoundError("HarnessMessage", str(message_id))
        if target.role != "user":
            raise ValueError("Only user messages can be edited")
        if normalized_mode is not None:
            session.mode = normalized_mode
            session.agent_name = normalized_mode
        if normalized_model is not None:
            session.model = normalized_model
        if normalized_effort is not None:
            session.reasoning_effort = normalized_effort

    async def _edit_model_effort(
        self,
        session: HarnessSession,
        model: str | None,
        reasoning_effort: str | None,
    ) -> tuple[str | None, str | None]:
        """Return the edit's normalized model and effort (None keeps the session's)."""
        engine_id = getattr(session, "harness_id", "native")
        normalized_model = (
            model.strip() if model is not None and model.strip() else None
        )
        if normalized_model is not None and engine_id == "claude":
            normalized_model = normalize_claude_model(normalized_model)
        if engine_id == "codex":
            return await sync_to_async(
                self.ports.session_settings.validate_codex_config
            )(
                session,
                normalized_model or session.model,
                reasoning_effort
                if reasoning_effort is not None
                else session.reasoning_effort,
            )
        if reasoning_effort is None or not reasoning_effort.strip():
            return normalized_model, None
        if engine_id == "claude":
            return normalized_model, normalize_claude_effort(reasoning_effort)
        return normalized_model, normalize_reasoning_effort(reasoning_effort)

    async def _validate_edit_skills(
        self, session: HarnessSession, options: EditOptions
    ) -> None:
        """Resolve the edit's skills; external engines also check the bodies."""
        engine_id = getattr(session, "harness_id", "native")
        skill_ids = options.get("skill_ids")
        user_id = options.get("user_id")
        organization_id = options.get("organization_id") or session.organization_id
        effective_skill_ids = (
            PluginSkillService.normalize_ids(skill_ids)
            if skill_ids is not None
            else await sync_to_async(self.available_skill_ids)(
                session, user_id=user_id, organization_id=organization_id
            )
        )
        if engine_id not in _EXTERNAL_ENGINES and skill_ids is None:
            return
        if user_id is None:
            if effective_skill_ids or skill_ids is not None:
                raise AuthenticationError(
                    "A user is required to validate selected skills"
                )
            bodies: list[str] = []
        else:
            bodies = await sync_to_async(self.ports.skills.resolve_bodies)(
                effective_skill_ids, user_id=user_id, organization_id=organization_id
            )
        if engine_id == "claude":
            validate_claude_skills(bodies)

    async def suffix_child_ids(self, suffix_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        """Return child session ids referenced by subtask parts in suffix."""
        parts = await sync_to_async(self.ports.parts.list_for_messages)(suffix_ids)
        child_ids: list[uuid.UUID] = []
        seen: set[str] = set()
        for part in parts:
            if part.type != "subtask":
                continue
            raw = str((part.meta or {}).get("child_session_id", "") or "").strip()
            if not raw or raw in seen:
                continue
            seen.add(raw)
            try:
                child_ids.append(uuid.UUID(raw))
            except ValueError:
                continue
        return child_ids

    async def edit(
        self,
        session_id: uuid.UUID,
        *,
        message_id: uuid.UUID,
        prompt: str,
        **options: Unpack[EditOptions],
    ) -> HarnessMessage:
        """Edit a user message, drop the suffix, and rerun with *prompt*."""
        user_id = options.get("user_id")
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        ports = self.ports
        session = await sync_to_async(ports.conversations.get_session)(session_id)
        await sync_to_async(ports.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        SessionAccessService.require_user_promptable(session.parent_id)
        if ports.is_running(session.id):
            raise ConflictError(
                f"Harness session '{session.id}' already has an active run"
            )
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native"),
            owner_id=getattr(session, "created_by_id", None),
            user_id=user_id,
            message="Only the session owner may edit an external conversation",
        )
        await ports.ensure_external_attempt_reconciled(session, force=True)
        await self.prepare_edit(session, message_id, **options)
        return await ports.start_run(
            session,
            prompt.strip(),
            organization_id=options.get("organization_id") or session.organization_id,
            workspace_id=options.get("workspace_id") or str(session.workspace_id),
            user_id=user_id,
            skill_ids=options.get("skill_ids"),
            edit_message_id=message_id,
        )

    async def commit_edit(
        self,
        session: HarnessSession,
        suffix_ids: list[uuid.UUID],
        *,
        model: str,
        reasoning_effort: str,
    ) -> None:
        """Replace an admitted edit's suffix before its runner can start."""
        ports = self.ports
        child_ids = await self.suffix_child_ids(suffix_ids)
        for child_id in child_ids:
            aborted_child = await ports.abort_run(child_id)
            await ports.ensure_external_attempt_reconciled(aborted_child, force=True)
        harness_id = getattr(session, "harness_id", "native")
        restart_state = (
            {"provider_id": codex_provider(session.model, session.engine_state)}
            if harness_id == "codex"
            else {}
        )
        permission_ids, question_ids = await sync_to_async(
            ports.sessions.commit_message_edit
        )(
            session,
            suffix_ids=suffix_ids,
            child_ids=child_ids,
            options=EditedRunOptions(model, reasoning_effort, restart_state),
        )
        ports.interactions.cancel_waiters(permission_ids, question_ids)
        if harness_id != "native":
            session.external_session_id = ""
            session.engine_state = restart_state

    async def delete(self, session_id: uuid.UUID) -> None:
        """Delete a session only after external process ownership is settled."""
        ports = self.ports
        session = await sync_to_async(ports.conversations.get_session)(session_id)
        await sync_to_async(ports.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        if (
            session.parent_id is not None
            and getattr(session, "harness_id", "native") == "claude"
        ):
            parent = await sync_to_async(ports.sessions.get_by_id)(session.parent_id)
            if (
                parent is not None
                and getattr(parent, "harness_id", "native") == "claude"
            ):
                if ports.is_running(parent.id):
                    await ports.abort_run(parent.id)
                await ports.ensure_external_attempt_reconciled(parent, force=True)
        if ports.is_running(session.id):
            await ports.abort_run(session.id)
        # A closing attempt with unconfirmed runner cleanup must survive deletion.
        await ports.ensure_external_attempt_reconciled(session, force=True)
        deleted_ids = await sync_to_async(ports.sessions.list_descendant_ids)(
            session.id
        )
        owner_id = (
            await sync_to_async(ports.sessions.workspace_owner_id)(session.id)
            if session.parent_id is None
            else None
        )
        await sync_to_async(ports.sessions.delete)(session)
        # Deleting clears ``session.id``.
        ports.run_registry.clear_abort(str(session_id))
        ports.forget_run(str(session_id))
        # Deleted chats (and cascaded subagents) keep no Computer Use REPL.
        await session_hosts.close_sessions(deleted_ids, reason="chat_deleted")
        if session.parent_id is None:
            await ports.conversation_events.emit(session.workspace_id)
        if owner_id is not None:
            await sync_to_async(ports.conversation_events.deleted)(
                session_id, organization_id=session.organization_id, owner_id=owner_id
            )
