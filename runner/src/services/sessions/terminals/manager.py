"""Interactive terminals of workspaces.

A broker in the guest holds each terminal, so it outlives connections and the
runner's process. What nobody uses would stay there for good: the runner bounds
the lifetime of terminals on its own instead of trusting clients to close them:

* a time without an attached client, which only the backend renews,
* an idle timeout without input, new output or resize,
* a per-workspace cap that closes the least recently used terminal.
"""

from __future__ import annotations

import asyncio
import shlex
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from functools import partial

import structlog

from src.runtime.base import PtyLaunch, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import ProcessGoneError, ProcessOutput
from src.services.capture_fence import CaptureFence
from src.services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE
from src.services.process_endings import ProcessEndings, end_process, note_ending
from src.services.steady_clock import CLOCK
from src.services.workspace_targets import WorkspaceTargets

from .session import TerminalGoneError, TerminalSession
from .store import TerminalRecord, TerminalStore

logger = structlog.get_logger(__name__)

#: Close reasons reported with ``terminal:closed``.
CLOSED = "closed"
EXITED = "exited"
DETACHED = "detached"
IDLE = "idle"
EVICTED = "evicted"

#: Seconds a caller waits for the end of a terminal, which goes on without it.
_CLOSE_TIMEOUT = 5.0
#: Seconds by which the recorded times of a terminal may lag behind.
_TIMES_LAG = 60.0

ClosedListener = Callable[[str, uuid.UUID, str], Awaitable[None]]


@dataclass(frozen=True)
class TerminalPolicy:
    """Limits of terminals, and the clock that measures them, also over restarts."""

    detached_timeout: float = 900
    idle_timeout: float = 3600
    max_per_workspace: int = 4
    clock: Callable[[], float] = CLOCK.now


