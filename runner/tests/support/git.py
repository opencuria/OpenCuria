"""Git test support: a fake guest runtime over real scratch repositories.

The Git service talks to the guest only through ``exec_command_wait`` argv.
``FakeGitRuntime`` maps ``/workspace`` onto a host temp dir and runs the same
argv (including the fixed batch scripts) with the local ``git`` binary.
Paths outside the temp dir stay outside the ``/workspace`` namespace, so
"no external path leaks" assertions are deterministic.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import uuid
from pathlib import Path

from typing_extensions import override

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeBackend
from src.runtime.qemu.host_commands import host_program, run_host_program
from src.services.git.commands import GIT_SOURCE_ENV_SCRIPT, git_exec_wrapper_argv
from src.services.git.executor import GitGuest, GitRepo
from src.services.git.service import GitService
from tests.support.local_runtime import run_guest_command
from tests.support.runtime import FakeRuntime

GUEST_ROOT = "/workspace"
_PATH_FLAGS = {"--show-toplevel", "--absolute-git-dir", "--git-common-dir", "--git-dir"}
#: ``["sh", "-c", <script>, <name>]`` in front of every wrapped git argv.
_GIT_EXEC_PREFIX = git_exec_wrapper_argv(["git"])[:4]


def unwrap_git_exec_argv(argv: list[str]) -> list[str] | None:
    """Return the inner git argv when *argv* is a wrapper call, else None."""
    if argv[:4] == _GIT_EXEC_PREFIX and argv[4:5] == ["git"]:
        return list(argv[4:])
    return None


async def run_git(
    args: list[str], cwd: str, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Run a local command in *cwd* and return ``(exit code, stdout+stderr)``."""
    done = await run_guest_command(
        args, cwd=cwd, env={**os.environ, **env} if env else None
    )
    return done.returncode, done.stdout + done.stderr


def git(repo: str | Path, *args: str) -> str:
    """Run a successful ``git`` command in *repo* and return its output."""
    try:
        done = run_host_program(
            [host_program("git"), "-C", str(repo), *args], timeout=30
        )
    except subprocess.CalledProcessError as exc:
        raise AssertionError(f"git {args!r} failed: {exc.stdout}{exc.stderr}") from exc
    return done.stdout + done.stderr


def make_repo(path: str | Path, *, branch: str = "main") -> str:
    """Create a repository with a local identity and one ``README.md`` commit."""
    path = str(path)
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-b", branch)
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Tester")
    Path(path, "README.md").write_text("# test\n")
    git(path, "add", "README.md")
    git(path, "commit", "-m", "initial")
    return path


def commit_file(repo: str | Path, name: str, content: str, message: str) -> str:
    """Write, stage and commit one file; return the new HEAD hash."""
    Path(repo, name).parent.mkdir(parents=True, exist_ok=True)
    Path(repo, name).write_text(content)
    git(repo, "add", name)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def inner_argv(call: tuple[list[str], str | None, dict[str, str]]) -> list[str]:
    """Unwrap one recorded runtime call to its inner git argv (or argv)."""
    argv = call[0]
    return unwrap_git_exec_argv(argv) or argv


def git_service(runtime: RuntimeBackend | None = None) -> tuple[GitService, uuid.UUID]:
    """Build a Git service bound to one running workspace on *runtime*."""
    workspace_id = uuid.uuid4()
    info = WorkspaceInfo(
        workspace_id=workspace_id, instance_id="instance-1", status="running"
    )
    backend = runtime or FakeRuntime()
    return GitService(lambda _: info, lambda _: backend), workspace_id


def guest_repo(
    runtime: RuntimeBackend | None = None, root: str = "/workspace/repo"
) -> GitRepo:
    """Return a repository handle for calling Git service internals directly."""
    return GitGuest(runtime or FakeRuntime(), "i", {}).repo(root)


