"""Index and working-tree mutations: editor patches, staging, commits, stashes."""

from __future__ import annotations

import contextlib
import json
import re

from src.runtime.json_values import JsonObject, is_json_array, is_json_object
from src.services.editor_protocol import EDITOR_GIT_SCRIPT, editor_command

from .diffs import STATUS_ARGV
from .executor import GitCall
from .parsing import changes_from_status_v2
from .protocol import (
    DIRTY_WORKTREE_MARKER,
    GitArgumentError,
    GitError,
    GitParams,
    GitResult,
    checkout_error,
)
from .snapshots import GitSnapshots
from .validation import (
    normalize_relative_path,
    validate_author_email,
    validate_author_name,
    validate_branch_name,
    validate_stash_selector,
)

_FILE_REVISION_RE = re.compile(r"[0-9a-fA-F]{4,64}\^?")
_EXPECTED_REVISION_RE = re.compile(r"[0-9a-f]{64}|missing")
#: Stash output that means the entry could not be applied cleanly.
_STASH_CONFLICT_MARKERS = (
    "conflict",
    "could not restore",
    DIRTY_WORKTREE_MARKER,
    "overwritten by merge",
    "needs merge",
)


def _file_content_arguments(params: GitParams, arguments: JsonObject) -> None:
    """Validate the revision of a ``file_content`` read."""
    revision = params.get("revision", "index")
    if not isinstance(revision, str) or not (
        revision in {"index", "head", "worktree"}
        or _FILE_REVISION_RE.fullmatch(revision)
    ):
        raise ValueError("Invalid file revision")
    arguments["revision"] = revision


def _patch_arguments(
    params: GitParams, arguments: JsonObject, operation: str, path: str
) -> None:
    """Validate the expected revisions and the hunks of a patch operation."""
    revision_keys = ["expected_index_revision", "expected_worktree_revision"]
    if operation == "unstage_patch":
        arguments["old_path"] = normalize_relative_path(params.get("old_path", path))
        revision_keys.append("expected_head_revision")
    for key in revision_keys:
        value = params.get(key)
        if not isinstance(value, str) or not _EXPECTED_REVISION_RE.fullmatch(value):
            raise ValueError(f"Invalid {key}")
    if not isinstance(params.get("patch"), str):
        raise GitArgumentError("patch must be unified diff hunks")


def _require_paths(call: GitCall) -> list[str]:
    """Extract and validate repo-relative paths from the call arguments."""
    raw = call.params.get("paths", [])
    items: object = [raw] if isinstance(raw, str) else raw
    if not is_json_array(items) or not items:
        raise ValueError(f"paths is required for operation {call.operation!r}")
    paths = [normalize_relative_path(str(item)) for item in items]
    if len(paths) > 256:
        raise ValueError("Too many paths (max 256)")
    return paths


