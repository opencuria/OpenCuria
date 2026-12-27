"""Follow the connections of runners whose streams or requests are open here.

The runner rows are the truth: they tell every process, also after a restart of
the API server, of Redis or of the runner, whether a runner is connected and
which process of it answers. While something waits, its rows are read every few
seconds; what the reply relay hears only makes that faster. A database that does
not answer changes nothing: nobody is declared gone without a fresh row.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Generator
from typing import TYPE_CHECKING, Any, NamedTuple

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.utils import timezone

from apps.runners.domain.runner_presence import RunnerPresence
from apps.runners.exceptions import RunnerOfflineError
from common.shared_reads import start_shared

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.repositories.runners import RunnerRepository

logger = structlog.get_logger(__name__)

#: How often the rows of watched runners are read.
WATCH_SECONDS = 5.0
#: A row this young still decides that a runner is gone.
_FRESH_SECONDS = 1.0

#: Sends ``request:ack`` for these requests to the runner's current session.
Acknowledge = Callable[["Runner", list[str]], Awaitable[None]]


class RunnerConnection(NamedTuple):
    """Which session of which process of a runner something was given to."""

    sid: str
    process_epoch: str
    #: The runner's streams and requests outlive the session.
    resumes: bool


class RunnerLink:
    """One user's view of the connection of one runner (used on one loop).

    ``revision`` changes whenever something sent before may be lost: another
    session, another process, or messages missed by this process.
    """

    def __init__(self, links: RunnerLinks, runner: Runner) -> None:
        self._links = links
        self.runner = runner
        self.revision = 0
        #: When this link last saw the runner connected, by this process's clock.
        self._connected_at = -math.inf
        self._presence = self._judge(runner)
        self._observed_at = links.clock()
        self._waiting: set[asyncio.Future[None]] = set()

    @property
    def connection(self) -> RunnerConnection:
        """The connection the runner's row last told of."""
        return RunnerConnection(
            self.runner.sid, self.runner.process_epoch, self.runner.resumes_work
        )

    @property
    def resumes(self) -> bool:
        """Whether the runner's work outlives its connection."""
        return self.runner.resumes_work

    @property
    def connected(self) -> bool:
        """Whether the runner was connected when its row was last read."""
        return self._presence is RunnerPresence.CONNECTED

    def observe(self, runner: Runner | None) -> None:
        """Take over a row read just now (``None``: the runner was deleted)."""
        before = (self.connection, self._presence)
        if runner is None:
            self._presence = RunnerPresence.GONE
        else:
            self.runner = runner
            self._presence = self._judge(runner)
        self._observed_at = self._links.clock()
        if before != (self.connection, self._presence):
            self.revision += 1
        self._wake()

    def _judge(self, runner: Runner) -> RunnerPresence:
        """Return the presence of a runner whose row was read just now.

        Whoever saw it connected gives it the whole grace by a clock that nobody
        sets: the time in the row lies far back once the wall clock jumped.
        """
        presence = runner.presence(now=timezone.now())
        now = self._links.clock()
        if presence is RunnerPresence.CONNECTED:
            self._connected_at = now
        elif (
            presence is RunnerPresence.GONE
            and runner.resumes_work
            and now - self._connected_at < settings.RUNNER_RECONNECT_GRACE_SECONDS
        ):
            return RunnerPresence.AWAY
        return presence

    def reach(self, runner: Runner) -> Runner:
        """Take over a row read just now; return it when it is connected.

        Raises:
            RunnerOfflineError: It is not connected at the moment.
        """
        self.observe(runner)
        if not runner.is_online or not runner.sid:
            raise RunnerOfflineError(str(runner.id))
        return runner

    def interrupted(self) -> None:
        """Note that this process may have missed messages of the runner."""
        self.revision += 1
        self._wake()

    def _wake(self) -> None:
        for waiting in self._waiting:
            if not waiting.done():
                waiting.set_result(None)

    async def _news(
        self, *others: asyncio.Future[Any], within: float | None = None
    ) -> None:
        """Wait until something was observed or one of *others* is done.

        No longer than *within* seconds.
        """
        news: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.add(news)
        try:
            await asyncio.wait(
                {news, *others}, timeout=within, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            self._waiting.discard(news)

    @contextlib.contextmanager
    def watched(self) -> Generator[None]:
        """Keep this link up to date meanwhile."""
        watch = self._links.watch()
        watch.add(self)
        try:
            yield
        finally:
            watch.remove(self)

    async def ready(self, *until: asyncio.Future[Any]) -> int:
        """Wait until the runner is connected; return the revision that says so.

        Returns early, without saying so, when one of *until* is done.

        Raises:
            RunnerOfflineError: It is gone: it did not return in time, or its
                work ends with its connection (runners before 1.0).
        """
        if self.connected:
            return self.revision
        with self.watched():
            while not self.connected and not any(each.done() for each in until):
                age = self._links.clock() - self._observed_at
                if self._presence is RunnerPresence.GONE and age < _FRESH_SECONDS:
                    raise RunnerOfflineError(str(self.runner.id))
                if age >= _FRESH_SECONDS:
                    self._links.refresh()
                await self._news(*until)
        return self.revision

    async def changed(
        self,
        revision: int,
        *until: asyncio.Future[Any],
        within: float | None = None,
    ) -> bool:
        """Wait up to *within* seconds for a revision after *revision*.

        Returns whether the revision changed, or early when one of *until* is
        done. The link has to be watched.
        """
        deadline = None if within is None else time.monotonic() + within
        while self.revision == revision and not any(each.done() for each in until):
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                break
            await self._news(*until, within=left)
        return self.revision != revision

    def acknowledge(self, request_id: str) -> None:
        """Let the runner forget the reply of a request; its taker has it.

        Best effort: a runner that misses this sends the reply once more after
        its next connection and is told again.
        """
        if self.resumes:
            self._links.acknowledge(self.runner, request_id)


class _Watch:
    """Reads the rows of the watched runners of one event loop."""

    def __init__(self, links: RunnerLinks, loop: asyncio.AbstractEventLoop) -> None:
        self._links = links
        self._loop = loop
        self._watched: dict[RunnerLink, int] = {}
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def add(self, link: RunnerLink) -> None:
        self._watched[link] = self._watched.get(link, 0) + 1
        if self._task is None or self._task.done():
            self._task = start_shared(self._run())

    def remove(self, link: RunnerLink) -> None:
        self._watched[link] -= 1
        if not self._watched[link]:
            del self._watched[link]

    def refresh(self) -> None:
        """Read the rows now (from any thread)."""
        with contextlib.suppress(RuntimeError):  # The loop is closed.
            self._loop.call_soon_threadsafe(self._wake.set)

    def interrupted(self) -> None:
        """Tell every link that messages may be lost (from any thread)."""
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._interrupt)

    def _interrupt(self) -> None:
        for link in list(self._watched):
            link.interrupted()
        self._wake.set()

    async def _run(self) -> None:
        """Follow the watched links; end once there are none."""
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), WATCH_SECONDS)
            self._wake.clear()
            if not self._watched:
                return
            try:
                await self._read()
            except Exception:
                # Loop boundary: without rows nothing is known to have changed.
                logger.exception("runner_links_not_read", secret_safe=True)
                await asyncio.sleep(1)

    async def _read(self) -> None:
        links = list(self._watched)
        runners = await sync_to_async(self._links.runners.list_by_ids)(
            {link.runner.id for link in links}
        )
        rows: dict[uuid.UUID, Runner] = {runner.id: runner for runner in runners}
        for link in links:
            link.observe(rows.get(link.runner.id))


