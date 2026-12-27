"""A barrier in front of the next step of a running Codex turn.

Codex runs command hooks before it asks its model and before it carries out a
call, and waits for them. A hold is such a hook; it waits as long as its marker
file exists. The running app-server gets it only while a turn is to leave, so
ordinary turns run without hooks. A call that passed the hook before is
unaffected: it is reported a moment later.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

import structlog

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.json_types import dict_items

from .protocol import CodexRPCError, Message
from .session_store import state_action

log = structlog.get_logger(__name__)

#: The hooks a hold is made of, by the step they stand in front of.
REQUEST = "PreModelRequest"
CALL = "PreToolUse"

NOTHING: frozenset[str] = frozenset()
REQUESTS = frozenset({REQUEST})
EVERYTHING = frozenset({REQUEST, CALL})

#: Seconds a hook may wait. A hold is lifted or its turn gone long before.
_HOOK_TIMEOUT = 86400
#: Seconds between attempts to lift a hold while the workspace does not answer.
_RETRY_SECONDS = 1.0


class ConfigurationRpc(Protocol):
    """The protocol call that changes a running app-server."""

    async def request(self, method: str, params: Message) -> Message:
        """Await one correlated reply."""
        ...


@dataclass(frozen=True)
class _Held:
    """One step that waits in front of the hold."""

    thread: str
    kind: str
    call_id: str


class TurnHold:
    """Keeps the turns of one app-server from beginning anything new.

    Its calls to the app-server must not be cancelled: an unanswered one ends
    the protocol.
    """

    def __init__(
        self, rpc: ConfigurationRpc, accessor: WorkspaceAccessor, home: str, cwd: str
    ) -> None:
        """Hold the app-server behind *rpc*; *cwd* is its own directory."""
        self._rpc, self._accessor = rpc, accessor
        self._home, self._cwd = home, cwd
        self._shell = guest_of(accessor).native_shell
        #: The steps that are kept from beginning.
        self.placed = NOTHING
        #: This app-server does not take a hold, so its turns cannot pause.
        self.refused = False
        self._number = 0
        self._token = ""
        self._since = 0.0
        self._waiting: dict[str, _Held] = {}

    @property
    def age(self) -> float:
        """Seconds since nothing new passes the hold."""
        return asyncio.get_running_loop().time() - self._since

    def holds_request(self, thread: str) -> bool:
        """Whether *thread* waits in front of a request to its model."""
        return any(
            held.thread == thread and held.kind == REQUEST
            for held in self._waiting.values()
        )

    def held_calls(self) -> set[str]:
        """Return the ids of the calls that wait and have not begun."""
        return {held.call_id for held in self._waiting.values() if held.kind == CALL}

    def observe(self, method: str, params: Message) -> None:
        """Follow which steps wait in front of the hold."""
        run: Message = params.get("run") or {}
        if (
            method not in {"hook/started", "hook/completed"}
            or not self._token
            or run.get("statusMessage") != self._token
        ):
            return
        key, event = str(run.get("id") or ""), str(run.get("eventName") or "")
        if method == "hook/started":
            self._waiting[key] = _Held(
                str(params.get("threadId") or ""),
                event[:1].upper() + event[1:],
                # The id of a call's hook ends with the call's own.
                key.rsplit(":", 1)[-1],
            )
        elif self._waiting.pop(key, None) is not None:
            # It should wait: the guest cannot run it, so it keeps nothing back.
            log.warning("codex_hold_ineffective", status=run.get("status"))
            self.refused = True

    async def place(self, steps: frozenset[str]) -> None:
        """Keep exactly *steps* from beginning, from its return on.

        Raises:
            Exception: When the workspace or the app-server does not answer.
        """
        if self.placed:
            await self.lift()
        if not steps:
            return
        self._number += 1
        await state_action(self._accessor, "hold", self._home, str(self._number))
        self.placed = steps
        self._token = f"OpenCuria moves this turn ({self._number})"
        try:
            trusted = await self._install(steps)
        except CodexRPCError:
            trusted = False
        if not trusted:
            log.warning("codex_hold_refused")
            self.refused = True
            await self.lift()
            return
        self._since = asyncio.get_running_loop().time()

    async def lift(self) -> None:
        """Let everything go on. Repeats until the marker is gone."""
        self.placed, self._token = NOTHING, ""
        self._waiting.clear()
        try:
            await self._configure("hooks", None)
        except CodexRPCError:
            # Hooks that stay do not wait without their marker.
            self.refused = True
        while True:
            try:
                await state_action(
                    self._accessor, "release", self._home, str(self._number)
                )
            except Exception:
                log.warning("codex_hold_lift_repeated", exc_info=True, secret_safe=True)
                await asyncio.sleep(_RETRY_SECONDS)
            else:
                return

    async def _install(self, steps: Iterable[str]) -> bool:
        """Put the hooks into the app-server; return whether it will run them."""
        marker = f"{self._home}/hold-{self._number}"
        hook = {
            "type": "command",
            "command": (
                f'{self._shell} -c "while [ -e {marker} ]; do sleep 0.1; done"'
            ),
            "timeout": _HOOK_TIMEOUT,
            "statusMessage": self._token,
        }
        kinds = sorted(steps)
        await self._configure("hooks", {kind: [{"hooks": [hook]}] for kind in kinds})
        await self._configure(
            "hooks.state",
            {
                str(entry.get("key")): {"trusted_hash": entry.get("currentHash")}
                for entry in await self._installed()
            },
        )
        states = [entry.get("trustStatus") for entry in await self._installed()]
        return states == ["trusted"] * len(kinds)

    async def _installed(self) -> list[dict[str, Any]]:
        """Return how the app-server sees the hooks of this hold."""
        reply = await self._rpc.request("hooks/list", {"cwds": [self._cwd]})
        return [
            entry
            for scope in dict_items(reply.get("data"))
            for entry in dict_items(scope.get("hooks"))
            if entry.get("statusMessage") == self._token
        ]

    async def _configure(self, key: str, value: object) -> None:
        """Replace one setting of the running app-server."""
        await self._rpc.request(
            "config/batchWrite",
            {
                "edits": [{"keyPath": key, "value": value, "mergeStrategy": "replace"}],
                "reloadUserConfig": True,
            },
        )
