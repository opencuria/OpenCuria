import unittest
from pathlib import Path

from src.config import RunnerSettings


class RunnerConfigDefaultsTests(unittest.TestCase):
    def test_qemu_ssh_user_default_matches_env_example(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        runner_root = repo_root / "runner"

        default_user = RunnerSettings().qemu_ssh_user
        assert default_user == "root"

        env_example = (runner_root / ".env.example").read_text(encoding="utf-8")
        assert f"RUNNER_QEMU_SSH_USER={default_user}" in env_example


def test_intervals_accept_fractional_seconds(monkeypatch) -> None:
    """PY-runner-2: the heartbeat interval is a float like the lease interval."""
    monkeypatch.setenv("RUNNER_HEARTBEAT_INTERVAL", "2.5")
    monkeypatch.setenv("RUNNER_DESKTOP_LEASE_INTERVAL", "0.5")
    settings = RunnerSettings()
    assert (settings.heartbeat_interval, settings.desktop_lease_interval) == (2.5, 0.5)
