"""Repository snapshots: HEAD, status, refs, history, stashes and merge state."""

from __future__ import annotations

import uuid
from typing import Any

from src.runtime.base import RuntimeBackend

from .commands import (
    head_read_argv,
    merge_state_probe_args,
    parse_git_reads,
    snapshot_read_argv,
)
from .executor import GitExecutor
from .parsing import (
    changes_from_status_v2,
    parse_ahead_behind,
    parse_for_each_ref,
    parse_log_us_rs,
    parse_stash_list,
)
from .protocol import (
    FIELD_SEP,
    GIT_HISTORY_MAX_LIMIT,
    GIT_HISTORY_PAGE_SIZE,
    GIT_READ_TIMEOUT_S,
    RECORD_SEP,
    GitError,
    redact_git_output,
)
from .validation import parse_single_path_output, validate_optional_branch


class GitSnapshots(GitExecutor):
    """Read repository state for list, snapshot and history operations."""

    async def _git_list_entry(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Build a lightweight list entry for one repository root.

        Batch ``rev-parse --abbrev-ref HEAD`` + ``rev-parse HEAD`` into one
        guest exec (no status, log or for-each-ref). Detached HEAD (abbrev ``HEAD``)
        and unborn repos (no ``HEAD`` commit) map to
        ``current_branch=None``; unborn additionally maps to
        ``head_hash=None``.
        """
        timeout = GIT_READ_TIMEOUT_S
        marker = uuid.uuid4().hex
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            head_read_argv(marker),
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "Git HEAD read failed",
                exit_code=exit_code,
                stderr=output,
            )
        reads = parse_git_reads(output, marker, count=2)
        for code, text in reads:
            self._check_git_binary(["git"], code, text)
        (exit_code_b, abbrev_out), (exit_code_h, head_out) = reads
        current_branch: str | None = None
        if exit_code_b == 0 and abbrev_out.strip():
            head_name = abbrev_out.strip().splitlines()[0].strip()
            # Detached HEAD reports literally "HEAD".
            current_branch = None if head_name in {"", "HEAD"} else head_name
        head_hash: str | None = None
        if exit_code_h == 0 and head_out.strip():
            head_hash = head_out.strip().splitlines()[0].strip() or None
        if head_hash is None:
            # Unborn repo: no commit exists, so no branch is meaningful
            # even when rev-parse --abbrev-ref echoed one.
            current_branch = None
        name = repo_root.rstrip("/").rsplit("/", 1)[-1] or "workspace"
        return {
            "id": repo_root,
            "name": name,
            "path": repo_root,
            "current_branch": current_branch,
            "head_hash": head_hash,
        }

    async def _git_repo_snapshot_no_log(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Build the snapshot dict for one repository root (no history)."""
        timeout = GIT_READ_TIMEOUT_S
        marker = uuid.uuid4().hex
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            snapshot_read_argv(marker),
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "Git snapshot read failed",
                exit_code=exit_code,
                stderr=output,
            )
        reads = parse_git_reads(output, marker, count=4, stop_on_first_error=True)
        for code, text in reads:
            self._check_git_binary(["git"], code, text)
        exit_code, status_out = reads[0]
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git status failed",
                exit_code=exit_code,
                stderr=status_out,
            )
        (
            (exit_code_r, refs_out),
            (exit_code_m, remotes_out),
            (exit_code_d, default_out),
        ) = reads[1:]
        changes, branch_header = changes_from_status_v2(status_out)

        if branch_header.get("oid") is None:
            exit_code_h, head_out = await self._git_exec(
                runtime,
                instance_id,
                ["git", "rev-parse", "HEAD"],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if exit_code_h == 0 and head_out.strip():
                branch_header["oid"] = head_out.strip().splitlines()[0].strip()

        # Branch list with upstream tracking + remote refs.
        branches: list[dict[str, Any]] = []
        remote_refs: list[dict[str, Any]] = []
        if exit_code_r == 0:
            parsed_branches, parsed_remotes = parse_for_each_ref(refs_out)
            for item in parsed_branches:
                ahead, behind = parse_ahead_behind(item.get("track", ""))
                branches.append(
                    {
                        "name": item["name"],
                        "tip_hash": item["tip_hash"],
                        "upstream": item.get("upstream"),
                        "ahead": ahead,
                        "behind": behind,
                    }
                )
            branches.sort(key=lambda item: item["name"])
            for item in parsed_remotes:
                remote_refs.append({"name": item["name"], "tip_hash": item["tip_hash"]})
            remote_refs.sort(key=lambda item: item["name"])

        remotes: list[str] = []
        if exit_code_m == 0:
            remotes = sorted(
                line.strip() for line in remotes_out.splitlines() if line.strip()
            )

        default_remote: str | None = None
        if exit_code_d == 0 and default_out.strip():
            default_remote = default_out.strip().splitlines()[0].strip() or None

        # Merge / rebase / cherry-pick state.
        merge_state = await self._git_merge_state(runtime, instance_id, repo_root, env)

        name = repo_root.rstrip("/").rsplit("/", 1)[-1] or "workspace"
        return {
            "id": repo_root,
            "name": name,
            "path": repo_root,
            "current_branch": branch_header.get("head"),
            "head_hash": branch_header.get("oid"),
            "branches": branches,
            "remote_refs": remote_refs,
            "remotes": remotes,
            "default_remote": default_remote,
            "upstream": branch_header.get("upstream"),
            "ahead": int(branch_header.get("ahead", 0)),
            "behind": int(branch_header.get("behind", 0)),
            "merge_state": merge_state,
            "changes": [
                {
                    "path": item["path"],
                    "old_path": item.get("old_path"),
                    "status": item["status"],
                    "staged": item.get("staged") is not None,
                    "staged_kind": item.get("staged"),
                    "unstaged": item.get("unstaged"),
                    "conflict": item.get("conflict"),
                }
                for item in changes
            ],
        }

    async def _git_repo_history(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
        *,
        limit: int = GIT_HISTORY_PAGE_SIZE,
        skip: int = 0,
        branch: str | None = None,
    ) -> dict[str, Any]:
        """Return one paginated history page for a repository root.

        Only ``git log --max-count limit+1 --skip skip`` (``--all`` when
        *branch* is None, else ``refs/heads/<branch>``).  The extra probe
        commit yields ``has_more``.
        """
        timeout = GIT_READ_TIMEOUT_S
        capped_limit = max(1, min(int(limit), GIT_HISTORY_MAX_LIMIT))
        capped_skip = max(0, int(skip))
        # Paginated history (newest first) + has_more probe.
        # ``--all --date-order`` covers every local branch, remote-tracking
        # ref and tag — like vscode-git-graph — while detached HEAD
        # commits stay included (HEAD is an implicit starting point).
        # ``--exclude`` precedes ``--all`` (option order matters) to hide
        # the internal notes fan-out (refs/notes/*) AND the stash ref
        # (refs/stash): like vscode-git-graph, stashes are enumerated
        # separately (``_git_stash_list``) so that exactly one row per
        # stash can be rendered — never the raw WIP commit plus its
        # internal ``index on …`` / ``untracked files on …`` parents.
        us = FIELD_SEP
        rs = RECORD_SEP
        log_format = (
            f"%H{us}%h{us}%P{us}%aN{us}%aE{us}%aI{us}%cN{us}%cE{us}%cI{us}%s{us}%b{rs}"
        )
        argv = [
            "git",
            "log",
            "--exclude=refs/notes/*",
            "--exclude=refs/stash",
        ]
        if branch is not None:
            argv.append(f"refs/heads/{branch}")
        else:
            argv.append("--all")
        argv += [
            "--date-order",
            f"--format={log_format}",
            f"--max-count={capped_limit + 1}",
            f"--skip={capped_skip}",
        ]
        exit_code_l, log_out = await self._git_exec(
            runtime,
            instance_id,
            argv,
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        commits: list[dict[str, Any]] = []
        has_more = False
        if exit_code_l == 0 and log_out.strip():
            parsed = parse_log_us_rs(log_out)
            has_more = len(parsed) > capped_limit
            for item in parsed[:capped_limit]:
                commits.append(
                    {
                        "hash": item["hash"],
                        "message": item["message"],
                        "body": item.get("body", ""),
                        "author": item.get("author", ""),
                        "author_email": item.get("author_email", ""),
                        "timestamp": item.get("author_date", ""),
                        "author_date": item.get("author_date", ""),
                        "committer": item.get("committer", ""),
                        "committer_email": item.get("committer_email", ""),
                        "committer_date": item.get("committer_date", ""),
                        "parents": item.get("parents", []),
                    }
                )
        if exit_code_l != 0:
            # Unborn repo: no commits exist yet — empty page, not an error.
            exit_code_h, _ = await self._git_exec(
                runtime,
                instance_id,
                ["git", "rev-parse", "--verify", "HEAD"],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
            if exit_code_h != 0:
                return {
                    "commits": [],
                    "has_more": False,
                    "history_skip": capped_skip,
                    "history_limit": capped_limit,
                }
            raise GitError(
                "git_failed",
                "git log failed",
                exit_code=exit_code_l,
                stderr=log_out,
            )
        return {
            "commits": commits,
            "has_more": has_more,
            "history_skip": capped_skip,
            "history_limit": capped_limit,
        }

    async def _git_stash_list(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> list[dict[str, Any]]:
        """List stash entries newest first (like vscode-git-graph).

        Uses ``git stash list`` with the US/RS record format so parsing
        never depends on the human-readable reflog subject.  Each entry
        carries its selector (``stash@{n}``), the WIP commit hash and the
        base commit hash (first stash parent); the internal ``index on
        …`` / ``untracked files on …`` parents never become rows — the
        frontend splices exactly one node per stash above its base.
        Empty/missing stash (exit != 0) yields ``[]``, never an error.
        """
        timeout = GIT_READ_TIMEOUT_S
        us = FIELD_SEP
        rs = RECORD_SEP
        stash_format = (
            f"%gd{us}%H{us}%P{us}%aN{us}%aE{us}%aI{us}%cN{us}%cE{us}%cI{us}%s{rs}"
        )
        exit_code, stash_out = await self._git_exec(
            runtime,
            instance_id,
            ["git", "stash", "list", f"--format={stash_format}"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0 or not stash_out.strip():
            return []
        return parse_stash_list(stash_out)

    async def _git_merge_state(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Detect MERGE_HEAD / rebase / cherry-pick state files.

        Re-resolves the verified git dir (already sandbox-checked before
        every operation) fail-closed, then checks all markers in one guest
        exec. Any verification failure yields the neutral (no-merge) state.
        """
        state: dict[str, Any] = {
            "merging": False,
            "rebasing": False,
            "cherry_picking": False,
        }
        exit_code, git_dir_out = await self._git_exec(
            runtime,
            instance_id,
            ["git", "rev-parse", "--absolute-git-dir"],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code != 0:
            return state
        git_dir_raw = parse_single_path_output(git_dir_out)
        if git_dir_raw is None or not git_dir_raw.startswith("/"):
            return state
        try:
            git_dir = await self._git_realpath_contained(
                runtime,
                instance_id,
                git_dir_raw,
                env,
                context="metadata",
                display=repo_root,
            )
        except (GitError, ValueError):
            return state
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            merge_state_probe_args(git_dir),
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        flags = set(output.splitlines())
        if exit_code != 0 or not flags <= state.keys():
            return state
        return {flag: flag in flags for flag in state}

    async def _git_fresh_snapshot(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Return a fresh single-repo snapshot after a mutation."""
        snapshot = await self._git_repo_snapshot_no_log(
            runtime, instance_id, repo_root, env
        )
        history = await self._git_repo_history(
            runtime,
            instance_id,
            repo_root,
            env,
            limit=GIT_HISTORY_PAGE_SIZE,
            skip=0,
        )
        history["stashes"] = await self._git_stash_list(
            runtime, instance_id, repo_root, env
        )
        snapshot.update(history)
        return snapshot

    def _git_mutation_result(
        self, snapshot: dict[str, Any], **extra: Any
    ) -> dict[str, Any]:
        """Wrap a mutation outcome with its fresh snapshot."""
        return {"ok": True, "snapshot": snapshot, **extra}

    def _git_conflict_result(
        self,
        snapshot: dict[str, Any],
        repo_root: str,
        message: str,
        *,
        output: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Report a conflict with the fresh snapshot (409-ready, not raised)."""
        result = self._git_mutation_result(snapshot, repo_path=repo_root)
        result.update(conflict=True, **extra, ok=False, code="conflict")
        result["message"] = message
        if output is not None:
            result["stderr"] = redact_git_output(output)
        return result

    async def _git_require_new_branch(
        self, runtime, instance_id, repo_root, env, branch: str
    ) -> None:
        """Reject a branch name Git refuses or that already exists."""
        exit_code, _ = await self._git_exec(
            runtime,
            instance_id,
            ["git", "check-ref-format", "--branch", branch],
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code != 0:
            raise ValueError(f"Invalid branch: {branch!r}")
        if await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, branch
        ):
            raise GitError(
                "branch_exists",
                f"Branch already exists: {branch}",
                exit_code=None,
                stderr="",
            )

    async def _git_op_repo_snapshot(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Return the repository snapshot with its first history page."""
        snapshot = await self._git_fresh_snapshot(runtime, instance_id, repo_root, env)
        return {"ok": True, "snapshot": snapshot}

    async def _git_op_repo_history(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Return one history page, optionally limited to a local branch."""
        branch = validate_optional_branch(params.get("branch"))
        if branch is not None and not await self._git_verify_branch_exists(
            runtime, instance_id, repo_root, env, branch
        ):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )
        try:
            history_limit = int(params.get("history_limit", GIT_HISTORY_PAGE_SIZE))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid history_limit: {params.get('history_limit')!r}"
            ) from exc
        try:
            history_skip = int(params.get("history_skip", 0))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Invalid history_skip: {params.get('history_skip')!r}"
            ) from exc
        history = await self._git_repo_history(
            runtime,
            instance_id,
            repo_root,
            env,
            limit=history_limit,
            skip=history_skip,
            branch=branch,
        )
        # Stash list is unpaginated and tiny (only loaded on the first page;
        # later pages reuse the snapshot copy).
        history["stashes"] = (
            await self._git_stash_list(runtime, instance_id, repo_root, env)
            if history_skip == 0
            else []
        )
        return {"ok": True, "repo_path": repo_root, **history}
