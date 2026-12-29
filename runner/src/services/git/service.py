"""Git RPC entry point: validation, credentials, locking and dispatch."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from src.runtime.base import RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.json_values import JsonObject

from .branches import GitBranchOps
from .commands import build_git_env, github_askpass_context
from .diffs import GitDiffs
from .executor import GIT_LIST_CONCURRENCY, GitCall, GitGuest
from .protocol import (
    GIT_OPERATIONS,
    GitParams,
    GitResult,
    check_git_args_allowed,
    git_error_payload,
    git_failure,
    git_timeout_for,
    git_unreachable_payload,
)
from .worktree import GitWorktreeOps

GitHandler = Callable[[GitCall], Awaitable[GitResult]]


@dataclass(frozen=True)
class _GitRequest:
    """One Git RPC for a running workspace instance."""

    workspace_id: uuid.UUID
    instance_id: str
    runtime: RuntimeBackend
    operation: str
    repo_path: str | None
    params: GitParams


def _check_pull_arguments(operation: str, params: GitParams) -> None:
    """Reject a pull branch without a remote (mirrors backend/MCP/REST)."""
    if operation == "pull" and params.get("branch") not in (None, ""):
        remote = params.get("remote")
        if remote is None or str(remote).strip() == "":
            raise ValueError("remote is required when branch is set for pull")


class GitService(GitDiffs, GitWorktreeOps, GitBranchOps):
    """Execute whitelisted Git operations inside workspace repositories."""

    def _git_handlers(self) -> dict[str, GitHandler]:
        """Return the handler of every repository operation."""
        return {
            "repo_snapshot": self._git_op_repo_snapshot,
            "repo_history": self._git_op_repo_history,
            "working_diff": self._git_op_working_diff,
            "commit_details": self._git_op_commit_details,
            "file_content": self._git_op_editor,
            "stage_patch": self._git_op_editor,
            "unstage_patch": self._git_op_editor,
            "discard_patch": self._git_op_editor,
            "stage": self._git_op_stage,
            "unstage": self._git_op_unstage,
            "discard": self._git_op_discard,
            "commit": self._git_op_commit,
            "fetch": self._git_op_fetch,
            "pull": self._git_op_pull,
            "push": self._git_op_push,
            "sync": self._git_op_sync,
            "checkout_branch": self._git_op_checkout_branch,
            "checkout_commit": self._git_op_checkout_commit,
            "checkout_remote_branch": self._git_op_checkout_remote_branch,
            "create_branch": self._git_op_create_branch,
            "rename_branch": self._git_op_rename_branch,
            "delete_branch": self._git_op_delete_branch,
            "merge_into_current": self._git_op_merge_into_current,
            "merge_current_into": self._git_op_merge_current_into,
            "merge_abort": self._git_op_merge_abort,
            "stash_apply": self._git_op_stash_apply,
            "stash_pop": self._git_op_stash_pop,
            "stash_drop": self._git_op_stash_drop,
            "stash_branch": self._git_op_stash_branch,
        }

    @live_interaction
    async def execute_git_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        repo_path: str | None = None,
        args: JsonObject | None = None,
    ) -> GitResult:
        """Execute one whitelisted git operation inside a workspace.

        Single RPC entry point for productive git integration.  All repo
        paths are resolved fail-closed under ``/workspace`` and verified
        as repository roots.  Mutations return a fresh ``snapshot`` so the
        backend/webapp can update atomically.

        Args:
            workspace_id: Target workspace.
            operation: Whitelisted operation name (see
                :data:`.protocol.GIT_OPERATIONS`).
            repo_path: Absolute repo path under ``/workspace``.  Omitted
                for ``list_repos`` (discovers all repos).
            args: Operation-specific arguments (paths, branch names,
                messages, pagination cursors).

        Returns:
            JSON-serialisable dict with ``ok`` plus ``snapshot`` /
            ``repos`` / ``diff`` / ``details`` payloads, or a structured
            error (``ok=False``, ``code``, ``message``, ``stderr``).
        """
        params = dict(args or {})
        if operation not in GIT_OPERATIONS:
            return git_failure(
                "unknown_operation", f"Unknown git operation: {operation}"
            )
        try:
            info = self._get_cached(workspace_id)
            runtime = self._get_runtime(workspace_id)
            if not info.instance_id:
                raise RuntimeError("Workspace has no instance assigned")
        except (ValueError, RuntimeError) as exc:
            return git_error_payload(exc)
        request = _GitRequest(
            workspace_id, info.instance_id, runtime, operation, repo_path, params
        )
        return await self._git_guarded(
            runtime,
            self._execute_git_operation_inner(request),
            git_timeout_for(operation) + 30.0,
        )

    @staticmethod
    async def _git_guarded(
        runtime: RuntimeBackend, body: Awaitable[GitResult], timeout: float
    ) -> GitResult:
        """Await *body* within *timeout*; every failure becomes a structured error.

        The RPC contract answers each failure with a structured payload, so
        this boundary maps any exception: a guest transport failure the
        runtime classifies, a timeout, or anything else (``git_failed``).
        """
        try:
            outcome = await asyncio.wait_for(body, timeout)
        except asyncio.TimeoutError:
            return git_failure("timeout", "Git operation timed out")
        except Exception as exc:  # noqa: BLE001 -- contract is structured errors
            if runtime.is_transport_failure(exc):
                return git_unreachable_payload()
            return git_error_payload(exc)
        outcome.setdefault("ok", True)
        return outcome

    async def _git_list_repos(
        self, workspace_id: uuid.UUID, guest: GitGuest
    ) -> GitResult:
        """List every repository under ``/workspace`` with its HEAD entry."""
        repos = await self._git_discover_repos(guest)

        async def read_entry(root: str) -> GitResult:
            lock = await self._git_lock(workspace_id, root)
            async with lock, self._git_list_slots.of(guest.instance_id):
                return await self._git_list_entry(guest.repo(root))

        entries: list[GitResult] = []
        for start in range(0, len(repos), GIT_LIST_CONCURRENCY):
            batch = await asyncio.gather(
                *(
                    read_entry(root)
                    for root in repos[start : start + GIT_LIST_CONCURRENCY]
                ),
                return_exceptions=True,
            )
            # Preserve repository order and deterministic first-error
            # selection, waiting for all reads before releasing context.
            for entry in batch:
                if isinstance(entry, BaseException):
                    raise entry
                entries.append(entry)
        return {"ok": True, "repos": entries}

    async def _execute_git_operation_inner(self, request: _GitRequest) -> GitResult:
        """Run the git operation body (locks + auth + dispatch).

        The Git RPC accepts no caller-provided env and no unknown
        operation-specific args: both are rejected fail-closed via
        :func:`.protocol.check_git_args_allowed` before any askpass/repo
        work, so ``env``/``GIT_CONFIG_*``/``PATH``/token injection via a
        future REST/MCP caller is impossible.  Auth comes only from the
        secure base env plus the persistent workspace credential file
        (sourced inside the workspace by the exec wrapper) and the
        throwaway askpass script derived from it.
        """
        operation, params = request.operation, request.params
        # Defense-in-depth strict allow-list (mirrors the backend map).
        # Runs before any askpass probe or repo command.
        check_git_args_allowed(operation, params)
        # Pull contract: branch without remote is a strict reject before
        # any askpass/repo work.
        _check_pull_arguments(operation, params)
        runtime, instance_id = request.runtime, request.instance_id
        async with github_askpass_context(runtime, instance_id) as askpass:
            guest = GitGuest(
                runtime, instance_id, build_git_env(askpass_script=askpass)
            )
            if operation == "list_repos":
                return await self._git_list_repos(request.workspace_id, guest)
            # All other operations require an explicit repository root.
            if not request.repo_path:
                raise ValueError(f"repo_path is required for operation {operation!r}")
            repo = await self._git_resolve_repo_root(guest, request.repo_path)
            lock = await self._git_lock(request.workspace_id, repo.root)
            async with lock:
                handler = self._git_handlers()[operation]
                return await handler(
                    GitCall(repo, operation, params, git_timeout_for(operation))
                )
