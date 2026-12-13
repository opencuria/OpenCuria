"""Editor guest programs: argv chunking and the shared text and path rules."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.services.editor_protocol import (
    EDITOR_FILE_SCRIPT,
    EDITOR_GIT_SCRIPT,
    editor_command,
)
from tests.support.git import commit_file, make_repo
from tests.support.local_runtime import run_guest_command_sync

CHUNK = 32768


def _answer(argv: list[str], cwd: Path | None = None) -> dict[str, object]:
    run = run_guest_command_sync(argv, cwd=cwd)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_small_payloads_are_one_ascii_json_argument():
    command = editor_command("print(1)", {"path": "/workspace/é.txt", "n": 1})

    assert command[:3] == ["python3", "-c", "print(1)"]
    assert command[3:] == ['{"path": "/workspace/\\u00e9.txt", "n": 1}']


def test_large_payloads_are_split_below_the_os_argument_limit():
    args = {"patch": "@@ -1 +1 @@\n" + "-é\n+ü\n" * 9000}

    chunks = editor_command("script", args)[3:]

    assert len(chunks) > 1
    assert all(len(chunk) <= CHUNK and chunk.isascii() for chunk in chunks)
    assert json.loads("".join(chunks)) == args


def test_the_file_program_reassembles_a_chunked_payload():
    """A path whose JSON outgrows one argument still reaches the path rules."""
    command = editor_command(
        EDITOR_FILE_SCRIPT, {"operation": "read", "path": "/outside/" + "é" * 6000}
    )
    assert len(command) > 4

    assert _answer(command) == {
        "ok": False,
        "code": "unsafe_path",
        "message": "File must be inside the workspace",
    }


@pytest.mark.usefixtures("git_env")
def test_the_git_program_reassembles_a_chunked_payload(tmp_path):
    repo = Path(make_repo(tmp_path / "repo"))
    commit_file(repo, "notes.txt", "draft\n", "notes")
    command = editor_command(
        EDITOR_GIT_SCRIPT,
        {
            "operation": "file_content",
            "revision": "worktree",
            "path": "notes.txt",
            "padding": "x" * (2 * CHUNK),
        },
    )
    assert len(command) > 4

    answer = _answer(command, cwd=repo)

    assert answer == {
        "ok": True,
        "content": "draft\n",
        "revision": hashlib.sha256(b"draft\n").hexdigest(),
        "exists": True,
        "size": 6,
    }


@pytest.mark.usefixtures("git_env")
@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("missing.txt", None),
        (".git/config", "unsafe_path"),
        ("../escape.txt", "unsafe_path"),
        ("binary.bin", "binary_file"),
        ("nul.txt", "binary_file"),
        ("link.txt", "unsupported_file"),
    ],
)
def test_git_program_reads_text_only_inside_the_repository(tmp_path, path, code):
    repo = Path(make_repo(tmp_path / "repo"))
    (repo / "binary.bin").write_bytes(b"\xff\xfe")
    (repo / "nul.txt").write_bytes(b"a\0b")
    (repo / "link.txt").symlink_to("binary.bin")
    command = editor_command(
        EDITOR_GIT_SCRIPT,
        {"operation": "file_content", "revision": "worktree", "path": path},
    )

    answer = _answer(command, cwd=repo)

    if code is None:
        assert answer == {
            "ok": True,
            "content": "",
            "revision": "missing",
            "exists": False,
            "size": 0,
        }
    else:
        assert (answer["ok"], answer["code"]) == (False, code)
