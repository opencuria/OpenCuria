"""Guest Git command lines: environment, exec wrapper, askpass and batched reads."""

from __future__ import annotations

import inspect
import os
import shlex
from pathlib import Path
from unittest.mock import patch

import pytest

from src.runtime.guest_paths import guest_temp_path
from src.services.git import commands as git_commands
from src.services.git.commands import (
    GIT_ASKPASS_SCRIPT_BODY,
    GIT_SOURCE_ENV_SCRIPT,
    build_git_env,
    git_exec_wrapper_argv,
    head_read_argv,
    parse_git_reads,
    snapshot_read_argv,
)
from src.services.git.protocol import (
    GitError,
)
from tests.support.git import (
    git,
    make_repo,
    unwrap_git_exec_argv,
)
from tests.support.local_runtime import run_guest_command_sync


def test_git_env_is_non_interactive_and_never_offers_the_token_to_ssh() -> None:
    env = build_git_env(askpass_script=guest_temp_path("x.sh"))
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_PAGER"] == "cat"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    assert env["GIT_ASKPASS"] == guest_temp_path("x.sh")
    assert "SSH_ASKPASS" not in env
    assert "SSH_ASKPASS_REQUIRE" not in env
    # Keyword-only: a positional token mapping cannot be passed by mistake.
    parameters = inspect.signature(build_git_env).parameters.values()
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parameters)


def test_exec_wrapper_keeps_argv_literal_and_tolerates_missing_credentials(
    tmp_path: Path,
) -> None:
    argv = git_exec_wrapper_argv(["git", "status"])
    assert argv[3:] == ["opencuria-git-exec", "git", "status"]
    assert unwrap_git_exec_argv(argv) == ["git", "status"]
    assert unwrap_git_exec_argv(["git", "status"]) is None
    # dash aborts an unguarded ``. <missing>``; the guard must keep git running.
    script = argv[2].replace("/root/.opencuria-env.sh", str(tmp_path / "missing.sh"))
    probe = run_guest_command_sync(
        ["sh", "-c", script, argv[3], "printf", "ok:%s", "yes"]
    )
    assert (probe.returncode, probe.stdout) == (0, "ok:yes")
    evil = git_exec_wrapper_argv(["git", "commit", "-m", "x'; rm -rf /; echo '"])
    assert evil[-1] == "x'; rm -rf /; echo '"
    assert "rm -rf" not in evil[2]


@pytest.mark.parametrize(
    ("prompt", "code", "output"),
    [
        ("Username for 'https://github.com':", 0, "x-access-token\n"),
        ("Password for 'https://x-access-token@github.com':", 0, "SECRET-123"),
        ("Enter passphrase for key '/root/.ssh/id_ed25519':", 1, ""),
        ("Are you sure you want to continue connecting (yes/no)?", 1, ""),
    ],
)
def test_askpass_answers_only_github_prompts(
    tmp_path: Path, prompt: str, code: int, output: str
) -> None:
    script = tmp_path / "askpass.sh"
    script.write_text("#!/bin/sh\n" + GIT_ASKPASS_SCRIPT_BODY + "\n")
    script.chmod(0o700)
    result = run_guest_command_sync(
        [str(script), prompt],
        env={"GITHUB_TOKEN": "SECRET-123", "PATH": "/usr/bin:/bin"},
    )
    assert (result.returncode, result.stdout) == (code, output)


MARKER = "a" * 32


def _snapshot_commands(ref_format: str) -> list[list[str]]:
    """Return the separate commands of the snapshot batch (its ref format)."""
    return [
        ["git", "status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"],
        [
            "git",
            "for-each-ref",
            f"--format={ref_format}",
            "refs/heads",
            "refs/remotes",
            "refs/tags",
        ],
        ["git", "remote"],
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
    ]


