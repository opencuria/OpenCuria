"""Dispatch validated Git operations and correlate owned runner replies."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async

from apps.runners.domain.git_validation import (
    GIT_ALLOWED_ARGS,
    validate_git_args,
    validate_repo_path,
)
from apps.runners.domain.json_guards import is_object
from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceNotFoundError,
)
from apps.runners.services.infra.rpc_registry import PendingGitRequest
from apps.runners.services.infra.runner_requests import (
    RunnerRequest,
    exchange,
    explain_interruption,
)
from common.correlation_ids import new_correlation_id
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import JsonObject

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.runners import Runner

if TYPE_CHECKING:
    from apps.runners.repositories.workspaces import WorkspaceRepository
    from apps.runners.services.domains.workspace_lifecycle import (
        WorkspaceLifecycleService,
    )
    from apps.runners.services.infra.context import RunnerInfra

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _GitReply:
    """A runner reply that matches its pending request."""

    request_id: str
    workspace_uuid: uuid.UUID


@dataclass(frozen=True)
class _GitCall:
    """One git:operation RPC and the time the backend waits for it."""

    payload: runner_events.GitOperation
    runner: Runner
    budget_seconds: float


def _reply_workspace(
    data: Mapping[str, object], pending: PendingGitRequest, request_id: str
) -> uuid.UUID | None:
    """Return the reply's workspace when it is the pending request's one."""
    workspace_id = str(data.get("workspace_id", "") or "")
    if not workspace_id:
        logger.warning(
            "git_operation_result_rejected",
            reason="missing workspace_id",
            request_id=request_id,
        )
        return None
    try:
        workspace_uuid = uuid.UUID(workspace_id)
    except (ValueError, TypeError, AttributeError):
        logger.warning(
            "git_operation_result_rejected",
            reason="invalid workspace_id",
            workspace_id=workspace_id,
        )
        return None
    if workspace_id != pending.workspace_id:
        logger.warning(
            "git_operation_result_rejected",
            reason="workspace_id mismatch",
            request_id=request_id,
        )
        return None
    return workspace_uuid


class GitOperationsService:
    """Whitelisted git RPCs with explicitly supplied collaborators."""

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
        self.rpc_registry = infra.rpc_registry
        self.runner_links = infra.runner_links
        self.runner_transport = infra.runner_transport
        self.workspace_lifecycle = workspace_lifecycle
        self.git_locks: dict[str, asyncio.Lock] = {}
        self.git_locks_guard = asyncio.Lock()

    # ------------------------------------------------------------------
    # Git operations (productive git integration)
    # ------------------------------------------------------------------

    #: Read-only operations (short timeout budget).
    GIT_READ_OPERATIONS = frozenset(
        {
            "list_repos",
            "repo_snapshot",
            "repo_history",
            "working_diff",
            "commit_details",
            "file_content",
        }
    )

    #: Timeout budgets (seconds): reads are fast; network ops may take
    #: as long as a full clone/fetch round-trip.
    #: Backend waits longer than the runner total outer budgets
    #: (60s reads / 150s network), adding +15s/+30s headroom so the
    #: runner answers first and the backend never times out early.
    _GIT_READ_TIMEOUT_SECONDS = 75
    _GIT_NETWORK_TIMEOUT_SECONDS = 180

    @classmethod
    def git_timeout_for(cls, operation: str) -> float:
        """Return the runner round-trip timeout budget for *operation*."""
        if operation in cls.GIT_READ_OPERATIONS:
            return cls._GIT_READ_TIMEOUT_SECONDS
        return cls._GIT_NETWORK_TIMEOUT_SECONDS

    @staticmethod
    def _git_lock_key(workspace_id: uuid.UUID, repo_path: str | None) -> str:
        """Return the serialisation key for one workspace/repo pair.

        The runner serialises per resolved repository root; the
        ``list_repos`` discovery aggregate locks per repo (see
        :meth:`run_git_operation`). These backend process-local locks
        are best effort only: they serialise concurrent dispatch inside
        this backend process, but multiple backend workers still rely
        on the runner-side lock. ``/workspace`` is the discovery
        aggregate key (runner lock per repo).
        """
        repo = (repo_path or "").strip() or "/workspace"
        return f"{workspace_id}:{repo}"

    async def _git_lock(
        self, workspace_id: uuid.UUID, repo_path: str | None
    ) -> asyncio.Lock:
        """Return the serialising lock for one workspace/repo pair.

        Backend process-local lock (best effort; the runner enforces the
        authoritative per-repo serialisation). Known keys are bounded:
        at most one entry per workspace plus one per repo path ever used,
        and entries are reused, never recreated per call.
        """
        key = self._git_lock_key(workspace_id, repo_path)
        async with self.git_locks_guard:
            lock = self.git_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self.git_locks[key] = lock
            return lock

    def handle_git_reply(
        self,
        event: str,
        data: object,
        runner_id: str | None = None,
    ) -> bool:
        """Route a git:operation_result reply to its waiter (sync).

        Called from the Socket.IO handler via ``sync_to_async`` after
        :func:`_require_runner_id` rejected unauthenticated sessions.
        The reply must carry ``request_id``, ``workspace_id`` and
        ``operation`` exactly matching the pending request registered by
        :meth:`_await_git_result` (fail-closed trust boundary — also
        enforced when *runner_id* is None, e.g. unit/internal calls).
        Missing/malformed/mismatched replies are logged and dropped —
        never forwarded to the frontend event bus. Runner-sender
        ownership of the reply workspace is always verified before the
        pending future is resolved; unknown ``request_id`` values are
        logged once and dropped.
        """
        if event != runner_events.GIT_OPERATION_RESULT:
            return False
        if not is_object(data):
            logger.warning("git_operation_result_rejected", reason="malformed payload")
            return False
        reply = self._matching_reply(data)
        if reply is None or not self._sender_owns(reply, runner_id):
            return False
        return self.rpc_registry.resolve_git_future(reply.request_id, data)

    def _matching_reply(self, data: Mapping[str, object]) -> _GitReply | None:
        """Return the reply when it matches a pending request exactly."""
        request_id = str(data.get("request_id", "") or "")
        if not request_id:
            logger.warning("git_operation_result_rejected", reason="missing request_id")
            return None
        pending = self.rpc_registry.git_pending.get(request_id)
        if pending is None:
            logger.warning("git_reply_unknown_request", request_id=request_id)
            return None
        workspace_uuid = _reply_workspace(data, pending, request_id)
        if workspace_uuid is None:
            return None
        operation = data.get("operation")
        if not isinstance(operation, str) or not operation:
            logger.warning(
                "git_operation_result_rejected",
                reason="missing operation",
                request_id=request_id,
            )
            return None
        if operation != pending.operation:
            logger.warning(
                "git_operation_result_rejected",
                reason="operation mismatch",
                request_id=request_id,
            )
            return None
        return _GitReply(request_id=request_id, workspace_uuid=workspace_uuid)

    def _sender_owns(self, reply: _GitReply, runner_id: str | None) -> bool:
        """Verify that the sending runner owns the reply's workspace.

        Without a sender (unit/internal call) the reply workspace must still
        resolve to a known workspace so a forged reply for a garbage UUID can
        never resolve a waiter.
        """
        if runner_id:
            return self.ownership.validate_harness_workspace_runner(
                reply.workspace_uuid, runner_id
            )
        if self.workspaces.get_runner_id(reply.workspace_uuid) is None:
            logger.warning(
                "git_operation_result_rejected",
                reason="workspace not found",
                workspace_id=str(reply.workspace_uuid),
            )
            return False
        return True

    async def _await_git_result(self, call: _GitCall) -> JsonObject:
        """Emit a git:operation RPC and wait for its correlated result."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[JsonObject] = loop.create_future()
        request_id = call.payload["request_id"]
        self.rpc_registry.git_pending[request_id] = PendingGitRequest(
            future=future,
            workspace_id=call.payload["workspace_id"],
            operation=call.payload["operation"],
        )
        link = self.runner_links.link(call.runner)

        async def send() -> None:
            await self.runner_transport.emit_to_runner(
                link.runner, runner_events.GIT_OPERATION, call.payload
            )

        try:
            async with asyncio.timeout(call.budget_seconds):
                result = await exchange(link, RunnerRequest(request_id, send, future))
            return explain_interruption(result, "message")
        except TimeoutError as exc:
            raise RunnerTimeoutError("git:operation", call.budget_seconds) from exc
        finally:
            self.rpc_registry.git_pending.pop(request_id, None)
            if not future.done():
                future.cancel()

    async def run_git_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        *,
        repo_path: str | None = None,
        args: Mapping[str, object] | None = None,
        user: User | None = None,
    ) -> JsonObject:
        """Dispatch one whitelisted git operation to the owning runner.

        Args:
            workspace_id: Target workspace (must be RUNNING, no blocking
                ``active_operation``, owner runner online).
            operation: Whitelisted operation name (see
                ``git_validation.GIT_ALLOWED_ARGS``). Anything else raises
                ``ValueError`` before any runner dispatch.
            repo_path: Absolute repo path under ``/workspace``
                (omitted for ``list_repos`` discovery, sent top-level
                for all other ops). Basic format check only — the
                runner re-validates fail-closed.
            args: Operation-specific typed args (paths, branch names,
                messages). Unknown keys (``env``, ``author_*``,
                ``args``/``argv``, aliases, typos) raise ``ValueError``;
                git auth comes only from injected workspace
                credentials on the runner.
            user: Optional account user for the commit-identity fallback
                (``author_name``/``author_email`` for ``commit`` when the
                repo has no git identity configured).

        Returns:
            The raw runner result dict (``ok`` plus ``repos`` /
            ``snapshot`` / ``diff`` / ``details`` / ``commits``
            payloads, or a structured ``ok: False`` error with
            ``code``/``message``).

        Raises:
            WorkspaceNotFoundError: Unknown workspace.
            WorkspaceStateError: Workspace not running / busy / deleting.
            RunnerOfflineError: Owning runner is offline and did not return.
            RunnerTimeoutError: Runner did not answer before the budget.
            ConflictError: Runner call failed (emit error etc.).
            ValueError: Unknown operation or invalid local arguments.
        """
        if operation not in GIT_ALLOWED_ARGS:
            raise ValueError(f"Unknown git operation: {operation!r}")
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        runner = self.ownership.ensure_git_dispatchable(workspace)

        safe_args = validate_git_args(operation, dict(args or {}))
        if operation == "commit" and user is not None:
            name, email = self.commit_identity_for_user(user)
            safe_args.update(author_name=name, author_email=email)
        if operation != "list_repos" and repo_path is None:
            raise ValueError(f"repo_path is required for operation {operation!r}")
        if repo_path is not None:
            repo_path = validate_repo_path(repo_path)

        request_id = new_correlation_id()
        payload: runner_events.GitOperation = {
            "request_id": request_id,
            "workspace_id": str(workspace_id),
            "operation": operation,
            "args": safe_args,
        }
        if repo_path is not None:
            payload["repo_path"] = repo_path

        lock = await self._git_lock(workspace_id, repo_path)
        call = _GitCall(
            payload=payload,
            runner=runner,
            budget_seconds=self.git_timeout_for(operation),
        )
        async with lock:
            try:
                result = await self._await_git_result(call)
            except (RunnerTimeoutError, RunnerOfflineError, RuntimeError):
                raise
            except Exception as exc:
                raise ConflictError(f"Git operation failed: {exc}") from exc
        await self.workspace_lifecycle.touch_workspace_activity(workspace_id)
        return result

    @staticmethod
    def commit_identity_for_user(user: User) -> tuple[str, str]:
        """Return the (author_name, author_email) fallback for *user*.

        The runner only uses these when the repo has no git identity
        configured; they never come from the API client.
        """
        email = (user.email or "").strip()
        name = (
            (user.get_full_name() or "").strip()
            or (user.username or "").strip()
            or (email.split("@", 1)[0] if "@" in email else "")
            or "opencuria"
        )
        return name[:255], (email or "opencuria@localhost")[:320]
