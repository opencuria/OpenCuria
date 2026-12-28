"""Working-tree and commit diffs with bounded inline patches."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from src.runtime.json_values import JsonObject

from .executor import UNTRACKED_DIFF_CONCURRENCY, GitCall, GitExecutor, GitRepo
from .parsing import FileChange, changes_from_status_v2
from .patches import DiffEntry, added_file_entry, parse_diff_z
from .protocol import (
    FIELD_SEP,
    GIT_DIFF_CONTEXT_LINES,
    RECORD_SEP,
    GitError,
    GitResult,
)
from .validation import normalize_relative_path, validate_commit_hash

#: Porcelain v2 status of every path, including each untracked file.
STATUS_ARGV = [
    "git",
    "status",
    "--porcelain=v2",
    "--branch",
    "--untracked-files=all",
    "-z",
]
#: Diff options shared by every diff read.
_DIFF_OPTIONS = ["--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"]
_PATCH_FORMAT = ["--patch", f"--unified={GIT_DIFF_CONTEXT_LINES}"]
#: ``git show --format`` header: hashes, identities, subject and body.
_HEADER_FIELDS = ["%H", "%P", "%aN", "%aE", "%aI", "%cN", "%cE", "%cI", "%s", "%b"]


@dataclass(frozen=True)
class _DiffRead:
    """One diff read: the argv to extend and whether patches are wanted."""

    argv: list[str]
    check: bool = True
    include_patch: bool = False
    separate_patch: bool = False


def _commit_header(header_out: str) -> JsonObject | None:
    """Parse the ``git show`` header fields; ``None`` when incomplete."""
    fields = header_out.split(RECORD_SEP)[0].split(FIELD_SEP)
    if len(fields) < 10:
        return None
    return {
        "hash": fields[0].strip(),
        "message": fields[8].strip(),
        "body": fields[9].strip("\n"),
        "author": fields[2].strip(),
        "author_email": fields[3].strip(),
        "author_date": fields[4].strip(),
        "committer": fields[5].strip(),
        "committer_email": fields[6].strip(),
        "committer_date": fields[7].strip(),
        "parents": fields[1].split() if fields[1].strip() else [],
    }


def _unstaged_paths(changes: list[FileChange]) -> tuple[list[str], list[str]]:
    """Return sorted tracked and untracked paths with worktree changes."""
    tracked = sorted(
        item["path"]
        for item in changes
        if item["unstaged"] is not None and item["unstaged"] != "untracked"
    )
    untracked = sorted(
        item["path"] for item in changes if item["unstaged"] == "untracked"
    )
    return tracked, untracked


class GitDiffs(GitExecutor):
    """Assemble staged, unstaged, untracked and commit file changes."""

    async def _git_status_changes(self, repo: GitRepo) -> list[FileChange]:
        """Return the changed paths of the working tree and index."""
        status_out = await self._git_checked(repo, STATUS_ARGV, "git status failed")
        changes, _ = changes_from_status_v2(status_out)
        return changes

    async def _git_untracked_entries(
        self, repo: GitRepo, untracked: list[str]
    ) -> list[DiffEntry]:
        """Render untracked paths in bounded concurrent batches."""
        combined: list[DiffEntry] = []
        for start in range(0, len(untracked), UNTRACKED_DIFF_CONCURRENCY):
            # Bound task creation as well as active SSH calls. Drain this
            # batch before releasing the repo lock, including on failure;
            # gather propagates caller cancellation to every child.
            entries = await asyncio.gather(
                *(
                    self._git_untracked_entry(repo, rel)
                    for rel in untracked[start : start + UNTRACKED_DIFF_CONCURRENCY]
                ),
                return_exceptions=True,
            )
            for entry in entries:
                if isinstance(entry, BaseException):
                    raise entry
                combined.append(entry)
        return combined

    async def _git_working_diff(self, repo: GitRepo) -> GitResult:
        """Build staged/unstaged/untracked diff entries for a repo."""
        changes = await self._git_status_changes(repo)
        staged_paths = sorted(
            {item["path"] for item in changes if item["staged"] is not None}
        )
        staged_entries: list[DiffEntry] = []
        if staged_paths:
            staged_entries = await self._git_diff_file_changes(
                repo,
                _DiffRead(
                    ["git", "diff", "--cached", "--", *staged_paths],
                    include_patch=True,
                ),
            )
        tracked_unstaged, untracked = _unstaged_paths(changes)
        unstaged_entries: list[DiffEntry] = []
        if tracked_unstaged:
            unstaged_entries = await self._git_diff_file_changes(
                repo,
                _DiffRead(
                    ["git", "diff", "--", *tracked_unstaged],
                    include_patch=True,
                    separate_patch=any(item["conflict"] for item in changes),
                ),
            )
        unstaged_entries.extend(await self._git_untracked_entries(repo, untracked))
        unstaged_entries.sort(key=lambda item: item["new_path"])
        staged_entries.sort(key=lambda item: item["new_path"])
        return {"staged": staged_entries, "unstaged": unstaged_entries}

    async def _git_diff_file_changes(
        self, repo: GitRepo, read: _DiffRead
    ) -> list[DiffEntry]:
        """Read file statistics, adding patch text only for commit suggestions.

        Unmerged working trees need a separate patch read: adding --patch
        makes Git emit combined raw records and suppress numstat for conflicts.
        Keep ordinary raw/numstat records there to preserve the response.
        """
        head, tail = read.argv[:2], read.argv[2:]
        formats = ["--raw", "--numstat", "-z"]
        if read.include_patch and not read.separate_patch:
            formats.extend(_PATCH_FORMAT)
        exit_code, output = await self._git_run(
            repo, [*head, *_DIFF_OPTIONS, *formats, *tail]
        )
        if exit_code != 0:
            if read.check:
                raise GitError(
                    "git_failed",
                    "git diff failed",
                    exit_code=exit_code,
                    stderr=output,
                )
            return []
        if read.include_patch and read.separate_patch:
            patch = await self._git_checked(
                repo, [*head, *_DIFF_OPTIONS, *_PATCH_FORMAT, *tail], "git diff failed"
            )
            output = output + "\x00" + patch
        return parse_diff_z(output)

    async def _git_untracked_entry(self, repo: GitRepo, rel: str) -> DiffEntry:
        """Render an untracked path as an added-file diff entry."""
        rel_validated = normalize_relative_path(rel)
        async with self._untracked_diff_slots.of(repo.guest.instance_id):
            exit_code, output = await self._git_run(
                repo,
                [
                    "git",
                    "diff",
                    "--no-index",
                    *_DIFF_OPTIONS,
                    f"--unified={GIT_DIFF_CONTEXT_LINES}",
                    "--raw",
                    "--numstat",
                    "--patch",
                    "-z",
                    "--",
                    "/dev/null",
                    rel_validated,
                ],
            )
        # --no-index exits 1 when a diff exists; that is the happy path.
        entries = parse_diff_z(output) if exit_code in {0, 1} else []
        if not entries:
            # Keep the file in the summary even when its patch is unreadable.
            return added_file_entry(rel_validated)
        entry = entries[0]
        entry["old_path"] = rel_validated
        entry["new_path"] = rel_validated
        return entry

    async def _git_commit_parents(
        self, repo: GitRepo, full: str, parents: list[str]
    ) -> list[str]:
        """Return the commit's parents as ``rev-list --parents`` reports them."""
        exit_code_r, parents_check = await self._git_run(
            repo, ["git", "rev-list", "--parents", "-n", "1", full]
        )
        if exit_code_r == 0 and parents_check.strip():
            return parents_check.strip().split()[1:]
        return parents

    async def _git_commit_details(self, repo: GitRepo, commit_hash: str) -> JsonObject:
        """Build commit metadata and file statistics for the app."""
        full_hash = validate_commit_hash(commit_hash)
        header_format = FIELD_SEP.join(_HEADER_FIELDS) + RECORD_SEP
        exit_code, header_out = await self._git_run(
            repo,
            ["git", "show", "--no-patch", f"--format={header_format}", full_hash, "--"],
        )
        details = _commit_header(header_out) if exit_code == 0 else None
        if details is None:
            raise GitError(
                "unknown_commit",
                f"Unknown commit: {commit_hash}",
                exit_code=exit_code,
                stderr=header_out,
            )
        full = str(details["hash"])
        parents = await self._git_commit_parents(repo, full, details["parents"])
        if parents:
            diff_argv = ["git", "diff", "-M", parents[0], full, "--"]
        else:
            diff_argv = ["git", "show", "--pretty=format:", "-M", full, "--"]
        details["parents"] = parents
        details["file_changes"] = await self._git_diff_file_changes(
            repo, _DiffRead(diff_argv, check=False)
        )
        return details

    async def _git_op_working_diff(self, call: GitCall) -> GitResult:
        """Return staged vs unstaged working-tree diffs."""
        diff = await self._git_working_diff(call.repo)
        return {"ok": True, "repo_path": call.repo.root, "diff": diff}

    async def _git_op_commit_details(self, call: GitCall) -> GitResult:
        """Return full details for one commit."""
        commit = call.params.get("commit") or ""
        if not commit:
            raise ValueError("commit is required for commit_details")
        details = await self._git_commit_details(call.repo, str(commit))
        return {"ok": True, "repo_path": call.repo.root, "details": details}
