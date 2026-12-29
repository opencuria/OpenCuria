"""Authorized desktop viewer sessions: leases, tickets, start/stop and clipboard."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypedDict

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.runners.enums import TaskType
from apps.runners.exceptions import (
    HarnessActionError,
    WorkspaceStateError,
)
from apps.runners.repositories.lifecycle import NewTask
from apps.runners.services.runner_access import reachable
from common import realtime
from common.exceptions import ConflictError, ServiceUnavailableError
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import JsonObject
from common.tickets import DESKTOP_TICKETS, EntryGrant
from common.utils import generate_uuid
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.workspaces import Task, Workspace
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories
    from apps.runners.services.session_state import DesktopInfo

    from .workspace_access import WorkspaceAccessService

logger = structlog.get_logger(__name__)


class ViewerIdentity(TypedDict):
    """Backend-derived identity of one viewer lease (never client-provided)."""

    lease_id: str
    owner_id: str
    kind: Literal["viewer"]


class DesktopProxyTarget(TypedDict):
    """The connected runner serving a workspace's active desktop."""

    runner_id: str
    runner_sid: str
    desktop_info: DesktopInfo
    guest_os: str


@dataclass(frozen=True)
class _ViewerRequest:
    """A viewer's request to start or stop the desktop at an intent revision."""

    workspace_id: uuid.UUID
    user: User
    organization_id: uuid.UUID
    viewer_client_id: uuid.UUID
    intent_revision: int


@dataclass(frozen=True)
class _ViewerIntent:
    """An authorized viewer lease bound to the runner's desktop epoch."""

    workspace: Workspace
    identity: ViewerIdentity
    revision: int
    epoch: str

    def payload(self, task: Task) -> runner_events.DesktopViewerTask:
        """Return the desktop task payload of this lease."""
        return {
            "task_id": str(task.id),
            "workspace_id": str(self.workspace.id),
            **self.identity,
            "revision": self.revision,
            "epoch": self.epoch,
        }


@dataclass(frozen=True)
class _ClipboardRead:
    """A viewer's clipboard read, optionally copying the selection first."""

    workspace_id: uuid.UUID
    user: User
    organization_id: uuid.UUID
    copy_selection: bool
    shift: bool


