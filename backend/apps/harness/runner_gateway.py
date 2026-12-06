"""Harness implementation of the runners ``HarnessGateway`` port.

Registered from :meth:`HarnessConfig.ready`, so the runner service reaches
harness accessors and session activity without importing ``apps.harness``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from apps.harness.execution.service import get_harness_service
from apps.harness.mcp_client.session_host import session_hosts
from apps.harness.sessions.activity import WorkspaceSessionActivity
from apps.runners.exceptions import HarnessActionError
from apps.runners.services.composition import RunnerService

from .access import runner_accessor, runner_streams
from .access.base import RunnerAccessorError


class RunnerHarnessGateway:
    """Route runner-service callbacks into the agent harness."""

    def owns_runner_reply(self, event: str, data: dict[str, object]) -> bool:
        """Expose local correlation ownership without sharing private registries."""
        return runner_accessor.owns_runner_reply(event, data)

    def route_harness_result(self, data: dict[str, object]) -> bool:
        """Deliver a ``harness:*_result`` payload to its accessor."""
        return runner_accessor.route_harness_result(data)

    def route_harness_file_chunk(self, data: dict[str, object]) -> bool:
        """Deliver a ``harness:read_file_chunk`` payload to its accessor."""
        return runner_accessor.route_harness_file_chunk(data)

    def route_stream_output(self, data: dict[str, object]) -> bool:
        """Deliver a ``workspace:stream_output`` chunk to its byte stream."""
        return runner_streams.route_stream_output(data)

    def route_stream_closed(self, data: dict[str, object]) -> bool:
        """Deliver a ``workspace:stream_closed`` notice to its byte stream."""
        return runner_streams.route_stream_closed(data)

    async def wait_stream_capacity(self, data: dict[str, object]) -> None:
        """Pace runner output to a byte stream's consumer."""
        await runner_streams.wait_stream_capacity(data)

    def fail_streams(
        self, matches_workspace: Callable[[str], bool], error: str
    ) -> None:
        """Fail open byte streams whose workspace id matches the predicate.

        Kept Computer Use hosts of those workspaces close too: their process
        stream is gone (runner disconnect, workspace stop or removal).
        """
        runner_streams.fail_streams(matches_workspace, error)
        session_hosts.close_workspaces(matches_workspace, reason="streams_failed")

    async def desktop_action(
        self,
        runner_service: object,
        workspace_id: str,
        action: str,
        args: dict[str, object],
    ) -> dict[str, object]:
        """Run a correlated desktop action through a harness accessor."""
        if not isinstance(runner_service, RunnerService):
            raise TypeError("desktop actions run through the runners RunnerService")
        accessor = await runner_accessor.create_harness_accessor(
            runner_service, workspace_id
        )
        try:
            return await accessor.desktop_action(action, args)
        except RunnerAccessorError as exc:
            raise HarnessActionError(str(exc)) from exc

    def has_busy_computeruse_session(self, workspace_id: uuid.UUID) -> bool:
        """Return True when a computer-use session is busy in the workspace."""
        return WorkspaceSessionActivity.has_busy_computeruse_session(workspace_id)

    def has_busy_session(self, workspace_id: uuid.UUID) -> bool:
        """Return True when any agent session in the workspace is busy."""
        return WorkspaceSessionActivity.has_busy_session(workspace_id)

    def busy_workspace_ids(self, workspace_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return requested workspaces with busy sessions in one batch."""
        return WorkspaceSessionActivity.busy_workspace_ids(workspace_ids)

    async def abort_busy_computeruse(self, workspace_id: uuid.UUID) -> list[uuid.UUID]:
        """Abort busy computer-use sessions and return their session ids."""
        aborted = await get_harness_service().abort_busy_computeruse_for_workspace(
            workspace_id
        )
        return [session.id for session in aborted]