class FakeGitRuntime(FakeRuntime):
    """Emulate workspace git via local subprocesses (no network)."""

    def __init__(self, workspace_root: str | Path) -> None:
        # Probes compare realpaths, so the root must be canonical (macOS /var).
        self.workspace_root = os.path.realpath(workspace_root)
        self.calls: list[tuple[list[str], str | None, dict[str, str]]] = []
        self.hold_release: asyncio.Event | None = None
        self.entered = 0
        self.max_entered = 0

    def host_path(self, path: str | None) -> str:
        """Map a guest path under ``/workspace`` to the scratch directory."""
        if not path or path == GUEST_ROOT:
            return self.workspace_root
        if path.startswith(GUEST_ROOT + "/"):
            return os.path.join(self.workspace_root, path[len(GUEST_ROOT) + 1 :])
        return path

    def guest_path(self, host: str) -> str:
        """Map a host path inside the scratch directory back to ``/workspace``."""
        rel = os.path.relpath(host, self.workspace_root)
        if rel.startswith(".."):
            return host
        return GUEST_ROOT if rel == "." else f"{GUEST_ROOT}/{rel}"

    def _find_git_entries(self, argv: list[str]) -> str:
        """Emulate ``find /workspace -maxdepth N -name .git -prune -print0``."""
        maxdepth = int(argv[argv.index("-maxdepth") + 1])
        hits: list[str] = []
        for dirpath, dirnames, _ in os.walk(self.workspace_root):
            rel = os.path.relpath(dirpath, self.workspace_root)
            depth = 0 if rel == "." else len(rel.split(os.sep))
            entry = os.path.join(dirpath, ".git")
            # ``.git`` may be a directory, a gitfile (worktree, submodule) or a
            # symlink; -maxdepth applies to the match itself (depth + 1).
            if depth + 1 <= maxdepth and os.path.lexists(entry):
                hits.append(self.guest_path(entry))
            if ".git" in dirnames:
                dirnames.remove(".git")
            if depth + 1 >= maxdepth:
                dirnames[:] = []
        return "".join(hit + "\0" for hit in hits)

    @override
    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        argv = [str(c) for c in command]
        inner = unwrap_git_exec_argv(argv) or argv
        self.calls.append((argv, workdir, dict(env or {})))
        cwd = self.host_path(workdir)
        if self.hold_release is not None and inner[:2] == ["git", "status"]:
            self.entered += 1
            self.max_entered = max(self.max_entered, self.entered)
            await asyncio.wait_for(self.hold_release.wait(), timeout=10)
            self.entered -= 1
        if inner[:2] == ["sh", "-c"]:
            return await self._batch(inner, cwd)
        if inner[:1] == ["git"]:
            os.makedirs(cwd, exist_ok=True)
            code, output = await run_git(inner, cwd, env)
            if _PATH_FLAGS.intersection(inner):
                output = output.replace(self.workspace_root, GUEST_ROOT)
            return code, output
        return self._probe(inner)

    async def _batch(self, inner: list[str], cwd: str) -> tuple[int, str]:
        """Run the production Git batch scripts (never credential probes)."""
        if inner[3:4] == ["opencuria-git-state"]:
            return await run_git([*inner[:4], self.host_path(inner[4])], cwd)
        if inner[3:4] in (["opencuria-git-snapshot"], ["opencuria-git-head"]):
            # Run the production batch without sourcing host credentials.
            mapped = list(inner)
            mapped[2] = mapped[2].removeprefix(GIT_SOURCE_ENV_SCRIPT)
            return await run_git(mapped, cwd)
        # Credential probes and askpass creation: no token in the workspace.
        return 1, ""

    def _probe(self, inner: list[str]) -> tuple[int, str]:
        """Answer the non-git probes: realpath, rm and the repository search."""
        if inner[:2] == ["realpath", "-m"]:
            resolved = os.path.realpath(self.host_path(inner[2]))
            return 0, self.guest_path(resolved) + "\n"
        if inner[:1] == ["rm"]:
            return 0, ""
        if inner[:1] == ["find"]:
            return 0, self._find_git_entries(inner)
        return 1, ""
