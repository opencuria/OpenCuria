"""Bash classification of read-only explore commands."""

from __future__ import annotations

import pytest

from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe


@pytest.mark.parametrize(
    "command",
    [
        "git branch -D feature",
        "git branch -d feature",
        "git branch --delete feature",
        "git branch -m old new",
        "git branch -M old new",
        "git branch --move old new",
        "git branch -c old copy",
        "git branch -C old copy",
        "git branch -f feature",
        "git branch feature",
        "git branch --sort=-committerdate feature",
        "git checkout -b feature",
        "git config user.name example",
        "git config alias.cleanup '!rm -rf .'",
        "git diff --ext-diff",
        "git diff --textconv",
        "git grep --open-files-in-pager=sh pattern",
        "git status --open-files-in-pager sh",
        "git status --config-env=alias.x=GIT_CONFIG_COUNT",
        "git status --config-env alias.x=GIT_CONFIG_COUNT",
        "git status -c alias.x=sh",
    ],
)
def test_explore_rejects_git_writes_and_execution_options(command: str) -> None:
    assert not shell_command_is_explore_safe(command), command


@pytest.mark.parametrize(
    "command",
    [
        "git branch",
        "git branch --list",
        "git branch -a",
        "git branch --merged",
        "git branch --contains HEAD",
        "git branch --contains HEAD --list",
        "git status --short",
        "git config --list",
        "git config --get user.name",
        "git config --get alias.cleanup rm",
        "git diff",
        "/usr/bin/git status --short",
    ],
)
def test_git_read_only_inspection_commands_remain_available(command: str) -> None:
    assert shell_command_is_explore_safe(command), command


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git diff",
        "git remote -v",
        "sed -n '1,4p' file.txt",
        "git log --oneline -5",
        "npm --version",
        "ruff --version",
    ],
)
def test_strict_explore_read_only_command_allowlist(command: str) -> None:
    assert shell_command_is_explore_safe(command), command


@pytest.mark.parametrize(
    "command",
    [
        "",
        "   ",
        "git status 'unterminated",
        "git status && git diff",
        "git remote add origin URL",
        "sed -n 'w output.txt' file.txt",
        "git status; touch file",
        "git status $(touch file)",
        "pytest -q > report.txt",
        "pytest -q || touch src/config.py",
        "pytest -q > report.txt && pytest -q",
        "pytest -q >> src/config.py",
        "pytest -q 2>& src/config.py",
        "pytest -q &> src/config.py",
        "pytest -q <<< payload",
        "pytest -q; touch src/config.py",
        "rg --pre rm pattern .",
        "rg --pre=rm pattern .",
        "rg --pre rm=arg pattern .",
        "rg --pre=rm=arg pattern .",
        "python -c 'print(1)'",
        "some-unknown-tool --help",
        "./git status",
        "./pytest -q",
        "./rg pattern .",
        "/workspace/bin/git status",
        "/home/agent/pytest -q",
        "ruff check --fix .",
        "ruff check --config=/workspace/ruff.toml --no-cache .",
        "ruff check --output-format=json --no-cache .",
        "ruff check --no-cache --fix .",
        "ruff check --no-cache .",
        "npm test",
        "npm run test:unit",
        "git branch -lv",
        "git status --open-files-in-pager=sh",
        "git diff --ext-diff",
        "git diff --textconv",
        "git config --config-env=alias.x=GIT_CONFIG_COUNT",
        "git config --list --add user.name x",
        "go env -w GOPROXY=example",
        "go test -exec ./test-wrapper",
        "go test -exec=/workspace/bin/wrapper",
        "go test -exec /workspace/bin/wrapper",
        "go test -coverprofile=coverage.out -exec=/workspace/bin/wrapper",
        "gunicorn app:app -c /workspace/config.py",
        "gunicorn app:app --config /workspace/config.py",
        "uvicorn app:app --config=/workspace/config.yml",
        "uvicorn app:app --log-config /workspace/logging.ini",
        "find . -fprint results.txt",
        "find . -fprint0 results.txt",
        "find . -fprintf results.txt %p",
        "find . -fls results.txt",
        "find . -fprint0=results.txt",
        "find . -fprintfx results.txt %p",
        "find . -flsx results.txt",
        "sed -n '1w out.txt' file.txt",
        "sed -n '1,4p' file.txt -i.bak",
        "sed -n '1,4p' file.txt --in-place=backup",
        "sed -n 's/a/b/w out.txt' file.txt",
    ],
)
def test_strict_explore_rejects_unknown_or_mutating_commands(command: str) -> None:
    assert not shell_command_is_explore_safe(command), command


@pytest.mark.parametrize(
    "command",
    [
        "rg --pre=/tmp/run pattern .",
        "rg --hostname-bin=/tmp/run --hyperlink-format=default pattern .",
        "rg --hostname-bin /tmp/run pattern .",
        "git diff --output=/tmp/written",
        "git log --output=/tmp/written -p",
        "git grep -O/tmp/run pattern",
        "git grep -Orun pattern",
        "git grep -iOrun pattern",
        "git grep -O pattern",
        "git grep --open=/tmp/run pattern",
        "git grep --open-files-in-pager=/tmp/run pattern",
        "git show --ext-diff=/x",
        "git config core.fsmonitor /tmp/run/--get",
        "git config -- core.fsmonitor --get",
        "git branch --set-upstream-to=origin/-v",
        "npm view/ls package",
        "npm help install --viewer=browser --browser=./run",
        "npm ls --git ./run",
        "pip list --python=./run",
        "pip list --log written.txt",
    ],
)
def test_explore_rejects_paths_that_hide_what_an_option_does(command: str) -> None:
    assert not shell_command_is_explore_safe(command), command


@pytest.mark.parametrize(
    "command",
    [
        "rg --files src/app",
        "rg --pre-glob '*.pdf' pattern .",
        "git diff --text HEAD~1 -- src/app.py",
        "git diff --output-indicator-new=+ HEAD~1",
        "git grep -n --heading pattern -- src/app.py",
        "git config --get --file=/etc/gitconfig user.name",
        "npm ls --depth=0 --json",
        "pip3.12 list --outdated --format=json",
        "pip show -f django",
        "ruff -V",
        "command -V git",
    ],
)
def test_explore_keeps_reads_with_paths_and_options(command: str) -> None:
    assert shell_command_is_explore_safe(command), command
