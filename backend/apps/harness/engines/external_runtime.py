"""Engine-specific dependencies for the common durable external run lifecycle."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Protocol, TypedDict, Unpack

from apps.harness.access.base import RuntimeArtifactDamagedError
from apps.harness.contracts.engine import EventNotStoredError
from apps.harness.contracts.handover import HandoverFailedError, HandoverStateError
from apps.harness.models.sessions import HarnessSession
from apps.harness.provider_accounts import chatgpt_credentials
from apps.harness.redaction import redact_text
from common.database_outages import outlast_outage, outlast_outage_sync
from common.exceptions import AuthenticationError

from .claude.errors import ClaudeTranscriptError
from .claude.session_store import HarnessClaudeSessionStore
from .codex.auth import CodexAuthConfiguration, resolve_codex_auth
from .codex.catalog import DEFAULT_CODEX_MODEL, codex_provider
from .codex.errors import CodexRecoveryError
from .codex.session_store import CodexSessionStore
from .connections import AuthConfiguration

#: Records that a provider turn used an account (revocation monitoring).
ProviderUseRecorder = Callable[[object, object], Awaitable[None]]
#: Resolves a user's Claude account authorization (organization, user, account).
ClaudeAuthResolver = Callable[[uuid.UUID, int | None, object], AuthConfiguration]


class RunIdentity(Protocol):
    """The durable run attempt that owns checkpoint writes."""

    @property
    def run_id(self) -> uuid.UUID | None:
        """Return the owned attempt's id."""
        ...

    @property
    def owner_token(self) -> uuid.UUID | None:
        """Return the fencing token of this owner."""
        ...


class ExternalRuntimeRequest(TypedDict):
    """What a durable external run supplies to resolve its engine runtime.

    Every key is required.
    """

    #: Records the provider account the run uses (required).
    register_provider_use: ProviderUseRecorder
    #: Resolves the Claude account's credentials (required).
    resolve_engine_auth: ClaudeAuthResolver
    #: External engine id, "claude" or "codex" (required).
    engine_id: str
    #: The run's session (required).
    session: HarnessSession
    #: Organization of the run (required).
    organization_id: uuid.UUID
    #: The run's captured context: accounts, initiator, provider turn (required).
    context: Mapping[str, Any]
    #: The durable run attempt this worker owns (required).
    ownership: RunIdentity
    #: Raises once this worker no longer owns the run (required).
    ensure_current: Callable[[], Awaitable[None]]


@dataclass
class ExternalRuntime:
    """Server-only dependencies; public state never includes engine options."""

    auth: AuthConfiguration | CodexAuthConfiguration = field(repr=False)
    session_store: HarnessClaudeSessionStore | CodexSessionStore
    default_model: str
    engine_options: dict[str, object] = field(repr=False)
    _secrets: list[str] = field(default_factory=list, repr=False, init=False)

    def remember_secrets(self, values: Iterable[str]) -> None:
        """Add credential values that diagnostics must never contain."""
        self._secrets.extend(values)

    def redact_error(self, error: object) -> str:
        """Bound and redact diagnostics before logging, never expose wire payloads."""
        return redact_text(str(error), self._secrets)[:1000]

    @staticmethod
    def recovery_message(error: object) -> str:
        """Only explicitly public recovery errors may reach the chat client."""
        if isinstance(
            error,
            (
                ClaudeTranscriptError,
                CodexRecoveryError,
                EventNotStoredError,
                HandoverFailedError,
                HandoverStateError,
                RuntimeArtifactDamagedError,
            ),
        ):
            return str(error)
        return ""


def _initiator(context: Mapping[str, Any]) -> int | None:
    """Return the id of the user who started the run, if recorded."""
    value = context.get("initiated_by_id")
    return value if isinstance(value, int) else None


def _required_user(user_id: int | None) -> int:
    """Return *user_id*; Codex credentials always belong to a user."""
    if user_id is None:
        raise AuthenticationError("A user is required for Codex authorization")
    return user_id


