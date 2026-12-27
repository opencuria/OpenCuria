"""Run plugin setup scripts in workspaces: in the background and at chat start.

The plugins context decides which setups are due and records how they went
(:mod:`apps.plugins.services.setups`); this module runs the scripts through
the runner:

- :class:`PluginSetupWorker` (an execution-worker job) picks up queued
  setups -- a plugin was enabled, its script changed, the workspace was
  reset or someone asked again -- as soon as the workspace runs.
- :func:`settle_setups` at chat start only compares stamps (milliseconds),
  queues what is not ready and waits briefly; a plugin whose setup takes
  longer joins the running chat once it is ready (the plugin fingerprint
  changes).

One workspace runs one setup at a time: a lock per workspace in this
process and ``flock`` in the guest, so two chats never run ``apt`` at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog
from asgiref.sync import sync_to_async

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.access.runner_accessor import create_harness_accessor
from apps.plugins.services.setups import PluginSetupService, SetupJob
from apps.runners.services.composition import get_runner_service
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.database_outages import outlast_outage_sync
from common.exceptions import ServiceError
from common.guest_os import WINDOWS

log = structlog.get_logger(__name__)

SETUP_DIR = "/workspace/.opencuria/plugin-setup"
#: How often the worker looks for queued setups.
POLL_SECONDS = 3.0
#: How long a chat start waits for setups it queued.
CHAT_START_WAIT_SECONDS = 20.0
_LINUX_WRAPPER = (
    'if command -v flock >/dev/null 2>&1; then exec flock "$1" bash "$2"; '
    'else exec bash "$2"; fi'
)

AccessorOpener = Callable[[str], Awaitable[WorkspaceAccessor]]
#: Failures of reaching a workspace or running a command there.
_RUN_ERRORS = (ServiceError, TimeoutError, OSError, RuntimeError, ValueError)


@dataclass
class _ProcessState:
    """Setup coordination within this process: locks, wake-up, live worker."""

    locks: dict[uuid.UUID, asyncio.Lock] = field(
        default_factory=dict[uuid.UUID, asyncio.Lock]
    )
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    worker_alive: bool = False

    def lock(self, workspace_id: uuid.UUID) -> asyncio.Lock:
        """Return the lock serializing setups of one workspace."""
        lock = self.locks.get(workspace_id)
        if lock is None:
            lock = self.locks[workspace_id] = asyncio.Lock()
        return lock

    def busy(self) -> set[uuid.UUID]:
        """Return the workspaces running a setup now."""
        return {key for key, lock in self.locks.items() if lock.locked()}


_state = _ProcessState()


async def _default_opener(workspace_id: str) -> WorkspaceAccessor:
    return await create_harness_accessor(get_runner_service(), workspace_id)


class PluginSetupExecutor:
    """Run one setup job in a workspace and record the outcome."""

    def __init__(self, service: PluginSetupService | None = None) -> None:
        self.service = service or PluginSetupService()

    async def run(self, job: SetupJob, accessor: WorkspaceAccessor) -> bool | None:
        """Run *job* unless another worker does; return readiness (None: not run)."""
        async with _state.lock(job.workspace_id):
            if not await sync_to_async(self.service.claim)(job):
                return None
            log.info(
                "plugin_setup_started",
                workspace_id=str(job.workspace_id),
                plugin_id=str(job.plugin_id),
            )
            try:
                exit_code, output = await self._execute(job, accessor)
            except asyncio.CancelledError:
                await sync_to_async(self.service.finish)(
                    job, exit_code=None, log_text="The setup was interrupted."
                )
                raise
            except _RUN_ERRORS as exc:
                # Boundary: the outcome is recorded instead of failing the caller.
                log.warning(
                    "plugin_setup_failed_to_run",
                    workspace_id=str(job.workspace_id),
                    plugin_id=str(job.plugin_id),
                    error=type(exc).__name__,
                )
                exit_code, output = (
                    None,
                    f"The setup could not run ({type(exc).__name__}).",
                )
            return await sync_to_async(self.service.finish)(
                job, exit_code=exit_code, log_text=output
            )

    @staticmethod
    async def _execute(job: SetupJob, accessor: WorkspaceAccessor) -> tuple[int, str]:
        windows = job.guest_os == WINDOWS
        script = f"{SETUP_DIR}/{job.plugin_slug}.{'ps1' if windows else 'sh'}"
        await accessor.write_file(script, job.script.encode(), mode=0o700)
        env = {**job.env, "OPENCURIA_PLUGIN": job.plugin_slug}
        if windows:
            command = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                guest_of(accessor).to_native_path(script),
            ]
        else:
            command = ["sh", "-c", _LINUX_WRAPPER, "sh", f"{SETUP_DIR}/.lock", script]
        result = await accessor.exec_wait(
            command, workdir="/workspace", env=env, timeout=float(job.timeout_seconds)
        )
        output = result.stdout
        if result.stderr:
            output = f"{output}\n{result.stderr}" if output else result.stderr
        return result.exit_code, output


class PluginSetupWorker:
    """Execution-worker job: run queued setups of running workspaces."""

    def __init__(
        self,
        *,
        runtime: WorkspacePluginRuntimeService | None = None,
        executor: PluginSetupExecutor | None = None,
        open_accessor: AccessorOpener = _default_opener,
        service: PluginSetupService | None = None,
    ) -> None:
        self.runtime = runtime or WorkspacePluginRuntimeService()
        self.executor = executor or PluginSetupExecutor()
        self.open_accessor = open_accessor
        self.service = service or PluginSetupService()
        self._task: asyncio.Task[None] | None = None
        self._running: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        """Start the polling loop once."""
        if self._task is not None:
            return
        _state.worker_alive = True
        self._task = asyncio.create_task(self._loop(), name="plugin-setups")

    @property
    def busy(self) -> bool:
        """Whether a setup is still running."""
        return bool(self._running)

    async def drain(self) -> None:
        """Stop polling; runs in flight go on. ``start`` polls again."""
        _state.worker_alive = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def stop(self) -> None:
        """Stop polling; runs in flight are interrupted (their claim expires)."""
        await self.drain()
        running = tuple(self._running)
        for task in running:
            task.cancel()
        for task in running:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._running.clear()

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("plugin_setup_worker_failed", secret_safe=True)
            _state.wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_state.wake.wait(), POLL_SECONDS)

    async def tick(self) -> int:
        """Start every due setup of a running workspace; return how many started."""
        rows = await sync_to_async(self.service.due_rows)()
        busy = _state.busy()
        started = 0
        for row in rows:
            if row.workspace_id in busy:
                continue
            job, running = await sync_to_async(self.runtime.setup_job)(
                row.workspace_id, row.plugin_id
            )
            if job is None:
                continue
            if not running:
                await sync_to_async(self.service.postpone)(
                    row.workspace_id, row.plugin_id
                )
                continue
            busy.add(row.workspace_id)
            task = asyncio.create_task(self._run(job), name="plugin-setup-run")
            self._running.add(task)
            task.add_done_callback(self._running.discard)
            started += 1
        return started

    async def _run(self, job: SetupJob) -> None:
        try:
            accessor = await self.open_accessor(str(job.workspace_id))
        except _RUN_ERRORS:
            # The runner went away; the setup waits at the end of the queue.
            await sync_to_async(self.service.postpone)(job.workspace_id, job.plugin_id)
            log.info(
                "plugin_setup_workspace_unreachable", workspace_id=str(job.workspace_id)
            )
            return
        await self.executor.run(job, accessor)
        _state.wake.set()


async def settle_setups(
    runtime: WorkspacePluginRuntimeService,
    workspace_id: uuid.UUID,
    organization_id: uuid.UUID,
    *,
    wait_seconds: float = CHAT_START_WAIT_SECONDS,
) -> None:
    """Queue the setups a chat start finds not ready and wait for them briefly.

    Without a setup worker in this process nothing waits: the plugins join
    once a worker set them up.
    """
    due = await outlast_outage_sync(
        runtime.request_setups, workspace_id, organization_id
    )
    if not due or not _state.worker_alive:
        return
    _state.wake.set()
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        await asyncio.sleep(0.5)
        if await outlast_outage_sync(runtime.setups_settled, workspace_id, due):
            return
    log.info(
        "plugin_setups_continue_in_background",
        workspace_id=str(workspace_id),
        plugins=[str(plugin_id) for plugin_id in due],
    )