class TerminalManager:
    """Owns the terminals of all workspaces.

    Workspace lookup, stale-cache eviction, the record store and the credential
    env-file path are injected by the runner composition root. ``on_closed`` is
    notified once per terminal, whatever ended it.
    """

    def __init__(
        self,
        targets: WorkspaceTargets,
        evict_workspace: Callable[[uuid.UUID], None],
        credential_env_file: str = WORKSPACE_CREDENTIAL_ENV_FILE,
        *,
        policy: TerminalPolicy | None = None,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self.store: TerminalStore | None = None
        self.on_closed: ClosedListener | None = None
        self._targets = targets
        self._evict_workspace = evict_workspace
        self._credential_env_file = credential_env_file
        self._policy = policy or TerminalPolicy()
        self._clock = self._policy.clock
        self._terminals: dict[str, TerminalSession] = {}
        self._endings = ProcessEndings()

    @property
    def _records(self) -> TerminalStore:
        if self.store is None:
            raise RuntimeError("Terminal persistence is not configured")
        return self.store

    # --- Open and attach ----------------------------------------------------------

    @live_interaction
    async def start_terminal(
        self,
        workspace_id: uuid.UUID,
        terminal_id: str,
        *,
        cols: int = 80,
        rows: int = 24,
        owner: str | None = None,
    ) -> None:
        """Open an interactive shell in the workspace, under an id of its own.

        Persistent workspace credentials are sourced via a login shell. Least
        recently used terminals beyond the per-workspace cap are closed first,
        so the guest never holds more than that.

        Raises:
            TerminalGoneError: A terminal had this id and is about to end.
        """
        info, runtime = self._targets.running(workspace_id)
        if not await runtime.workspace_exists(info.instance_id):
            self._evict_workspace(workspace_id)
            raise RuntimeError("Workspace instance no longer exists")

        await self._close_surplus(workspace_id)

        now = self._clock()
        record = TerminalRecord(
            terminal_id=terminal_id,
            workspace_id=workspace_id,
            instance_id=info.instance_id,
            control_path=guest_control_path(f"terminal:{terminal_id}"),
            owner=owner,
            attached_at=now,
            used_at=now,
        )
        launch = PtyLaunch(
            control_path=record.control_path,
            cols=cols,
            rows=rows,
            workdir="/workspace",
            env={"TERM": "xterm-256color"},
            command=self._shell(),
        )
        session = await self._open(record, launch, runtime)
        self._terminals[terminal_id] = session
        # Concurrent starts may have passed the cap check together.
        await self._close_surplus(workspace_id, keep=terminal_id)
        logger.info(
            "terminal_started", workspace_id=str(workspace_id), terminal_id=terminal_id
        )

    async def _open(
        self, record: TerminalRecord, launch: PtyLaunch, runtime: RuntimeBackend
    ) -> TerminalSession:
        """Open a recorded terminal; one that failed to open is ended."""
        if not await self._records.add(record):
            raise TerminalGoneError
        try:
            handle = await runtime.exec_pty(record.instance_id, launch)
        except BaseException:
            self._end_later(record)
            raise
        now = self._clock()
        return TerminalSession(record, runtime, now, now, handle)

    def _shell(self) -> list[str]:
        env_file = shlex.quote(self._credential_env_file)
        script = (
            f"if [ -f {env_file} ]; then . {env_file} >/dev/null 2>&1; fi; "
            "exec /bin/bash -l"
        )
        return ["/bin/bash", "-lc", script]

    @live_interaction
    async def attach_terminal(
        self,
        workspace_id: uuid.UUID,
        terminal_id: str,
        owner: str,
        position: int | None = None,
    ) -> int:
        """Attach a client of the owner; return where the output goes on for it.

        Without a *position* that is the oldest output the guest still has.

        Raises:
            TerminalGoneError: It has ended or belongs to somebody else.
        """
        session = self._terminals.get(terminal_id)
        if (
            session is None
            or session.workspace_id != workspace_id
            or session.record.owner != owner
        ):
            raise TerminalGoneError
        session.attached_at = self._clock()
        await session.stop_attaching()
        try:
            return await session.attach(position)
        except ProcessGoneError as gone:
            raise TerminalGoneError from gone
        except Exception:
            session.read_again()
            raise

    def belongs_to(self, terminal_id: str, workspace_id: uuid.UUID) -> bool:
        """Return whether *terminal_id* is open in *workspace_id*."""
        session = self._terminals.get(terminal_id)
        return session is not None and session.workspace_id == workspace_id

    # --- Output and input ---------------------------------------------------------

    async def read_terminal(self, terminal_id: str) -> AsyncIterator[ProcessOutput]:
        """Yield the output of a terminal, by position, until it has ended."""
        session = self._session(terminal_id)
        while (read := await session.read()) is not None:
            output, new = read
            if new:
                session.used_at = self._clock()
            yield output

    @live_interaction
    async def write_terminal(self, terminal_id: str, data: bytes) -> None:
        """Hand user input to the terminal."""
        session = self._session(terminal_id)
        session.used_at = self._clock()
        await session.write(data)

    @live_interaction
    async def resize_terminal(self, terminal_id: str, cols: int, rows: int) -> None:
        """Change the size of the terminal."""
        session = self._session(terminal_id)
        session.used_at = self._clock()
        await session.resize(cols, rows)

    def _session(self, terminal_id: str) -> TerminalSession:
        session = self._terminals.get(terminal_id)
        if session is None:
            raise TerminalGoneError
        return session

    # --- Lifetime -----------------------------------------------------------------

    def renew_terminals(
        self, attached: Iterable[tuple[str, uuid.UUID]]
    ) -> list[tuple[str, uuid.UUID]]:
        """Note which terminals have a client; return the unknown ones.

        Only the backend knows that. Unknown pairs let it drop routes to
        terminals that ended while it could not be told.
        """
        now = self._clock()
        unknown: list[tuple[str, uuid.UUID]] = []
        for terminal_id, workspace_id in attached:
            if self.belongs_to(terminal_id, workspace_id):
                self._terminals[terminal_id].attached_at = now
            else:
                unknown.append((terminal_id, workspace_id))
        return unknown

    async def expire_terminals(self) -> None:
        """Close terminals nobody is attached to or uses any more."""
        now = self._clock()
        expired = [
            (terminal_id, reason)
            for terminal_id, session in self._terminals.items()
            if (reason := self._expiry(session, now)) is not None
        ]
        for terminal_id, reason in expired:
            await self.close_terminal(terminal_id, reason)
        await self._save_times(_TIMES_LAG)

    def _expiry(self, session: TerminalSession, now: float) -> str | None:
        """Return why a terminal has to end now, if it has."""
        if now - session.attached_at >= self._policy.detached_timeout:
            return DETACHED
        idle_timeout = self._policy.idle_timeout
        if idle_timeout and now - session.used_at >= idle_timeout:
            return IDLE
        return None

    async def close_terminal(self, terminal_id: str, reason: str = CLOSED) -> bool:
        """End a terminal and notify once; False if it was closed already."""
        session = self._terminals.pop(terminal_id, None)
        if session is None:
            return False
        log = logger.bind(
            terminal_id=terminal_id,
            workspace_id=str(session.workspace_id),
            reason=reason,
        )
        await asyncio.wait(
            {self._end_later(session.record, session)}, timeout=_CLOSE_TIMEOUT
        )
        log.info("terminal_closed")
        if self.on_closed is not None:
            try:
                await self.on_closed(terminal_id, session.workspace_id, reason)
            except Exception:
                log.warning("terminal_closed_notification_failed", exc_info=True)
        return True

    async def _close_surplus(
        self, workspace_id: uuid.UUID, *, keep: str | None = None
    ) -> None:
        """Close least recently used terminals so a new one fits the cap."""
        others = sorted(
            (session.used_at, terminal_id)
            for terminal_id, session in self._terminals.items()
            if session.workspace_id == workspace_id and terminal_id != keep
        )
        surplus = len(others) - (max(1, self._policy.max_per_workspace) - 1)
        for _, terminal_id in others[: max(0, surplus)]:
            await self.close_terminal(terminal_id, EVICTED)

    def _end_later(
        self, record: TerminalRecord, session: TerminalSession | None = None
    ) -> asyncio.Task[None]:
        return self._endings.start(partial(self._end, record, session))

    async def _end(
        self, record: TerminalRecord, session: TerminalSession | None
    ) -> None:
        """End a terminal and drop its record once that is proven."""
        ended = False
        if session is not None:
            await session.stop_attaching()
            if session.handle is not None:
                ended = await session.runtime.pty_close(session.handle)
        if not ended:
            await note_ending(self._records.close(record.terminal_id))
            await end_process(
                self._targets,
                record.workspace_id,
                record.instance_id,
                record.control_path,
            )
        await self._records.forget(record.terminal_id)

    # --- Restart and lost connections ---------------------------------------------

    async def adopt_terminals(self) -> list[tuple[str, uuid.UUID]]:
        """Take up the terminals of the last process; return them and their workspace.

        Their output is held until :meth:`repeat_output`. Expired ones, and those
        of other guests, are ended in the background.
        """
        adopted: list[tuple[str, uuid.UUID]] = []
        for record in await self._records.records():
            session = self._adoptable(record)
            if session is None:
                self._end_later(record)
                continue
            self._terminals[record.terminal_id] = session
            session.hold()
            adopted.append((record.terminal_id, record.workspace_id))
        logger.info("terminals_adopted", count=len(adopted))
        return adopted

    def _adoptable(self, record: TerminalRecord) -> TerminalSession | None:
        """Return the session of a terminal that may go on."""
        if record.closing:
            return None
        try:
            info, runtime = self._targets.running(record.workspace_id)
        except (ValueError, RuntimeError):
            return None
        now = self._clock()
        session = TerminalSession(
            record,
            runtime,
            # A clock that began anew with the host may be behind the record.
            min(now, record.attached_at),
            min(now, record.used_at),
        )
        if info.instance_id != record.instance_id or self._expiry(session, now):
            return None
        return session

    def hold_output(self) -> None:
        """Leave output in the guests while there is no connection to the backend."""
        for session in self._terminals.values():
            session.hold()

    def repeat_output(self, terminal_id: str | None = None) -> None:
        """Read again what the guests still have of the output, of one or of all.

        Nobody knows what a lost connection to the backend swallowed; clients
        drop what they have by its position.
        """
        for session in self._terminals.values():
            if terminal_id in {None, session.record.terminal_id}:
                session.read_again()

    async def detach(self) -> None:
        """Leave all terminals to the runner's next process."""
        await self._endings.stop()
        if self._terminals:
            await self._save_times(0)
        sessions, self._terminals = self._terminals, {}
        await asyncio.gather(
            *(session.detach() for session in sessions.values()),
            return_exceptions=True,
        )

    async def _save_times(self, lag: float) -> None:
        """Record when terminals were attached and used, if that is news."""
        times: list[tuple[str, float, float]] = []
        for terminal_id, session in self._terminals.items():
            attached, used = session.attached_at, session.used_at
            before = session.recorded
            if attached - before[0] > lag or used - before[1] > lag:
                session.recorded = (attached, used)
                times.append((terminal_id, attached, used))
        if times:
            await self._records.save_times(times)
