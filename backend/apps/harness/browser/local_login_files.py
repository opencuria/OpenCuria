"""Find a workspace's test-login files: by working directory, port or everywhere.

The file of a working directory lies in its repository: the nearest ancestor
with ``.git`` (the directory itself without one). A local origin
(``localhost:<port>``) belongs to the process OpenCuria started that listens
on the port, the same mapping web previews use (``common.listening_ports``);
its working directory names the repository. One command per lookup finds the
roots and returns the files; parsing and validation stay in the backend.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter
from typing import Protocol, cast

import structlog

from apps.harness.access.base import ExecResult
from apps.runners.enums import ProcessKind, ProcessStatus
from apps.runners.services.composition import get_runner_service
from common.exceptions import ServiceError
from common.listening_ports import LISTENING_COMMAND, parse_listening

from .local_logins import (
    MAX_FILE_BYTES,
    TEST_LOGINS_FILE,
    TestLoginFile,
    local_port,
    parse_test_logins,
)

log = structlog.get_logger(__name__)

#: Runner-side deadline of one lookup command.
LOOKUP_TIMEOUT = 15.0
#: Most repositories one listing reads.
MAX_ROOTS = 20

#: Where repositories live; their roots are searched no higher.
WORKSPACE_ROOT = "/workspace"

# Arguments: the workspace root, then start directories. Prints one line per
# start directory: "<base64 root> file <base64 content>" or "<base64 root>
# none -". The root is the nearest ancestor with .git up to the workspace
# root, else the start directory.
_READ_SCRIPT = f"""
top=$1
shift
oc_root() {{
  d=$1
  while :; do
    if [ -e "$d/.git" ]; then printf '%s' "$d"; return; fi
    case $d in "$top"/*) d=${{d%/*}} ;; *) break ;; esac
  done
  printf '%s' "$1"
}}
for start in "$@"; do
  root=$(oc_root "$start")
  file=$root/{TEST_LOGINS_FILE}
  printf '%s ' "$(printf '%s' "$root" | base64 | tr -d '\\n')"
  if [ -f "$file" ] && [ ! -h "$file" ]; then
    printf 'file '
    head -c {MAX_FILE_BYTES + 1} "$file" | base64 | tr -d '\\n'
  else
    printf 'none -'
  fi
  printf '\\n'
done
"""

#: Failures of the repository discovery, which only widens a lookup.
_DISCOVERY_FAILURES = (ServiceError, RuntimeError, TimeoutError, OSError, ValueError)


class LookupShell(Protocol):
    """Runs one command in the workspace (a ``WorkspaceAccessor``)."""

    def exec_wait(
        self,
        command: list[str],
        *,
        timeout: float | None = None,
    ) -> Awaitable[ExecResult]:
        """Run *command*; the timeout is the runner-side deadline."""
        ...


@dataclass(frozen=True)
class ProcessRow:
    """The fields of a workspace process row the lookup reads."""

    pid: int | None
    #: Working directory the process was started in.
    workdir: str
    #: ``persistent`` (for the user) or ``temp``.
    kind: str
    status: str


_ROW_FIELDS = attrgetter("pid", "workdir", "kind", "status")


def process_row(record: object) -> ProcessRow:
    """Copy the fields the lookup reads from a runner process record.

    Runner models stay inside the runners app; the record is read by name.
    """
    pid, workdir, kind, status = _ROW_FIELDS(record)
    return ProcessRow(
        pid=pid if isinstance(pid, int) else None,
        workdir=str(workdir or ""),
        kind=str(kind or ""),
        status=str(status or ""),
    )


class WorkspaceSources(Protocol):
    """Where a workspace's repositories are: its processes and Git repos."""

    async def processes(self, workspace_id: uuid.UUID) -> Sequence[ProcessRow]:
        """Return every process row of the workspace."""
        ...

    async def repositories(self, workspace_id: uuid.UUID) -> list[str]:
        """Return the roots of the Git repositories under ``/workspace``."""
        ...


class _ProcessRows(Protocol):
    async def list_processes(
        self,
        workspace_id: uuid.UUID,
        /,
        *,
        kinds: tuple[str, ...] | None = None,
        live: bool = True,
    ) -> Sequence[object]: ...


class _GitCalls(Protocol):
    async def run_git_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        *,
        args: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]: ...


class SourceRunners(Protocol):
    """The runner services the lookup reads (``RunnerService``)."""

    @property
    def process_manager(self) -> _ProcessRows:
        """Workspace processes."""
        ...

    @property
    def git_operations(self) -> _GitCalls:
        """Workspace Git reads."""
        ...


class RunnerSources:
    """:class:`WorkspaceSources` of the runners app."""

    def __init__(
        self, runners: Callable[[], SourceRunners] = get_runner_service
    ) -> None:
        """Use the process-wide runner service unless one is given."""
        self._runners = runners

    async def processes(self, workspace_id: uuid.UUID) -> Sequence[ProcessRow]:
        """Return the workspace's process rows (database state, no runner call)."""
        records = await self._runners().process_manager.list_processes(
            workspace_id, kinds=None, live=False
        )
        return [process_row(record) for record in records]

    async def repositories(self, workspace_id: uuid.UUID) -> list[str]:
        """Return the discovered repository roots; none when discovery fails."""
        git = self._runners().git_operations
        try:
            result = await git.run_git_operation(workspace_id, "list_repos", args={})
        except _DISCOVERY_FAILURES as exc:
            log.info("test_logins_repos_failed", error_type=type(exc).__name__)
            return []
        repos = result.get("repos")
        if not isinstance(repos, list):
            return []
        roots: list[str] = []
        for repo in cast("list[object]", repos):
            fields = cast("dict[str, object]", repo) if isinstance(repo, dict) else {}
            path = fields.get("path")
            if isinstance(path, str) and path:
                roots.append(path)
        return roots


def _decode(field: str) -> bytes:
    try:
        return base64.b64decode(field, validate=True)
    except (binascii.Error, ValueError):
        return b""


def parse_lookup(stdout: str) -> list[TestLoginFile]:
    """Parse the lookup command's output into files, one per distinct root."""
    files: dict[str, TestLoginFile] = {}
    for line in stdout.splitlines():
        fields = line.split(" ")
        root = _decode(fields[0]).decode("utf-8", "replace")
        if len(fields) < 2 or not root or root in files:
            continue
        if fields[1] == "file":
            content = _decode(fields[2]) if len(fields) > 2 else b""
            files[root] = parse_test_logins(root, content)
        else:
            files[root] = TestLoginFile(root=root)
    return list(files.values())


async def read_files(
    shell: LookupShell, workdirs: Iterable[str], *, top: str = WORKSPACE_ROOT
) -> list[TestLoginFile]:
    """Return the test-login file of each working directory's repository.

    Repository roots are searched up to *top* (the workspace root).

    Raises:
        RuntimeError: The lookup command failed.
    """
    starts = list(dict.fromkeys(workdir for workdir in workdirs if workdir))
    if not starts:
        return []
    result = await shell.exec_wait(
        ["sh", "-c", _READ_SCRIPT, "sh", top, *starts[:MAX_ROOTS]],
        timeout=LOOKUP_TIMEOUT,
    )
    if result.exit_code != 0:
        raise RuntimeError("The test-login lookup failed in the workspace")
    return parse_lookup(result.stdout)


class OriginLogins(Protocol):
    """Finds the test-login files whose logins may fill a local origin."""

    async def for_origin(
        self, shell: LookupShell, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLoginFile]:
        """Return the files for *origin*, reduced to its logins."""
        ...


class WorkdirLogins(Protocol):
    """Finds the test-login file of a working directory's repository."""

    async def for_workdir(self, shell: LookupShell, workdir: str) -> TestLoginFile:
        """Return the file of *workdir*'s repository."""
        ...


class WorkspaceLogins(OriginLogins, Protocol):
    """Finds the test-login files of a local origin or of the whole workspace."""

    async def everywhere(
        self, shell: LookupShell, workspace_id: uuid.UUID
    ) -> list[TestLoginFile]:
        """Return the files of every repository of the workspace."""
        ...


class TestLoginFinder:
    """The test-login files of a workspace: of a directory, a port or all."""

    __test__ = False  # Not a pytest test class.

    def __init__(self, sources: WorkspaceSources | None = None) -> None:
        """Read processes and repositories from *sources* (the runners app)."""
        self.sources: WorkspaceSources = sources or RunnerSources()

    async def for_workdir(self, shell: LookupShell, workdir: str) -> TestLoginFile:
        """Return the file of *workdir*'s repository.

        Raises:
            RuntimeError: The lookup command failed.
        """
        files = await read_files(shell, [workdir])
        if not files:
            raise RuntimeError("The test-login lookup returned nothing")
        return files[0]

    async def everywhere(
        self, shell: LookupShell, workspace_id: uuid.UUID
    ) -> list[TestLoginFile]:
        """Return the files of every repository with an app or under Git.

        Raises:
            RuntimeError: The lookup command failed.
        """
        processes = await self.sources.processes(workspace_id)
        workdirs = [
            process.workdir
            for process in processes
            if process.kind == ProcessKind.PERSISTENT.value and process.workdir
        ]
        workdirs += await self.sources.repositories(workspace_id)
        return await read_files(shell, workdirs)

    async def for_origin(
        self, shell: LookupShell, workspace_id: uuid.UUID, origin: str
    ) -> list[TestLoginFile]:
        """Return the files whose logins may fill the local *origin*.

        The repository of the process listening on the origin's port; when
        no process OpenCuria started listens there, every repository of the
        workspace. Origins of other hosts have none. Each file keeps only
        the logins of *origin*, and all of its errors.

        Raises:
            RuntimeError: A lookup command failed.
        """
        port = local_port(origin)
        if port is None:
            return []
        owner = await self.port_owner(shell, workspace_id, port)
        if owner is not None:
            files = await read_files(shell, [owner.workdir])
        else:
            files = await self.everywhere(shell, workspace_id)
        return [
            TestLoginFile(
                root=file.root,
                logins=file.matching(origin),
                errors=file.errors,
                present=file.present,
            )
            for file in files
        ]

    async def port_owner(
        self, shell: LookupShell, workspace_id: uuid.UUID, port: int
    ) -> ProcessRow | None:
        """Return the running process (or its descendant) listening on *port*."""
        running = {
            process.pid: process
            for process in await self.sources.processes(workspace_id)
            if process.status == ProcessStatus.RUNNING.value
            and process.pid is not None
            and process.workdir
        }
        if not running:
            return None
        result = await shell.exec_wait(list(LISTENING_COMMAND), timeout=LOOKUP_TIMEOUT)
        pid = parse_listening(result.stdout, None, tuple(running)).apps.get(port)
        return None if pid is None else running.get(pid)
