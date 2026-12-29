"""Finding test-login files: by working directory, by port and everywhere.

The lookup command runs for real in a local ``sh`` against a temporary tree;
the port lookup gets the ``ss``/``ps`` output a workspace prints.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from apps.harness.access.base import ExecResult
from apps.harness.browser import local_login_files as files_module
from apps.harness.browser.local_login_files import (
    ProcessRow,
    RunnerSources,
    TestLoginFinder,
    parse_lookup,
    read_files,
)
from common.exceptions import ConflictError
from common.listening_ports import LISTENING_COMMAND

WORKSPACE_ID = uuid.uuid4()
ADMIN = {
    "name": "Admin",
    "origin": "http://localhost:5173",
    "username": "admin@example.com",
    "password": "admin",
}
API = {**ADMIN, "name": "Api", "origin": "http://localhost:8000"}
LISTENING = (
    'LISTEN 0 511 *:5173 *:* users:(("node",pid=1201,fd=19))\n'
    'LISTEN 0 511 *:8000 *:* users:(("python",pid=1300,fd=4))\n'
    "--opencuria-sessions--\n"
    " 1200  1 1200\n 1201 1200 1200\n 1300 1 1300\n"
)


@dataclass
class LocalShell:
    """Runs the lookup in a local ``sh``; answers the port probe from a script."""

    top: Path
    listening: str = LISTENING
    commands: list[list[str]] = field(default_factory=list[list[str]])
    exit_code: int | None = None

    def exec_wait(
        self, command: list[str], *, timeout: float | None = None
    ) -> Awaitable[ExecResult]:
        assert timeout == files_module.LOOKUP_TIMEOUT
        return self._run(command)

    async def _run(self, command: list[str]) -> ExecResult:
        self.commands.append(command)
        if command == LISTENING_COMMAND:
            return ExecResult(0, self.listening)
        # Search the temporary tree as the workspace root.
        argv = [*command[:4], str(self.top), *command[5:]]
        process = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE
        )
        stdout, _ = await process.communicate()
        code = process.returncode if self.exit_code is None else self.exit_code
        return ExecResult(code or 0, stdout.decode())


def _row(
    workdir: str,
    pid: int | None = None,
    *,
    kind: str = "persistent",
    status: str = "running",
) -> ProcessRow:
    return ProcessRow(pid=pid, workdir=workdir, kind=kind, status=status)


@dataclass
class Sources:
    rows: list[ProcessRow] = field(default_factory=list[ProcessRow])
    repos: list[str] = field(default_factory=list[str])

    async def processes(self, workspace_id: uuid.UUID) -> Sequence[ProcessRow]:
        assert workspace_id == WORKSPACE_ID
        return self.rows

    async def repositories(self, workspace_id: uuid.UUID) -> list[str]:
        assert workspace_id == WORKSPACE_ID
        return self.repos


def _repo(top: Path, name: str, *logins: object, raw: str | None = None) -> Path:
    root = top / name
    (root / ".git").mkdir(parents=True)
    if logins or raw is not None:
        (root / ".opencuria").mkdir()
        content = (
            raw
            if raw is not None
            else json.dumps({"version": 1, "logins": list(logins)})
        )
        (root / ".opencuria" / "test-logins.json").write_text(content)
    return root


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    _repo(tmp_path, "app", ADMIN)
    (tmp_path / "app" / "web" / "src").mkdir(parents=True)
    _repo(tmp_path, "api", API)
    _repo(tmp_path, "broken", raw="{")
    _repo(tmp_path, "empty")
    (tmp_path / "loose").mkdir()
    return tmp_path


async def test_finds_the_repository_root_of_each_working_directory(tree: Path) -> None:
    shell = LocalShell(tree)

    found = await read_files(
        shell,
        [
            str(tree / "app" / "web" / "src"),
            str(tree / "app"),
            str(tree / "broken"),
            str(tree / "empty"),
            str(tree / "loose"),
            "",
        ],
        top=str(tree),
    )

    assert [(file.root, file.present) for file in found] == [
        (str(tree / "app"), True),
        (str(tree / "broken"), True),
        (str(tree / "empty"), False),
        (str(tree / "loose"), False),
    ]
    assert [login.name for login in found[0].logins] == ["Admin"]
    assert found[1].errors[0].startswith("Not valid JSON")
    assert await read_files(shell, ["", ""]) == []


async def test_never_reads_a_linked_file_or_searches_above_the_workspace(
    tree: Path, tmp_path: Path
) -> None:
    linked = _repo(tree, "linked")
    (linked / ".opencuria").mkdir()
    (linked / ".opencuria" / "test-logins.json").symlink_to(
        tree / "app" / ".opencuria" / "test-logins.json"
    )
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / ".git").mkdir()

    found = await read_files(
        LocalShell(tree / "app"),
        [str(linked), str(outside / "sub")],
        top=str(tree / "app"),
    )

    assert [(file.root, file.present) for file in found] == [
        (str(linked), False),
        (str(outside / "sub"), False),
    ]


async def test_a_failing_lookup_is_an_error(tree: Path) -> None:
    with pytest.raises(RuntimeError, match="lookup failed"):
        await read_files(LocalShell(tree, exit_code=2), [str(tree / "app")])


def test_parses_what_the_lookup_printed() -> None:
    assert parse_lookup(
        "\n???\nL3dvcmtzcGFjZQ== none -\nL3dvcmtzcGFjZQ== none -\n"
    ) == [files_module.TestLoginFile(root="/workspace")]
    # A file whose content does not decode is an empty (invalid) file.
    (broken,) = parse_lookup("L3dvcmtzcGFjZQ== file !!!")
    assert broken.present
    assert broken.errors[0].startswith("Not valid JSON")


async def test_the_file_of_a_working_directory(tree: Path) -> None:
    finder = TestLoginFinder(Sources())
    shell = LocalShell(tree)

    found = await finder.for_workdir(shell, str(tree / "app"))

    assert found.root == str(tree / "app")
    assert found.valid
    with pytest.raises(RuntimeError, match="returned nothing"):
        await finder.for_workdir(LocalShell(tree, exit_code=0), "")


async def test_every_repository_with_an_app_or_under_git(tree: Path) -> None:
    sources = Sources(
        rows=[
            _row(str(tree / "app" / "web"), 1201),
            _row(str(tree / "loose"), kind="temp"),
            _row(""),
        ],
        repos=[str(tree / "api"), str(tree / "app")],
    )

    found = await TestLoginFinder(sources).everywhere(LocalShell(tree), WORKSPACE_ID)

    assert [file.root for file in found] == [str(tree / "app"), str(tree / "api")]


async def test_an_origin_takes_the_logins_of_the_process_on_its_port(
    tree: Path,
) -> None:
    sources = Sources(
        rows=[
            _row(str(tree / "app"), 1200),
            _row(str(tree / "api"), 1300),
            _row(str(tree / "loose"), 99, status="exited"),
        ],
        repos=[str(tree / "api")],
    )
    finder = TestLoginFinder(sources)
    shell = LocalShell(tree)

    (app,) = await finder.for_origin(shell, WORKSPACE_ID, "http://127.0.0.1:5173")
    (api,) = await finder.for_origin(shell, WORKSPACE_ID, "http://localhost:8000")

    assert app.root == str(tree / "app")
    assert [login.name for login in app.logins] == ["Admin"]
    assert [login.name for login in api.logins] == ["Api"]
    assert await finder.for_origin(shell, WORKSPACE_ID, "https://github.com") == []


async def test_a_port_no_app_owns_takes_the_logins_of_every_repository(
    tree: Path,
) -> None:
    sources = Sources(rows=[_row(str(tree / "app"))], repos=[str(tree / "api")])
    shell = LocalShell(tree)

    found = await TestLoginFinder(sources).for_origin(
        shell, WORKSPACE_ID, "http://localhost:8000"
    )

    assert [(file.root, len(file.logins)) for file in found] == [
        (str(tree / "app"), 0),
        (str(tree / "api"), 1),
    ]
    # Without a running process, the workspace's sockets are never listed.
    assert LISTENING_COMMAND not in shell.commands
    owner = await TestLoginFinder(
        Sources(rows=[_row(str(tree / "api"), 4242)])
    ).port_owner(LocalShell(tree), WORKSPACE_ID, 8000)
    assert owner is None


@dataclass
class _Manager:
    rows: list[object]
    calls: list[Mapping[str, object]] = field(
        default_factory=list[Mapping[str, object]]
    )

    async def list_processes(
        self,
        workspace_id: uuid.UUID,
        /,
        *,
        kinds: tuple[str, ...] | None = None,
        live: bool = True,
    ) -> Sequence[object]:
        self.calls.append({"kinds": kinds, "live": live})
        return self.rows


@dataclass
class _Git:
    answer: Mapping[str, object] | Exception

    async def run_git_operation(
        self,
        workspace_id: uuid.UUID,
        operation: str,
        *,
        args: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        assert (operation, args) == ("list_repos", {})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@dataclass
class _Runners:
    process_manager: _Manager
    git_operations: _Git


@pytest.mark.parametrize(
    ("answer", "roots"),
    [
        (
            {"repos": [{"path": "/workspace/a"}, {"path": ""}, "x", {"path": 3}]},
            ["/workspace/a"],
        ),
        ({"repos": "none"}, []),
        (ConflictError("Runner offline"), []),
    ],
)
async def test_runner_sources_read_processes_and_repositories(
    answer: Mapping[str, object] | Exception, roots: list[str]
) -> None:
    @dataclass
    class Row:
        pid: object = 7
        workdir: str | None = "/workspace/a"
        kind: str = "persistent"
        status: str = "running"

    manager = _Manager([Row(), Row(pid=None, workdir=None)])
    sources = RunnerSources(lambda: _Runners(manager, _Git(answer)))

    assert await sources.processes(WORKSPACE_ID) == [
        _row("/workspace/a", 7),
        _row(""),
    ]
    assert manager.calls == [{"kinds": None, "live": False}]
    assert await sources.repositories(WORKSPACE_ID) == roots
