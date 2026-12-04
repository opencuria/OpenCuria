"""Guest shell commands keep workdir, env and argv values as data."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.runtime.guest_paths import guest_temp_path
from src.runtime.qemu.runtime import QemuRuntime
from src.runtime.stream_wrapper import is_env_key, stream_wrapper_argv, validated_env
from src.services.sessions.background.manager import BackgroundProcessManager


def _shell(command: list[str], workdir: str | None, env: dict | None) -> str:
    return object.__new__(QemuRuntime)._build_shell_command(command, workdir, env)


def _run(script: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", "-c", script],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


def test_quoted_workdir_env_and_argv_reach_the_command_verbatim(tmp_path: Path):
    workdir = tmp_path / "it's $(here)"
    workdir.mkdir()
    script = _shell(
        ["sh", "-c", 'printf "%s|%s|%s" "$PWD" "$VALUE" "$0"', "a'b $(c)"],
        str(workdir),
        {"VALUE": "x'; touch pwned; '$(id)"},
    )

    result = _run(script, tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{workdir}|x'; touch pwned; '$(id)|a'b $(c)"
    assert not (tmp_path / "pwned").exists()


def test_workdir_injection_from_the_review_stays_a_missing_directory(
    tmp_path: Path,
):
    workdir = f"{tmp_path}' ; touch {tmp_path}/pwned ; echo '"
    script = _shell(["sh", "-lc", "true"], workdir, None)

    result = _run(script, tmp_path)

    assert result.returncode != 0
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize(
    "key", ["A=1;touch /tmp/x;B", "PATH\n", "1ABC", "", "A-B", "A B", "$(id)"]
)
def test_invalid_env_keys_are_rejected_before_anything_runs(key: str):
    with pytest.raises(ValueError, match="Invalid env key"):
        _shell(
            ["sh", "-lc", "git status"],
            "/workspace' ; id > /tmp/pwned ; echo '",
            {key: "v"},
        )
    with pytest.raises(ValueError, match="Invalid env key"):
        stream_wrapper_argv(guest_temp_path("pid"), "/workspace", {key: "v"}, ["true"])
    with pytest.raises(ValueError, match="Invalid env key"):
        BackgroundProcessManager._build_background_start_shell(
            "true", guest_temp_path("a.log"), guest_temp_path("a.exit"), {key: "v"}
        )
    assert not is_env_key(key)


def test_identifier_keys_are_accepted_and_values_stringified():
    assert validated_env({"_A1": 1, "b": "two"}) == {"_A1": "1", "b": "two"}
    assert validated_env(None) == {}