def _frame(reads: list[tuple[int, str]]) -> str:
    return "".join(f"{output}\0{MARKER}:{code}\0" for code, output in reads)


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Run *argv* with stderr merged into stdout, as the batches do (``2>&1``)."""
    merged = ["sh", "-c", 'exec "$@" 2>&1', "sh", *argv]
    done = run_guest_command_sync(merged, cwd=cwd, env=env, timeout=10)
    return done.returncode, done.stdout


def _local(argv: list[str]) -> list[str]:
    """Drop credential sourcing so the fixed batch runs against the host."""
    argv[2] = argv[2].removeprefix(GIT_SOURCE_ENV_SCRIPT)
    return argv


def test_snapshot_batch_matches_separate_commands(tmp_path: Path) -> None:
    """NULs, separators, Unicode and shell syntax in paths survive framing."""
    make_repo(tmp_path)
    for name in [
        "line\nbreak",
        "tab\tname",
        "quotes'\"",
        "$(touch INJECTED)",
        "é\x1e\x1f",
    ]:
        (tmp_path / name).write_text("untracked\n")
    argv = _local(snapshot_read_argv(MARKER))
    commands = _snapshot_commands(argv[-1])

    code, output = _run(argv, tmp_path)

    assert code == 0
    assert parse_git_reads(output, MARKER, count=4, stop_on_first_error=True) == [
        _run(command, tmp_path) for command in commands
    ]
    assert not (tmp_path / "INJECTED").exists()
    # A failed status stops the batch and keeps its diagnostics.
    (tmp_path / ".git").rename(tmp_path / "moved.git")
    reads = parse_git_reads(
        _run(argv, tmp_path)[1], MARKER, count=4, stop_on_first_error=True
    )
    assert len(reads) == 1
    assert reads[0][0] == 128
    assert "not a git repository" in reads[0][1]


@pytest.mark.parametrize("state", ["branch", "detached", "unborn", "not-repo"])
def test_head_batch_matches_both_commands(tmp_path: Path, state: str) -> None:
    if state in {"branch", "detached"}:
        make_repo(tmp_path)
        checkout = ["--detach"] if state == "detached" else ["-b", "f/é;$(touch_INJ)"]
        git(tmp_path, "checkout", "-q", *checkout)
    elif state == "unborn":
        git(tmp_path, "init", "-q", "-b", "main")

    code, output = _run(_local(head_read_argv(MARKER)), tmp_path)

    assert code == 0
    assert parse_git_reads(output, MARKER, count=2) == [
        _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], tmp_path),
        _run(["git", "rev-parse", "HEAD"], tmp_path),
    ]
    assert not (tmp_path / "INJ").exists()


@pytest.mark.parametrize(
    ("build", "count", "codes"),
    [(snapshot_read_argv, 4, (0, 7, 0, 0)), (head_read_argv, 2, (1, 0))],
)
def test_batches_source_credentials_and_keep_marker_literal(
    tmp_path: Path, build, count: int, codes: tuple[int, ...]
) -> None:
    """Credentials are sourced once; failures stay per read even under set -e."""
    source = tmp_path / "env file"
    source.write_text("set -e\nexport OC_TEST=synthetic\n")
    executable = tmp_path / "git"
    executable.write_text(
        '#!/bin/sh\nprintf "%s" "$OC_TEST"\n'
        'case "$1$2" in for-each-ref*) exit 7;; rev-parse--abbrev-ref) exit 1;; esac\n'
    )
    executable.chmod(0o755)
    marker = "$(touch INJECTED); ' \""
    with patch.object(
        git_commands, "GIT_SOURCE_ENV_SCRIPT", f". {shlex.quote(str(source))}; "
    ):
        argv = build(marker)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.defpath}

    code, output = _run(argv, tmp_path, env)

    assert code == 0
    assert parse_git_reads(output, marker, count=count) == [
        (read_code, "synthetic") for read_code in codes
    ]
    assert "synthetic" not in str(argv)
    assert not (tmp_path / "INJECTED").exists()


@pytest.mark.parametrize(
    ("output", "count"),
    [
        ("", 4),
        ("unframed", 4),
        (_frame([(0, "status")]), 4),
        (_frame([(0, "")] * 4)[:-1], 4),
        (_frame([(0, "")] * 4) + "extra", 4),
        (_frame([(1, "failed"), (0, "unexpected")]), 4),
        (_frame([(0, "")] * 5), 4),
        (_frame([(256, "bad")]), 4),
        (f"bad\0{MARKER}:no\0", 4),
        (f"bad\0{MARKER}:-1\0", 4),
        (f"bad\0{MARKER}:\u0661\0", 4),  # an Arabic-Indic digit one
        (f"bad\0{MARKER}:0\0" + _frame([(0, "")] * 4), 4),
        (_frame([(1, "failure")]), 2),
        (_frame([(0, "main"), (0, "head"), (0, "extra")]), 2),
    ],
)
def test_malformed_batch_output_fails_closed(output: str, count: int) -> None:
    """Truncation, extra frames or an injected boundary are never accepted."""
    with pytest.raises(GitError, match="Invalid Git snapshot"):
        parse_git_reads(output, MARKER, count=count, stop_on_first_error=count == 4)
