"""Git RPC entry point: validation, credentials, locking and dispatch."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from src.runtime.base import RuntimeBackend
from src.services.capture_fence import live_interaction

from .branches import GitBranchOps
from .commands import build_git_env, github_askpass_context
from .diffs import GitDiffs
from .executor import _GIT_LIST_CONCURRENCY
from .protocol import (
    GIT_OPERATIONS,
    check_git_args_allowed,
    git_error_payload,
    git_timeout_for,
    git_unreachable_payload,
)
from .worktree import GitWorktreeOps


class GitService(GitDiffs, GitWorktreeOps, GitBranchOps):
    """Execute whitelisted Git operations inside workspace repositories."""

    @live_interaction
    async def execute_git_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        repo_path: str | None = None,
        args: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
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
            return {
                "ok": False,
                "code": "unknown_operation",
                "message": f"Unknown git operation: {operation}",
                "stderr": "",
                "exit_code": None,
            }
        try:
            info = self._get_cached(workspace_id)
            runtime = self._get_runtime(workspace_id)
            if not info.instance_id:
                raise RuntimeError("Workspace has no instance assigned")
        except (ValueError, RuntimeError) as exc:
            return git_error_payload(exc)

        timeout = git_timeout_for(operation)
        try:
            outcome = await asyncio.wait_for(
                self._execute_git_operation_inner(
                    workspace_id,
                    info.instance_id,
                    runtime,
                    operation,
                    repo_path,
                    params,
                ),
                timeout + 30.0,
            )
            if not isinstance(outcome, dict):
                return {
                    "ok": False,
                    "code": "git_failed",
                    "message": "Git operation returned no result",
                    "stderr": "",
                    "exit_code": None,
                }
            outcome.setdefault("ok", True)
            return outcome
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "code": "timeout",
                "message": "Git operation timed out",
                "stderr": "",
                "exit_code": None,
            }
        except Exception as exc:  # noqa: BLE001 - contract is structured errors
            is_transport_failure = getattr(runtime, "is_transport_failure", None)
            if is_transport_failure is not None and is_transport_failure(exc):
                return git_unreachable_payload()
            return git_error_payload(exc)

    async def _execute_git_operation_inner(
        self,
        workspace_id: uuid.UUID,
        instance_id: str,
        runtime: RuntimeBackend,
        operation: str,
        repo_path: str | None,
        params: dict[str, Any],
    ) -> dict[str, Any]:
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
        timeout = git_timeout_for(operation)
        # Defense-in-depth strict allow-list (mirrors the backend map).
        # Runs before any askpass probe or repo command.
        check_git_args_allowed(operation, params)
        # Pull contract: branch without remote is a strict reject before
        # any askpass/repo work (mirrors backend/MCP/REST validation).
        if operation == "pull" and params.get("branch") not in (None, ""):
            remote = params.get("remote")
            if remote is None or str(remote).strip() == "":
                raise ValueError("remote is required when branch is set for pull")
        async with github_askpass_context(runtime, instance_id) as askpass:
            env = build_git_env(askpass_script=askpass)
            if operation == "list_repos":
                repos = await self._git_discover_repos(runtime, instance_id, env)

                async def read_entry(root: str) -> dict[str, Any]:
                    lock = await self._git_lock(workspace_id, root)
                    async with lock, self._git_list_slots:
                        return await self._git_list_entry(
                            runtime, instance_id, root, env
                        )

                entries: list[dict[str, Any]] = []
                for start in range(0, len(repos), _GIT_LIST_CONCURRENCY):
                    batch = await asyncio.gather(
                        *(
                            read_entry(root)
                            for root in repos[start : start + _GIT_LIST_CONCURRENCY]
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

            # All other operations require an explicit repository root.
            if not repo_path:
                raise ValueError(f"repo_path is required for operation {operation!r}")
            repo_root = await self._git_resolve_repo_root(
                runtime, instance_id, repo_path, env
            )
            lock = await self._git_lock(workspace_id, repo_root)
            async with lock:
                handler = {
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
                }[operation]
                return await handler(
                    runtime,
                    instance_id,
                    repo_root,
                    env,
                    params,
                    timeout,
                    workspace_id=workspace_id,
                    operation=operation,
                )
