"""Repository snapshots: HEAD, status, refs, history, stashes and merge state."""

from __future__ import annotations

import uuid

from src.runtime.json_values import JsonObject

from .commands import (
    head_read_argv,
    merge_state_probe_args,
    parse_git_reads,
    snapshot_read_argv,
)
from .executor import GitCall, GitExecutor, GitRepo
from .parsing import (
    FileChange,
    StatusBranch,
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
    RECORD_SEP,
    GitError,
    GitResult,
    redact_git_output,
)
from .validation import parse_single_path_output, validate_optional_branch

#: ``git log`` record format: hashes, parents, identities, subject and body.
_LOG_FORMAT = FIELD_SEP.join(
    ["%H", "%h", "%P", "%aN", "%aE", "%aI", "%cN", "%cE", "%cI", "%s", "%b"]
)
#: ``git stash list`` record format: selector, hashes, identities, subject.
_STASH_FORMAT = FIELD_SEP.join(
    ["%gd", "%H", "%P", "%aN", "%aE", "%aI", "%cN", "%cE", "%cI", "%s"]
)


def _first_line(output: str) -> str | None:
    """Return the first stripped line of *output*, ``None`` when empty."""
    if not output.strip():
        return None
    return output.strip().splitlines()[0].strip() or None


def _branches_from_refs(refs_out: str) -> tuple[list[JsonObject], list[JsonObject]]:
    """Return sorted local branches (with tracking) and remote-tracking refs."""
    parsed_branches, parsed_remotes = parse_for_each_ref(refs_out)
    branches: list[JsonObject] = []
    for item in parsed_branches:
        ahead, behind = parse_ahead_behind(item["track"])
        branches.append(
            {
                "name": item["name"],
                "tip_hash": item["tip_hash"],
                "upstream": item["upstream"],
                "ahead": ahead,
                "behind": behind,
            }
        )
    branches.sort(key=lambda item: item["name"])
    remote_refs: list[JsonObject] = [
        {"name": item["name"], "tip_hash": item["tip_hash"]} for item in parsed_remotes
    ]
    remote_refs.sort(key=lambda item: item["name"])
    return branches, remote_refs


def _snapshot_change(item: FileChange) -> JsonObject:
    """Render one changed path for the snapshot."""
    return {
        "path": item["path"],
        "old_path": item["old_path"],
        "status": item["status"],
        "staged": item["staged"] is not None,
        "staged_kind": item["staged"],
        "unstaged": item["unstaged"],
        "conflict": item["conflict"],
    }


def _history_page(
    commits: list[JsonObject], *, has_more: bool, skip: int, limit: int
) -> GitResult:
    """Return one history page with its pagination echo."""
    return {
        "commits": commits,
        "has_more": has_more,
        "history_skip": skip,
        "history_limit": limit,
    }


def _history_argv(limit: int, skip: int, branch: str | None) -> list[str]:
    """Return the paginated ``git log`` argv (one extra commit probes more).

    ``--all --date-order`` covers every local branch, remote-tracking ref
    and tag — like vscode-git-graph — while detached HEAD commits stay
    included (HEAD is an implicit starting point). ``--exclude`` precedes
    ``--all`` (option order matters) to hide the internal notes fan-out
    (refs/notes/*) AND the stash ref (refs/stash): like vscode-git-graph,
    stashes are enumerated separately (``_git_stash_list``) so that exactly
    one row per stash can be rendered — never the raw WIP commit plus its
    internal ``index on …`` / ``untracked files on …`` parents.
    """
    return [
        "git",
        "log",
        "--exclude=refs/notes/*",
        "--exclude=refs/stash",
        f"refs/heads/{branch}" if branch is not None else "--all",
        "--date-order",
        f"--format={_LOG_FORMAT}{RECORD_SEP}",
        f"--max-count={limit + 1}",
        f"--skip={skip}",
    ]


def _int_param(call: GitCall, key: str, default: int) -> int:
    """Return integer argument *key*; anything else is an invalid argument."""
    raw = call.params.get(key, default)
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {key}: {call.params.get(key)!r}") from exc


