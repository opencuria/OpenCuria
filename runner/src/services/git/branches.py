"""Remote synchronisation, branch, checkout and merge operations."""

from __future__ import annotations

import re
import uuid
from typing import Any

from .protocol import (
    DIRTY_WORKTREE_MARKER,
    GIT_NETWORK_TIMEOUT_S,
    GIT_READ_TIMEOUT_S,
    GitError,
    dirty_worktree_error,
)
from .snapshots import GitSnapshots
from .validation import validate_branch_name, validate_commit_hash, validate_remote_ref


class GitBranchOps(GitSnapshots):
    """Move refs and talk to remotes, returning a fresh snapshot."""

    def _git_remote_arg(self, params: dict[str, Any]) -> str | None:
        """Return the validated remote name, if any."""
        remote = params.get("remote")
        if remote is None or str(remote).strip() == "":
            return None
        name = str(remote).strip()
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]*$", name):
            raise ValueError(f"Invalid remote: {remote!r}")
        return name

    async def _git_op_fetch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Fetch with prune (non-interactive, PAT via askpass)."""
        argv = ["git", "fetch", "--prune"]
        remote = self._git_remote_arg(params)
        if remote:
            argv.append(remote)
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "network_failed",
                "git fetch failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_pull(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Pull following repo config (ff/merge), never interactive."""
        argv = ["git", "pull", "--no-edit"]
        remote = self._git_remote_arg(params)
        branch = params.get("branch")
        if remote:
            argv.append(remote)
            if branch:
                argv.append(validate_branch_name(str(branch)))
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if "no tracking information" in lowered or "no upstream" in lowered:
                raise GitError(
                    "no_upstream",
                    "No upstream configured for the current branch",
                    exit_code=exit_code,
                    stderr=output,
                )
            if "conflict" in lowered or "automatic merge failed" in lowered:
                snapshot = await self._git_fresh_snapshot(
                    runtime, instance_id, repo_root, env
                )
                return self._git_conflict_result(
                    snapshot,
                    repo_root,
                    "Merge conflict — resolve or run merge_abort",
                )
            raise GitError(
                "network_failed",
                "git pull failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_push(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Push following the branch upstream when one exists.

        Matches VS Code/Git semantics: with an upstream configured and
        no explicit remote (and ``set_upstream`` not true), run plain
        ``git push`` so branch push config/upstream wins.  An explicit
        remote is honoured as ``git push <remote>``.  Without upstream
        (or when ``set_upstream`` is true) set it via
        ``git push -u <explicit remote or origin> <current>``.
        """
        current = await self._git_current_branch(runtime, instance_id, repo_root, env)
        if current is None:
            raise GitError(
                "detached_head",
                "Cannot push while HEAD is detached",
                exit_code=None,
                stderr="",
            )
        explicit_remote = self._git_remote_arg(params)
        exit_code_u, upstream_out = await self._git_exec(
            runtime,
            instance_id,
            ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        has_upstream = exit_code_u == 0 and bool(upstream_out.strip())
        set_upstream = bool(params.get("set_upstream"))
        if has_upstream and not set_upstream:
            if explicit_remote is not None:
                argv = ["git", "push", explicit_remote]
            else:
                argv = ["git", "push"]
        else:
            argv = ["git", "push", "-u", explicit_remote or "origin", current]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "network_failed",
                "git push failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_sync(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Sync = pull, then push when ahead of upstream."""
        pull_result = await self._git_op_pull(
            runtime, instance_id, repo_root, env, params, timeout
        )
        if pull_result.get("ok") is False:
            return pull_result
        snapshot = pull_result.get("snapshot", {})
        if int(snapshot.get("ahead", 0)) > 0:
            return await self._git_op_push(
                runtime, instance_id, repo_root, env, params, timeout
            )
        return pull_result

    async def _git_op_checkout_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Checkout a local branch (dirty-worktree errors surface)."""
        branch = validate_branch_name(str(params.get("branch", "")))
        exit_code_c, _ = await self._git_exec(
            runtime,
            instance_id,
            ["git", "check-ref-format", "--branch", branch],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code_c != 0:
            raise ValueError(f"Invalid branch: {branch!r}")
        if not await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, branch
        ):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "checkout", branch, "--"],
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
                "git checkout failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_checkout_commit(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Detach HEAD at *commit* (dirty-worktree errors surface)."""
        commit = validate_commit_hash(str(params.get("commit", "")))
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "checkout", "--detach", commit, "--"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if DIRTY_WORKTREE_MARKER in lowered:
                raise dirty_worktree_error(exit_code, output)
            if "unknown revision" in lowered or "bad revision" in lowered:
                raise GitError(
                    "unknown_commit",
                    f"Unknown commit: {commit}",
                    exit_code=exit_code,
                    stderr=output,
                )
            raise GitError(
                "git_failed",
                "git checkout failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_checkout_remote_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Track a remote branch locally (fetch + checkout/create)."""
        remote_ref = validate_remote_ref(str(params.get("remote_ref", "")))
        # Default local branch: strip only the remote prefix
        # ("origin/feat/x" -> "feat/x", like `git switch <remote_ref>`).
        _remote, _, _short = remote_ref.partition("/")
        local_raw = params.get("local_name")
        local = (
            validate_branch_name(str(local_raw), field="local_name")
            if local_raw not in (None, "")
            else validate_branch_name(_short, field="local_name")
        )
        exit_code_f, fetch_out = await self._git_exec(
            runtime,
            instance_id,
            ["git", "fetch", _remote],
            workdir=repo_root,
            env=env,
            timeout=GIT_NETWORK_TIMEOUT_S,
        )
        if exit_code_f != 0:
            raise GitError(
                "network_failed",
                "git fetch failed",
                exit_code=exit_code_f,
                stderr=fetch_out,
            )
        exit_code_r, _ = await self._git_exec(
            runtime,
            instance_id,
            ["git", "show-ref", "--verify", "--quiet", f"refs/remotes/{remote_ref}"],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code_r != 0:
            raise GitError(
                "unknown_branch",
                f"Unknown remote branch: {remote_ref}",
                exit_code=exit_code_r,
                stderr="",
            )
        if await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, local
        ):
            argv = ["git", "checkout", local, "--"]
        else:
            argv = ["git", "checkout", "-b", local, "--track", remote_ref, "--"]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if DIRTY_WORKTREE_MARKER in lowered or "overwritten by checkout" in lowered:
                raise dirty_worktree_error(exit_code, output)
            raise GitError(
                "git_failed",
                "git checkout failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_create_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Create a branch; optionally check it out (``checkout=True``)."""
        branch = validate_branch_name(str(params.get("branch", "")))
        await self._git_require_new_branch(runtime, instance_id, repo_root, env, branch)
        start = params.get("start_point")
        argv = ["git", "branch", "--", branch]
        if start:
            start_ref = str(start).strip()
            # Accept hashes or validated branch names as start points.
            try:
                start_ref = validate_commit_hash(start_ref)
            except ValueError:
                start_ref = validate_branch_name(start_ref, field="start_point")
            if not await self._git_verify_ref_exists(
                runtime, instance_id, repo_root, env, start_ref
            ):
                raise GitError(
                    "unknown_commit",
                    f"Unknown start point: {start}",
                    exit_code=None,
                    stderr="",
                )
            argv.append(start_ref)
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git branch failed",
                exit_code=exit_code,
                stderr=output,
            )
        if params.get("checkout"):
            exit_code_o, output_o = await self._git_exec(
                runtime,
                instance_id,
                ["git", "checkout", branch, "--"],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if exit_code_o != 0:
                raise GitError(
                    "git_failed",
                    "git checkout failed",
                    exit_code=exit_code_o,
                    stderr=output_o,
                )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_rename_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Rename a branch (defaults to the current branch)."""
        old = str(params.get("old_branch") or "").strip()
        new = validate_branch_name(
            str(params.get("new_branch", "")), field="new_branch"
        )
        await self._git_require_new_branch(runtime, instance_id, repo_root, env, new)
        if old:
            old_validated = validate_branch_name(old, field="old_branch")
            if not await self._git_verify_branch_exists(
                runtime, instance_id, repo_root, env, old_validated
            ):
                raise GitError(
                    "unknown_branch",
                    f"Unknown branch: {old_validated}",
                    exit_code=None,
                    stderr="",
                )
            argv = ["git", "branch", "-m", "--", old_validated, new]
        else:
            current = await self._git_current_branch(
                runtime, instance_id, repo_root, env
            )
            if current is None:
                raise GitError(
                    "detached_head",
                    "Cannot rename while HEAD is detached",
                    exit_code=None,
                    stderr="",
                )
            argv = ["git", "branch", "-m", "--", new]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git branch rename failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    async def _git_op_delete_branch(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Safe-delete a branch (``-d`` only; current branch protected)."""
        branch = validate_branch_name(str(params.get("branch", "")))
        current = await self._git_current_branch(runtime, instance_id, repo_root, env)
        if current is not None and current == branch:
            raise GitError(
                "current_branch",
                "Cannot delete the current branch",
                exit_code=None,
                stderr="",
            )
        if not await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, branch
        ):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "branch", "-d", "--", branch],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            if "not fully merged" in lowered:
                raise GitError(
                    "not_merged",
                    f"Branch is not fully merged: {branch}",
                    exit_code=exit_code,
                    stderr=output,
                )
            raise GitError(
                "git_failed",
                "git branch delete failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)

    # -- merge operations ----------------------------------------------------------

    def _git_merge_msg(self, params: dict[str, Any]) -> list[str]:
        """Return ``-m <message>`` argv for merges (single argv element)."""
        message = params.get("message")
        if message is None or str(message).strip() == "":
            return []
        text = str(message)
        if len(text) > 4096:
            raise ValueError("merge message too long (max 4096 chars)")
        return ["-m", text]

    async def _git_op_merge_into_current(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Merge *branch* into the current branch (fast-forward allowed)."""
        branch = validate_branch_name(str(params.get("branch", "")))
        if not await self._git_verify_ref_exists(
            runtime, instance_id, repo_root, env, branch
        ):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )
        argv = ["git", "merge", "--no-edit", *self._git_merge_msg(params), "--", branch]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        if exit_code != 0:
            lowered = output.lower()
            if "conflict" in lowered or "automatic merge failed" in lowered:
                return self._git_conflict_result(
                    snapshot,
                    repo_root,
                    "Merge conflict — resolve or run merge_abort",
                    output=output,
                )
            raise GitError(
                "git_failed",
                "git merge failed",
                exit_code=exit_code,
                stderr=output,
            )
        result = self._git_mutation_result(snapshot, repo_path=repo_root)
        result["conflict"] = False
        return result

    async def _git_op_merge_current_into(
        self,
        runtime,
        instance_id,
        repo_root,
        env,
        params,
        timeout,
        workspace_id: uuid.UUID | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        """Merge the current branch into *target* and return to the start branch.

        The target branch is checked out temporarily and the original
        (source) branch is merged into it.  On success the runner checks
        back out to the original branch.  On conflict it *stays* on the
        target so the user can resolve/abort there — the result payload
        reports ``stayed_on_target=True`` and the conflict flag.  On a
        non-conflict merge failure the runner makes a best-effort return
        to the source branch (conflict state, if any, stays for manual
        resolution).
        """
        target = validate_branch_name(str(params.get("target", "")), field="target")
        if not await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, target
        ):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {target}",
                exit_code=None,
                stderr="",
            )
        source = await self._git_current_branch(runtime, instance_id, repo_root, env)
        if source is None:
            raise GitError(
                "detached_head",
                "Cannot merge while HEAD is detached",
                exit_code=None,
                stderr="",
            )
        if source == target:
            raise ValueError("source and target branches must differ")
        exit_code_o, output_o = await self._git_exec(
            runtime,
            instance_id,
            ["git", "checkout", target, "--"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code_o != 0:
            lowered = output_o.lower()
            if DIRTY_WORKTREE_MARKER in lowered:
                raise dirty_worktree_error(exit_code_o, output_o)
            raise GitError(
                "git_failed",
                "git checkout failed",
                exit_code=exit_code_o,
                stderr=output_o,
            )
        argv = ["git", "merge", "--no-edit", *self._git_merge_msg(params), "--", source]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            snapshot = await self._git_fresh_snapshot(
                runtime, instance_id, repo_root, env
            )
            if "conflict" in lowered or "automatic merge failed" in lowered:
                return self._git_conflict_result(
                    snapshot,
                    repo_root,
                    f"Merge conflict on {target} — resolve or run merge_abort",
                    output=output,
                    stayed_on_target=True,
                    target=target,
                    source=source,
                )
            # Non-conflict failure: best-effort return to the source branch.
            try:
                await self._git_exec(
                    runtime,
                    instance_id,
                    ["git", "checkout", source, "--"],
                    workdir=repo_root,
                    env=env,
                    timeout=timeout,
                )
            except Exception:  # noqa: BLE001 -- best effort return
                pass
            raise GitError(
                "git_failed",
                "git merge failed",
                exit_code=exit_code,
                stderr=output,
            )
        # Success: return to the original branch.
        exit_code_b, output_b = await self._git_exec(
            runtime,
            instance_id,
            ["git", "checkout", source, "--"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code_b != 0:
            raise GitError(
                "git_failed",
                f"Merged into {target} but could not return to {source}",
                exit_code=exit_code_b,
                stderr=output_b,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        result = self._git_mutation_result(snapshot, repo_path=repo_root)
        result["conflict"] = False
        result["stayed_on_target"] = False
        result["target"] = target
        result["source"] = source
        return result

    async def _git_op_merge_abort(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Abort an in-progress merge (no-op error when none active)."""
        state = await self._git_merge_state(runtime, instance_id, repo_root, env)
        if not state.get("merging"):
            raise GitError(
                "no_merge",
                "No merge in progress",
                exit_code=None,
                stderr="",
            )
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            ["git", "merge", "--abort"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git merge --abort failed",
                exit_code=exit_code,
                stderr=output,
            )
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return self._git_mutation_result(snapshot, repo_path=repo_root)
