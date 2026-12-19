"""A contract-level runner for the backend's desktop lease RPCs.

:class:`FakeDesktopRunner` answers ``harness:desktop_action`` as the realtime
contract (``contracts/realtime/runner.schema.json``) describes it: each request
is validated as ``HarnessDesktopAction`` and each reply as
``HarnessDesktopActionResult`` on its way to the backend's real
:class:`RunnerWorkspaceAccessor`. The ledger keeps only the facts the backend
reads (lease state and activation, holders, epoch, display, input owner,
recordings); the runner's own lease rules (revision fencing, tombstones,
recovery, guest effects) are tested in the runner.
"""

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from typing_extensions import override

from apps.harness.access.base import WorkspaceByteStream
from apps.harness.access.guest import LINUX_GUEST, GuestPlatform
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_accessor import (
    RunnerWorkspaceAccessor,
    route_harness_result,
)
from apps.harness.computer_use.desktop import AgentDesktop
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import HarnessDesktopAction, JsonObject
from common.realtime_contract import parse_payload

_REQUEST: TypeAdapter[HarnessDesktopAction] = TypeAdapter(HarnessDesktopAction)

#: The X11 binding the runner reports; ``epoch`` is added per answer.
BINDING: JsonObject = {
    "display": ":1",
    "xauthority": "/root/.Xauthority",
    "lease_ttl_seconds": 180,
    "renew_interval_seconds": 45,
}

_ENDED = frozenset({"released", "expired"})

ProcessOpener = Callable[[ProcessStreamLaunch], Awaitable[WorkspaceByteStream]]


class RunnerRejectedError(Exception):
    """The runner answers the request with an ``error`` reply."""


@dataclass
class LeaseRow:
    """What the runner reports about one lease."""

    lease_id: str
    kind: str
    owner_id: str
    epoch: str
    state: str = "reserved"
    activated: bool = False
    expired: bool = False


