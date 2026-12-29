"""Relay editor operations and file-explorer listings.

File contents move over HTTP (``apps.workspace_files``); this service only
relays listing/search requests and the revision-checked editor RPCs.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

import structlog
from asgiref.sync import sync_to_async

from apps.runners.domain.json_guards import is_object
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from common import realtime
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import FILE_CHUNK_B64_SIZE, FILE_READ_MAX_CHUNKS

if TYPE_CHECKING:
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Workspace
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.domains.workspace_lifecycle import (
        WorkspaceLifecycleService,
    )
    from apps.runners.services.infra.context import RunnerInfra

logger = structlog.get_logger(__name__)

P = TypeVar("P")

#: Longest a file request waits for a runner that is away for a moment.
_RETURN_SECONDS = 60.0


class FileTransferService:
    """Stateless editor and file-listing relay with explicit collaborators."""

    def __init__(
        self,
        infra: RunnerInfra,
        *,
        workspaces: type[WorkspaceRepository],
        workspace_lifecycle: WorkspaceLifecycleService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.workspaces = workspaces
        self.ownership = infra.ownership
        self.runner_links = infra.runner_links
        self.runner_transport = infra.runner_transport
        self.workspace_lifecycle = workspace_lifecycle

    async def _connected(self, runner: Runner) -> Runner:
        """Return the runner once it is connected; it may be away for a moment.

        Raises:
            RunnerOfflineError: It is gone, or did not return in time.
        """
        link = self.runner_links.link(runner)
        try:
            async with asyncio.timeout(_RETURN_SECONDS):
                await link.ready()
        except TimeoutError as exc:
            raise RunnerOfflineError(str(runner.id)) from exc
        return link.runner

    async def editor_file_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Relay an owned editor read/save through the existing runner channel."""
        if operation not in {"read", "write"}:
            raise ValueError("Invalid editor operation")
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        runner = await self._connected(
            self.ownership.ensure_git_dispatchable(workspace)
        )
        if operation == "read":
            read: runner_events.FilesEditorRead = {
                "workspace_id": str(workspace_id),
                "path": payload["path"],
            }
            result = await self.runner_transport.call_runner(
                runner, runner_events.FILES_EDITOR_READ, read, ack_timeout=60
            )
        else:
            write: runner_events.FilesEditorWrite = {
                "workspace_id": str(workspace_id),
                "path": payload["path"],
                "content": payload["content"],
                "expected_revision": payload["expected_revision"],
            }
            result = await self.runner_transport.call_runner(
                runner, runner_events.FILES_EDITOR_WRITE, write, ack_timeout=60
            )
        await self.workspace_lifecycle.touch_workspace_activity(workspace_id)
        return result

    async def forward_files_list(
        self, workspace_id: str, data: runner_events.FilesList
    ) -> None:
        """Forward a file explorer listing request from a client to the runner.

        When the runner is offline the client gets a synthetic error result,
        so it does not wait for an answer that never comes.
        """
        workspace = await self._file_request_workspace(workspace_id)
        if workspace is None:
            return
        if await self._forward(workspace, runner_events.FILES_LIST, data):
            return
        offline: frontend_events.FilesListResult = {
            "workspace_id": workspace_id,
            "request_id": data.get("request_id", ""),
            "path": data.get("path", ""),
            "entries": [],
            "error": "Runner is offline",
        }
        await realtime.emit_to_frontend(
            frontend_events.FILES_LIST_RESULT, offline, workspace_id
        )

    async def forward_files_find(
        self, workspace_id: str, data: runner_events.FilesFind
    ) -> None:
        """Forward a workspace file search from a client to the runner."""
        workspace = await self._file_request_workspace(workspace_id)
        if workspace is None:
            return
        if await self._forward(workspace, runner_events.FILES_FIND, data):
            return
        offline: frontend_events.FilesFindResult = {
            "workspace_id": workspace_id,
            "request_id": data.get("request_id", ""),
            "query": data.get("query", ""),
            "paths": [],
            "truncated": False,
            "error": "Runner is offline",
        }
        await realtime.emit_to_frontend(
            frontend_events.FILES_FIND_RESULT, offline, workspace_id
        )

    async def _forward(
        self,
        workspace: Workspace,
        event: runner_events.BackendToRunnerEvent[P],
        data: P,
    ) -> bool:
        """Send a client's request to the runner; return False when it is gone."""
        try:
            runner = await self._connected(workspace.runner)
            await self.runner_transport.emit_to_runner(runner, event, data)
        except RunnerOfflineError:
            return False
        await sync_to_async(self.workspaces.touch_activity)(workspace)
        return True

    async def _file_request_workspace(self, workspace_id: str) -> Workspace | None:
        """Return the workspace of a file request if it exists and is available."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(
            uuid.UUID(workspace_id)
        )
        if workspace is not None:
            self.ownership.ensure_workspace_available(workspace)
        return workspace

    # Runner→backend harness read chunks: dropped/invalid payloads are
    # logged and never routed. Whitespace is normalized and JSON framing
    # lives outside content, so the slice bound applies without slack.
    @classmethod
    def validate_runner_file_chunk(cls, event: str, data: object) -> bool:
        """Validate a runner-originated ``harness:read_file_chunk`` reply.

        Requires a dict payload, non-empty request/path strings, int
        index/total with total in 1..``FILE_READ_MAX_CHUNKS`` and index in
        range, and non-empty string content whose whitespace-cleaned form
        fits ``FILE_CHUNK_B64_SIZE``.
        """
        if event != runner_events.HARNESS_READ_FILE_CHUNK:
            return True
        if not is_object(data):
            return False
        chunk: dict[str, object] = data
        return (
            _chunk_names_ok(chunk)
            and _chunk_position_ok(chunk)
            and _chunk_content_ok(chunk)
        )

    async def handle_files_list_result(
        self, data: runner_events.FilesListResult, runner_id: str | None = None
    ) -> None:
        """Forward a runner's directory listing to subscribed frontends."""
        workspace_id = data["workspace_id"]
        if await self._result_owned(
            runner_events.FILES_LIST_RESULT, workspace_id, runner_id
        ):
            await realtime.emit_to_frontend(
                frontend_events.FILES_LIST_RESULT, data, workspace_id
            )

    async def handle_files_find_result(
        self, data: runner_events.FilesFindResult, runner_id: str | None = None
    ) -> None:
        """Forward a runner's file search result to subscribed frontends."""
        workspace_id = data["workspace_id"]
        if await self._result_owned(
            runner_events.FILES_FIND_RESULT, workspace_id, runner_id
        ):
            await realtime.emit_to_frontend(
                frontend_events.FILES_FIND_RESULT, data, workspace_id
            )

    async def _result_owned(
        self, event: str, workspace_id: str, runner_id: str | None
    ) -> bool:
        """Return whether a result of *runner_id* may reach the workspace's clients.

        Ownership is fail-closed: with a runner claim present, only a valid
        workspace_id owned by that runner may fan out; missing or malformed
        ids drop (they must never bypass ownership).
        """
        if not runner_id:
            return True
        try:
            workspace_uuid = uuid.UUID(workspace_id)
        except ValueError:
            logger.warning(
                "file_transfer_rejected",
                event_name=event,
                reason="invalid workspace_id",
                workspace_id=workspace_id,
            )
            return False
        owner = await sync_to_async(self.workspaces.get_runner_id)(workspace_uuid)
        if owner is None or str(owner) != runner_id:
            logger.warning(
                "file_transfer_rejected",
                event_name=event,
                reason="workspace of another runner",
                workspace_id=workspace_id,
                runner_id=runner_id,
            )
            return False
        return True