class GitWorktreeOps(GitSnapshots):
    """Mutate the index and working tree, returning a fresh snapshot."""

    async def _git_op_editor(self, call: GitCall) -> GitResult:
        """Read complete Git text or apply a version-checked single-file patch."""
        params, operation = call.params, call.operation
        path = normalize_relative_path(params.get("path", ""))
        arguments: JsonObject = {**params, "path": path, "operation": operation}
        if operation == "file_content":
            _file_content_arguments(params, arguments)
        else:
            _patch_arguments(params, arguments, operation, path)
        code, output = await self._git_run(
            call.repo,
            editor_command(EDITOR_GIT_SCRIPT, arguments),
            timeout=call.timeout,
        )
        result: object = None
        if not code:
            # Unparsable output is the guest program's failure, never an
            # invalid argument of the caller.
            with contextlib.suppress(ValueError):
                result = json.loads(output)
        if not is_json_object(result):
            raise GitError("git_failed", "Editor Git operation failed")
        if result.get("ok") and operation != "file_content":
            return await self._git_mutated(call.repo)
        return {**result, "repo_path": call.repo.root, "path": path}

    async def _git_op_stage(self, call: GitCall) -> GitResult:
        """Stage paths via ``git add -- <paths>``."""
        paths = _require_paths(call)
        await self._git_checked(
            call.repo,
            ["git", "add", "--", *paths],
            "git add failed",
            timeout=call.timeout,
        )
        return await self._git_mutated(call.repo)

    async def _git_op_unstage(self, call: GitCall) -> GitResult:
        """Unstage paths (unborn-safe via ``rm --cached`` fallback)."""
        repo, timeout = call.repo, call.timeout
        paths = _require_paths(call)
        exit_code, output = await self._git_run(
            repo, ["git", "restore", "--staged", "--", *paths], timeout=timeout
        )
        if exit_code != 0:
            head_code, _ = await self._git_run(
                repo, ["git", "rev-parse", "--verify", "HEAD"], timeout=timeout
            )
            if head_code != 0:
                # Detect an unborn repo by exit status, not Git-version- or
                # locale-dependent restore diagnostics. Preserve worktree files.
                exit_code, output = await self._git_run(
                    repo, ["git", "rm", "--cached", "-r", "--", *paths], timeout=timeout
                )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git unstage failed",
                exit_code=exit_code,
                stderr=output,
            )
        return await self._git_mutated(repo)

    async def _git_op_discard(self, call: GitCall) -> GitResult:
        """Discard worktree changes; untracked paths are cleaned exactly."""
        repo, timeout = call.repo, call.timeout
        paths = _require_paths(call)
        status_out = await self._git_checked(repo, STATUS_ARGV, "git status failed")
        changes, _ = changes_from_status_v2(status_out)
        by_path = {item["path"]: item for item in changes}
        to_restore: list[str] = []
        to_clean: list[str] = []
        for rel in paths:
            state = by_path.get(rel)
            if state is None:
                continue
            if state["unstaged"] == "untracked":
                to_clean.append(rel)
            else:
                to_restore.append(rel)
        if to_restore:
            await self._git_checked(
                repo,
                ["git", "restore", "--worktree", "--", *to_restore],
                "git discard failed",
                timeout=timeout,
            )
        if to_clean:
            # One call for all untracked paths keeps "discard all" fast in VMs.
            await self._git_checked(
                repo,
                ["git", "clean", "-f", "--", *to_clean],
                "git clean failed",
                timeout=timeout,
            )
        return await self._git_mutated(repo)

    # -- commit ------------------------------------------------------------------

    async def _git_identity_fallback(self, call: GitCall) -> list[str]:
        """Return ``-c`` argv for the identity fields the repo does not set.

        An existing user.name/user.email repo value is respected as-is; only
        the missing side is supplied from the backend fallback, validated
        before ``-c`` argv use (no NUL/CR/LF, length-capped).
        """
        extra: list[str] = []
        exit_code_n, _ = await self._git_run(
            call.repo, ["git", "config", "--get", "user.name"]
        )
        exit_code_e, _ = await self._git_run(
            call.repo, ["git", "config", "--get", "user.email"]
        )
        if exit_code_n != 0:
            name = str(call.params.get("author_name", "") or "opencuria")
            extra += ["-c", f"user.name={validate_author_name(name)}"]
        if exit_code_e != 0:
            email = str(call.params.get("author_email", "") or "opencuria@localhost")
            extra += ["-c", f"user.email={validate_author_email(email)}"]
        return extra

    async def _git_op_commit(self, call: GitCall) -> GitResult:
        """Commit the index only; message passed as a single argv element.

        Git argv runs behind the fixed sourcing wrapper (persistent
        credentials only), and SSH preserves the argv boundary
        behind ``exec "$@"`` (SSH single-quote
        escaping), so ``-m <message>`` cannot inject flags or shell
        operators.  Plain ``message`` is the transport (argv-safe).
        """
        text = str(call.params.get("message", "") or "")
        if not text.strip():
            raise ValueError("message is required for commit")
        extra = await self._git_identity_fallback(call)
        commit_argv = [
            "git",
            *extra,
            "commit",
            "--quiet",
            "--allow-empty-message",
            "-m",
            text,
        ]
        exit_code, output = await self._git_run(
            call.repo, commit_argv, timeout=call.timeout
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
        return await self._git_mutated(call.repo)

    async def _git_stash_restore(
        self, call: GitCall, action: str, *conflict_markers: str
    ) -> GitResult:
        """Apply or pop a stash entry; conflicts answer with the snapshot."""
        repo = call.repo
        selector = validate_stash_selector(call.text("stash"))
        exit_code, output = await self._git_run(
            repo, ["git", "stash", action, "--", selector], timeout=call.timeout
        )
        snapshot = await self._git_fresh_snapshot(repo)
        if exit_code == 0:
            return self._git_mutation_result(snapshot, repo)
        lowered = output.lower()
        if any(marker in lowered for marker in conflict_markers):
            return self._git_conflict_result(
                snapshot,
                repo,
                f"Stash {action} conflict — resolve or restore the stash entry",
                output=output,
            )
        raise GitError(
            "git_failed",
            f"git stash {action} failed",
            exit_code=exit_code,
            stderr=output,
        )

    async def _git_op_stash_apply(self, call: GitCall) -> GitResult:
        """Apply a stash entry without dropping it (conflicts surface)."""
        return await self._git_stash_restore(call, "apply", *_STASH_CONFLICT_MARKERS)

    async def _git_op_stash_pop(self, call: GitCall) -> GitResult:
        """Apply a stash entry and drop it (conflicts surface, entry kept)."""
        return await self._git_stash_restore(
            call, "pop", *_STASH_CONFLICT_MARKERS, "already exists, no checkout"
        )

    async def _git_op_stash_drop(self, call: GitCall) -> GitResult:
        """Drop a stash entry (no worktree changes)."""
        selector = validate_stash_selector(call.text("stash"))
        await self._git_checked(
            call.repo,
            ["git", "stash", "drop", "--", selector],
            "git stash drop failed",
            timeout=call.timeout,
        )
        return await self._git_mutated(call.repo)

    async def _git_op_stash_branch(self, call: GitCall) -> GitResult:
        """Create + checkout a branch from a stash, dropping the entry."""
        repo = call.repo
        selector = validate_stash_selector(call.text("stash"))
        branch = validate_branch_name(call.text("branch"))
        await self._git_require_new_branch(repo, branch)
        exit_code, output = await self._git_run(
            repo,
            ["git", "stash", "branch", "--", branch, selector],
            timeout=call.timeout,
        )
        if exit_code != 0:
            raise checkout_error(exit_code, output, "git stash branch failed")
        return await self._git_mutated(repo)
