"""Working-tree and commit diffs with bounded inline patches."""

from __future__ import annotations

import asyncio
from typing import Any

from src.runtime.base import RuntimeBackend

from .executor import _UNTRACKED_DIFF_CONCURRENCY, GitExecutor
from .parsing import changes_from_status_v2
from .patches import parse_diff_z
from .protocol import GIT_DIFF_CONTEXT_LINES, GIT_READ_TIMEOUT_S, GitError
from .validation import normalize_relative_path, validate_commit_hash


class GitDiffs(GitExecutor):
    """Assemble staged, unstaged, untracked and commit file changes."""

    async def _git_working_diff(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
    ) -> dict[str, Any]:
        """Build staged/unstaged/untracked diff entries for a repo."""
        timeout = GIT_READ_TIMEOUT_S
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
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "git_failed",
                "git status failed",
                exit_code=exit_code,
                stderr=status_out,
            )
        changes, _ = changes_from_status_v2(status_out)

        staged_entries: list[dict[str, Any]] = []
        unstaged_entries: list[dict[str, Any]] = []

        staged_paths = sorted(
            {item["path"] for item in changes if item.get("staged") is not None}
        )
        unstaged_paths = sorted(
            {item["path"] for item in changes if item.get("unstaged") not in (None,)}
        )

        if staged_paths:
            staged_entries = await self._git_diff_file_changes(
                runtime,
                instance_id,
                repo_root,
                env,
                ["git", "diff", "--cached", "--", *staged_paths],
                include_patch=True,
            )

        if unstaged_paths:
            tracked_unstaged = sorted(
                item["path"]
                for item in changes
                if item.get("unstaged") not in (None, "untracked")
            )
            untracked = sorted(
                item["path"] for item in changes if item.get("unstaged") == "untracked"
            )
            combined: list[dict[str, Any]] = []
            if tracked_unstaged:
                combined.extend(
                    await self._git_diff_file_changes(
                        runtime,
                        instance_id,
                        repo_root,
                        env,
                        ["git", "diff", "--", *tracked_unstaged],
                        include_patch=True,
                        separate_patch=any(item.get("conflict") for item in changes),
                    )
                )
            for start in range(0, len(untracked), _UNTRACKED_DIFF_CONCURRENCY):
                # Bound task creation as well as active SSH calls. Drain this
                # batch before releasing the repo lock, including on failure;
                # gather propagates caller cancellation to every child.
                entries = await asyncio.gather(
                    *(
                        self._git_untracked_entry(
                            runtime, instance_id, repo_root, env, rel
                        )
                        for rel in untracked[
                            start : start + _UNTRACKED_DIFF_CONCURRENCY
                        ]
                    ),
                    return_exceptions=True,
                )
                for entry in entries:
                    if isinstance(entry, BaseException):
                        raise entry
                    combined.append(entry)
            combined.sort(key=lambda item: item["new_path"])
            unstaged_entries = combined

        staged_entries.sort(key=lambda item: item["new_path"])
        return {"staged": staged_entries, "unstaged": unstaged_entries}

    async def _git_diff_file_changes(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
        argv: list[str],
        *,
        check: bool = True,
        include_patch: bool = False,
        separate_patch: bool = False,
    ) -> list[dict[str, Any]]:
        """Read file statistics, adding patch text only for commit suggestions.

        Unmerged working trees need a separate patch read: adding --patch
        makes Git emit combined raw records and suppress numstat for conflicts.
        Keep ordinary raw/numstat records there to preserve the response.
        """
        options = [
            "--no-color",
            "--no-ext-diff",
            "--src-prefix=a/",
            "--dst-prefix=b/",
        ]
        patch_format = ["--patch", f"--unified={GIT_DIFF_CONTEXT_LINES}"]
        formats = ["--raw", "--numstat", "-z"]
        if include_patch and not separate_patch:
            formats.extend(patch_format)
        command = [*argv[:2], *options, *formats, *argv[2:]]
        exit_code, output = await self._git_exec(
            runtime,
            instance_id,
            command,
            workdir=repo_root,
            env=env,
            timeout=GIT_READ_TIMEOUT_S,
        )
        if exit_code != 0:
            if check:
                raise GitError(
                    "git_failed",
                    "git diff failed",
                    exit_code=exit_code,
                    stderr=output,
                )
            return []
        if include_patch and separate_patch:
            exit_code, patch = await self._git_exec(
                runtime,
                instance_id,
                [*argv[:2], *options, *patch_format, *argv[2:]],
                workdir=repo_root,
                env=env,
                timeout=GIT_READ_TIMEOUT_S,
            )
            if exit_code != 0:
                raise GitError(
                    "git_failed",
                    "git diff failed",
                    exit_code=exit_code,
                    stderr=patch,
                )
            output = output + "\x00" + patch
        return parse_diff_z(output)

    async def _git_untracked_entry(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
        rel: str,
    ) -> dict[str, Any]:
        """Render an untracked path as an added-file diff entry."""
        rel_validated = normalize_relative_path(rel)
        timeout = GIT_READ_TIMEOUT_S
        async with self._untracked_diff_slots:
            exit_code, output = await self._git_exec(
                runtime,
                instance_id,
                [
                    "git",
                    "diff",
                    "--no-index",
                    "--no-color",
                    "--no-ext-diff",
                    "--src-prefix=a/",
                    "--dst-prefix=b/",
                    f"--unified={GIT_DIFF_CONTEXT_LINES}",
                    "--raw",
                    "--numstat",
                    "--patch",
                    "-z",
                    "--",
                    "/dev/null",
                    rel_validated,
                ],
                workdir=repo_root,
                env=env,
                timeout=timeout,
            )
        # --no-index exits 1 when a diff exists; that is the happy path.
        entries = parse_diff_z(output) if exit_code in {0, 1} else []
        if entries:
            return {**entries[0], "old_path": rel_validated, "new_path": rel_validated}
        # Keep the file in the summary even when its patch is unreadable.
        return {
            "old_path": rel_validated,
            "new_path": rel_validated,
            "status": "A",
            "additions": 0,
            "deletions": 0,
            "binary": False,
        }

    async def _git_commit_details(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        repo_root: str,
        env: dict[str, str],
        commit_hash: str,
    ) -> dict[str, Any]:
        """Build commit metadata and file statistics for the app."""
        timeout = GIT_READ_TIMEOUT_S
        full_hash = validate_commit_hash(commit_hash)
        us = "\x1f"
        rs = "\x1e"
        header_format = (
            f"%H{us}%P{us}%aN{us}%aE{us}%aI{us}%cN{us}%cE{us}%cI{us}%s{us}%b{rs}"
        )
        exit_code, header_out = await self._git_exec(
            runtime,
            instance_id,
            ["git", "show", "--no-patch", f"--format={header_format}", full_hash, "--"],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        if exit_code != 0:
            raise GitError(
                "unknown_commit",
                f"Unknown commit: {commit_hash}",
                exit_code=exit_code,
                stderr=header_out,
            )
        fields = header_out.split(rs)[0].split(us)
        if len(fields) < 10:
            raise GitError(
                "unknown_commit",
                f"Unknown commit: {commit_hash}",
                exit_code=exit_code,
                stderr=header_out,
            )
        full, parents_raw, author, author_email, author_date = (
            fields[0].strip(),
            fields[1],
            fields[2].strip(),
            fields[3].strip(),
            fields[4].strip(),
        )
        committer, committer_email, committer_date = (
            fields[5].strip(),
            fields[6].strip(),
            fields[7].strip(),
        )
        subject, body = fields[8].strip(), fields[9].strip("\n")
        exit_code_r, parents_check = await self._git_exec(
            runtime,
            instance_id,
            ["git", "rev-list", "--parents", "-n", "1", full],
            workdir=repo_root,
            env=env,
            timeout=timeout,
        )
        parents = parents_raw.split() if parents_raw.strip() else []
        if exit_code_r == 0 and parents_check.strip():
            tokens = parents_check.strip().split()
            parents = tokens[1:] if len(tokens) > 1 else []

        is_root = len(parents) == 0
        if is_root:
            diff_argv = ["git", "show", "--pretty=format:", "-M", full, "--"]
        else:
            diff_argv = ["git", "diff", "-M", parents[0], full, "--"]
        file_changes = await self._git_diff_file_changes(
            runtime,
            instance_id,
            repo_root,
            env,
            diff_argv,
            check=False,
        )
        return {
            "hash": full,
            "message": subject,
            "body": body,
            "author": author,
            "author_email": author_email,
            "author_date": author_date,
            "committer": committer,
            "committer_email": committer_email,
            "committer_date": committer_date,
            "parents": parents,
            "file_changes": file_changes,
        }

    async def _git_op_working_diff(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Return staged vs unstaged working-tree diffs."""
        diff = await self._git_working_diff(runtime, instance_id, repo_root, env)
        return {"ok": True, "repo_path": repo_root, "diff": diff}

    async def _git_op_commit_details(
        self, runtime, instance_id, repo_root, env, params, timeout, **_: Any
    ) -> dict[str, Any]:
        """Return full details for one commit."""
        commit = params.get("commit") or ""
        if not commit:
            raise ValueError("commit is required for commit_details")
        details = await self._git_commit_details(
            runtime, instance_id, repo_root, env, str(commit)
        )
        return {"ok": True, "repo_path": repo_root, "details": details}
