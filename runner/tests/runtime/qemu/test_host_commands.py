"""Host programs: resolved on PATH, run from an argv list, bounded and checked."""

from __future__ import annotations

import ast
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.qemu import host_commands
from src.runtime.qemu.host_commands import (
    host_program,
    run_host_program,
    run_tool,
    run_tool_status,
)

PYTHON = sys.executable


def _program(folder: Path, name: str) -> Path:
    path = folder / name
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_host_programs_resolve_to_an_absolute_path_on_the_search_path(tmp_path):
    program = _program(tmp_path, "qemu-img")

    assert host_program("qemu-img", search_path=str(tmp_path)) == str(program)
    assert os.path.isabs(host_program("sh"))


def test_a_missing_or_non_executable_program_fails_like_starting_it(tmp_path):
    (tmp_path / "nft").write_text("not executable\n")

    for name in ("nft", "missing-tool"):
        with pytest.raises(FileNotFoundError, match=f"Host program not found: {name}"):
            host_program(name, search_path=str(tmp_path))


def test_a_host_program_runs_with_stdin_and_returns_its_text_output():
    done = run_host_program(
        [PYTHON, "-c", "import sys; print(sys.stdin.read().upper())"],
        timeout=30,
        stdin="key material",
    )

    assert (done.returncode, done.stdout) == (0, "KEY MATERIAL\n")


def test_invalid_utf8_output_is_replaced_not_raised():
    done = run_host_program(
        [PYTHON, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff')"], timeout=30
    )

    assert done.stdout == "ok \N{REPLACEMENT CHARACTER}"


def test_a_failing_host_program_raises_with_its_output():
    with pytest.raises(subprocess.CalledProcessError) as failed:
        run_host_program(
            [PYTHON, "-c", "import sys; sys.stderr.write('bad disk'); sys.exit(3)"],
            timeout=30,
        )

    assert (failed.value.returncode, failed.value.stderr) == (3, "bad disk")


def test_a_hanging_host_program_is_bounded_by_its_timeout():
    with pytest.raises(subprocess.TimeoutExpired):
        run_host_program([PYTHON, "-c", "import time; time.sleep(30)"], timeout=0.5)


def test_arguments_are_never_interpreted_by_a_shell(tmp_path):
    marker = tmp_path / "marker"

    done = run_host_program(
        [PYTHON, "-c", "import sys; print(sys.argv[1])", f"x; touch {marker}"],
        timeout=30,
    )

    assert done.stdout == f"x; touch {marker}\n"
    assert not marker.exists()


async def test_tools_return_their_stdout_as_bytes():
    output = await run_tool(
        [PYTHON, "-c", "import sys; sys.stdout.buffer.write(b'\\x00\\x01')"],
        failure="dump failed",
    )

    assert output == b"\x00\x01"


async def test_a_failing_tool_raises_its_failure_with_stderr():
    with pytest.raises(RuntimeError) as failed:
        await run_tool(
            [PYTHON, "-c", "import sys; sys.stderr.write('no space'); sys.exit(1)"],
            failure="qemu-img convert failed",
        )

    assert str(failed.value) == "qemu-img convert failed: no space"


@pytest.mark.parametrize("entries", [["{bin}", ""], ["", "{bin}"], ["{bin}", "."]])
def test_empty_and_relative_path_entries_never_find_the_working_directory(
    tmp_path, monkeypatch, entries
):
    work = tmp_path / "work"
    work.mkdir()
    _program(work, "qemu-img")
    monkeypatch.chdir(work)
    search = os.pathsep.join(entry.format(bin=tmp_path / "bin") for entry in entries)

    with pytest.raises(FileNotFoundError):
        host_program("qemu-img", search_path=search)
    monkeypatch.setenv("PATH", search)
    with pytest.raises(FileNotFoundError):
        host_program("qemu-img")
    installed = _program(_folder(tmp_path / "bin"), "qemu-img")
    assert host_program("qemu-img", search_path=search) == str(installed)


def test_a_relative_program_name_is_never_returned(tmp_path, monkeypatch):
    _program(tmp_path, "qemu-img")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(FileNotFoundError):
        host_program("./qemu-img", search_path=str(tmp_path))


def _folder(path: Path) -> Path:
    path.mkdir()
    return path


#: Calls that start a process; only host_commands may make them in runtime/qemu.
_PROCESS_STARTS = {
    ("asyncio", "create_subprocess_exec"),
    ("asyncio", "create_subprocess_shell"),
    *(
        ("subprocess", name)
        for name in ("run", "Popen", "call", "check_call", "check_output")
    ),
    *(("os", name) for name in ("system", "popen", "execv", "execvp", "spawnv")),
}


def _process_starts(source: Path) -> list[str]:
    tree = ast.parse(source.read_text(), filename=str(source))
    return [
        f"{source.name}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and (node.func.value.id, node.func.attr) in _PROCESS_STARTS
    ]


def test_host_commands_is_the_only_qemu_module_that_starts_a_process():
    package = Path(host_commands.__file__).parent
    owner = Path(host_commands.__file__)

    starts = {
        source.name: _process_starts(source)
        for source in sorted(package.glob("*.py"))
        if _process_starts(source)
    }

    assert list(starts) == [owner.name]


async def test_an_async_tool_reports_its_status_and_output():
    status, output = await run_tool_status(
        [PYTHON, "-c", "import sys; print('info'); sys.exit(3)"]
    )

    assert (status, output) == (3, b"info\n")


def _reporting_program(folder: Path, name: str, report: Path) -> Path:
    path = folder / name
    path.write_text(f'#!/bin/sh\necho "$0" > {report}\necho ran\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.parametrize("entries", [["{bin}", ""], ["", "{bin}"], ["{bin}", "."]])
async def test_async_tools_never_run_a_program_from_the_working_directory(
    tmp_path, monkeypatch, entries
):
    report = tmp_path / "started"
    work = _folder(tmp_path / "work")
    _reporting_program(work, "qemu-img", report)
    monkeypatch.chdir(work)
    monkeypatch.setenv(
        "PATH", os.pathsep.join(e.format(bin=tmp_path / "bin") for e in entries)
    )

    with pytest.raises(FileNotFoundError):
        await run_tool(["qemu-img", "info"], failure="inspect failed")
    with pytest.raises(FileNotFoundError):
        await run_tool_status(["qemu-img", "info"])
    assert not report.exists()

    installed = _reporting_program(_folder(tmp_path / "bin"), "qemu-img", report)
    assert await run_tool(["qemu-img", "info"], failure="inspect failed") == b"ran\n"
    assert report.read_text() == f"{installed}\n"
    assert await run_tool_status(["qemu-img", "info"]) == (0, b"ran\n")