@dataclass
class FakeDesktopRunner:
    """Answer desktop lease, input and recording actions of one workspace."""

    workspace_id: str
    epoch: str = "epoch"
    display_active: bool = False
    display_starts: int = 0
    display_stops: int = 0
    input_owner: str | None = None
    #: How often a user's viewer took the input over.
    user_generation: int = 0
    leases: dict[str, LeaseRow] = field(default_factory=dict[str, LeaseRow])
    requests: list[HarnessDesktopAction] = field(
        default_factory=list[HarnessDesktopAction]
    )
    recordings: dict[str, str] = field(default_factory=dict[str, str])
    _failures: dict[str, str] = field(default_factory=dict[str, str])
    _input_generations: itertools.count[int] = field(
        default_factory=lambda: itertools.count(1)
    )

    async def emit(self, event: str, payload: object) -> None:
        """Receive one backend event and route the runner's reply back."""
        if event != runner_events.HARNESS_DESKTOP_ACTION:
            raise AssertionError(f"The fake runner does not serve {event}")
        request = _REQUEST.validate_python(payload, strict=True)
        self.requests.append(request)
        reply: JsonObject = {
            "workspace_id": request["workspace_id"],
            "request_id": request["request_id"],
        }
        try:
            reply.update(self.answer(request["action"], request.get("args", {})))
        except RunnerRejectedError as exc:
            reply["error"] = str(exc)
        result = parse_payload(runner_events.HARNESS_DESKTOP_ACTION_RESULT, reply)
        if result is None:
            raise AssertionError(f"Reply outside the contract: {reply}")
        if not route_harness_result(dict(result)):
            raise AssertionError("No accessor awaited the reply")

    def answer(self, action: str, args: JsonObject) -> JsonObject:
        """Return the action's result keys (beside the request echo)."""
        failure = self._failures.pop(action, None)
        if failure is not None:
            raise RunnerRejectedError(failure)
        handlers: dict[str, Callable[[JsonObject], JsonObject]] = {
            "binding": lambda _args: self.binding(),
            "reserve": self._reserve,
            "hold": self._hold,
            "unhold": self._unhold,
            "renew": self._renew,
            "release": self._release,
            "lease_status": self._lease_status,
            "input_acquire": lambda args: self._input(args, acquire=True),
            "input_release": lambda args: self._input(args, acquire=False),
            "input_status": lambda _args: self._input_status(),
            "record_start": self._record_start,
            "record_stop": self._record_stop,
        }
        handler = handlers.get(action)
        if handler is None:
            raise RunnerRejectedError(f"Unknown desktop action: {action}")
        return handler(args)

    def fail_next(self, action: str, error: str) -> None:
        """Answer the next *action* with *error* and change nothing."""
        self._failures[action] = error

    def unfinished(self) -> list[LeaseRow]:
        """Return the leases that are neither released nor expired."""
        return [row for row in self.leases.values() if row.state not in _ENDED]

    def actions(self, action: str) -> list[JsonObject]:
        """Return the arguments of every *action* request, oldest first."""
        return [
            request.get("args", {})
            for request in self.requests
            if request["action"] == action
        ]

    def binding(self) -> JsonObject:
        """Return the runner's desktop binding."""
        return {"ok": True, **BINDING, "epoch": self.epoch}

    def _projection(self) -> JsonObject:
        held = {row.kind for row in self.leases.values() if row.activated}
        holders = sum(row.activated for row in self.leases.values())
        return {
            "viewer": "viewer" in held,
            "viewer_held": "viewer" in held,
            "computer_use": "computeruse" in held,
            "computer_use_active": "computeruse" in held,
            "mcp": "mcp" in held,
            "mcp_active": "mcp" in held,
            "holder_count": holders,
            "active": self.display_active,
            "generation": self.display_starts,
            "epoch": self.epoch,
        }

    def _lease_reply(self, row: LeaseRow) -> JsonObject:
        return {
            **self.binding(),
            **self._projection(),
            "lease_state": row.state,
            "revision": 1,
        }

    def _row(self, args: JsonObject, *, create: bool = False) -> LeaseRow:
        """Return the current-epoch lease the arguments name."""
        if args.get("epoch") != self.epoch:
            raise RunnerRejectedError("Stale runner epoch")
        lease_id = str(args.get("lease_id") or "")
        if not lease_id:
            raise RunnerRejectedError("lease_id is required")
        row = self.leases.get(lease_id)
        if row is None and create:
            row = self.leases[lease_id] = LeaseRow(
                lease_id,
                kind=str(args.get("kind") or ""),
                owner_id=str(args.get("owner_id") or ""),
                epoch=self.epoch,
            )
        if row is None:
            raise RunnerRejectedError("Unknown or stale desktop claim")
        if row.state in _ENDED:
            raise RunnerRejectedError("Desktop lease ended")
        return row

    def _stop_unheld_display(self) -> bool:
        """Stop the display once no lease holds it; return whether it stopped."""
        if not self.display_active or any(r.activated for r in self.leases.values()):
            return False
        self.display_active = False
        self.display_stops += 1
        return True

    def _reserve(self, args: JsonObject) -> JsonObject:
        return self._lease_reply(self._row(args, create=True))

    def _hold(self, args: JsonObject) -> JsonObject:
        row = self._row(args, create=True)
        row.state, row.activated = "held", True
        if not self.display_active:
            self.display_active = True
            self.display_starts += 1
        return self._lease_reply(row)

    def _unhold(self, args: JsonObject) -> JsonObject:
        row = self._row(args)
        row.state, row.activated = "reserved", False
        self._stop_unheld_display()
        return self._lease_reply(row)

    def _renew(self, args: JsonObject) -> JsonObject:
        return self._lease_reply(self._row(args))

    def _release(self, args: JsonObject) -> JsonObject:
        lease_id = str(args.get("lease_id") or "")
        row = self.leases.get(lease_id)
        if row is None:
            row = self.leases[lease_id] = LeaseRow(
                lease_id,
                kind=str(args.get("kind") or ""),
                owner_id=str(args.get("owner_id") or ""),
                epoch=str(args.get("epoch") or self.epoch),
            )
        if row.state not in _ENDED:
            row.state = "released"
        row.activated = False
        if self.input_owner == lease_id:
            self.input_owner = None
        stopped = self._stop_unheld_display()
        return {
            **self.binding(),
            **self._projection(),
            "ok": True,
            "lease_state": row.state,
            "stopped": stopped,
            "process_alive": self.display_active,
        }

    def _lease_status(self, args: JsonObject) -> JsonObject:
        row = self.leases.get(str(args.get("lease_id") or ""))
        live = bool(
            row
            and row.epoch == self.epoch
            and row.state not in _ENDED
            and not row.expired
        )
        return {
            **self.binding(),
            **self._projection(),
            "lease_state": row.state if row else "unknown",
            "revision": 1 if row else None,
            "lease_activated": bool(row and row.activated),
            "lease_live": live,
        }

    def user_control(self) -> bool:
        """Whether a user's viewer owns the input."""
        owner = self.leases.get(self.input_owner or "")
        return owner is not None and owner.kind == "viewer"

    def _input(self, args: JsonObject, *, acquire: bool) -> JsonObject:
        """Serialize input; a viewer (a user taking control) preempts agents."""
        if args.get("epoch") != self.epoch:
            raise RunnerRejectedError("Stale desktop input epoch")
        lease_id = str(args.get("lease_id") or "")
        owned = self.input_owner == lease_id
        if acquire:
            row = self.leases.get(lease_id)
            viewer = row is not None and row.kind == "viewer"
            if self.input_owner not in (None, lease_id) and (
                self.user_control() or not viewer
            ):
                return {"ok": False, "busy": True, "user_control": self.user_control()}
            if viewer and not owned:
                self.user_generation += 1
            self.input_owner = lease_id
        elif owned:
            self.input_owner = None
        return {
            "ok": True,
            "input_generation": next(self._input_generations),
            "user_generation": self.user_generation,
            "owned": owned,
            "generation": self.display_starts,
        }

    def _input_status(self) -> JsonObject:
        return {
            "ok": True,
            "user_control": self.user_control(),
            "user_generation": self.user_generation,
            "input_owner": self.input_owner,
        }

    def _record_start(self, args: JsonObject) -> JsonObject:
        if not self.display_active:
            raise RunnerRejectedError("Desktop session is not active")
        row = self._row(args)
        path = str(args.get("path") or "")
        self.recordings[row.lease_id] = path
        return {"ok": True, "path": path, "run_id": str(args.get("run_id") or "")}

    def _record_stop(self, args: JsonObject) -> JsonObject:
        path = self.recordings.pop(str(args.get("lease_id") or ""), "")
        return {"ok": True, "path": path}


