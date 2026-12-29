"""Guest Git execution, repository containment and discovery."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeBackend
from src.services.capture_fence import CaptureFence
from src.services.workspace_helpers import KeyedLockMap, KeyedSlots

from .commands import discovery_find_args, git_exec_wrapper_argv
from .parsing import discovery_repo_roots
from .protocol import (
    GIT_DISCOVERY_MAX_REPOS,
    GIT_MAX_OUTPUT_BYTES,
    GIT_READ_TIMEOUT_S,
    GitError,
    GitParams,
)
from .validation import is_workspace_path, normalize_repo_arg, parse_single_path_output

UNTRACKED_DIFF_CONCURRENCY = 4
GIT_LIST_CONCURRENCY = 4

#: Markers of a missing binary in shell output (checked with exit 126/127).
_MISSING_BINARY_MARKERS = (
    "command not found",
    "not recognized",
    "no such file or directory",
    "no such file",
    "not found",
)


@dataclass(frozen=True)
class GitGuest:
    """Where one Git RPC runs: the workspace runtime, instance and Git env."""

    runtime: RuntimeBackend
    instance_id: str
    env: dict[str, str]

    def repo(self, root: str) -> GitRepo:
        """Return the repository at the verified *root* in this guest."""
        return GitRepo(self, root)


@dataclass(frozen=True)
class GitRepo:
    """A verified repository root inside a guest."""

    guest: GitGuest
    root: str

    @property
    def name(self) -> str:
        """Return the display name: the root's last path component."""
        return self.root.rstrip("/").rsplit("/", 1)[-1] or "workspace"


@dataclass(frozen=True)
class GitCall:
    """One repository operation: the verified repository and the request."""

    repo: GitRepo
    operation: str
    params: GitParams
    timeout: float

    def text(self, key: str, default: str = "") -> str:
        """Return argument *key* as text (*default* when it is missing)."""
        return str(self.params.get(key, default))