class RunnerLinks:
    """The runner connections this process waits for."""

    def __init__(
        self,
        *,
        runners: type[RunnerRepository],
        acknowledge: Acknowledge,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Read rows through *runners*; confirm replies through *acknowledge*."""
        self.runners = runners
        self.clock = clock
        self._send_ack = acknowledge
        self._watches: dict[asyncio.AbstractEventLoop, _Watch] = {}
        self._watches_lock = threading.Lock()
        self._acks: set[asyncio.Task[None]] = set()

    def link(self, runner: Runner) -> RunnerLink:
        """Return a link to *runner*, whose row was read just now."""
        return RunnerLink(self, runner)

    def watch(self) -> _Watch:
        """Return the watch of the running loop."""
        loop = asyncio.get_running_loop()
        with self._watches_lock:
            watch = self._watches.get(loop)
            if watch is None:
                for ended in [each for each in self._watches if each.is_closed()]:
                    del self._watches[ended]
                watch = self._watches[loop] = _Watch(self, loop)
            return watch

    def refresh(self) -> None:
        """Look again now: a runner connected or disconnected (from any thread)."""
        for watch in self._all():
            watch.refresh()

    def interrupted(self) -> None:
        """Note that this process may have missed messages of its runners."""
        for watch in self._all():
            watch.interrupted()

    def _all(self) -> list[_Watch]:
        with self._watches_lock:
            return list(self._watches.values())

    def acknowledge(self, runner: Runner, request_id: str) -> None:
        """Confirm a taken reply without holding up its taker."""
        task = asyncio.get_running_loop().create_task(
            self._acknowledge(runner, request_id)
        )
        self._acks.add(task)
        task.add_done_callback(self._acks.discard)

    async def _acknowledge(self, runner: Runner, request_id: str) -> None:
        try:
            await self._send_ack(runner, [request_id])
        except Exception:
            # Task boundary: the runner sends an unconfirmed reply again.
            logger.info("runner_reply_not_confirmed", exc_info=True, secret_safe=True)