async def _claude_runtime(request: ExternalRuntimeRequest) -> ExternalRuntime:
    """Resolve the captured Claude account and its transcript store."""
    context, session = request["context"], request["session"]
    account_id = dict(context.get("account_ids") or {}).get("claude-agent")
    await request["register_provider_use"](context.get("provider_turn_id"), account_id)
    auth = await outlast_outage_sync(
        request["resolve_engine_auth"],
        request["organization_id"],
        _initiator(context),
        account_id,
    )
    runtime = ExternalRuntime(
        auth=auth,
        session_store=HarnessClaudeSessionStore(
            session_id=session.id,
            external_session_id=session.external_session_id or "",
            project_key="",
        ),
        default_model="sonnet",
        engine_options={"auth_env": auth.secret_env},
    )
    runtime.remember_secrets([auth.token])
    return runtime


@dataclass
class _CapturedCodexAccount:
    """Refreshes only the answer's captured account, never a new selection."""

    request: ExternalRuntimeRequest
    runtime: ExternalRuntime
    auth: CodexAuthConfiguration
    user_id: int

    async def refresh(self) -> CodexAuthConfiguration:
        """Return fresh ChatGPT tokens after the provider rejected the current ones."""
        request = self.request
        await request["ensure_current"]()
        await request["register_provider_use"](
            request["context"].get("provider_turn_id"), str(self.auth.connection_id)
        )
        credentials = await chatgpt_credentials.get_fresh_workspace_chatgpt_credentials(
            request["organization_id"],
            self.user_id,
            self.auth.connection_id,
            rejected_access_token=str(self.auth.credentials.get("access") or ""),
        )
        await request["ensure_current"]()
        self.auth = replace(self.auth, credentials=credentials)
        self.runtime.auth = self.auth
        self.runtime.remember_secrets(str(value) for value in credentials.values())
        return self.auth


async def _codex_runtime(request: ExternalRuntimeRequest) -> ExternalRuntime:
    """Resolve the captured Codex account, fresh tokens and checkpoint store."""
    context, session = request["context"], request["session"]
    organization_id, user_id = request["organization_id"], _initiator(context)
    accounts: dict[str, Any] = dict(context.get("account_ids") or {})
    provider_id = codex_provider(session.model, session.engine_state)
    await request["register_provider_use"](
        context.get("provider_turn_id"), accounts.get(provider_id)
    )
    auth = await outlast_outage_sync(
        resolve_codex_auth, organization_id, user_id, accounts, session.model
    )
    user = _required_user(user_id)
    if provider_id == "chatgpt":
        credentials = await outlast_outage(
            partial(
                chatgpt_credentials.get_fresh_workspace_chatgpt_credentials,
                organization_id,
                user,
                auth.connection_id,
            )
        )
        auth = replace(auth, credentials=credentials)
    await request["ensure_current"]()
    ownership = request["ownership"]
    runtime = ExternalRuntime(
        auth=auth,
        session_store=CodexSessionStore(
            session_id=session.id,
            external_session_id=session.external_session_id or "",
            run_id=ownership.run_id,
            owner_token=ownership.owner_token,
        ),
        default_model=DEFAULT_CODEX_MODEL,
        engine_options={"auth": auth},
    )
    runtime.remember_secrets(str(value) for value in auth.credentials.values())
    account = _CapturedCodexAccount(request, runtime, auth, user)
    runtime.engine_options["refresh_auth"] = account.refresh
    return runtime


_RUNTIMES: dict[str, Callable[[ExternalRuntimeRequest], Awaitable[ExternalRuntime]]] = {
    "claude": _claude_runtime,
    "codex": _codex_runtime,
}


async def prepare_external_runtime(
    **request: Unpack[ExternalRuntimeRequest],
) -> ExternalRuntime:
    """Resolve one captured account and its engine's authoritative state adapter."""
    prepare = _RUNTIMES.get(request["engine_id"])
    if prepare is None:
        raise ValueError(f"Unsupported external harness {request['engine_id']!r}")
    return await prepare(request)
