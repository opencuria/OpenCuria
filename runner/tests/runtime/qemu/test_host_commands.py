"""Host programs: resolved on PATH, run from an argv list, bounded and checked."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.qemu.host_commands import host_program, run_host_program, run_tool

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