class GitExecutor:
    """Run Git inside workspaces and verify every repository root fail-closed.

    Injected workspace lookups:

    - ``get_cached``: ``(workspace_id) -> WorkspaceInfo``; raises
      ``ValueError("... not found")`` for unknown ids.
    - ``get_runtime``: ``(workspace_id) -> RuntimeBackend``; raises
      ``RuntimeError`` for unknown runtimes.
    """

    def __init__(
        self,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo],
        get_runtime: Callable[[uuid.UUID], RuntimeBackend],
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        # Never evict locks: queued waiters must share the same lock object.
        self._git_lock_map: KeyedLockMap[tuple[uuid.UUID, str]] = KeyedLockMap()
        # Share each guest's budget across its repos and requests.
        # Leave SSH channel capacity for terminals and other file operations.
        self._untracked_diff_slots: KeyedSlots[str] = KeyedSlots(
            UNTRACKED_DIFF_CONCURRENCY
        )
        # Listing is read-only across repositories, but concurrent list RPCs
        # must share a bounded SSH budget rather than multiplying fan-out.
        self._git_list_slots: KeyedSlots[str] = KeyedSlots(GIT_LIST_CONCURRENCY)

    async def _git_lock(self, workspace_id: uuid.UUID, repo_root: str) -> asyncio.Lock:
        """Return the serialising lock for one workspace/repo pair.

        The entry is created once and retained for the lifetime of the
        runner process (bounded by ever-seen workspace/repo pairs;
        cleared on restart). It is never dropped: dropping after release
        cannot observe queued waiters via the public ``asyncio.Lock``
        API — ``release()`` only schedules the first waiter's wakeup,
        and the waiter sets its locked state later — so a drop in that
        window hands a third caller a different lock object while the
        woken waiter still references the old one, silently breaking
        serialisation. One small in-memory ``asyncio.Lock`` per
        workspace/repo pair is the accepted trade-off for correctness.
        """
        return await self._git_lock_map.get((workspace_id, repo_root))

    async def _git_exec(
        self,
        guest: GitGuest,
        argv: list[str],
        *,
        workdir: str,
        timeout: float,
        check_git: bool = False,
    ) -> tuple[int, str]:
        """Run one git argv inside the workspace with a timeout.

        Every git argv runs behind the fixed sourcing wrapper
        (:func:`.commands.git_exec_wrapper_argv`) so the persistent
        credential file is sourced and ``GITHUB_TOKEN`` is inherited by
        git and its askpass child — without ever appearing in argv, URLs
        or logs.  User-controlled git arguments stay separate argv
        elements behind ``exec "$@"`` and are never shell-interpreted.
        Fixed metadata batches source the same credential prefix once;
        non-git probes (``realpath``/``find``/``test``/``rm``) run unwrapped.
        Raises :class:`GitError` with code ``missing_git``
        when the git binary is absent.
        """
        if argv[:1] == ["git"]:
            command = git_exec_wrapper_argv(list(argv))
        else:
            command = list(argv)
        try:
            exit_code, output = await asyncio.wait_for(
                guest.runtime.exec_command_wait(
                    guest.instance_id,
                    command=command,
                    workdir=workdir,
                    env=guest.env,
                    max_output=GIT_MAX_OUTPUT_BYTES,
                ),
                timeout,
            )
        except asyncio.TimeoutError as exc:
            raise GitError("timeout", "Git operation timed out") from exc
        self._check_git_binary(argv, exit_code, output)
        if check_git and exit_code != 0 and "not a git repository" in output.lower():
            raise GitError(
                "not_a_repo",
                "Path is not inside a git repository",
                exit_code=exit_code,
                stderr=output,
            )
        return exit_code, output

    async def _git_run(
        self, repo: GitRepo, argv: list[str], *, timeout: float | None = None
    ) -> tuple[int, str]:
        """Run one argv in the repository root (default: the read timeout)."""
        return await self._git_exec(
            repo.guest,
            argv,
            workdir=repo.root,
            timeout=GIT_READ_TIMEOUT_S if timeout is None else timeout,
        )

    async def _git_checked(
        self,
        repo: GitRepo,
        argv: list[str],
        failure: str,
        *,
        timeout: float | None = None,
        code: str = "git_failed",
    ) -> str:
        """Run one argv in the repository root; a nonzero exit raises *code*."""
        exit_code, output = await self._git_run(repo, argv, timeout=timeout)
        if exit_code != 0:
            raise GitError(code, failure, exit_code=exit_code, stderr=output)
        return output

    @staticmethod
    def _check_git_binary(argv: list[str], exit_code: int, output: str) -> None:
        """Preserve missing-binary errors for individual and batched Git reads."""
        # Missing-binary detection is deliberately narrow: only a nonzero
        # exit of 126/127 *plus* a binary marker counts as missing_git.
        # Plain "not found" text from successful (exit 0) or exit-1 git
        # output — e.g. filenames or git's own messages — must stay a
        # normal operation result, never a false-positive missing_git.
        # _git_exec wraps git argv (sh -c wrapper) but inspects the
        # unwrapped argv, so both wrapped ["git", ...] and bare
        # ["realpath", "-m", ...] probes are covered here.
        if exit_code not in {126, 127}:
            return
        lowered = output.lower()
        if not any(marker in lowered for marker in _MISSING_BINARY_MARKERS):
            return
        # Only treat as missing-git when the marker refers to the binary
        # under test, not to repo content leaking into output.
        is_realpath_probe = argv[:1] == ["realpath", "-m"]
        if argv[:1] == ["git"] or (is_realpath_probe and "realpath" in lowered):
            raise GitError(
                "missing_git",
                "git is not available inside the workspace",
                exit_code=exit_code,
                stderr=output,
            )

    async def _git_realpath_contained(
        self,
        guest: GitGuest,
        path: str,
        *,
        context: str,
        display: str | None = None,
    ) -> str:
        """Resolve *path* via ``realpath -m`` and enforce ``/workspace``.

        *context* is ``"repo"`` for worktree roots and ``"metadata"`` for
        gitdir/common-dir values.  Fail-closed: realpath errors, empty or
        multiline output, and containment escapes all raise.  Messages only
        ever carry ``/workspace`` paths (never external host paths):
        metadata failures echo *display* (the repo root), never *path*.
        """
        exit_code, output = await self._git_exec(
            guest,
            ["realpath", "-m", path],
            workdir="/workspace",
            timeout=GIT_READ_TIMEOUT_S,
        )
        safe_display = display if display is not None else path
        resolved = parse_single_path_output(output) if exit_code == 0 else None
        if resolved is None and context == "repo":
            raise GitError(
                "not_a_repo",
                f"Could not resolve repo path: {safe_display}",
                exit_code=exit_code,
                stderr="",
            )
        if resolved is None or not is_workspace_path(resolved):
            raise GitError(
                "unsafe_repository",
                f"Repository metadata outside workspace: {safe_display}",
                exit_code=exit_code,
                stderr="",
            )
        return resolved

    async def _git_verify_repo_root(self, guest: GitGuest, resolved: str) -> str:
        """Verify the repo root and both metadata paths with one Git probe.

        ``resolved`` is already realpath-contained by the caller. Git emits
        exactly three absolute paths in option order. Reject malformed output
        before resolving metadata; distinct gitdir/common-dir paths (worktrees)
        each need their own containment check. Ordinary repos share one path.
        """
        exit_code, output = await self._git_exec(
            guest,
            [
                "git",
                "rev-parse",
                "--path-format=absolute",
                "--show-toplevel",
                "--absolute-git-dir",
                "--git-common-dir",
            ],
            workdir=resolved,
            timeout=GIT_READ_TIMEOUT_S,
        )
        paths = [parse_single_path_output(line) or "" for line in output.splitlines()]
        if (
            exit_code != 0
            or len(paths) != 3
            or any(not path.startswith("/") for path in paths)
        ):
            raise GitError(
                "not_a_repo",
                f"Path is not a git repository: {resolved}",
                exit_code=exit_code,
                stderr="",
            )
        toplevel, git_dir_raw, common_dir_raw = paths
        if toplevel != resolved:
            raise GitError(
                "not_a_repo",
                f"Path is not a repository root: {resolved}",
                exit_code=exit_code,
                stderr="",
            )
        for metadata in dict.fromkeys((git_dir_raw, common_dir_raw)):
            await self._git_realpath_contained(
                guest, metadata, context="metadata", display=resolved
            )
        return resolved

    async def _git_resolve_repo_root(self, guest: GitGuest, repo_arg: str) -> GitRepo:
        """Resolve *repo_arg* to a verified repository root (fail-closed).

        Steps: normalise under ``/workspace`` → ``realpath -m`` symlink
        containment (a realpath failure is fatal — no unsandboxed
        fallback, symlinks must resolve) → ``git rev-parse
        --show-toplevel`` must equal the resolved path (no
        ``.git``-outside access, no subdirectories) → gitdir + common-dir
        must resolve under ``/workspace`` (no external ``.git`` file,
        symlink, ``--separate-git-dir``, worktree or submodule metadata).
        See :meth:`_git_verify_repo_root` for the shared check.
        """
        normalized = normalize_repo_arg(repo_arg)
        resolved = await self._git_realpath_contained(guest, normalized, context="repo")
        # Extra lexical guard so ``ValueError`` (invalid_argument) still
        # surfaces for direct escapes even if realpath mapping changes.
        if not is_workspace_path(resolved):
            raise ValueError(f"Repo path escapes /workspace: {repo_arg!r}")
        return guest.repo(await self._git_verify_repo_root(guest, resolved))

    async def _git_verified_root(self, guest: GitGuest, candidate: str) -> str | None:
        """Verify one discovered candidate root; unsafe candidates are omitted.

        Keeps every root/gitdir/common-dir containment check in its original
        order. Only independent candidates run in parallel.
        """
        async with self._git_list_slots.of(guest.instance_id):
            try:
                resolved = await self._git_realpath_contained(
                    guest, candidate, context="repo"
                )
                if (
                    not is_workspace_path(resolved)
                    or "/.git/" in resolved
                    or resolved == "/workspace"
                ):
                    return None
                return await self._git_verify_repo_root(guest, resolved)
            except (GitError, ValueError):
                return None

    async def _git_discovery_candidates(self, guest: GitGuest) -> list[str]:
        """Find ``.git`` entries under ``/workspace`` and map them to roots."""
        async with self._git_list_slots.of(guest.instance_id):
            exit_code, output = await self._git_exec(
                guest,
                discovery_find_args("/workspace"),
                workdir="/workspace",
                timeout=GIT_READ_TIMEOUT_S,
            )
        if exit_code != 0 or not output.strip():
            return []
        return discovery_repo_roots(output)

    async def _git_discover_repos(self, guest: GitGuest) -> list[str]:
        """Discover repository roots under ``/workspace`` (capped).

        Detects a repo directly in ``/workspace`` plus cloned repos at any
        depth (``find -prune`` never descends into ``.git`` internals).
        Every candidate goes through the central root+metadata check
        (:meth:`_git_verify_repo_root`); unsafe/unresolvable candidates
        (external gitdir/common-dir, symlink escapes, subdirectories) are
        omitted fail-closed.
        """
        roots: list[str] = []
        async with self._git_list_slots.of(guest.instance_id):
            try:
                await self._git_verify_repo_root(guest, "/workspace")
                roots.append("/workspace")
            except (GitError, ValueError):
                pass
        candidates = [
            path
            for path in await self._git_discovery_candidates(guest)
            if path not in roots
        ]
        while candidates and len(roots) < GIT_DISCOVERY_MAX_REPOS:
            size = min(GIT_LIST_CONCURRENCY, GIT_DISCOVERY_MAX_REPOS - len(roots))
            batch, candidates = candidates[:size], candidates[size:]
            # Drain the batch even on failure before leaving the askpass
            # and capture contexts. Caller cancellation reaches all children.
            verified_roots = await asyncio.gather(
                *(self._git_verified_root(guest, candidate) for candidate in batch),
                return_exceptions=True,
            )
            for root in verified_roots:
                if isinstance(root, BaseException):
                    raise root
                if root is not None:
                    roots.append(root)
        return sorted(set(roots))[:GIT_DISCOVERY_MAX_REPOS]

    async def _git_current_branch(self, repo: GitRepo) -> str | None:
        """Return the current branch name, or None when detached/unborn."""
        exit_code, output = await self._git_run(
            repo, ["git", "branch", "--show-current"]
        )
        if exit_code != 0:
            return None
        name = output.strip().splitlines()[0].strip() if output.strip() else ""
        return name or None

    async def _git_verify_branch_exists(self, repo: GitRepo, branch: str) -> bool:
        """Return True when local branch *branch* exists."""
        exit_code, _ = await self._git_run(
            repo, ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"]
        )
        return exit_code == 0

    async def _git_require_branch(self, repo: GitRepo, branch: str) -> None:
        """Raise ``unknown_branch`` unless local branch *branch* exists."""
        if not await self._git_verify_branch_exists(repo, branch):
            raise GitError(
                "unknown_branch",
                f"Unknown branch: {branch}",
                exit_code=None,
                stderr="",
            )

    async def _git_verify_ref_exists(self, repo: GitRepo, ref: str) -> bool:
        """Return True when *ref* resolves (branch, tag or commit)."""
        exit_code, _ = await self._git_run(
            repo, ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"]
        )
        return exit_code == 0
