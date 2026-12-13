"""Remote synchronisation, branch, checkout and merge operations."""

from __future__ import annotations

import re

import structlog

from .executor import GitCall, GitRepo
from .protocol import (
    DIRTY_WORKTREE_MARKER,
    GIT_NETWORK_TIMEOUT_S,
    GitError,
    GitParams,
    GitResult,
    checkout_error,
)
from .snapshots import GitSnapshots
from .validation import validate_branch_name, validate_commit_hash, validate_remote_ref

logger = structlog.get_logger(__name__)

_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MERGE_CONFLICT_MESSAGE = "Merge conflict — resolve or run merge_abort"


def _remote_arg(params: GitParams) -> str | None:
    """Return the validated remote name, if any."""
    remote = params.get("remote")
    if remote is None or str(remote).strip() == "":
        return None
    name = str(remote).strip()
    if not _REMOTE_NAME_RE.match(name):
        raise ValueError(f"Invalid remote: {remote!r}")
    return name


def _merge_msg(params: GitParams) -> list[str]:
    """Return ``-m <message>`` argv for merges (single argv element)."""
    message = params.get("message")
    if message is None or str(message).strip() == "":
        return []
    text = str(message)
    if len(text) > 4096:
        raise ValueError("merge message too long (max 4096 chars)")
    return ["-m", text]


def _is_merge_conflict(output: str) -> bool:
    """Whether a merge or pull stopped on conflicts."""
    lowered = output.lower()
    return "conflict" in lowered or "automatic merge failed" in lowered


def _detached_head(action: str) -> GitError:
    """Return the error for an operation that needs a current branch."""
    return GitError(
        "detached_head",
        f"Cannot {action} while HEAD is detached",
        exit_code=None,
        stderr="",
    )


