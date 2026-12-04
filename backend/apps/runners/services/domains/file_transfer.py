"""Relay editor operations and file-explorer listings.

File contents move over HTTP (``apps.workspace_files``); this service only
relays listing/search requests and the revision-checked editor RPCs.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import structlog
from asgiref.sync import sync_to_async

from common import realtime
from common.generated import realtime_frontend as frontend_events
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import FILE_CHUNK_B64_SIZE, FILE_READ_MAX_CHUNKS

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Workspace
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.domains.workspace_lifecycle import (
        WorkspaceLifecycleService,
    )
    from apps.runners.services.infra.ownership import OwnershipService
    from apps.runners.services.ports import RunnerTransport

logger = structlog.get_logger(__name__)


class FileTransferService:
    """Stateless editor and file-listing relay with explicit collaborators."""

    def __init__(
        self,
        *,
        workspaces: type[WorkspaceRepository],
        ownership: OwnershipService,
        runner_transport: RunnerTransport,
        workspace_lifecycle: WorkspaceLifecycleService,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.workspaces = workspaces
        self.ownership = ownership
        self.runner_transport = runner_transport
        self.workspace_lifecycle = workspace_lifecycle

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
            from apps.runners.exceptions import WorkspaceNotFoundError

            raise WorkspaceNotFoundError(str(workspace_id))
        runner = self.ownership.ensure_git_dispatchable(workspace)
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
        if workspace.runner.is_online:
            await self.runner_transport.emit_to_runner(
                workspace.runner, runner_events.FILES_LIST, data
            )
            await sync_to_async(self.workspaces.touch_activity)(workspace)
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
        if workspace.runner.is_online:
            await self.runner_transport.emit_to_runner(
                workspace.runner, runner_events.FILES_FIND, data
            )
            await sync_to_async(self.workspaces.touch_activity)(workspace)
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
    def validate_runner_file_chunk(cls, event: str, data: dict) -> bool:
        """Validate a runner-originated ``harness:read_file_chunk`` reply.

        Requires a dict payload, non-empty request/path strings, int
        index/total with total in 1..``FILE_READ_MAX_CHUNKS`` and index in
        range, and non-empty string content whose whitespace-cleaned form
        fits ``FILE_CHUNK_B64_SIZE``.
        """
        if event != runner_events.HARNESS_READ_FILE_CHUNK:
            return True
        if not isinstance(data, dict):
            return False
        request_id = data.get("request_id", "")
        path = data.get("path", "")
        if not isinstance(request_id, str) or not request_id.strip():
            return False
        if not isinstance(path, str) or not path.strip():
            return False
        try:
            index = int(data.get("index", -1))
            total = int(data.get("total_chunks", 0))
        except (TypeError, ValueError):
            return False
        # bool is an int subclass; reject it explicitly so True/False
        # can never pass as chunk counters.
        if isinstance(data.get("index"), bool) or isinstance(
            data.get("total_chunks"), bool
        ):
            return False
        if total < 1 or total > FILE_READ_MAX_CHUNKS:
            return False
        if index < 0 or index >= total:
            return False
        content = data.get("content", "")
        if not isinstance(content, str):
            return False
        clean = "".join(content.split())
        if not clean:
            return False
        return len(clean) <= FILE_CHUNK_B64_SIZE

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
