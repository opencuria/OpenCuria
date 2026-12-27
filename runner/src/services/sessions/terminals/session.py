"""One terminal and this process's connection to it."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field

import structlog

from src.runtime.base import PtyHandle, RuntimeBackend
from src.runtime.managed_process import ProcessGoneError, ProcessOutput

from .store import TerminalRecord

logger = structlog.get_logger(__name__)

#: Seconds until an unreachable guest is asked again; they double up to the last.
_FIRST_RETRY = 0.5
_LONGEST_RETRY = 10.0
#: Seconds input waits for the guest to take it, or to be attached to.
_INPUT_TIMEOUT = 5.0


class TerminalGoneError(LookupError):
    """There is no such terminal, or none the caller may use."""

    def __init__(self) -> None:
        super().__init__("The terminal has ended")


@dataclass(eq=False)
class TerminalSession:
    """A terminal that is open; attached, or about to be attached again."""

    record: TerminalRecord
    runtime: RuntimeBackend
    #: Times of the manager's clock.
    attached_at: float
    used_at: float
    handle: PtyHandle | None = None
    #: What the record says of both times.
    recorded: tuple[float, float] = field(init=False)
    #: End of the output that was ever read.
    _seen: int = field(default=0, init=False)
    #: Output from here on is still to be read; None: all of it, once more.
    _next: int | None = field(default=None, init=False)
    #: Whether nothing is read for now.
    _held: bool = field(default=False, init=False)
    #: Set while *handle* may be used, or is None because the terminal is over.
    _settled: asyncio.Event = field(default_factory=asyncio.Event, init=False)
    #: Input, sizes and attachments take turns.
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _attaching: asyncio.Task[None] | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        """Take over what is given."""
        self.recorded = (self.record.attached_at, self.record.used_at)
        if self.handle is not None:
            self._use(self.handle)

    @property
    def workspace_id(self) -> uuid.UUID:
        """The workspace the terminal runs in."""
        return self.record.workspace_id

    def _use(self, handle: PtyHandle) -> None:
        self.handle = handle
        if not self._held:
            self._next = handle.position
            self._settled.set()

    async def attach(self, position: int | None) -> int:
        """Attach anew; return where the output goes on.

        That may be before *position*: other clients still need what comes there.

        Raises:
            ProcessGoneError: The terminal is over.
        """
        async with self._lock:
            if position is not None:
                position = None if self._next is None else min(position, self._next)
            self._settled.clear()
            previous, self.handle = self.handle, None
            if previous is not None:
                await self.runtime.pty_detach(previous)
            try:
                handle = await self.runtime.attach_pty(
                    self.record.instance_id, self.record.control_path, position
                )
            except ProcessGoneError:
                self._settled.set()
                raise
            self._use(handle)
            return handle.position

    def hold(self) -> None:
        """Read nothing until :meth:`read_again`: nobody would get it.

        So the last output of a shell that exits meanwhile is not lost either.
        """
        self._held = True
        self._next = None
        self._settled.clear()

    def read_again(self) -> None:
        """Attach anew as soon as the guest answers, and read all it still has."""
        self.hold()
        self._held = False
        if self._attaching is None or self._attaching.done():
            self._attaching = asyncio.create_task(self._attach_until_done())

    async def stop_attaching(self) -> None:
        """Do not attach by itself any more."""
        if self._attaching is not None:
            self._attaching.cancel()
            await asyncio.gather(self._attaching, return_exceptions=True)
            self._attaching = None

    async def _attach_until_done(self) -> None:
        pause = _FIRST_RETRY
        while not await self._attach_if_reachable():
            await asyncio.sleep(pause)
            pause = min(2 * pause, _LONGEST_RETRY)

    async def _attach_if_reachable(self) -> bool:
        """Whether it is attached or over; False if the guest cannot tell."""
        log = logger.bind(terminal_id=self.record.terminal_id)
        try:
            await self.attach(None)
        except ProcessGoneError as gone:
            log.info("terminal_is_over", state=gone.state.status)
        except Exception:
            log.info("terminal_attachment_pending", exc_info=True)
            return False
        return True

    async def read(self) -> tuple[ProcessOutput, bool] | None:
        """Wait for output and tell whether it is new; None once there is no more.

        An attachment in between may repeat output, which its position tells.
        """
        while True:
            await self._settled.wait()
            handle = self.handle
            if handle is None:
                return None
            output = await self.runtime.pty_output(handle)
            if self.handle is not handle or self._next is None:
                # It is read again; sent now, it might leave a gap before it.
                continue
            if not output.data:
                return None
            self._next = end = output.position + len(output.data)
            new, self._seen = end > self._seen, max(end, self._seen)
            return output, new

    async def write(self, data: bytes) -> None:
        """Hand input to the terminal's program, in the order of the calls."""
        async with self._attached() as handle:
            # Input the program does not read for now waits in the guest.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    self.runtime.pty_write(handle, data), _INPUT_TIMEOUT
                )

    async def resize(self, cols: int, rows: int) -> None:
        """Change the size of the terminal."""
        async with self._attached() as handle:
            await self.runtime.pty_resize(handle, cols, rows)

    @contextlib.asynccontextmanager
    async def _attached(self) -> AsyncGenerator[PtyHandle]:
        """Keep the attachment for the duration of the context."""
        if not self._settled.is_set():
            await asyncio.wait_for(self._settled.wait(), _INPUT_TIMEOUT)
        async with self._lock:
            if self.handle is None:
                raise TerminalGoneError
            yield self.handle

    async def detach(self) -> None:
        """Leave the terminal to the runner's next process."""
        await self.stop_attaching()
        if self.handle is not None:
            await self.runtime.pty_detach(self.handle)
