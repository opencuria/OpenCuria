"""Tests for resolving the captured account and state store of external engine runs."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any, cast

import pytest
from django.db import OperationalError

from apps.harness.access.base import RunnerAccessorError, RuntimeArtifactDamagedError
from apps.harness.contracts.engine import EventNotStoredError
from apps.harness.contracts.handover import HandoverFailedError, HandoverStateError
from apps.harness.engines import external_runtime
from apps.harness.engines.claude.errors import ClaudeTranscriptError
from apps.harness.engines.claude.session_store import HarnessClaudeSessionStore
from apps.harness.engines.codex.auth import CodexAuthConfiguration
from apps.harness.engines.codex.errors import CodexRecoveryError
from apps.harness.engines.codex.session_store import CodexSessionStore
from apps.harness.engines.connections import AuthConfiguration
from apps.harness.engines.external_runtime import (
    ExternalRuntime,
    prepare_external_runtime,
)
from apps.harness.models.sessions import HarnessSession
from apps.harness.provider_accounts import chatgpt_credentials
from common.database_outages import outlast_outage
from common.exceptions import AuthenticationError

ORG = uuid.UUID(int=7)
CLAUDE_ACCOUNT = "11111111-1111-1111-1111-111111111111"
CODEX_CONNECTION = uuid.UUID(int=9)
EXTERNAL = "22222222-2222-2222-2222-222222222222"


class Ownership:
    run_id = uuid.UUID(int=3)
    owner_token = uuid.UUID(int=4)


class Run:
    """Records what the runtime asks of the durable run."""

    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []
        self.lost = False

    async def register_use(self, turn: object, account: object) -> None:
        self.log.append(("use", turn, account))

    async def ensure_current(self) -> None:
        self.log.append(("current",))
        if self.lost:
            raise RuntimeError("run moved to another worker")

    def resolve_claude(
        self, organization_id: uuid.UUID, user_id: int | None, account: object
    ) -> AuthConfiguration:
        self.log.append(("resolve", organization_id, user_id, account))
        return AuthConfiguration(auth_type="api_token", token="claude-secret-token")

    async def prepare(
        self, engine_id: str, session: HarnessSession, context: dict[str, Any]
    ) -> ExternalRuntime:
        return await prepare_external_runtime(
            register_provider_use=self.register_use,
            resolve_engine_auth=self.resolve_claude,
            engine_id=engine_id,
            session=session,
            organization_id=ORG,
            context=context,
            ownership=Ownership(),
            ensure_current=self.ensure_current,
        )


def _session(model: str = "sonnet", external: str = EXTERNAL) -> HarnessSession:
    return HarnessSession(
        id=uuid.uuid4(), model=model, external_session_id=external, engine_state={}
    )


def _context(**accounts: str) -> dict[str, Any]:
    return {
        "account_ids": accounts,
        "initiated_by_id": 5,
        "provider_turn_id": "turn-1",
    }


async def test_unknown_engines_are_refused() -> None:
    with pytest.raises(ValueError, match="Unsupported external harness 'native'"):
        await Run().prepare("native", _session(), _context())


async def test_claude_runs_use_the_captured_account() -> None:
    run = Run()
    session = _session(external=f" {EXTERNAL} ")
    runtime = await run.prepare(
        "claude", session, _context(**{"claude-agent": CLAUDE_ACCOUNT})
    )
    assert run.log == [
        ("use", "turn-1", CLAUDE_ACCOUNT),
        ("resolve", ORG, 5, CLAUDE_ACCOUNT),
    ]
    assert runtime.default_model == "sonnet"
    assert runtime.engine_options == {
        "auth_env": {"ANTHROPIC_API_KEY": "claude-secret-token"}
    }
    store = runtime.session_store
    assert isinstance(store, HarnessClaudeSessionStore)
    assert (store.session_id, store.external_session_id) == (session.id, EXTERNAL)
    assert runtime.redact_error("failed with claude-secret-token") == (
        "failed with [redacted]"
    )
    assert "claude-secret-token" not in repr(runtime)


async def test_an_unrecorded_initiator_resolves_without_a_user() -> None:
    run = Run()
    context = {**_context(), "initiated_by_id": "5"}
    await run.prepare("claude", _session(), context)
    assert run.log[-1] == ("resolve", ORG, None, None)


def _codex_auth(provider: str, **credentials: str) -> CodexAuthConfiguration:
    return CodexAuthConfiguration(provider, CODEX_CONNECTION, credentials)


def _access(runtime: ExternalRuntime) -> str:
    auth = runtime.auth
    assert isinstance(auth, CodexAuthConfiguration)
    return auth.credentials["access"]


def _refresher(
    runtime: ExternalRuntime,
) -> Callable[[], Awaitable[CodexAuthConfiguration]]:
    refresh = runtime.engine_options["refresh_auth"]
    assert callable(refresh)
    return cast("Callable[[], Awaitable[CodexAuthConfiguration]]", refresh)


async def test_codex_api_key_runs_resolve_the_snapshot(monkeypatch) -> None:
    resolved: list[tuple[Any, ...]] = []

    def resolve(organization_id, user_id, accounts, model):
        resolved.append((organization_id, user_id, accounts, model))
        return _codex_auth("openrouter", api_key="router-secret")

    async def never(*args: object, **kwargs: object) -> dict[str, str]:
        raise AssertionError("API keys are never refreshed")

    monkeypatch.setattr(external_runtime, "resolve_codex_auth", resolve)
    monkeypatch.setattr(
        chatgpt_credentials, "get_fresh_workspace_chatgpt_credentials", never
    )
    run = Run()
    session = _session("openrouter/vendor/coder")
    runtime = await run.prepare("codex", session, _context(openrouter="acct-r"))
    assert resolved == [(ORG, 5, {"openrouter": "acct-r"}, session.model)]
    assert run.log == [("use", "turn-1", "acct-r"), ("current",)]
    store = runtime.session_store
    assert isinstance(store, CodexSessionStore)
    assert (store.session_id, store.external_session_id) == (session.id, EXTERNAL)
    assert (store.run_id, store.owner_token) == (
        Ownership.run_id,
        Ownership.owner_token,
    )
    assert runtime.default_model == "chatgpt/gpt-6.3-astra"
    assert runtime.engine_options["auth"] is runtime.auth
    assert callable(runtime.engine_options["refresh_auth"])
    assert runtime.redact_error("echo router-secret") == "echo [redacted]"


@pytest.mark.parametrize("engine", ["claude", "codex"])
async def test_a_run_that_starts_waits_for_the_database(monkeypatch, engine) -> None:
    answers = [
        OperationalError("the database is starting up"),
        AuthConfiguration(auth_type="api_token", token="secret")
        if engine == "claude"
        else _codex_auth("openrouter", api_key="secret"),
    ]

    def resolve(*_account: object) -> AuthConfiguration | CodexAuthConfiguration:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    monkeypatch.setattr(external_runtime, "resolve_codex_auth", resolve)
    run = Run()
    monkeypatch.setattr(run, "resolve_claude", resolve)
    runtime = await run.prepare(engine, _session("openrouter/vendor/coder"), _context())
    assert runtime.redact_error("secret") == "[redacted]"
    assert not answers


async def test_chatgpt_runs_start_with_fresh_tokens_and_refresh_the_same_account(
    monkeypatch,
) -> None:
    refreshed: list[tuple[Any, ...]] = []

    async def fresh(organization_id, user_id, connection, **kwargs):
        refreshed.append((organization_id, user_id, connection, kwargs))
        access = "preflight-access" if len(refreshed) == 1 else "refreshed-access"
        return {"access": access, "refresh": "r", "account_id": "acct"}

    monkeypatch.setattr(
        external_runtime,
        "resolve_codex_auth",
        lambda *args: _codex_auth("chatgpt", access="stale-access", refresh="r"),
    )
    monkeypatch.setattr(
        chatgpt_credentials, "get_fresh_workspace_chatgpt_credentials", fresh
    )
    run = Run()
    runtime = await run.prepare(
        "codex", _session("chatgpt/gpt-6.1-sol"), _context(chatgpt="acct-c")
    )
    assert refreshed == [(ORG, 5, CODEX_CONNECTION, {})]
    assert _access(runtime) == "preflight-access"
    run.log.clear()
    auth = await _refresher(runtime)()
    assert refreshed[-1] == (
        ORG,
        5,
        CODEX_CONNECTION,
        {"rejected_access_token": "preflight-access"},
    )
    assert run.log == [
        ("current",),
        ("use", "turn-1", str(CODEX_CONNECTION)),
        ("current",),
    ]
    assert runtime.auth is auth
    assert auth.credentials["access"] == "refreshed-access"
    assert runtime.redact_error("refreshed-access preflight-access") == (
        "[redacted] [redacted]"
    )


async def test_fresh_tokens_wait_for_the_database(monkeypatch) -> None:
    outages = [OperationalError("terminating connection")]

    async def fresh(*_account: object) -> dict[str, str]:
        if outages:
            raise outages.pop()
        return {"access": "fresh-access", "refresh": "r", "account_id": "acct"}

    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    monkeypatch.setattr(
        external_runtime,
        "resolve_codex_auth",
        lambda *args: _codex_auth("chatgpt", access="stale-access", refresh="r"),
    )
    monkeypatch.setattr(
        chatgpt_credentials, "get_fresh_workspace_chatgpt_credentials", fresh
    )
    runtime = await Run().prepare(
        "codex", _session("chatgpt/gpt-6.1-sol"), _context(chatgpt="acct-c")
    )
    assert _access(runtime) == "fresh-access"


async def test_a_lost_run_never_uses_refreshed_tokens(monkeypatch) -> None:
    run = Run()
    answers = iter(["preflight", "too-late"])

    async def fresh(*args: object, **kwargs: object) -> dict[str, str]:
        access = next(answers)
        # The run moves to another worker while the refresh is in flight.
        run.lost = access == "too-late"
        return {"access": access, "refresh": "r", "account_id": "acct"}

    monkeypatch.setattr(
        external_runtime,
        "resolve_codex_auth",
        lambda *args: _codex_auth("chatgpt", access="a", refresh="r"),
    )
    monkeypatch.setattr(
        chatgpt_credentials, "get_fresh_workspace_chatgpt_credentials", fresh
    )
    runtime = await run.prepare(
        "codex", _session("chatgpt/gpt-6.1-sol"), _context(chatgpt="acct-c")
    )
    with pytest.raises(RuntimeError, match="another worker"):
        await _refresher(runtime)()
    assert _access(runtime) == "preflight"


def test_diagnostics_are_bounded_and_recovery_errors_public_only() -> None:
    runtime = ExternalRuntime(
        auth=AuthConfiguration(auth_type="api_token", token="t"),
        session_store=HarnessClaudeSessionStore(session_id=uuid.uuid4()),
        default_model="sonnet",
        engine_options={},
    )
    assert len(runtime.redact_error("x" * 5000)) == 1000
    assert runtime.recovery_message(CodexRecoveryError("Start a new chat")) == (
        "Start a new chat"
    )
    transcript = ClaudeTranscriptError("transcript missing")
    assert runtime.recovery_message(transcript) == str(transcript)
    damaged = RuntimeArtifactDamagedError("claude-agent")
    assert runtime.recovery_message(damaged) == str(damaged)
    for failure in (
        EventNotStoredError("tool_completed"),
        HandoverFailedError("its state could not be stored"),
        HandoverStateError(),
    ):
        assert runtime.recovery_message(failure) == str(failure) != ""
    assert runtime.recovery_message(RuntimeError("internal detail")) == ""
    assert runtime.recovery_message(RunnerAccessorError("runner detail")) == ""


async def test_codex_runs_need_the_initiating_user() -> None:
    run = Run()
    context = {**_context(openrouter="acct-r"), "initiated_by_id": None}
    with pytest.raises(AuthenticationError, match="A user is required"):
        await run.prepare("codex", _session("openrouter/vendor/coder"), context)