class LedgerAccessor(RunnerWorkspaceAccessor):
    """The backend's runner accessor, connected to a :class:`FakeDesktopRunner`.

    Stdio processes come from :attr:`opener`, set by the tests that open MCP
    servers through the accessor.
    """

    def __init__(
        self, runner: FakeDesktopRunner, *, guest: GuestPlatform = LINUX_GUEST
    ) -> None:
        super().__init__(runner.workspace_id, emit=runner.emit, guest=guest)
        self.runner = runner
        self.opener: ProcessOpener | None = None

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        """Open a scripted stdio process."""
        if self.opener is None:
            raise AssertionError("This test opens no workspace processes")
        return await self.opener(launch)


@dataclass
class DesktopWorld:
    """One workspace whose desktop leases a contract-level runner answers."""

    workspace: UUID
    runner: FakeDesktopRunner
    accessor: LedgerAccessor
    agents: list[AgentDesktop] = field(default_factory=list[AgentDesktop])

    @classmethod
    def create(cls) -> DesktopWorld:
        """Return a world for a fresh workspace."""
        workspace = uuid4()
        runner = FakeDesktopRunner(str(workspace))
        return cls(workspace, runner, LedgerAccessor(runner))

    async def agent(self) -> AgentDesktop:
        """Return a prepared agent desktop, closed by :meth:`aclose`."""
        desktop = AgentDesktop(self.accessor, str(uuid4()))
        self.agents.append(desktop)
        await desktop.prepare()
        return desktop

    async def aclose(self) -> None:
        """Close the agent desktops this world prepared."""
        for desktop in self.agents:
            await desktop.aclose()
