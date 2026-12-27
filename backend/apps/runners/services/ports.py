"""Port protocols for the runners service package.

Only :class:`typing.Protocol` definitions — no implementations and no
imports from ``apps.harness`` / ``apps.credentials``. Concrete adapters
live outside this package; the service depends on these protocols only
via structural typing so tests can inject fakes.

Wiring status (what ``RunnerService`` consumes):

- ``CredentialResolver``: resolves the credentials attached to a workspace
  (``credential_sync.dispatch_credential_inject`` and the ``resume`` /
  ``recreate`` lifecycle paths). Credential selections requested by callers
  (create / update / clone by ``credential_ids``) always resolve through
  ``CredentialSyncService.resolve_credential_selection``.
- ``HarnessGateway``: the only way the runners app reaches the agent
  harness (reply/stream routing, stream failure, viewer desktop actions,
  busy agent checks, workspace activity reads, desktop take-over).
  The harness app registers its implementation at startup
  (``infra/harness_gateway.register_harness_gateway``);
  tests may inject a fake via ``RunnerService(harness_gateway=...)``.
  Repositories never resolve the gateway themselves: lifecycle admissions
  receive ``has_busy_session`` from the service as a predicate evaluated
  under their row lock.

Everything else in ``workspace_lifecycle``, ``terminal_sessions``,
``desktop_sessions`` and ``file_transfer`` uses the shared ``emit_to_frontend``
transport adapter.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, TypeAlias, TypeVar, overload

from apps.runners.repositories.images import (
    ImageBuildJobRepository,
    ImageDefinitionRepository,
    ImageInstanceRepository,
)
from apps.runners.repositories.lifecycle import TaskRepository
from apps.runners.repositories.processes import WorkspaceProcessRepository
from apps.runners.repositories.runner_updates import RunnerUpdateRepository
from apps.runners.repositories.runners import (
    RunnerRepository,
    RunnerSystemMetricsRepository,
)
from apps.runners.repositories.workspaces import WorkspaceRepository
from common.generated import realtime_runner as protocol
from common.runner_reply_relay import ReplyDelivery

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.credentials.services.credentials import ResolvedCredentials
    from apps.runners.models.images import ImageBuildJob, ImageDefinition
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Workspace

P = TypeVar("P")

#: A durable lifecycle command; callers pass the command-specific request.
LifecycleEvent: TypeAlias = protocol.BackendToRunnerCall[
    protocol.LifecycleCommand, protocol.CommandAck
]


@dataclass(frozen=True)
class RunnerRepositories:
    """Persistence adapters selected once at composition time."""

    runners: type[RunnerRepository] = RunnerRepository
    runner_updates: type[RunnerUpdateRepository] = RunnerUpdateRepository
    runner_metrics: type[RunnerSystemMetricsRepository] = RunnerSystemMetricsRepository
    workspaces: type[WorkspaceRepository] = WorkspaceRepository
    tasks: type[TaskRepository] = TaskRepository
    image_instances: type[ImageInstanceRepository] = ImageInstanceRepository
    image_definitions: type[ImageDefinitionRepository] = ImageDefinitionRepository
    build_jobs: type[ImageBuildJobRepository] = ImageBuildJobRepository
    processes: type[WorkspaceProcessRepository] = WorkspaceProcessRepository


class ImageBuilds(Protocol):
    """The runner image build flows that recipe management starts."""

    async def activate_image_definition(self, definition_id: uuid.UUID) -> None:
        """Make a deactivated recipe selectable again."""
        ...

    async def trigger_build_job(
        self,
        *,
        image_definition: ImageDefinition,
        runner: Runner,
        activate: bool = True,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        """Assign a recipe to a runner and, when active, request a build."""
        ...

    def deactivate_runner_image(self, build: ImageBuildJob) -> ImageBuildJob:
        """Disable a runner build's selection without touching its versions."""
        ...

    async def activate_build_job(
        self,
        build: ImageBuildJob,
        *,
        created_by: User | None = None,
        message: str = "",
    ) -> ImageBuildJob:
        """Make a runner build selectable again, building it if needed."""
        ...