class GitBranchOps(GitSnapshots):
    """Move refs and talk to remotes, returning a fresh snapshot."""

    async def _git_checkout(self, call: GitCall, ref: str, *extra_markers: str) -> None:
        """Check out *ref*; a refused overwrite raises dirty_worktree."""
        exit_code, output = await self._git_run(
            call.repo, ["git", "checkout", ref, "--"], timeout=call.timeout
        )
        if exit_code != 0:
            raise checkout_error(
                exit_code, output, "git checkout failed", *extra_markers
            )

    async def _git_op_fetch(self, call: GitCall) -> GitResult:
        """Fetch with prune (non-interactive, PAT via askpass)."""
        argv = ["git", "fetch", "--prune"]
        remote = _remote_arg(call.params)
        if remote:
            argv.append(remote)
        await self._git_checked(
            call.repo,
            argv,
            "git fetch failed",
            timeout=call.timeout,
            code="network_failed",
        )
        return await self._git_mutated(call.repo)

    async def _git_op_pull(self, call: GitCall) -> GitResult:
        """Pull following repo config (ff/merge), never interactive."""
        repo = call.repo
        argv = ["git", "pull", "--no-edit"]
        remote = _remote_arg(call.params)
        branch = call.params.get("branch")
        if remote:
            argv.append(remote)
            if branch:
                argv.append(validate_branch_name(str(branch)))
        exit_code, output = await self._git_run(repo, argv, timeout=call.timeout)
        if exit_code == 0:
            return await self._git_mutated(repo)
        lowered = output.lower()
        if "no tracking information" in lowered or "no upstream" in lowered:
            raise GitError(
                "no_upstream",
                "No upstream configured for the current branch",
                exit_code=exit_code,
                stderr=output,
            )
        if _is_merge_conflict(output):
            snapshot = await self._git_fresh_snapshot(repo)
            return self._git_conflict_result(snapshot, repo, _MERGE_CONFLICT_MESSAGE)
        raise GitError(
            "network_failed",
            "git pull failed",
            exit_code=exit_code,
            stderr=output,
        )

    async def _git_op_push(self, call: GitCall) -> GitResult:
        """Push following the branch upstream when one exists.

        Matches VS Code/Git semantics: with an upstream configured and
        no explicit remote (and ``set_upstream`` not true), run plain
        ``git push`` so branch push config/upstream wins.  An explicit
        remote is honoured as ``git push <remote>``.  Without upstream
        (or when ``set_upstream`` is true) set it via
        ``git push -u <explicit remote or origin> <current>``.
        """
        repo = call.repo
        current = await self._git_current_branch(repo)
        if current is None:
            raise _detached_head("push")
        explicit_remote = _remote_arg(call.params)
        exit_code_u, upstream_out = await self._git_run(
            repo, ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]
        )
        has_upstream = exit_code_u == 0 and bool(upstream_out.strip())
        if not has_upstream or call.params.get("set_upstream"):
            argv = ["git", "push", "-u", explicit_remote or "origin", current]
        elif explicit_remote is not None:
            argv = ["git", "push", explicit_remote]
        else:
            argv = ["git", "push"]
        await self._git_checked(
            repo, argv, "git push failed", timeout=call.timeout, code="network_failed"
        )
        return await self._git_mutated(repo)

    async def _git_op_sync(self, call: GitCall) -> GitResult:
        """Sync = pull, then push when ahead of upstream."""
        pull_result = await self._git_op_pull(call)
        if pull_result.get("ok") is False:
            return pull_result
        snapshot = pull_result.get("snapshot", {})
        if int(snapshot.get("ahead", 0)) > 0:
            return await self._git_op_push(call)
        return pull_result

    async def _git_op_checkout_branch(self, call: GitCall) -> GitResult:
        """Checkout a local branch (dirty-worktree errors surface)."""
        repo = call.repo
        branch = validate_branch_name(call.text("branch"))
        exit_code_c, _ = await self._git_run(
            repo, ["git", "check-ref-format", "--branch", branch]
        )
        if exit_code_c != 0:
            raise ValueError(f"Invalid branch: {branch!r}")
        await self._git_require_branch(repo, branch)
        await self._git_checkout(call, branch)
        return await self._git_mutated(repo)

    async def _git_op_checkout_commit(self, call: GitCall) -> GitResult:
        """Detach HEAD at *commit* (dirty-worktree errors surface)."""
        commit = validate_commit_hash(call.text("commit"))
        exit_code, output = await self._git_run(
            call.repo,
            ["git", "checkout", "--detach", commit, "--"],
            timeout=call.timeout,
        )
        if exit_code != 0:
            lowered = output.lower()
            unknown = "unknown revision" in lowered or "bad revision" in lowered
            if unknown and DIRTY_WORKTREE_MARKER not in lowered:
                raise GitError(
                    "unknown_commit",
                    f"Unknown commit: {commit}",
                    exit_code=exit_code,
                    stderr=output,
                )
            raise checkout_error(exit_code, output, "git checkout failed")
        return await self._git_mutated(call.repo)

    async def _git_require_remote_branch(self, repo: GitRepo, remote_ref: str) -> None:
        """Fetch the remote of *remote_ref* and require the tracking ref."""
        remote = remote_ref.partition("/")[0]
        await self._git_checked(
            repo,
            ["git", "fetch", remote],
            "git fetch failed",
            timeout=GIT_NETWORK_TIMEOUT_S,
            code="network_failed",
        )
        exit_code_r, _ = await self._git_run(
            repo,
            ["git", "show-ref", "--verify", "--quiet", f"refs/remotes/{remote_ref}"],
        )
        if exit_code_r != 0:
            raise GitError(
                "unknown_branch",
                f"Unknown remote branch: {remote_ref}",
                exit_code=exit_code_r,
                stderr="",
            )

    async def _git_op_checkout_remote_branch(self, call: GitCall) -> GitResult:
        """Track a remote branch locally (fetch + checkout/create)."""
        repo = call.repo
        remote_ref = validate_remote_ref(call.text("remote_ref"))
        # Default local branch: strip only the remote prefix
        # ("origin/feat/x" -> "feat/x", like `git switch <remote_ref>`).
        local_raw = call.params.get("local_name")
        local_name = (
            str(local_raw)
            if local_raw not in (None, "")
            else remote_ref.partition("/")[2]
        )
        local = validate_branch_name(local_name, field="local_name")
        await self._git_require_remote_branch(repo, remote_ref)
        if await self._git_verify_branch_exists(repo, local):
            await self._git_checkout(call, local, "overwritten by checkout")
        else:
            exit_code, output = await self._git_run(
                repo,
                ["git", "checkout", "-b", local, "--track", remote_ref, "--"],
                timeout=call.timeout,
            )
            if exit_code != 0:
                raise checkout_error(
                    exit_code, output, "git checkout failed", "overwritten by checkout"
                )
        return await self._git_mutated(repo)

    async def _git_start_point(self, repo: GitRepo, start: object) -> str:
        """Validate a branch start point (hash or branch name) that resolves."""
        start_ref = str(start).strip()
        # Accept hashes or validated branch names as start points.
        try:
            start_ref = validate_commit_hash(start_ref)
        except ValueError:
            start_ref = validate_branch_name(start_ref, field="start_point")
        if not await self._git_verify_ref_exists(repo, start_ref):
            raise GitError(
                "unknown_commit",
                f"Unknown start point: {start}",
                exit_code=None,
                stderr="",
            )
        return start_ref

    async def _git_op_create_branch(self, call: GitCall) -> GitResult:
        """Create a branch; optionally check it out (``checkout=True``)."""
        repo = call.repo
        branch = validate_branch_name(call.text("branch"))
        await self._git_require_new_branch(repo, branch)
        start = call.params.get("start_point")
        argv = ["git", "branch", "--", branch]
        if start:
            argv.append(await self._git_start_point(repo, start))
        await self._git_checked(repo, argv, "git branch failed", timeout=call.timeout)
        if call.params.get("checkout"):
            await self._git_checked(
                repo,
                ["git", "checkout", branch, "--"],
                "git checkout failed",
                timeout=call.timeout,
            )
        return await self._git_mutated(repo)

    async def _git_op_rename_branch(self, call: GitCall) -> GitResult:
        """Rename a branch (defaults to the current branch)."""
        repo = call.repo
        old = str(call.params.get("old_branch") or "").strip()
        new = validate_branch_name(call.text("new_branch"), field="new_branch")
        await self._git_require_new_branch(repo, new)
        if old:
            old_validated = validate_branch_name(old, field="old_branch")
            await self._git_require_branch(repo, old_validated)
            argv = ["git", "branch", "-m", "--", old_validated, new]
        else:
            if await self._git_current_branch(repo) is None:
                raise _detached_head("rename")
            argv = ["git", "branch", "-m", "--", new]
        await self._git_checked(
            repo, argv, "git branch rename failed", timeout=call.timeout
        )
        return await self._git_mutated(repo)

    async def _git_op_delete_branch(self, call: GitCall) -> GitResult:
        """Safe-delete a branch (``-d`` only; current branch protected)."""
        repo = call.repo
        branch = validate_branch_name(call.text("branch"))
        if await self._git_current_branch(repo) == branch:
            raise GitError(
                "current_branch",
                "Cannot delete the current branch",
                exit_code=None,
                stderr="",
            )
        await self._git_require_branch(repo, branch)
        exit_code, output = await self._git_run(
            repo, ["git", "branch", "-d", "--", branch], timeout=call.timeout
        )
        if exit_code != 0:
            if "not fully merged" in output.lower():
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
        return await self._git_mutated(repo)

    # -- merge operations ----------------------------------------------------------

    async def _git_op_merge_into_current(self, call: GitCall) -> GitResult:
        """Merge *branch* into the current branch (fast-forward allowed)."""
        repo = call.repo
        branch = validate_branch_name(call.text("branch"))
        if not await self._git_verify_ref_exists(repo, branch):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )
        argv = ["git", "merge", "--no-edit", *_merge_msg(call.params), "--", branch]
        exit_code, output = await self._git_run(repo, argv, timeout=call.timeout)
        snapshot = await self._git_fresh_snapshot(repo)
        if exit_code != 0:
            if _is_merge_conflict(output):
                return self._git_conflict_result(
                    snapshot, repo, _MERGE_CONFLICT_MESSAGE, output=output
                )
            raise GitError(
                "git_failed",
                "git merge failed",
                exit_code=exit_code,
                stderr=output,
            )
        result = self._git_mutation_result(snapshot, repo)
        result["conflict"] = False
        return result

    async def _git_merge_source(self, repo: GitRepo, target: str) -> str:
        """Return the current branch to merge into an existing *target*."""
        await self._git_require_branch(repo, target)
        source = await self._git_current_branch(repo)
        if source is None:
            raise _detached_head("merge")
        if source == target:
            raise ValueError("source and target branches must differ")
        return source

    async def _git_return_to_source(self, call: GitCall, source: str) -> None:
        """Best-effort return to the source branch after a failed merge.

        Any conflict state stays for manual resolution. The merge failure is
        what the caller reports, so no failure of the return (Git, transport
        or runtime) may replace it: it is logged instead.
        """
        try:
            await self._git_run(
                call.repo, ["git", "checkout", source, "--"], timeout=call.timeout
            )
        except Exception:
            logger.warning("git_return_to_source_failed", exc_info=True)

    async def _git_op_merge_current_into(self, call: GitCall) -> GitResult:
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
        repo = call.repo
        target = validate_branch_name(call.text("target"), field="target")
        source = await self._git_merge_source(repo, target)
        await self._git_checkout(call, target)
        argv = ["git", "merge", "--no-edit", *_merge_msg(call.params), "--", source]
        exit_code, output = await self._git_run(repo, argv, timeout=call.timeout)
        merged = {"target": target, "source": source}
        if exit_code != 0:
            snapshot = await self._git_fresh_snapshot(repo)
            if _is_merge_conflict(output):
                result = self._git_conflict_result(
                    snapshot,
                    repo,
                    f"Merge conflict on {target} — resolve or run merge_abort",
                    output=output,
                )
                result.update(stayed_on_target=True, **merged)
                return result
            # Non-conflict failure: best-effort return to the source branch.
            await self._git_return_to_source(call, source)
            raise GitError(
                "git_failed",
                "git merge failed",
                exit_code=exit_code,
                stderr=output,
            )
        # Success: return to the original branch.
        await self._git_checked(
            repo,
            ["git", "checkout", source, "--"],
            f"Merged into {target} but could not return to {source}",
            timeout=call.timeout,
        )
        result = await self._git_mutated(repo)
        result.update(conflict=False, stayed_on_target=False, **merged)
        return result

    async def _git_op_merge_abort(self, call: GitCall) -> GitResult:
        """Abort an in-progress merge (no-op error when none active)."""
        state = await self._git_merge_state(call.repo)
        if not state["merging"]:
            raise GitError(
                "no_merge",
                "No merge in progress",
                exit_code=None,
                stderr="",
            )
        await self._git_checked(
            call.repo,
            ["git", "merge", "--abort"],
            "git merge --abort failed",
            timeout=call.timeout,
        )
        return await self._git_mutated(call.repo)