class GitSnapshots(GitExecutor):
    """Read repository state for list, snapshot and history operations."""

    async def _git_list_entry(self, repo: GitRepo) -> GitResult:
        """Build a lightweight list entry for one repository root.

        Batch ``rev-parse --abbrev-ref HEAD`` + ``rev-parse HEAD`` into one
        guest exec (no status, log or for-each-ref). Detached HEAD (abbrev ``HEAD``)
        and unborn repos (no ``HEAD`` commit) map to
        ``current_branch=None``; unborn additionally maps to
        ``head_hash=None``.
        """
        marker = uuid.uuid4().hex
        output = await self._git_checked(
            repo, head_read_argv(marker), "Git HEAD read failed"
        )
        reads = parse_git_reads(output, marker, count=2)
        for code, text in reads:
            self._check_git_binary(["git"], code, text)
        (exit_code_b, abbrev_out), (exit_code_h, head_out) = reads
        head_name = _first_line(abbrev_out) if exit_code_b == 0 else None
        head_hash = _first_line(head_out) if exit_code_h == 0 else None
        # Detached HEAD reports literally "HEAD". Unborn repo: no commit
        # exists, so no branch is meaningful even when rev-parse
        # --abbrev-ref echoed one.
        current_branch = None if head_name == "HEAD" or head_hash is None else head_name
        return {
            "id": repo.root,
            "name": repo.name,
            "path": repo.root,
            "current_branch": current_branch,
            "head_hash": head_hash,
        }

    async def _git_snapshot_reads(self, repo: GitRepo) -> list[tuple[int, str]]:
        """Run the batched status/refs/remotes/default-remote reads."""
        marker = uuid.uuid4().hex
        output = await self._git_checked(
            repo, snapshot_read_argv(marker), "Git snapshot read failed"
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
        return reads

    async def _git_head_oid(self, repo: GitRepo, branch_header: StatusBranch) -> None:
        """Fill a missing HEAD oid from ``rev-parse HEAD`` when it resolves."""
        if branch_header["oid"] is not None:
            return
        exit_code_h, head_out = await self._git_run(repo, ["git", "rev-parse", "HEAD"])
        if exit_code_h == 0 and head_out.strip():
            branch_header["oid"] = head_out.strip().splitlines()[0].strip()

    async def _git_repo_snapshot_no_log(self, repo: GitRepo) -> GitResult:
        """Build the snapshot dict for one repository root (no history)."""
        reads = await self._git_snapshot_reads(repo)
        (
            (_, status_out),
            (exit_code_r, refs_out),
            (exit_code_m, remotes_out),
            (exit_code_d, default_out),
        ) = reads
        changes, branch_header = changes_from_status_v2(status_out)
        await self._git_head_oid(repo, branch_header)
        # Branch list with upstream tracking + remote refs.
        branches, remote_refs = (
            _branches_from_refs(refs_out) if exit_code_r == 0 else ([], [])
        )
        remotes: list[str] = []
        if exit_code_m == 0:
            remotes = sorted(
                line.strip() for line in remotes_out.splitlines() if line.strip()
            )
        default_remote = _first_line(default_out) if exit_code_d == 0 else None
        return {
            "id": repo.root,
            "name": repo.name,
            "path": repo.root,
            "current_branch": branch_header["head"],
            "head_hash": branch_header["oid"],
            "branches": branches,
            "remote_refs": remote_refs,
            "remotes": remotes,
            "default_remote": default_remote,
            "upstream": branch_header["upstream"],
            "ahead": branch_header["ahead"],
            "behind": branch_header["behind"],
            # Merge / rebase / cherry-pick state.
            "merge_state": await self._git_merge_state(repo),
            "changes": [_snapshot_change(item) for item in changes],
        }

    async def _git_repo_history(
        self,
        repo: GitRepo,
        *,
        limit: int = GIT_HISTORY_PAGE_SIZE,
        skip: int = 0,
        branch: str | None = None,
    ) -> GitResult:
        """Return one paginated history page for a repository root.

        Only ``git log --max-count limit+1 --skip skip`` (``--all`` when
        *branch* is None, else ``refs/heads/<branch>``).  The extra probe
        commit yields ``has_more``.
        """
        capped_limit = max(1, min(limit, GIT_HISTORY_MAX_LIMIT))
        capped_skip = max(0, skip)
        exit_code_l, log_out = await self._git_run(
            repo, _history_argv(capped_limit, capped_skip, branch)
        )
        if exit_code_l != 0:
            # Unborn repo: no commits exist yet — empty page, not an error.
            exit_code_h, _ = await self._git_run(
                repo, ["git", "rev-parse", "--verify", "HEAD"]
            )
            if exit_code_h != 0:
                return _history_page(
                    [], has_more=False, skip=capped_skip, limit=capped_limit
                )
            raise GitError(
                "git_failed",
                "git log failed",
                exit_code=exit_code_l,
                stderr=log_out,
            )
        parsed = parse_log_us_rs(log_out) if log_out.strip() else []
        commits: list[JsonObject] = [
            {
                "hash": item["hash"],
                "message": item["message"],
                "body": item["body"],
                "author": item["author"],
                "author_email": item["author_email"],
                "timestamp": item["author_date"],
                "author_date": item["author_date"],
                "committer": item["committer"],
                "committer_email": item["committer_email"],
                "committer_date": item["committer_date"],
                "parents": item["parents"],
            }
            for item in parsed[:capped_limit]
        ]
        return _history_page(
            commits,
            has_more=len(parsed) > capped_limit,
            skip=capped_skip,
            limit=capped_limit,
        )

    async def _git_stash_list(self, repo: GitRepo) -> list[JsonObject]:
        """List stash entries newest first (like vscode-git-graph).

        Uses ``git stash list`` with the US/RS record format so parsing
        never depends on the human-readable reflog subject.  Each entry
        carries its selector (``stash@{n}``), the WIP commit hash and the
        base commit hash (first stash parent); the internal ``index on
        …`` / ``untracked files on …`` parents never become rows — the
        frontend splices exactly one node per stash above its base.
        Empty/missing stash (exit != 0) yields ``[]``, never an error.
        """
        exit_code, stash_out = await self._git_run(
            repo, ["git", "stash", "list", f"--format={_STASH_FORMAT}{RECORD_SEP}"]
        )
        if exit_code != 0 or not stash_out.strip():
            return []
        return parse_stash_list(stash_out)

    async def _git_verified_git_dir(self, repo: GitRepo) -> str | None:
        """Re-resolve the repository's git dir fail-closed (``None``: unsafe)."""
        exit_code, git_dir_out = await self._git_run(
            repo, ["git", "rev-parse", "--absolute-git-dir"]
        )
        git_dir_raw = parse_single_path_output(git_dir_out) if exit_code == 0 else None
        if git_dir_raw is None or not git_dir_raw.startswith("/"):
            return None
        try:
            return await self._git_realpath_contained(
                repo.guest, git_dir_raw, context="metadata", display=repo.root
            )
        except (GitError, ValueError):
            return None

    async def _git_merge_state(self, repo: GitRepo) -> dict[str, bool]:
        """Detect MERGE_HEAD / rebase / cherry-pick state files.

        Re-resolves the verified git dir (already sandbox-checked before
        every operation) fail-closed, then checks all markers in one guest
        exec. Any verification failure yields the neutral (no-merge) state.
        """
        state = {"merging": False, "rebasing": False, "cherry_picking": False}
        git_dir = await self._git_verified_git_dir(repo)
        if git_dir is None:
            return state
        exit_code, output = await self._git_run(repo, merge_state_probe_args(git_dir))
        flags = set(output.splitlines())
        if exit_code != 0 or not flags <= state.keys():
            return state
        return {flag: flag in flags for flag in state}

    async def _git_fresh_snapshot(self, repo: GitRepo) -> GitResult:
        """Return a fresh single-repo snapshot after a mutation."""
        snapshot = await self._git_repo_snapshot_no_log(repo)
        history = await self._git_repo_history(
            repo, limit=GIT_HISTORY_PAGE_SIZE, skip=0
        )
        history["stashes"] = await self._git_stash_list(repo)
        snapshot.update(history)
        return snapshot

    @staticmethod
    def _git_mutation_result(snapshot: GitResult, repo: GitRepo) -> GitResult:
        """Wrap a successful mutation outcome with its fresh snapshot."""
        return {"ok": True, "snapshot": snapshot, "repo_path": repo.root}

    async def _git_mutated(self, repo: GitRepo) -> GitResult:
        """Wrap a successful mutation with the repository's fresh snapshot."""
        return self._git_mutation_result(await self._git_fresh_snapshot(repo), repo)

    def _git_conflict_result(
        self,
        snapshot: GitResult,
        repo: GitRepo,
        message: str,
        *,
        output: str | None = None,
    ) -> GitResult:
        """Report a conflict with the fresh snapshot (409-ready, not raised)."""
        result: GitResult = {
            "ok": False,
            "snapshot": snapshot,
            "repo_path": repo.root,
            "conflict": True,
            "code": "conflict",
            "message": message,
        }
        if output is not None:
            result["stderr"] = redact_git_output(output)
        return result

    async def _git_require_new_branch(self, repo: GitRepo, branch: str) -> None:
        """Reject a branch name Git refuses or that already exists."""
        exit_code, _ = await self._git_run(
            repo, ["git", "check-ref-format", "--branch", branch]
        )
        if exit_code != 0:
            raise ValueError(f"Invalid branch: {branch!r}")
        if await self._git_verify_branch_exists(repo, branch):
            raise GitError(
                "branch_exists",
                f"Branch already exists: {branch}",
                exit_code=None,
                stderr="",
            )

    async def _git_op_repo_snapshot(self, call: GitCall) -> GitResult:
        """Return the repository snapshot with its first history page."""
        snapshot = await self._git_fresh_snapshot(call.repo)
        return {"ok": True, "snapshot": snapshot}

    async def _git_op_repo_history(self, call: GitCall) -> GitResult:
        """Return one history page, optionally limited to a local branch."""
        repo = call.repo
        branch = validate_optional_branch(call.params.get("branch"))
        if branch is not None:
            await self._git_require_branch(repo, branch)
        history_limit = _int_param(call, "history_limit", GIT_HISTORY_PAGE_SIZE)
        history_skip = _int_param(call, "history_skip", 0)
        history = await self._git_repo_history(
            repo, limit=history_limit, skip=history_skip, branch=branch
        )
        # Stash list is unpaginated and tiny (only loaded on the first page;
        # later pages reuse the snapshot copy).
        history["stashes"] = (
            await self._git_stash_list(repo) if history_skip == 0 else []
        )
        return {"ok": True, "repo_path": repo.root, **history}