class DesktopSessionsService:
    """Desktop viewer leases, tickets, start/stop and clipboard."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        desktop_action: Callable[
            [str, str, dict[str, object]], Awaitable[dict[str, object]]
        ],
        workspace_access: WorkspaceAccessService,
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.tasks = repositories.tasks
        self.workspaces = repositories.workspaces
        self.state = infra.state
        self.desktop_action = desktop_action
        self.harness = infra.harness
        self.ownership = infra.ownership
        self.runner_transport = infra.runner_transport
        self.session_store = infra.session_store
        self.workspace_access = workspace_access

    @staticmethod
    def viewer_identity(
        workspace_id: uuid.UUID, user_id: int, viewer_client_id: uuid.UUID
    ) -> ViewerIdentity:
        """Derive a viewer identity; caller-provided owner IDs are never accepted."""
        client = uuid.UUID(str(viewer_client_id))
        return {
            "lease_id": str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"opencuria:viewer:{workspace_id}:{user_id}:{client}",
                )
            ),
            "owner_id": str(user_id),
            "kind": "viewer",
        }

    async def _viewer_workspace(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> Workspace:
        """Apply shared REST and proxy workspace authorization."""
        workspace = await sync_to_async(self.workspace_access.get_workspace_for_user)(
            workspace_id,
            user=user,
            organization_id=organization_id,
            access=WorkspaceAccess.USE,
        )
        self.ownership.ensure_workspace_available(workspace)
        reachable(workspace.runner)
        return workspace

    async def _viewer_rpc(
        self, workspace_id: uuid.UUID, action: str, args: dict[str, object]
    ) -> JsonObject:
        """Use the existing correlated desktop_action transport."""
        try:
            return await self.desktop_action(str(workspace_id), action, args)
        except (HarnessActionError, TimeoutError) as exc:
            raise ConflictError(
                "Viewer desktop operation could not be confirmed"
            ) from exc

    async def _held_viewer_claim(
        self, workspace_id: uuid.UUID, identity: ViewerIdentity
    ) -> dict[str, object]:
        """Return the input claim of the viewer's held lease.

        Raises:
            ConflictError: The viewer holds no lease (its desktop is closed).
        """
        own = await self._viewer_rpc(
            workspace_id, "lease_status", {"lease_id": identity["lease_id"]}
        )
        if own.get("lease_state") != "held":
            raise ConflictError("Open the desktop before taking control")
        return {
            "lease_id": identity["lease_id"],
            "epoch": own.get("epoch"),
            "revision": own.get("revision"),
        }

    async def set_desktop_control(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        take: bool,
    ) -> JsonObject:
        """Take the desktop input for the user's viewer, or give it back.

        Taking control never stops an agent: its desktop and browser actions
        wait until the user gives control back, closes the viewer or its
        lease lapses. Only one user controls the desktop at a time.
        """
        await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        claim = await self._held_viewer_claim(workspace_id, identity)
        result = await self._viewer_rpc(
            workspace_id, "input_acquire" if take else "input_release", claim
        )
        if not result.get("ok"):
            raise ConflictError("Another user controls the desktop")
        control = await self._control(workspace_id, identity)
        await realtime.emit_to_frontend(
            frontend_events.DESKTOP_CONTROL,
            {
                "workspace_id": str(workspace_id),
                "user_control": bool(control["user_control"]),
            },
            str(workspace_id),
        )
        logger.info(
            "desktop_control_changed",
            workspace_id=workspace_id,
            user_id=user.id,
            user_control=control["user_control"],
        )
        return control

    @asynccontextmanager
    async def user_input(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
    ) -> AsyncGenerator[None]:
        """Hold the desktop input for the user's viewer while the block runs.

        A viewer that controls the desktop keeps control. Otherwise it takes
        control for the block and gives it back afterwards: agents wait and
        drop what they observed meanwhile, as with "Take control". The block
        is short (filling a login), so the change is not announced.

        Raises:
            ConflictError: The viewer holds no lease, or another user
                controls the desktop.
        """
        await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        if (await self._control(workspace_id, identity))["own_control"]:
            yield
            return
        claim = await self._held_viewer_claim(workspace_id, identity)
        result = await self._viewer_rpc(workspace_id, "input_acquire", claim)
        if not result.get("ok"):
            raise ConflictError("Another user controls the desktop")
        try:
            yield
        finally:
            await self._viewer_rpc(workspace_id, "input_release", claim)

    async def _control(
        self, workspace_id: uuid.UUID, identity: ViewerIdentity | None
    ) -> JsonObject:
        """Whether a user controls the desktop input, and whether it is *identity*."""
        status = await self._viewer_rpc(workspace_id, "input_status", {})
        user_control = bool(status.get("user_control"))
        return {
            "user_control": user_control,
            "own_control": user_control
            and identity is not None
            and status.get("input_owner") == identity["lease_id"],
        }

    def _live_desktop(self, workspace: Workspace) -> DesktopInfo | None:
        """Return the workspace's desktop, None when none runs.

        Raises:
            ServiceUnavailableError: The runner has not told this process its
                desktops yet, so a missing one may well run.
        """
        info = self.session_store.get_desktop_info(str(workspace.id))
        runner = workspace.runner
        if (
            info is None
            and workspace.status == WorkspaceStatus.RUNNING.value
            and not self.session_store.knows_desktops(str(runner.id), runner.sid)
        ):
            raise _unreachable()
        return info

    async def viewer_desktop_status(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID | None = None,
    ) -> JsonObject:
        """Return global summaries and only the authenticated client's intent."""
        workspace = await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        info = self._live_desktop(workspace) or {}
        result: JsonObject = {
            "active": bool(info),
            "proxy_url": f"/ws/desktop/{workspace_id}/" if info else None,
            "viewer_held": bool(info.get("viewer")),
            "computer_use_active": bool(info.get("computer_use")),
            "mcp_active": bool(info.get("mcp")),
            "holder_count": int(info.get("holder_count", 0)),
            "viewer_lease_state": "unknown",
            "revision": None,
            "epoch": None,
        }
        identity = None
        if viewer_client_id is not None:
            identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
            own = await self._viewer_rpc(
                workspace_id, "lease_status", {"lease_id": identity["lease_id"]}
            )
            result.update(
                viewer_lease_state=own.get("lease_state", "unknown"),
                revision=own.get("revision"),
                epoch=own.get("epoch"),
            )
        if info:
            result.update(await self._control(workspace_id, identity))
        return result

    async def issue_desktop_ticket(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        session: str,
    ) -> str:
        """Return a single-use ticket that opens the desktop viewer for *user*.

        The ticket replaces access tokens in viewer URLs; the proxy re-checks
        workspace access and the login *session* that asked for it when
        redeeming it and on every later request.
        """
        await sync_to_async(self.workspace_access.get_workspace_for_user)(
            workspace_id,
            user=user,
            organization_id=organization_id,
            access=WorkspaceAccess.USE,
        )
        return DESKTOP_TICKETS.issue_ticket(
            str(workspace_id), EntryGrant(user_id=user.id, session=session)
        )

    def get_desktop_proxy_target(self, workspace_id: str) -> DesktopProxyTarget | None:
        """Return the connected runner serving the workspace's active desktop.

        Raises:
            ServiceUnavailableError: The runner is away for a moment, or this
                process cannot tell yet.
        """
        workspace = self.workspaces.get_by_id(uuid.UUID(workspace_id))
        if workspace is None or not workspace.runner.takes_work(now=timezone.now()):
            return None
        desktop_info = self._live_desktop(workspace)
        if desktop_info is None:
            return None
        if not workspace.runner.sid:
            raise _unreachable()
        return DesktopProxyTarget(
            runner_id=str(workspace.runner_id),
            runner_sid=workspace.runner.sid,
            desktop_info=desktop_info,
            guest_os=workspace.guest_os,
        )

    async def renew_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> JsonObject:
        """Extend an existing intent, never reserve or restart a desktop."""
        await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        identity = self.viewer_identity(workspace_id, user.id, viewer_client_id)
        own = await self._viewer_rpc(
            workspace_id, "lease_status", {"lease_id": identity["lease_id"]}
        )
        if own.get("lease_state") != "held" or own.get("revision") != intent_revision:
            raise ConflictError("Viewer lease is not held at this revision")
        response = await self._viewer_rpc(
            workspace_id,
            "renew",
            {
                "lease_id": identity["lease_id"],
                "epoch": own["epoch"],
                "revision": intent_revision,
            },
        )
        return {
            "viewer_lease_state": response.get("lease_state", "unknown"),
            "revision": response.get("revision", intent_revision),
            "epoch": response.get("epoch"),
        }

    async def start_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> Task:
        """Dispatch a start_desktop task to the runner."""
        intent = await self._viewer_intent(
            _ViewerRequest(
                workspace_id, user, organization_id, viewer_client_id, intent_revision
            )
        )
        workspace = intent.workspace
        if workspace.status != WorkspaceStatus.RUNNING.value:
            raise WorkspaceStateError("Workspace must be running")
        task = await self._create_desktop_task(workspace, TaskType.START_DESKTOP)
        await self.runner_transport.emit_to_runner(
            workspace.runner,
            runner_events.TASK_START_DESKTOP,
            {
                **intent.payload(task),
                "desktop_width": workspace.desktop_width,
                "desktop_height": workspace.desktop_height,
            },
        )
        await sync_to_async(self.tasks.mark_in_progress)(task)
        logger.info(
            "start_desktop_dispatched",
            runner_id=str(workspace.runner.id),
            workspace_id=workspace_id,
            task_id=task.id,
        )
        await sync_to_async(self.workspaces.touch_activity)(workspace)
        return task

    async def stop_desktop(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> Task:
        """Dispatch a stop_desktop task to the runner."""
        intent = await self._viewer_intent(
            _ViewerRequest(
                workspace_id, user, organization_id, viewer_client_id, intent_revision
            )
        )
        workspace = intent.workspace
        task = await self._create_desktop_task(workspace, TaskType.STOP_DESKTOP)
        await self.runner_transport.emit_to_runner(
            workspace.runner, runner_events.TASK_STOP_DESKTOP, intent.payload(task)
        )
        await sync_to_async(self.tasks.mark_in_progress)(task)
        logger.info(
            "stop_desktop_dispatched",
            runner_id=str(workspace.runner.id),
            workspace_id=workspace_id,
            task_id=task.id,
        )
        return task

    async def _viewer_intent(self, request: _ViewerRequest) -> _ViewerIntent:
        """Authorize a viewer and bind its lease to the desktop's epoch."""
        workspace = await self._viewer_workspace(
            request.workspace_id,
            user=request.user,
            organization_id=request.organization_id,
        )
        if request.intent_revision < 1:
            raise ValueError("intent_revision must be positive")
        identity = self.viewer_identity(
            request.workspace_id, request.user.id, request.viewer_client_id
        )
        binding = await self._viewer_rpc(request.workspace_id, "binding", {})
        return _ViewerIntent(
            workspace=workspace,
            identity=identity,
            revision=request.intent_revision,
            epoch=binding["epoch"],
        )

    async def _create_desktop_task(
        self, workspace: Workspace, task_type: TaskType
    ) -> Task:
        """Record a desktop task of the workspace's runner."""
        return await sync_to_async(self.tasks.create)(
            NewTask(
                task_id=generate_uuid(),
                runner=workspace.runner,
                task_type=task_type,
                workspace=workspace,
            )
        )

    async def write_desktop_clipboard(
        self,
        workspace_id: uuid.UUID,
        text: str,
        *,
        user: User,
        organization_id: uuid.UUID,
    ) -> None:
        """Write plain text into a running desktop session clipboard."""
        workspace = await self._active_desktop_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        response = await self.runner_transport.call_runner(
            workspace.runner,
            runner_events.DESKTOP_CLIPBOARD_WRITE,
            {
                "workspace_id": str(workspace_id),
                "text": text,
            },
            ack_timeout=120,
        )
        if response.get("ok") is False:
            raise RuntimeError(str(response.get("error") or "Clipboard write failed"))
        await sync_to_async(self.workspaces.touch_activity)(workspace)

    async def read_desktop_clipboard(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        copy_selection: bool = False,
        shift: bool = False,
    ) -> str:
        """Read clipboard text, optionally copying the current desktop selection."""
        if type(copy_selection) is not bool:
            raise ValueError("copy_selection must be a boolean")
        if type(shift) is not bool:
            raise ValueError("shift must be a boolean")
        if shift and not copy_selection:
            raise ValueError("shift requires copy_selection")
        read = _ClipboardRead(
            workspace_id, user, organization_id, copy_selection, shift
        )
        if not copy_selection:
            return await self._read_clipboard(read)
        try:
            async with asyncio.timeout(4):
                return await self._read_clipboard(read)
        except (RuntimeError, TimeoutError, SocketIOTimeoutError):
            raise ConflictError(_SELECTION_UNAVAILABLE) from None

    async def _active_desktop_workspace(
        self, workspace_id: uuid.UUID, *, user: User, organization_id: uuid.UUID
    ) -> Workspace:
        """Authorize a viewer of a workspace whose desktop session runs."""
        workspace = await self._viewer_workspace(
            workspace_id, user=user, organization_id=organization_id
        )
        if self._live_desktop(workspace) is None:
            raise ConflictError(
                "Desktop session is not active. Start the desktop first."
            )
        return workspace

    async def _read_clipboard(self, read: _ClipboardRead) -> str:
        """Read the clipboard, copying the selection first when asked."""
        workspace = await self._active_desktop_workspace(
            read.workspace_id, user=read.user, organization_id=read.organization_id
        )
        if read.copy_selection:
            await self._ensure_selection_copyable(read.workspace_id)
        args: runner_events.DesktopClipboardRead = {
            "workspace_id": str(read.workspace_id)
        }
        if read.copy_selection:
            args["copy_selection"] = True
            if read.shift:
                args["shift"] = True
        response = await self.runner_transport.call_runner(
            workspace.runner,
            runner_events.DESKTOP_CLIPBOARD_READ,
            args,
            ack_timeout=3.5 if read.copy_selection else 120,
        )
        await sync_to_async(self.workspaces.touch_activity)(workspace)
        return _clipboard_text(response, copy_selection=read.copy_selection)

    async def _ensure_selection_copyable(self, workspace_id: uuid.UUID) -> None:
        """Refuse to copy a selection while computer use drives the desktop.

        A user who took control drives it themselves.
        """
        info = self.session_store.get_desktop_info(str(workspace_id)) or {}
        busy = bool(info.get("computer_use")) or await sync_to_async(
            self.harness().has_busy_computeruse_session
        )(workspace_id)
        if busy and not (await self._control(workspace_id, None))["user_control"]:
            raise ConflictError(_SELECTION_UNAVAILABLE)


_SELECTION_UNAVAILABLE = "Unable to copy the desktop selection. Try again."


def _unreachable() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "The desktop is not reachable for a moment. Try again."
    )


def _clipboard_text(response: Mapping[str, object], *, copy_selection: bool) -> str:
    """Return the clipboard text of a runner answer, or raise on failure."""
    text = response.get("text", "")
    if copy_selection:
        if response.get("ok") is not True or not isinstance(text, str):
            raise RuntimeError("Unable to copy the desktop selection")
        return text
    if response.get("ok") is False:
        raise RuntimeError(str(response.get("error") or "Clipboard read failed"))
    return text if isinstance(text, str) else str(text)
