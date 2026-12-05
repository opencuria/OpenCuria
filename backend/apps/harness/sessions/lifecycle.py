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

from apps.harness.agent_settings.service import AgentConfigService
from apps.harness.agents.definitions import get_agent, normalize_mode
from apps.harness.contracts.runs import EditOptions, NewSessionRequest
from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.providers.models_catalog import normalize_reasoning_effort
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import (
    EditedRunOptions,
    HarnessSessionRepository,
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


class SessionLifecycle:
    """Create, edit and delete sessions."""

    def __init__(self, ports: SessionLifecyclePorts) -> None:
        self.ports = ports

    def create(self, **request: Unpack[NewSessionRequest]) -> HarnessSession:
        """Create a session row (prompt persisted on run start)."""
        workspace_id = request["workspace_id"]
        organization_id = request["organization_id"]
        prompt = request["prompt"]
        agent_name = request.get("agent_name", "build")
        mode = request.get("mode", "build")
        model = request.get("model", "")
        reasoning_effort = request.get("reasoning_effort", "")
        title = request.get("title", "")
        parent_id = request.get("parent_id")
        skill_ids = request.get("skill_ids")
        user_id = request.get("user_id")
        harness_id = request.get("harness_id", "native")
        connection_id = request.get("connection_id")
        self.ports.workspace_admission.ensure_interactions_available(workspace_id)
        if parent_id is not None:
            parent_session = self.ports.conversations.get_session(parent_id)
            harness_id = getattr(parent_session, "harness_id", "native") or "native"
            if (
                parent_session.workspace_id != workspace_id
                or parent_session.organization_id != organization_id
            ):
                raise ValueError(
                    "Child sessions must share their parent workspace and organization"
                )
            if harness_id in {"claude", "codex"}:
                created_by_id = getattr(parent_session, "created_by_id", None)
                if user_id is not None and str(user_id) != str(created_by_id):
                    raise AuthenticationError(
                        "External child sessions inherit their owner's scope"
                    )
                if created_by_id is None:
                    raise AuthenticationError(
                        "External child sessions require an owner"
                    )
                user_id = created_by_id
                connection_id = None
                if harness_id == "codex":
                    model = model or parent_session.model
                    if skill_ids is None:
                        skill_ids = list(parent_session.skill_ids or [])
        from apps.harness.engines.catalog import (
            DEFAULT_CLAUDE_EFFORT,
            DEFAULT_CLAUDE_MODEL,
            ENGINE_IDS,
            normalize_claude_effort,
            normalize_claude_model,
        )

        engine_id = (harness_id or "native").strip().lower()
        if engine_id not in ENGINE_IDS:
            raise ValueError(f"Unknown harness engine {harness_id!r}")
        normalized_mode = normalize_mode(mode or "build")
        requested = (agent_name or "").strip().lower()
        if engine_id in {"claude", "codex"} and requested in {
            "title",
            "summary",
            "compaction",
        }:
            raise ValueError(f"{engine_id} engine cannot use hidden harness agents")
        # Root sessions: agent_name follows mode (plan|build). Child sessions
        # honor subagent agent_name while keeping parent plan|build mode.
        resolved_agent = normalized_mode
        if parent_id is not None and requested:
            definition = get_agent(requested)
            if definition.mode == "hidden":
                raise ValueError(
                    f"Agent '{requested}' cannot be used as a subagent child"
                )
            if definition.mode == "subagent":
                resolved_agent = requested
        get_agent(resolved_agent)  # raises KeyError for unknown agents
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        normalized_skills = PluginSkillService.normalize_ids(skill_ids)
        if normalized_skills and user_id is not None:
            self.ports.skills.resolve_bodies(
                normalized_skills,
                user_id=user_id,
                organization_id=organization_id,
            )
        codex_provider_id = None
        if engine_id == "codex":
            from apps.harness.engines.service import EngineCatalogService

            if user_id is None:
                raise AuthenticationError("A user is required for Codex authorization")
            parent_provider = (
                codex_provider(parent_session.model, parent_session.engine_state)
                if parent_id is not None
                else None
            )
            inherited = (
                self.ports.provider_turn_context(parent_session) if parent_id else {}
            )
            model, reasoning_effort = EngineCatalogService().validate_codex_config(
                organization_id,
                user_id,
                model,
                reasoning_effort,
                provider=parent_provider,
                account_ids=inherited.get("account_ids"),
            )
            codex_provider_id = codex_provider(model)
        normalized_effort = (
            normalize_claude_effort(reasoning_effort or DEFAULT_CLAUDE_EFFORT)
            if engine_id == "claude"
            else reasoning_effort
            if engine_id == "codex"
            else normalize_reasoning_effort(reasoning_effort)
        )
        normalized_model = (
            normalize_claude_model(model or DEFAULT_CLAUDE_MODEL)
            if engine_id == "claude"
            else (model or "").strip()
        )
        if engine_id == "native" and not normalized_effort:
            # Fall back to the AgentConfig fixed effort of the resolved agent
            # (inherit-mode leaves "" so the caller decides).
            try:
                defaults = AgentConfigService().defaults_for(
                    organization_id, resolved_agent
                )
                if not defaults["inherit_model"]:
                    normalized_effort = normalize_reasoning_effort(defaults["effort"])
            except Exception:
                normalized_effort = ""
        session_kwargs: dict[str, Any] = {
            "workspace_id": workspace_id,
            "organization_id": organization_id,
            "title": title or title_from_prompt(prompt),
            "mode": normalized_mode,
            "agent_name": resolved_agent,
            "model": normalized_model,
            "reasoning_effort": normalized_effort,
            "parent_id": parent_id,
            "skill_ids": normalized_skills,
        }
        if engine_id != "native":
            if user_id is None:
                raise AuthenticationError("An engine provider account is required")
            if engine_id == "codex":
                if connection_id is not None:
                    raise ValueError(
                        "Codex uses the selected provider account, not connection_id"
                    )
            else:
                from apps.harness.provider_accounts.service import (
                    ProviderAccountService,
                )

                accounts = ProviderAccountService()
                if connection_id is not None:
                    account = accounts.get_account(
                        organization_id, user_id, connection_id
                    )
                    if account.provider != "claude-agent":
                        raise NotFoundError("ProviderAccount", str(connection_id))
                else:
                    account = accounts.selected_accounts(organization_id, user_id).get(
                        "claude-agent"
                    )
                if account is None:
                    raise NotFoundError("ProviderAccount", str(user_id))
            session_kwargs.update(
                harness_id=engine_id,
                created_by_id=user_id,
                external_session_id="",
                engine_state={"provider_id": codex_provider_id}
                if codex_provider_id
                else {},
            )
        if user_id is not None:
            session_kwargs["created_by_id"] = user_id
        session = self.ports.sessions.create(**session_kwargs)
        log.info("harness_session_created", session_id=str(session.id))
        if session.parent_id is None:
            self.ports.conversation_events.emit_sync(session.workspace_id)
        return session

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
        *,
        message_id: uuid.UUID,
        mode: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        skill_ids: list[str] | None = None,
        organization_id: uuid.UUID | None = None,
        user_id: int | None = None,
    ) -> None:
        """Validate an edit's options and apply them to the unsaved *session*.

        Run admission owns the fence and commits the edit only after all
        prerequisites (including provider-turn admission) have succeeded.
        """
        owner_id = getattr(session, "created_by_id", None)
        normalized_mode = None
        normalized_model = None
        normalized_effort = None
        if mode is not None and mode.strip():
            normalized_mode = normalize_mode(mode)
        if model is not None and model.strip():
            normalized_model = model.strip()
            if getattr(session, "harness_id", "native") == "claude":
                from apps.harness.engines.catalog import normalize_claude_model

                normalized_model = normalize_claude_model(normalized_model)
        if getattr(session, "harness_id", "native") == "codex":
            normalized_model, normalized_effort = await sync_to_async(
                self.ports.session_settings.validate_codex_config
            )(
                session,
                normalized_model or session.model,
                reasoning_effort
                if reasoning_effort is not None
                else session.reasoning_effort,
            )
        if (
            getattr(session, "harness_id", "native") != "codex"
            and reasoning_effort is not None
            and reasoning_effort.strip()
        ):
            if getattr(session, "harness_id", "native") == "claude":
                from apps.harness.engines.catalog import normalize_claude_effort

                normalized_effort = normalize_claude_effort(reasoning_effort)
            else:
                normalized_effort = normalize_reasoning_effort(reasoning_effort)
        if getattr(session, "harness_id", "native") == "claude":
            await sync_to_async(self.ports.resolve_engine_auth)(
                session.organization_id,
                owner_id,
                None,
            )
        effective_skill_ids = (
            PluginSkillService.normalize_ids(skill_ids)
            if skill_ids is not None
            else await sync_to_async(self.available_skill_ids)(
                session,
                user_id=user_id,
                organization_id=organization_id or session.organization_id,
            )
        )
        claude_session = getattr(session, "harness_id", "native") == "claude"
        if (
            claude_session
            or getattr(session, "harness_id", "native") == "codex"
            or skill_ids is not None
        ):
            if user_id is None and (effective_skill_ids or skill_ids is not None):
                raise AuthenticationError(
                    "A user is required to validate selected skills"
                )
            effective_skill_bodies: list[str] = []
            if user_id is not None:
                resolve_bodies = sync_to_async(self.ports.skills.resolve_bodies)
                effective_skill_bodies = await resolve_bodies(
                    effective_skill_ids,
                    user_id=user_id,
                    organization_id=organization_id or session.organization_id,
                )
            if getattr(session, "harness_id", "native") == "claude":
                from apps.harness.engines.claude.runtime_state import (
                    validate_claude_skills,
                )

                validate_claude_skills(effective_skill_bodies)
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
        mode = options.get("mode")
        model = options.get("model")
        reasoning_effort = options.get("reasoning_effort")
        skill_ids = options.get("skill_ids")
        organization_id = options.get("organization_id")
        workspace_id = options.get("workspace_id", "")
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
        await self.prepare_edit(
            session,
            message_id=message_id,
            mode=mode,
            model=model,
            reasoning_effort=reasoning_effort,
            skill_ids=skill_ids,
            organization_id=organization_id,
            user_id=user_id,
        )
        return await ports.start_run(
            session,
            prompt.strip(),
            organization_id=organization_id or session.organization_id,
            workspace_id=workspace_id or str(session.workspace_id),
            user_id=user_id,
            skill_ids=skill_ids,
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