def _chunk_names_ok(chunk: Mapping[str, object]) -> bool:
    """Tell whether a chunk names its request and path."""
    request_id = chunk.get("request_id", "")
    path = chunk.get("path", "")
    return (
        isinstance(request_id, str)
        and bool(request_id.strip())
        and isinstance(path, str)
        and bool(path.strip())
    )


def _chunk_counter(value: object) -> int | None:
    """Return a chunk counter as an int; booleans and garbage are refused."""
    # bool is an int subclass; reject it explicitly so True/False can never
    # pass as chunk counters.
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (ValueError, OverflowError):
        return None


def _chunk_position_ok(chunk: Mapping[str, object]) -> bool:
    """Tell whether a chunk's index lies within its announced total."""
    index = _chunk_counter(chunk.get("index", -1))
    total = _chunk_counter(chunk.get("total_chunks", 0))
    if index is None or total is None:
        return False
    return 1 <= total <= FILE_READ_MAX_CHUNKS and 0 <= index < total


def _chunk_content_ok(chunk: Mapping[str, object]) -> bool:
    """Tell whether a chunk carries content within the frame budget."""
    content = chunk.get("content", "")
    if not isinstance(content, str):
        return False
    clean = "".join(content.split())
    return bool(clean) and len(clean) <= FILE_CHUNK_B64_SIZE
