"""Factories for engines used by the persistent harness service."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Required, TypedDict, Unpack

from claude_agent_sdk.types import SessionStore

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.contracts.engine import HarnessEngine
from apps.harness.native.provider_steps import ModelBinding, ModelResolver
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import ChatOptions
from apps.harness.tools.base import ToolRegistry

from .claude.engine import ClaudeEngine, ClaudeSession
from .codex.auth import AuthRefresh, CodexAuthConfiguration
from .codex.engine import CodexEngine
from .codex.session_store import CheckpointStore
from .codex.turn import CodexSession
from .shared.observers import (
    BindingCallback,
    ChildEventCallback,
    EmitCallback,
    EngineObservers,
    OwnerCallback,
)

EngineFactory = Callable[..., HarnessEngine]


class _EngineOptions(TypedDict, total=False):
    """Ports every engine accepts."""

    #: Tool registry of the run (required).
    tools: Required[ToolRegistry]
    #: Receives the engine's events; absent: None (dropped).
    emit: EmitCallback | None


class NativeEngineOptions(_EngineOptions, total=False):
    """Options of the built-in harness loop (the workspace is optional)."""

    #: Workspace of the run; absent: None (no workspace tools).
    accessor: WorkspaceAccessor
    #: Resolves the run's model and provider (required).
    model_resolver: Required[ModelResolver]
    #: Provider request options; absent or None: ChatOptions().
    chat_options: ChatOptions | None


class _ExternalEngineOptions(_EngineOptions, total=False):
    """Options of the CLI engines that continue an external transcript."""

    #: Workspace the CLI runs in (required).
    accessor: Required[WorkspaceAccessor]
    #: Transcript to continue; absent: "" (a new one).
    external_session_id: str
    #: Saved engine state; absent: None.
    engine_state: Mapping[str, object] | None
    #: Receives the new transcript binding; absent: None.
    on_binding: BindingCallback | None
    #: Receives subagent events; absent: None.
    on_child_event: ChildEventCallback | None
    #: Receives process ownership changes; absent: None.
    on_owner: OwnerCallback | None
    #: Permission evaluator of the run; absent: None (engine default).
    evaluator: PermissionEvaluator | None
    #: Reasoning effort; absent: "high" (Claude) or "low" (Codex).
    effort: str


class ClaudeEngineOptions(_ExternalEngineOptions, total=False):
    """Options of the Claude Code engine."""

    #: Credential environment of the CLI; absent or None: {}.
    auth_env: Mapping[str, str] | None
    #: Transcript store; absent: None.
    session_store: SessionStore | None


class CodexEngineOptions(_ExternalEngineOptions, total=False):
    """Options of the Codex engine."""

    #: Account credentials of the run (required).
    auth: Required[CodexAuthConfiguration]
    #: Refreshes rejected credentials; absent: None.
    refresh_auth: AuthRefresh | None
    #: Checkpoint store; absent: None.
    session_store: CheckpointStore | None


def _observers(options: _ExternalEngineOptions) -> EngineObservers:
    """Return the harness callbacks of an external engine's options."""
    return EngineObservers(
        emit=options.get("emit"),
        on_binding=options.get("on_binding"),
        on_child_event=options.get("on_child_event"),
        on_owner=options.get("on_owner"),
    )


def _create_native_engine(**options: Unpack[NativeEngineOptions]) -> HarnessEngine:
    """Construct the built-in harness loop with its existing ports."""
    return HarnessRunner(
        models=ModelBinding(
            options["model_resolver"], options.get("chat_options") or ChatOptions()
        ),
        tools=options["tools"],
        accessor=options.get("accessor"),
        emit=options.get("emit"),
    )


def _create_claude_engine(**options: Unpack[ClaudeEngineOptions]) -> HarnessEngine:
    """Construct Claude with only the ports its adapter supports."""
    return ClaudeEngine(
        tools=options["tools"],
        accessor=options["accessor"],
        session=ClaudeSession(
            auth_env=options.get("auth_env") or {},
            external_session_id=options.get("external_session_id", ""),
            session_store=options.get("session_store"),
            engine_state=options.get("engine_state"),
            effort=options.get("effort", "high"),
        ),
        observers=_observers(options),
        evaluator=options.get("evaluator"),
    )


def _create_codex_engine(**options: Unpack[CodexEngineOptions]) -> HarnessEngine:
    """Construct Codex; credentials remain server-side."""
    return CodexEngine(
        tools=options["tools"],
        accessor=options["accessor"],
        session=CodexSession(
            auth=options["auth"],
            refresh_auth=options.get("refresh_auth"),
            external_session_id=options.get("external_session_id", ""),
            engine_state=options.get("engine_state"),
            session_store=options.get("session_store"),
            effort=options.get("effort", "low"),
        ),
        observers=_observers(options),
        evaluator=options.get("evaluator"),
    )


class DefaultEngineRegistry:
    """Create engines from a name-to-factory registry."""

    def __init__(self) -> None:
        self._factories: dict[str, EngineFactory] = {}
        self.register("native", _create_native_engine)
        self.register("claude", _create_claude_engine)
        self.register("codex", _create_codex_engine)

    @staticmethod
    def _normalize_name(name: str) -> str:
        """Normalize and validate an engine registration name."""
        normalized = name.strip().lower()
        if not normalized or any(character.isspace() for character in normalized):
            raise ValueError("Engine name must be a non-empty token")
        return normalized

    def register(self, name: str, factory: EngineFactory) -> None:
        """Register a factory; duplicate normalized names are rejected."""
        normalized = self._normalize_name(name)
        if not callable(factory):
            raise TypeError("Engine factory must be callable")
        if normalized in self._factories:
            raise ValueError(f"Harness engine {normalized!r} is already registered")
        self._factories[normalized] = factory

    def create(self, harness_id: str, **kwargs: object) -> HarnessEngine:
        """Create a registered engine, passing its factory-specific options."""
        engine_id = self._normalize_name(harness_id or "native")
        try:
            factory = self._factories[engine_id]
        except KeyError:
            raise ValueError(f"Unknown harness engine {harness_id!r}") from None
        return factory(**kwargs)


def default_engine_registry() -> DefaultEngineRegistry:
    """Return a registry of the built-in engines."""
    return DefaultEngineRegistry()


__all__ = ["DefaultEngineRegistry", "default_engine_registry"]
