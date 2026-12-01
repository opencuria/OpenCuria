"""Index and working-tree mutations: editor patches, staging, commits, stashes."""

from __future__ import annotations

import json
import re
from typing import Any

from src.services.editor_protocol import EDITOR_GIT_SCRIPT, editor_command

from .parsing import changes_from_status_v2
from .protocol import (
    DIRTY_WORKTREE_MARKER,
    GIT_READ_TIMEOUT_S,
    GitError,
    dirty_worktree_error,
)
from .snapshots import GitSnapshots
from .validation import (
    normalize_relative_path,
    validate_author_email,
    validate_author_name,
    validate_branch_name,
    validate_stash_selector,
)


class GitWorktreeOps(GitSnapshots):
    """Mutate the index and working tree, returning a fresh snapshot."""

    async def _git_op_editor(
        self,
        runtime,
        instance_id,
        repo_root,
        env,
        params,
        timeout,
        *,
        operation: str,
        **_: Any,
    ) -> dict[str, Any]:
        """Read complete Git text or apply a version-checked single-file patch."""
        path = normalize_relative_path(params.get("path", ""))
        arguments = {**params, "path": path, "operation": operation}
        if operation == "file_content":
            revision = params.get("revision", "index")
            if not isinstance(revision, str) or not (
                revision in {"index", "head", "worktree"}
                or re.fullmatch(r"[0-9a-fA-F]{4,64}\^?", revision)
            ):
                raise ValueError("Invalid file revision")
            arguments["revision"] = revision
        else:
            revision_keys = ["expected_index_revision", "expected_worktree_revision"]
            if operation == "unstage_patch":
                arguments["old_path"] = normalize_relative_path(
                    params.get("old_path", path)
                )
                revision_keys.append("expected_head_revision")
            for key in revision_keys:
                value = params.get(key)
                if not isinstance(value, str) or not re.fullmatch(
                    r"[0-9a-f]{64}|missing", value
                ):
                    raise ValueError(f"Invalid {key}")
            if not isinstance(params.get("patch"), str):
                raise ValueError("patch must be unified diff hunks")
        code, output = await self._git_exec(
            runtime,
            instance_id,
            editor_command(EDITOR_GIT_SCRIPT, arguments),
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if code:
            raise GitError("git_failed", "Editor Git operation failed")
        result = json.loads(output)
        if result.get("ok") and operation != "file_content":
            snapshot = await self._git_fresh_snapshot(
                runtime, instance_id, repo_root, env
            )
            return self._git_mutation_result(snapshot, repo_path=repo_root)
        return {**result, "repo_path": repo_root, "path": path}

    @staticmethod
    def _git_require_paths(params: dict[str, Any], operation: str) -> list[str]:
        """Extract and validate repo-relative paths from *params*."""
        raw = params.get("paths", [])
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list) or not raw:
            raise ValueError(f"paths is required for operation {operation!r}")
        paths = [normalize_relative_path(str(item)) for item in raw]
        if len(paths) > 256:
            raise ValueError("Too many paths (max 256)")
        return paths

    async def _git_op_stage(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Stage paths via ``git add -- <paths>``."""
        paths = self._git_require_paths(params, "stage")
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "add", "--", *paths],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git add failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_unstage(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Unstage paths (unborn-safe via ``rm --cached`` fallback)."""
        paths = self._git_require_paths(params, "unstage")
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "restore", "--staged", "--", *paths],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            head_code, _ = await self._git_exec(
                runtime,
                instance_id,
                ["git", "rev-parse", "--verify", "HEAD"],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if head_code != 0:
                # Detect an unborn repo by exit status, not Git-version- or
                # locale-dependent restore diagnostics. Preserve worktree files.
                exit_code, output = await self._git_exec(
                    runtime,
                    instance_id,
                    ["git", "rm", "--cached", "-r", "--", *paths],
                    workdir=repo_root,
                    env=env,
                    timeout=timeout,
                )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git unstage failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_discard(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Discard worktree changes; untracked paths are cleaned exactly."""
        paths = self._git_require_paths(params, "discard")
        exit_code, status_out = await self._git_exec(
            runtime,
            instance_id,
            [
                "git",
                "status",
                "--porcelain=v2",
                "--branch",
                "--untracked-files=all",
                "-z",
            ],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git status failed",
                exit_code=exit_code,
                stderr=status_out,
            )
        changes, _ = changes_from_status_v2(status_out)
        by_path = {item["path"]: item for item in changes}
        to_restore: list[str] = []
        to_clean: list[str] = []
        for rel in paths:
            state = by_path.get(rel)
            if state is None:
                continue
            if state.get("unstaged") == "untracked":
                to_clean.append(rel)
            else:
                to_restore.append(rel)
        if to_restore:
            exit_code, output = await self._git_exec(
                runtime,
                instance_id,
                ["git", "restore", "--worktree", "--", *to_restore],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if exit_code != 0:
                raise GitError(
                    "git_failed",
                    "git discard failed",
                    exit_code=exit_code,
                    stderr=output,
                )
        if to_clean:
            # One call for all untracked paths keeps "discard all" fast in VMs.
            exit_code, output = await self._git_exec(
                runtime,
                instance_id,
                ["git", "clean", "-f", "--", *to_clean],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if exit_code != 0:
                raise GitError(
                    "git_failed",
                    "git clean failed",
                    exit_code=exit_code,
                    stderr=output,
                )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    # -- commit ------------------------------------------------------------------

    async def _git_op_commit(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Commit the index only; message passed as a single argv element.

        Git argv runs behind the fixed sourcing wrapper (persistent
        credentials only), and SSH preserves the argv boundary
        behind ``exec "$@"`` (SSH single-quote
        escaping), so ``-m <message>`` cannot inject flags or shell
        operators.  Plain ``message`` is the transport (argv-safe).
        """
        text = str(params.get("message", "") or "")
        if not text.strip():
            raise ValueError("message is required for commit")
        # Identity fallback per missing field only: an existing
        # user.name/user.email repo value is respected as-is; only the
        # missing side is supplied via ``-c`` from the backend fallback.
        extra: list[str] = []
        exit_code_n, _ = await self._git_exec(
            runtime,
            instance_id,
            ["git", "config", "--get", "user.name"],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        exit_code_e, _ = await self._git_exec(
            runtime,
            instance_id,
            ["git", "config", "--get", "user.email"],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code_n != 0 or exit_code_e != 0:
            # Backend-supplied fallback identity; only actually used
            # fields are validated here before ``-c`` argv use (no
            # NUL/CR/LF, length-capped).
            if exit_code_n != 0:
                author_name = validate_author_name(
                    str(params.get("author_name", "") or "opencuria"),
                )
                extra += ["-c", f"user.name={author_name}"]
            if exit_code_e != 0:
                author_email = validate_author_email(
                    str(params.get("author_email", "") or "opencuria@localhost"),
                )
                extra += ["-c", f"user.email={author_email}"]
        commit_argv = [
            "git",
            *extra,
            "commit",
            "--quiet",
            "--allow-empty-message",
            "-m",
            text,
        ]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            commit_argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if "nothing to commit" in lowered or "no changes added" in lowered:
                raise GitError(
                    "nothing_to_commit",
                    "Nothing to commit",
                    exit_code=exit_code,
                    stderr=output,
                )
            raise GitError(
                "git_failed",
                "git commit failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_stash_apply(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Apply a stash entry without dropping it (conflicts surface)."""
        selector = validate_stash_selector(str(params.get("stash", "")))
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "stash", "apply", "--", selector],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        if exit_code != 0:
            lowered = output.lower()
            if (
                "conflict" in lowered
                or "could not restore" in lowered
                or DIRTY_WORKTREE_MARKER in lowered
                or "overwritten by merge" in lowered
                or "needs merge" in lowered
            ):
                return self._git_conflict_result(
                    snapshot,
                    repo_root,
                    "Stash apply conflict — resolve or restore the stash entry",
                    output=output,
                )
            raise GitError(
                "git_failed",
                "git stash apply failed",
                exit_code=exit_code,
                stderr=output,
            )
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_stash_pop(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Apply a stash entry and drop it (conflicts surface, entry kept)."""
        selector = validate_stash_selector(str(params.get("stash", "")))
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "stash", "pop", "--", selector],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        if exit_code != 0:
            lowered = output.lower()
            if (
                "conflict" in lowered
                or "could not restore" in lowered
                or "already exists, no checkout" in lowered
                or DIRTY_WORKTREE_MARKER in lowered
                or "overwritten by merge" in lowered
                or "needs merge" in lowered
            ):
                return self._git_conflict_result(
                    snapshot,
                    repo_root,
                    "Stash pop conflict — resolve or restore the stash entry",
                    output=output,
                )
            raise GitError(
                "git_failed",
                "git stash pop failed",
                exit_code=exit_code,
                stderr=output,
            )
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_stash_drop(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Drop a stash entry (no worktree changes)."""
        selector = validate_stash_selector(str(params.get("stash", "")))
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "stash", "drop", "--", selector],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git stash drop failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_stash_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Create + checkout a branch from a stash, dropping the entry."""
        selector = validate_stash_selector(str(params.get("stash", "")))
        branch = validate_branch_name(str(params.get("branch", "")))
        await self._git_require_new_branch(runtime, instance_id, repo_root, env, branch)
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "stash", "branch", "--", branch, selector],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if DIRTY_WORKTREE_MARKER in lowered:
                raise dirty_worktree_error(exit_code, output)
            raise GitError(
                "git_failed",
                "git stash branch failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)
