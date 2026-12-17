"""Provider, skill, ancestry and engine validation before run admission."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.agent_settings.service import SubagentConfigService
from apps.harness.contracts.runs import (
    DEFAULT_START_RUN_OPTIONS,
    ProviderCheck,
    StartRunOptions,
)
from apps.harness.engines.claude.runtime_state import validate_claude_skills
from apps.harness.models.sessions import HarnessSession, HarnessSessionStatus
from apps.harness.providers.model_ref import parse_model_ref
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.settings import SessionSettingsService
from apps.plugins.services.skill_documents import SkillPackage
from apps.plugins.services.skills import PluginSkillService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import AuthenticationError
from common.generated import realtime_frontend as frontend_events

from .settings_snapshot import RunSettingsSnapshot

log = structlog.get_logger(__name__)

EmitFn = Callable[[frontend_events.ServerEvent[Any], dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class RunPreparationPorts:
    """Authorization, engine readiness and immutable provider/skill selection."""

    accessor_factory: Callable[..., Any] | None
    available_session_skill_ids: Callable[..., Any]
    capture_provider_account_ids: Callable[..., Any]
    forget_run: Callable[..., Any]
    provider_turn_context: Callable[..., Any]
    remember_run: Callable[..., Any]
    reconcile_recovered_run: Callable[[uuid.UUID | str, uuid.UUID | str], None]
    resolve_engine_auth: Callable[..., Any]
    run_service_for_engine: Callable[..., Any]
    session_settings: SessionSettingsService
    sessions: type[HarnessSessionRepository]
    skills: PluginSkillService
    user_abort_requested: Callable[..., Any]
    validate_provider_for_run: Callable[..., Any]
    workspace_admission: WorkspaceAdmissionService


@dataclass(frozen=True)
class PreparedRun:
    """Validated inputs for one transactional admission."""

    session: HarnessSession
    prompt: str
    org_id: uuid.UUID
    workspace_id: str
    run_user_id: int | None
    scheduled: bool
    account_ids: dict[str, str]
    max_depth: int
    depth: int
    edit_message_id: uuid.UUID | None
    key: str
    engine_id: str
    inherited_context: dict[str, Any]
    skill_bodies: list[SkillPackage]
    edit_model: str
    edit_effort: str
    resolved_model: str
    resolved_provider: str


#: The inherited context has no provider-turn snapshot, so no owner to inherit.
_NO_SNAPSHOT_OWNER = object()


def _engine_id(session: HarnessSession) -> str:
    return (getattr(session, "harness_id", "native") or "native").strip()


@dataclass(frozen=True)
class _Request:
    """The run options and whose accounts and skills the run uses."""

    organization_id: uuid.UUID | None
    workspace_id: str
    #: Whose skills an explicit selection is validated for.
    user_id: int | None
    #: Whose provider accounts the run uses (a snapshot owner wins).
    run_user_id: int | None
    skill_ids: list[str] | None
    scheduled: bool
    account_ids: dict[str, str] | None
    max_depth: int | None
    edit_message_id: uuid.UUID | None

    @classmethod
    def from_options(
        cls, options: StartRunOptions, session: HarnessSession, snapshot_owner: object
    ) -> _Request:
        """Resolve the run user; subagents inherit their snapshot owner."""
        user_id = options.user_id
        run_user_id = user_id
        if snapshot_owner is not _NO_SNAPSHOT_OWNER:
            if (
                run_user_id is not None
                and snapshot_owner is not None
                and str(run_user_id) != str(snapshot_owner)
            ):
                raise AuthenticationError(
                    "Subagent provider accounts inherit their owner's snapshot"
                )
            run_user_id = snapshot_owner if isinstance(snapshot_owner, int) else None
        if _engine_id(session) == "codex":
            user_id = run_user_id
        account_ids = options.account_ids
        return cls(
            organization_id=options.organization_id,
            workspace_id=options.workspace_id,
            user_id=user_id,
            run_user_id=run_user_id,
            skill_ids=options.skill_ids,
            scheduled=options.scheduled,
            account_ids=dict(account_ids) if account_ids is not None else None,
            max_depth=options.max_depth,
            edit_message_id=options.edit_message_id,
        )


class RunPreparation:
    """Resolve and validate a run before reserving or persisting its turn."""

    def __init__(self, ports: RunPreparationPorts) -> None:
        self.ports = ports

    async def prepare(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions = DEFAULT_START_RUN_OPTIONS,
    ) -> PreparedRun:
        """Validate the request and capture its execution dependencies."""
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        captured_settings = RunSettingsSnapshot.capture(session)
        inherited_context = self.ports.provider_turn_context(session)
        request = _Request.from_options(
            options,
            session,
            inherited_context.get("initiated_by_id")
            if inherited_context.get("provider_turn_id")
            else _NO_SNAPSHOT_OWNER,
        )
        await self._admit_session(session, request)
        org_id = request.organization_id or session.organization_id
        account_ids = await self._account_ids(org_id, request, inherited_context)
        engine_id = _engine_id(session)
        if engine_id == "claude":
            await self._require_claude_account(org_id, request, account_ids)
        session = await self._sync_available_skills(session, request, org_id)
        captured_settings.retain_execution_settings(session)
        if engine_id == "claude":
            await self._validate_claude_skills(session, request, org_id)
        depth, max_depth = await self._depth(session, org_id, request.max_depth)
        session = await self._apply_skill_selection(session, request, org_id)
        captured_settings.retain_execution_settings(session)
        skill_bodies = await self._skill_bodies(session, request.user_id, org_id)
        # Provider validation may fill per-turn defaults in memory. Do not
        # turn Auto selections into persisted edit overrides.
        edit_model, edit_effort = session.model, session.reasoning_effort
        resolved_model = await sync_to_async(self.ports.validate_provider_for_run)(
            org_id,
            session,
            ProviderCheck(user_id=request.run_user_id, account_ids=account_ids),
        )
        resolved_provider, _ = parse_model_ref(resolved_model)
        return PreparedRun(
            session=session,
            prompt=prompt,
            org_id=org_id,
            workspace_id=request.workspace_id,
            run_user_id=request.run_user_id,
            scheduled=request.scheduled,
            account_ids=account_ids,
            max_depth=max_depth,
            depth=depth,
            edit_message_id=request.edit_message_id,
            key=str(session.id),
            engine_id=engine_id,
            inherited_context=inherited_context,
            skill_bodies=skill_bodies,
            edit_model=edit_model,
            edit_effort=edit_effort,
            resolved_model=resolved_model,
            resolved_provider=resolved_provider,
        )

    async def _admit_session(self, session: HarnessSession, request: _Request) -> None:
        """Index the run, honor a pending parent stop and settle stale state."""
        SessionAccessService.require_external_owner(
            engine_id=_engine_id(session),
            owner_id=getattr(session, "created_by_id", None),
            user_id=request.run_user_id,
        )
        self.ports.remember_run(session)
        # Parent stop already covers this session: do not spawn another run.
        if self.ports.user_abort_requested(session):
            self.ports.forget_run(str(session.id))
            raise asyncio.CancelledError()
        await sync_to_async(
            self.ports.workspace_admission.ensure_interactions_available
        )(session.workspace_id)
        if _engine_id(session) != "native":
            await self._recover_external_attempt(session)
        if str(session.status) != HarnessSessionStatus.IDLE.value:
            # Self-heal a stale busy flag: no live task exists, so a previous
            # run died without reaching its finally block (e.g. question
            # answered after the waiter was gone) and the session would
            # otherwise reject every new prompt with 409.
            log.warning(
                "harness_stale_busy_reset",
                session_id=str(session.id),
                status=str(session.status),
            )
            await sync_to_async(self.ports.sessions.mark_status)(
                session, HarnessSessionStatus.IDLE
            )
            session.status = HarnessSessionStatus.IDLE

    async def _recover_external_attempt(self, session: HarnessSession) -> None:
        """Recover an unresolved external attempt before a new one starts."""
        run_service = self.ports.run_service_for_engine()
        open_attempt = await sync_to_async(
            run_service.repository.get_open_for_session, thread_sensitive=True
        )(session.id)
        if open_attempt is None:
            return
        if (
            open_attempt.lease_id is not None
            and self.ports.accessor_factory is not None
        ):
            recovery_accessor = await self.ports.accessor_factory(
                str(session.workspace_id)
            )
            await run_service.prepare_session(session.id, recovery_accessor)
        else:
            # Without a lease, let RunOwnership apply its persisted staleness
            # window; do not create runner connectivity for a healthy run.
            await run_service.prepare_session(session.id, None)
        self.ports.reconcile_recovered_run(
            session.id, open_attempt.assistant_message_id
        )

    async def _account_ids(
        self,
        org_id: uuid.UUID,
        request: _Request,
        inherited_context: dict[str, Any],
    ) -> dict[str, str]:
        """Freeze the run's provider accounts: given, inherited or selected now."""
        if request.account_ids is not None:
            return request.account_ids
        inherited_ids = inherited_context.get("account_ids")
        if inherited_ids is not None:
            return dict(inherited_ids)
        if request.run_user_id is None:
            return {}
        captured = await sync_to_async(self.ports.capture_provider_account_ids)(
            org_id, request.run_user_id
        )
        return captured if captured is not None else {}

    async def _require_claude_account(
        self, org_id: uuid.UUID, request: _Request, account_ids: dict[str, str]
    ) -> None:
        selected_claude = account_ids.get("claude-agent")
        if not selected_claude:
            raise AuthenticationError(
                "No Claude Agent account is selected for this organization"
            )
        await sync_to_async(self.ports.resolve_engine_auth)(
            org_id, request.run_user_id, selected_claude
        )

    async def _sync_available_skills(
        self, session: HarnessSession, request: _Request, org_id: uuid.UUID
    ) -> HarnessSession:
        """Drop inherited skills that no longer resolve (edits commit later)."""
        if request.skill_ids is not None or not session.skill_ids:
            return session
        available = await sync_to_async(self.ports.available_session_skill_ids)(
            session, user_id=request.user_id, organization_id=org_id
        )
        if available == list(session.skill_ids):
            return session
        if request.edit_message_id is not None:
            # Edits commit session options only once admitted.
            session.skill_ids = available
            return session
        return await sync_to_async(self.ports.sessions.set_skill_ids)(
            session, available
        )

    async def _validate_claude_skills(
        self, session: HarnessSession, request: _Request, org_id: uuid.UUID
    ) -> None:
        effective_skill_ids = PluginSkillService.normalize_ids(
            request.skill_ids
            if request.skill_ids is not None
            else list(session.skill_ids or [])
        )
        if not effective_skill_ids:
            validate_claude_skills([])
            return
        if request.run_user_id is None:
            # Unreachable: Claude runs passed require_external_owner.
            raise AuthenticationError(
                "Only the session owner may use its external engine connection"
            )
        bodies = await sync_to_async(self.ports.skills.resolve_bodies)(
            effective_skill_ids, user_id=request.run_user_id, organization_id=org_id
        )
        validate_claude_skills(bodies)

    async def _depth(
        self, session: HarnessSession, org_id: uuid.UUID, max_depth: int | None
    ) -> tuple[int, int]:
        """Return the session's depth and the limit it must respect."""
        depth = await sync_to_async(self.ports.sessions.get_depth)(session.id)
        if max_depth is None:
            config = await sync_to_async(SubagentConfigService().get_or_default)(org_id)
            max_depth = config["max_depth"]
        if depth > max_depth:
            raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")
        return depth, max_depth

    async def _apply_skill_selection(
        self, session: HarnessSession, request: _Request, org_id: uuid.UUID
    ) -> HarnessSession:
        """Store an explicit skill selection (edits apply it in memory only)."""
        if request.skill_ids is None:
            return session
        if request.user_id is None:
            raise AuthenticationError("A user is required to validate selected skills")
        if request.edit_message_id is not None:
            session.skill_ids = PluginSkillService.normalize_ids(request.skill_ids)
            return session
        return await sync_to_async(self.ports.session_settings.update_skill_ids)(
            session.id,
            request.skill_ids,
            user_id=request.user_id,
            organization_id=org_id,
        )

    async def _skill_bodies(
        self, session: HarnessSession, user_id: int | None, org_id: uuid.UUID
    ) -> list[SkillPackage]:
        if not session.skill_ids:
            return []
        if user_id is None:
            raise AuthenticationError("A user is required to validate selected skills")
        return await sync_to_async(self.ports.skills.resolve_bodies)(
            list(session.skill_ids or []), user_id=user_id, organization_id=org_id
        )