class RunnerTransport(Protocol):
    """Socket.IO transport towards a connected runner (catalogue events only)."""

    @overload
    async def emit_to_runner(
        self, runner: Runner, event: LifecycleEvent, data: Mapping[str, Any]
    ) -> None: ...

    @overload
    async def emit_to_runner(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[P] | protocol.BackendToRunnerCall[P, Any],
        data: P,
    ) -> None: ...

    async def emit_to_runner(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[Any]
        | protocol.BackendToRunnerCall[Any, Any],
        data: object,
    ) -> None:
        """Send a fire-and-forget event to *runner*."""
        ...

    async def call_runner(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerCall[P, Any],
        data: P,
        *,
        ack_timeout: float = 15,
    ) -> dict[str, Any]:
        """Send a request/response call to *runner* and return the reply."""
        ...

    async def deliver(
        self,
        runner: Runner,
        event: protocol.BackendToRunnerEvent[P],
        data: P,
        *,
        ack_timeout: float,
    ) -> None:
        """Send an event to *runner* and wait until it has handled it."""
        ...

    async def call_lifecycle(
        self,
        runner: Runner,
        event: LifecycleEvent,
        request: Mapping[str, Any],
        *,
        ack_timeout: float,
    ) -> dict[str, Any]:
        """Deliver a durable lifecycle command with a call; return its ack."""
        ...

    def route_harness_reply(
        self, event: str, data: dict[str, object], runner_id: str | None = None
    ) -> bool | None:
        """Return None for unrelated events, otherwise reply acceptance."""
        ...


class CredentialResolver(Protocol):
    """Resolve the credentials attached to a workspace.

    Phase-4 wiring: ``RunnerService(credential_resolver=...)`` stores the
    object on ``self._credential_resolver``; attached-credential call sites
    use ``resolver.resolve_workspace_credentials(workspace)`` (sync method,
    called via ``sync_to_async``) instead of constructing ``CredentialSvc()``.
    """

    def resolve_workspace_credentials(
        self, workspace: Workspace
    ) -> ResolvedCredentials:
        """Return the resolved credentials for *workspace*."""
        ...


class HarnessGateway(Protocol):
    """Runner-service view of the agent harness.

    Implemented by ``apps.harness`` and registered at app startup, so the
    runner service never imports harness internals. Routing methods return
    True when the payload reached a live harness waiter.
    """

    def route_harness_result(self, data: dict[str, object]) -> bool:
        """Route a ``harness:*_result`` payload to its waiting accessor."""
        ...

    def route_harness_file_chunk(self, data: dict[str, object]) -> bool:
        """Route a ``harness:read_file_chunk`` payload to its accessor."""
        ...

    async def route_stream_output(self, data: dict[str, object]) -> ReplyDelivery:
        """Route a ``workspace:stream_output`` chunk to its byte stream.

        Accepted output returns once the stream's consumer keeps up.
        """
        ...

    async def route_stream_closed(self, data: dict[str, object]) -> ReplyDelivery:
        """Route a ``workspace:stream_closed`` notice to its byte stream."""
        ...

    def fail_streams(
        self, matches_workspace: Callable[[str], bool], error: str
    ) -> None:
        """Fail open byte streams whose workspace id matches the predicate."""
        ...

    async def desktop_action(
        self,
        runner_service: object,
        workspace_id: str,
        action: str,
        args: dict[str, object],
    ) -> dict[str, object]:
        """Run a correlated desktop action in *workspace_id*.

        Raises:
            HarnessActionError: When the runner reports a failure.
            TimeoutError: When no reply arrives in time.
        """
        ...

    def has_busy_computeruse_session(self, workspace_id: uuid.UUID) -> bool:
        """Return True when a computer-use agent drives the desktop (sync)."""
        ...

    def has_busy_session(self, workspace_id: uuid.UUID) -> bool:
        """Return True when any agent session in the workspace is busy (sync).

        Busy includes sessions waiting for a user answer or approval.
        """
        ...

    def busy_workspace_ids(self, workspace_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return requested workspace IDs with any busy root or child session."""
        ...
