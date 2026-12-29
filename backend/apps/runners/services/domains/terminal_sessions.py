"""Terminals of the users: started once, reached again from any connection.

A terminal belongs to the user who started it; its runner knows that and keeps
it for a while when nobody is connected. The backend remembers nothing: which
clients receive its output is a Socket.IO room, which every API process shares,
and who asked for it stands with its task. A client that lost its connection, or
its API server, attaches again and goes on where it was.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from functools import partial
from typing import TYPE_CHECKING, NamedTuple, Protocol, TypeVar

import structlog
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.exceptions import (
    RunnerCallTimeoutError,
    RunnerOfflineError,
    WorkspaceNotFoundError,
)
from apps.runners.repositories.lifecycle import LIVE_TASK_STATUSES, NewTask
from apps.runners.services.infra.runner_requests import RunnerRequest, exchange
from common import realtime
from common.database_outages import outlast_outage
from common.exceptions import ConflictError
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.shared_reads import start_shared
from common.turns import Turns
from common.utils import generate_uuid
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.repositories.lifecycle import TaskRepository
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.infra.runner_links import RunnerLink, RunnerLinks
    from apps.runners.services.ports import RunnerRepositories, RunnerTransport

logger = structlog.get_logger(__name__)

#: Seconds a client's command waits for a runner that is away for a moment, and
#: before that for the database.
RUNNER_WAIT_SECONDS = 20.0
#: Seconds a terminal has to open, also if the runner restarts meanwhile. The
#: clients wait 120 seconds.
START_SECONDS = 90.0
#: Seconds between two looks at the task of a terminal that opens. Its runner
#: may be connected to another process, which closes the task.
_LOOK_SECONDS = 1.0
#: Seconds a runner has to confirm a client's command. Input itself may wait 10
#: seconds there: for the terminal after a restart, then for the guest.
_ANSWER_TIMEOUT = 12.0
#: Seconds between the renewals of attached terminals. Runners before 1.0 end a
#: terminal after 90 seconds without one, later ones after 15 minutes.
RENEWAL_SECONDS = 20.0
#: Bytes of input one client may have waiting for one terminal.
_MAX_WAITING_INPUT = 256 * 1024
#: Attaches behind any output: tells whose the terminal is, repeats nothing.
_AT_THE_END = 2**53 - 1
_ROOMS = "terminal:"

P = TypeVar("P")


class WorkspaceUseCheck(Protocol):
    """Whether a member may still use a workspace (``WorkspaceAccessService``)."""

    def can_user_access_workspace(
        self, user_id: int | str, workspace_id: str, *, access: WorkspaceAccess
    ) -> bool:
        """Return whether an active member of the org may reach it with *access*."""
        ...


class TerminalAddress(NamedTuple):
    """Where a terminal runs; only its runner can send to its room."""

    runner_id: str
    workspace_id: str
    terminal_id: str

    @property
    def room(self) -> str:
        """The room of the clients attached to the terminal."""
        return f"{_ROOMS}{self.runner_id}:{self.workspace_id}:{self.terminal_id}"

    @classmethod
    def of_room(cls, room: str) -> TerminalAddress:
        """Return the terminal a room belongs to."""
        return cls(*room.removeprefix(_ROOMS).split(":", 2))


async def load_runner_task(
    tasks: type[TaskRepository],
    ownership: OwnershipService,
    task_id: object,
    workspace_id: str,
    runner_id: str | None,
) -> Task | None:
    """Return the task only when it belongs to this runner and workspace."""
    try:
        task_uuid = uuid.UUID(str(task_id))
    except (ValueError, TypeError, AttributeError):
        task_uuid = None
    task = (
        await sync_to_async(tasks.get_by_id)(task_uuid)
        if task_uuid is not None
        else None
    )
    if task is None or str(task.workspace_id) != str(workspace_id):
        logger.warning(
            "runner_event_rejected",
            reason="task of another workspace",
            task_id=task_id,
            workspace_id=workspace_id,
        )
        return None
    if not ownership.validate_task_runner(task, runner_id):
        return None
    return task


class TerminalSessionsService:
    """Terminals: start, attach, runner events, client input and leases."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        *,
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
        runner_links: RunnerLinks,
        workspace_access: WorkspaceUseCheck,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = repositories.tasks
        self.runners = repositories.runners
        self.workspaces = repositories.workspaces
        self.ownership = ownership
        self.runner_transport = runner_transport
        self.runner_links = runner_links
        self.workspace_access = workspace_access
        #: What a runner tells about one terminal, by room.
        self._events: Turns[str] = Turns()
        #: What one client sends to one terminal, by its session and the ids.
        self._commands: Turns[tuple[str, str, str]] = Turns(max_size=_MAX_WAITING_INPUT)
        self._renewals: asyncio.Task[None] | None = None

    # --- Start --------------------------------------------------------------------

    async def start_terminal(
        self,
        workspace_id: uuid.UUID,
        cols: int = 80,
        rows: int = 24,
        *,
        user_id: int,
        client_id: str | None = None,
    ) -> Task:
        """Have the runner open a terminal; return the task that tells how it went.

        The terminal belongs to the user; ``client_id`` is the frontend
        connection that receives it (see :meth:`handle_terminal_started`).
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))

        self.ownership.ensure_workspace_available(workspace)
        self.ownership.ensure_running(workspace, "to start a terminal")
        link = await self._ready(workspace.runner)

        task_id = generate_uuid()
        task = await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=task_id,
                runner=link.runner,
                task_type=TaskType.START_TERMINAL,
                workspace=workspace,
                requested_by_id=user_id,
                requesting_client=(
                    client_id if client_id and client_id.isprintable() else ""
                ),
            )
        )
        await sync_to_async(self.tasks.mark_in_progress)(task)
        start_shared(
            self._open(
                link,
                {
                    "task_id": str(task_id),
                    "workspace_id": str(workspace_id),
                    "cols": cols,
                    "rows": rows,
                    "owner": str(user_id),
                },
            )
        )
        logger.info(
            "start_terminal_dispatched",
            runner_id=str(link.runner.id),
            workspace_id=workspace_id,
            task_id=task_id,
        )
        await self._record_activity(workspace)
        return task

    async def _open(self, link: RunnerLink, start: runner_events.TerminalStart) -> None:
        """Ask the runner for a terminal until its task is over, or give it up.

        The runner opens one terminal per task, however often it is asked.
        """

        async def send() -> None:
            await self.runner_transport.emit_to_runner(
                link.runner, runner_events.TASK_START_TERMINAL, start
            )

        task_id = uuid.UUID(start["task_id"])
        over = asyncio.create_task(self._over(task_id))
        try:
            async with asyncio.timeout(START_SECONDS):
                await exchange(link, RunnerRequest(start["task_id"], send, over))
        except Exception:
            # Task boundary: whatever went wrong, the user has to hear of it.
            logger.exception(
                "terminal_not_opened", task_id=start["task_id"], secret_safe=True
            )
            await self._give_up(task_id)
        finally:
            over.cancel()

    async def _over(self, task_id: uuid.UUID) -> None:
        """Wait until a task is over."""
        while True:
            await asyncio.sleep(_LOOK_SECONDS)
            try:
                if await self._live_task(task_id) is None:
                    return
            except (OperationalError, InterfaceError):
                logger.info("terminal_task_not_read", task_id=str(task_id))

    async def _live_task(self, task_id: uuid.UUID) -> Task | None:
        """Return a task that is not over yet."""
        task = await sync_to_async(self.tasks.get_by_id)(task_id)
        return task if task and task.status in LIVE_TASK_STATUSES else None

    async def _give_up(self, task_id: uuid.UUID) -> None:
        """End the task of a terminal that did not open in time; tell its user."""
        task = await self._live_task(task_id)
        if task is not None:
            error = "The runner did not open the terminal in time"
            await sync_to_async(self.tasks.fail)(task, error)
            await self._tell_failure(task, error)

    @staticmethod
    async def _tell_failure(task: Task, error: str) -> None:
        """Tell the clients that wait for the terminal of a task that it failed."""
        workspace_id = str(task.workspace_id)
        await realtime.emit_to_frontend(
            frontend_events.WORKSPACE_ERROR,
            {"workspace_id": workspace_id, "task_id": str(task.id), "error": error},
            workspace_id,
        )

    async def _reached(self, runner: Runner) -> Runner:
        """Return the connected runner, see :meth:`_ready`."""
        return (await self._ready(runner)).runner

    async def _ready(self, runner: Runner) -> RunnerLink:
        """Return a link to the connected runner; wait if it is away for a moment.

        Raises:
            RunnerOfflineError: It did not return in time.
        """
        link = self.runner_links.link(runner)
        try:
            async with asyncio.timeout(RUNNER_WAIT_SECONDS):
                await link.ready()
        except TimeoutError as exc:
            raise RunnerOfflineError(str(runner.id)) from exc
        return link

    # --- Events of the runner -----------------------------------------------------

    async def handle_terminal_started(
        self, runner_id: str, data: runner_events.TerminalStarted
    ) -> None:
        """Attach the client that asked for a terminal and tell its user.

        Only this runner's start task for this workspace may announce one. Any
        other connection of the user, such as the one after a reconnect,
        attaches by itself. A terminal of nobody ends at once, and so does one
        that was given up. The runner may announce one again.
        """
        address = TerminalAddress(runner_id, data["workspace_id"], data["terminal_id"])
        async with self._events.turn(address.room):
            task = await load_runner_task(
                self.tasks,
                self.ownership,
                data["task_id"],
                address.workspace_id,
                runner_id,
            )
            if task is None or task.status == TaskStatus.COMPLETED.value:
                return
            if task.status == TaskStatus.FAILED.value:
                await self._end(address)
                return
            if task.requested_by_id is None:
                await self._end(address)
                await self._tell_failure(
                    task, "The terminal could not be given to its user"
                )
            else:
                await self._give_to_user(task, address, data)
            # Until then the runner is asked again, so nothing is lost here.
            await sync_to_async(self.tasks.complete)(task)
            logger.info(
                "terminal_started",
                workspace_id=address.workspace_id,
                terminal_id=address.terminal_id,
                owned=task.requested_by_id is not None,
            )

    async def _give_to_user(
        self, task: Task, address: TerminalAddress, data: runner_events.TerminalStarted
    ) -> None:
        """Attach the client that asked for a terminal and tell its user."""
        user_id = str(task.requested_by_id)
        for sid in self._starters(task, user_id):
            await realtime.join_frontend_room(sid, address.room)
        started: frontend_events.TerminalStarted = {
            "workspace_id": address.workspace_id,
            "terminal_id": address.terminal_id,
            "task_id": data["task_id"],
        }
        if "position" in data:
            started["position"] = data["position"]
        await realtime.emit_to_rooms(
            frontend_events.TERMINAL_STARTED, started, [realtime.user_room(user_id)]
        )

    @staticmethod
    def _starters(task: Task, user_id: str) -> set[str]:
        """Return the clients that receive a terminal without attaching to it.

        A request that names no client is for those of the user that watch the
        workspace here. A client known to be somebody else's never is.
        """
        client = task.requesting_client
        if not client:
            return realtime.workspace_subscribers(str(task.workspace_id), user_id)
        return {client} if realtime.frontend_user(client) in {None, user_id} else set()

    async def handle_terminal_output(
        self, runner_id: str, data: runner_events.TerminalOutput
    ) -> None:
        """Forward output to the clients attached to the terminal (no DB)."""
        address = TerminalAddress(runner_id, data["workspace_id"], data["terminal_id"])
        output: frontend_events.TerminalOutput = {
            "workspace_id": address.workspace_id,
            "terminal_id": address.terminal_id,
            "data": data["data"],
        }
        if "position" in data:
            output["position"] = data["position"]
        async with self._events.turn(address.room):
            await realtime.emit_to_rooms(
                frontend_events.TERMINAL_OUTPUT, output, [address.room]
            )

    async def handle_terminal_closed(
        self, runner_id: str, data: runner_events.TerminalClosed
    ) -> None:
        """Tell the attached clients that and why their terminal ended."""
        address = TerminalAddress(runner_id, data["workspace_id"], data["terminal_id"])
        closed: frontend_events.TerminalClosed = {
            "workspace_id": address.workspace_id,
            "terminal_id": address.terminal_id,
        }
        if data["reason"]:
            closed["reason"] = data["reason"]
        async with self._events.turn(address.room):
            await realtime.emit_to_rooms(
                frontend_events.TERMINAL_CLOSED, closed, [address.room]
            )
            await realtime.close_frontend_room(address.room)
        logger.info(
            "terminal_closed",
            workspace_id=address.workspace_id,
            terminal_id=address.terminal_id,
            reason=data["reason"],
        )

    # --- Attached clients ---------------------------------------------------------

    async def attach_terminal(
        self, sid: str, data: frontend_events.TerminalAttach
    ) -> None:
        """Let a client of the owner go on with a terminal, wherever it was.

        Raises:
            ConflictError: Not possible at the moment; the client tries again.
        """
        async with self._command(sid, data):
            workspace = await self._usable_workspace(sid, data["workspace_id"])
            position = None
            if (
                workspace is not None
                and workspace.status == WorkspaceStatus.RUNNING.value
            ):
                runner = await self._reached(workspace.runner)
                address = TerminalAddress(
                    str(runner.id), str(workspace.id), data["terminal_id"]
                )
                position = await self._join(sid, runner, address, data.get("position"))
            if position is None:
                await self._tell_unknown(sid, data["workspace_id"], data["terminal_id"])
                return
            await realtime.emit_to_rooms(
                frontend_events.TERMINAL_ATTACHED,
                {
                    "workspace_id": data["workspace_id"],
                    "terminal_id": data["terminal_id"],
                    "position": position,
                },
                [sid],
            )

    async def _join(
        self, sid: str, runner: Runner, address: TerminalAddress, position: int | None
    ) -> int | None:
        """Let a client into the terminal's room; return where its output goes on.

        The runner decides whether the terminal is the user's before the client
        enters, and repeats the output only after that, so none is missed.
        """
        joined = realtime.in_frontend_room(sid, address.room)
        if not joined:
            if await self._attach(sid, runner, address, _AT_THE_END) is None:
                return None
            await realtime.join_frontend_room(sid, address.room)
        reached = await self._attach(sid, runner, address, position)
        if reached is None:
            await realtime.leave_frontend_room(sid, address.room)
        return reached

    async def _attach(
        self, sid: str, runner: Runner, address: TerminalAddress, position: int | None
    ) -> int | None:
        """Ask the runner for the user's terminal; None: gone, or not the user's."""
        user_id = realtime.frontend_user(sid)
        if user_id is None or not runner.attaches_terminals:
            # LEGACY(runner-without-capabilities): only the connection that
            # started a terminal has it; without that the runner ends it.
            return None
        try:
            answer = await self.runner_transport.call_runner(
                runner,
                runner_events.TERMINAL_ATTACH,
                {
                    "workspace_id": address.workspace_id,
                    "terminal_id": address.terminal_id,
                    "owner": user_id,
                    "position": position,
                },
                ack_timeout=_ANSWER_TIMEOUT,
            )
        except RunnerCallTimeoutError as exc:
            raise ConflictError("The runner does not answer") from exc
        if answer.get("ok") and "position" in answer:
            return int(answer["position"])
        if answer.get("code") == "unknown":
            return None
        raise ConflictError(str(answer.get("error") or "The runner does not answer"))

    @staticmethod
    async def _tell_unknown(sid: str, workspace_id: str, terminal_id: str) -> None:
        """Tell a client that it has no such terminal (any more)."""
        await realtime.emit_to_rooms(
            frontend_events.TERMINAL_CLOSED,
            {
                "workspace_id": workspace_id,
                "terminal_id": terminal_id,
                "reason": "unknown",
            },
            [sid],
        )

    async def detach_client(self, sid: str, workspace_id: str) -> None:
        """End the output of a client that left a workspace; terminals go on."""
        for room in realtime.frontend_rooms(_ROOMS):
            if TerminalAddress.of_room(
                room
            ).workspace_id == workspace_id and realtime.in_frontend_room(sid, room):
                await realtime.leave_frontend_room(sid, room)

    # --- Commands of the clients --------------------------------------------------

    @contextlib.asynccontextmanager
    async def _command(
        self,
        sid: str,
        data: frontend_events.TerminalClose | frontend_events.TerminalAttach,
        typed: bytes = b"",
    ) -> AsyncGenerator[bytes]:
        """Wait until what the client sent to the terminal before is done.

        Yields what it typed and typed since, all of which goes together.

        Raises:
            ConflictError: The command failed, for whatever reason. The client
                hears of it and nothing it sent meanwhile is carried out.
        """
        key = (sid, data["workspace_id"], data["terminal_id"])
        async with self._commands.turn(key, typed) as pieces:
            try:
                yield pieces
            except ConflictError:
                raise
            except Exception as exc:
                logger.exception(
                    "terminal_command_failed", terminal_id=key[-1], secret_safe=True
                )
                raise ConflictError(
                    "The server had a problem. What you sent last may not have arrived"
                ) from exc

    async def _deliver(
        self, runner: Runner, event: runner_events.BackendToRunnerEvent[P], command: P
    ) -> None:
        """Send a client's command to its connected runner until that has it.

        Raises:
            ConflictError: The runner is gone, or its connection may have ended
                before the command arrived. Nobody knows, so it is not repeated.
        """
        reached = await self._reached(runner)
        try:
            await self.runner_transport.deliver(
                reached, event, command, ack_timeout=_ANSWER_TIMEOUT
            )
        except RunnerCallTimeoutError as exc:
            raise ConflictError(
                "The runner does not answer. What you sent last may not have arrived"
            ) from exc

    async def _record_activity(self, workspace: Workspace) -> None:
        """Note that a workspace is used; what the user did is done without it."""
        try:
            await sync_to_async(self.workspaces.touch_activity)(workspace)
        except (OperationalError, InterfaceError):
            logger.warning(
                "terminal_activity_not_recorded", workspace_id=str(workspace.pk)
            )

    async def _usable_workspace(self, sid: str, workspace_id: str) -> Workspace | None:
        """Return the workspace of a client's command if its user may use it.

        Waits for a database that is away for a moment.

        Raises:
            ConflictError: The workspace is busy.
        """
        return await outlast_outage(
            partial(self._look_up_workspace, sid, workspace_id),
            seconds=RUNNER_WAIT_SECONDS,
        )

    async def _look_up_workspace(self, sid: str, workspace_id: str) -> Workspace | None:
        """See :meth:`_usable_workspace`."""
        user_id = realtime.frontend_user(sid)
        if user_id is None or not await self._may_use(user_id, workspace_id):
            logger.warning(
                "frontend_event_rejected",
                reason="workspace access",
                sid=sid,
                user_id=user_id,
                workspace_id=workspace_id,
            )
            return None
        return await self.ownership.available_workspace(uuid.UUID(workspace_id))

    async def _may_use(self, user_id: str, workspace_id: str) -> bool:
        return await sync_to_async(self.workspace_access.can_user_access_workspace)(
            user_id, workspace_id, access=WorkspaceAccess.USE
        )

    async def _attached_workspace(
        self, sid: str, data: frontend_events.TerminalClose
    ) -> tuple[Workspace, TerminalAddress] | None:
        """Return where a client's command goes, if it is attached there."""
        workspace = await self._usable_workspace(sid, data["workspace_id"])
        if workspace is None:
            return None
        address = TerminalAddress(
            str(workspace.runner_id), str(workspace.id), data["terminal_id"]
        )
        if not realtime.in_frontend_room(sid, address.room):
            return None
        return workspace, address

    async def forward_terminal_input(
        self, sid: str, data: frontend_events.TerminalInput
    ) -> None:
        """Forward what an attached client typed, in order.

        What it types while the runner has not confirmed the last piece goes
        together with the next one.

        Raises:
            ConflictError: It did not arrive, and nothing typed after it will.
        """
        async with self._command(sid, data, base64.b64decode(data["data"])) as typed:
            target = await self._attached_workspace(sid, data) if typed else None
            if target is None:
                return
            workspace, address = target
            await self._deliver(
                workspace.runner,
                runner_events.TERMINAL_INPUT,
                {
                    "workspace_id": address.workspace_id,
                    "terminal_id": address.terminal_id,
                    "data": base64.b64encode(typed).decode("ascii"),
                },
            )
            await self._record_activity(workspace)

    async def forward_terminal_resize(
        self, sid: str, data: frontend_events.TerminalResize
    ) -> None:
        """Forward the size of an attached client's window."""
        async with self._command(sid, data):
            target = await self._attached_workspace(sid, data)
            if target is None:
                return
            workspace, address = target
            await self._deliver(
                workspace.runner,
                runner_events.TERMINAL_RESIZE,
                {
                    "workspace_id": address.workspace_id,
                    "terminal_id": address.terminal_id,
                    "cols": data.get("cols", 80),
                    "rows": data.get("rows", 24),
                },
            )

    async def forward_terminal_close(
        self, sid: str, data: frontend_events.TerminalClose
    ) -> None:
        """End a terminal of the user, also one the client is not attached to.

        The client leaves it at once: a terminal whose runner never hears of
        this ends because nobody renews it.
        """
        async with self._command(sid, data):
            workspace = await self._usable_workspace(sid, data["workspace_id"])
            if workspace is None:
                return
            address = TerminalAddress(
                str(workspace.runner_id), str(workspace.id), data["terminal_id"]
            )
            attached = realtime.in_frontend_room(sid, address.room)
            if attached:
                await realtime.leave_frontend_room(sid, address.room)
            runner = await self._reached(workspace.runner)
            if (
                attached
                or await self._attach(sid, runner, address, _AT_THE_END) is not None
            ):
                await self._close(runner, address)

    async def _end(self, address: TerminalAddress) -> None:
        """Ask the runner of *address* to end the terminal."""
        runner_ids = [uuid.UUID(address.runner_id)]
        for runner in await sync_to_async(self.runners.list_by_ids)(runner_ids):
            await self._close(runner, address)

    async def _close(self, runner: Runner, address: TerminalAddress) -> None:
        """Ask the runner to end a terminal; it does so by itself later."""
        try:
            await self.runner_transport.emit_to_runner(
                runner,
                runner_events.TERMINAL_CLOSE,
                {
                    "workspace_id": address.workspace_id,
                    "terminal_id": address.terminal_id,
                },
            )
        except RunnerOfflineError:
            logger.info("terminal_close_deferred", terminal_id=address.terminal_id)

    # --- Leases -------------------------------------------------------------------

    def keep_renewing(self) -> None:
        """Renew the terminals of the clients connected here while there are any."""
        if self._renewals is None or self._renewals.done():
            self._renewals = start_shared(self._renew_regularly())

    async def _renew_regularly(self) -> None:
        while realtime.has_frontends():
            await asyncio.sleep(RENEWAL_SECONDS)
            try:
                await self.renew_terminal_leases()
            except Exception:
                # Loop boundary: the leases outlast several attempts.
                logger.exception("terminal_renewal_failed", secret_safe=True)

    async def renew_terminal_leases(self) -> None:
        """Tell the runners which terminals a client of this process is attached to.

        A runner ends a terminal that nobody renews for a while. Members who
        may no longer use the workspace lose theirs here.
        """
        leases: dict[uuid.UUID, list[runner_events.TerminalLease]] = defaultdict(list)
        allowed: dict[tuple[str, str], bool] = {}
        for room, clients in realtime.frontend_rooms(_ROOMS).items():
            address = TerminalAddress.of_room(room)
            attached = False
            for sid in clients:
                user_id = realtime.frontend_user(sid)
                if user_id is None:
                    continue
                key = (user_id, address.workspace_id)
                if key not in allowed:
                    allowed[key] = await self._may_use(*key)
                if allowed[key]:
                    attached = True
                else:
                    await self._expel(sid, address)
            if attached:
                leases[uuid.UUID(address.runner_id)].append(
                    {
                        "terminal_id": address.terminal_id,
                        "workspace_id": address.workspace_id,
                    }
                )
        if not leases:
            return
        for runner in await sync_to_async(self.runners.list_by_ids)(leases):
            if runner.sid:
                await self.runner_transport.emit_to_runner(
                    runner,
                    runner_events.TERMINAL_RENEW,
                    {"terminals": leases[runner.id]},
                )

    async def _expel(self, sid: str, address: TerminalAddress) -> None:
        """Take a terminal from a member who may not use the workspace any more."""
        await realtime.leave_frontend_room(sid, address.room)
        await self._tell_unknown(sid, address.workspace_id, address.terminal_id)
        await self._end(address)
