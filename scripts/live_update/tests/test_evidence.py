"""Tests for the logs a failed run leaves behind."""

import pytest

from live_update import evidence
from live_update.evidence import Recorder, collect, redact, secrets_of
from live_update.tools import wait_for

ENVIRONMENT = """\
DJANGO_SECRET_KEY=abcdefghijklmnopqrstuvwxyz
export IGNORED
RUNNER_API_TOKEN="0123456789abcdef0123"
DATABASE_URL=postgres://user:passwordpassword@db:5432/x
RUNNER_BACKEND_URL=http://127.0.0.1:8000
SMALL_TOKEN=short
RUNNER_LOG_LEVEL=INFO
"""


def test_only_the_secrets_of_the_settings_are_secrets():
    assert secrets_of(ENVIRONMENT) == {
        "abcdefghijklmnopqrstuvwxyz",
        "0123456789abcdef0123",
        "passwordpassword",
    }


def test_no_file_of_the_logs_keeps_a_secret(tmp_path):
    (tmp_path / "deep").mkdir()
    log = tmp_path / "deep" / "log"
    log.write_bytes(b"\xff token=0123456789abcdef0123 end")

    redact(tmp_path, ["0123456789abcdef0123", ""])

    assert log.read_bytes() == b"\xff token=(a secret) end"


def test_the_logs_of_the_installation_are_collected_without_its_secrets(
    tmp_path, monkeypatch
):
    installation, logs = tmp_path / "opencuria", tmp_path / "logs"
    (installation / "update" / "log").mkdir(parents=True)
    (installation / "runner").mkdir()
    logs.mkdir()
    (installation / "runner" / ".env").write_text(ENVIRONMENT)
    (installation / "update" / "log" / "1.log").write_text("abcdefghijklmnopqrstuvwxyz")
    (installation / "update" / "log" / "1.log").chmod(0o600)
    (installation / "update" / "last.json").write_text("{}")
    monkeypatch.setattr(evidence.shutil, "which", lambda name: name != "virsh" or None)
    monkeypatch.setattr(evidence, "ask", lambda argv, **_: f"{argv[0]} says")

    collect(logs, installation, "runner.service")

    log = logs / "installer" / "1.log"
    assert (log.read_text(), log.stat().st_mode & 0o777) == ("(a secret)", 0o644)
    assert (logs / "last.json").exists()
    assert not (logs / "journal.json").exists()
    assert (logs / "runner.log").read_text() == "journalctl says\n"
    assert not (logs / "machines.txt").exists()
    assert not list(logs.rglob(".env"))


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """Put a docker in the way that knows one container and prints its log."""
    program = tmp_path / "bin" / "docker"
    program.parent.mkdir()
    program.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = ps ]; then echo "0123456789 opencuria-1-0-backend-1"; '
        'echo "9876543210 registry"; else echo "$*"; fi\n'
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=":")


def test_containers_are_recorded_and_again_when_they_start_again(docker, tmp_path):
    recorder = Recorder(tmp_path)
    recorder.open()
    log = tmp_path / "containers" / "opencuria-1-0-backend-1-01234567.log"

    wait_for(
        "a second line", lambda: log.exists() and log.read_text().count("\n") > 1, 20
    )
    recorder.close()

    first, second, *_ = log.read_text().splitlines()
    assert first == "logs --follow --timestamps 0123456789"
    assert second == "logs --follow --timestamps --since 1s 0123456789"
    assert [path.name for path in (tmp_path / "containers").iterdir()] == [log.name]
