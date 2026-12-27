"""Isolated launches: what the guest checks itself, whatever the runner sends."""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

import pytest

from src.runtime import guest_agent_env
from src.runtime.agent_env import ProcessProfile
from src.runtime.guest_agent_env import (
    AGENT_FIXED_ENV,
    CODEX_VERSION,
    ISOLATED_AGENT_PATH,
    ISOLATED_CODEX_PATH,
)
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch
from tests.support.guest import LocalGuest, RawClient, Reply, refusal
from tests.support.waiting import wait_until

REFUSAL = refusal("config")
Tamper = Callable[[dict[str, dict[str, object]]], None]


@dataclass
class IsolatedLaunch:
    """A launch as the runner makes it, and what it left on this host."""

    guest: LocalGuest
    profile: ProcessProfile
    root: Path
    config: Path
    env: dict[str, str]
    home: Path = field(
        default_factory=lambda: Path(
            guest_temp_path(f"opencuria-agent-home-{uuid.uuid4().hex}")
        )
    )

    @property
    def report(self) -> Path:
        """The file that the process writes its environment to."""
        return self.root / "environment.json"

    def request(
        self,
        *,
        environment: dict[str, str] | None = None,
        tamper: Tamper | None = None,
        command: list[str] | None = None,
    ) -> Reply:
        """Start a process that reports its environment."""
        code = (
            "import json, os, pathlib, sys;"
            f"pathlib.Path({str(self.report)!r}).write_text("
            "json.dumps(dict(os.environ)));"
            "sys.stdin.read()"
        )
        launch = ProcessLaunch(
            command=command or [sys.executable, "-I", "-c", code],
            workdir=str(self.root),
            env=self.env,
            control_path=str(self.guest.control()),
            process_profile=self.profile,
            isolated_home=str(self.home),
        )
        return self.guest.request(
            launch,
            config_root=str(self.config.parents[1]),
            environment=environment,
            tamper=tamper,
        )

    def seen(self) -> dict[str, str]:
        """Return the environment that the process reported."""
        assert wait_until(self.report.exists)
        assert wait_until(lambda: self.report.read_text().endswith("}"))
        return json.loads(self.report.read_text())

    def left_nothing(self) -> bool:
        """Whether the launch ran nothing and no home remains."""
        return not self.report.exists() and not self.home.exists()


def make_launch(guest: LocalGuest, tmp_path: Path, engine: str) -> IsolatedLaunch:
    """Return a valid launch of one engine, or of a helper."""
    config = tmp_path / "config-root" / str(uuid.uuid4()) / "config"
    config.mkdir(parents=True)
    environments = {
        "claude": {
            **AGENT_FIXED_ENV,
            "CLAUDE_AGENT_SDK_VERSION": "9.0.1",
            "ANTHROPIC_API_KEY": "private-key",
            "CLAUDE_CONFIG_DIR": str(config),
        },
        "codex": {"CODEX_HOME": str(config)},
        "helper": {},
    }
    profile: ProcessProfile = "helper" if engine == "helper" else "agent"
    return IsolatedLaunch(guest, profile, tmp_path, config, environments[engine])


@pytest.fixture
def claude(guest: LocalGuest, tmp_path: Path) -> IsolatedLaunch:
    """Return a valid launch of a Claude agent."""
    return make_launch(guest, tmp_path, "claude")


@pytest.fixture
def codex(guest: LocalGuest, tmp_path: Path) -> IsolatedLaunch:
    """Return a valid launch of a Codex agent."""
    return make_launch(guest, tmp_path, "codex")


@pytest.fixture
def helper(guest: LocalGuest, tmp_path: Path) -> IsolatedLaunch:
    """Return a valid launch of a helper without credentials."""
    return make_launch(guest, tmp_path, "helper")


@pytest.mark.parametrize("engine", ["claude", "codex", "helper"])
def test_an_isolated_process_sees_its_explicit_environment_only(
    guest: LocalGuest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str
) -> None:
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "of-the-workspace")
    launch = make_launch(guest, tmp_path, engine)
    if engine != "helper":
        launch.env.update(DISPLAY=":1", XAUTHORITY="/root/.Xauthority")

    assert launch.request() == Reply(0, {"ok": True})

    seen = launch.seen()
    seen.pop("LC_CTYPE", None)  # CPython adds it to an environment without a locale.
    path = ISOLATED_CODEX_PATH if engine == "codex" else ISOLATED_AGENT_PATH
    assert seen == {**launch.env, "HOME": str(launch.home), "PATH": path}
    assert launch.home.stat().st_mode & 0o777 == 0o700
    guest.close(guest.control())
    assert not launch.home.exists()


def test_the_home_goes_with_the_process(helper: IsolatedLaunch) -> None:
    fill = "mkdir -p $HOME/a/b; seq 1000 > $HOME/a/b/c; seq 20 | xargs mktemp -dp $HOME"
    reply = helper.request(command=["/bin/sh", "-c", f"{fill}; read x"])
    assert reply == Reply(0, {"ok": True})
    control = helper.guest.control()

    with RawClient(control) as client:
        client.attach()
        assert helper.home.exists()
        client.send("terminate")
        # Whoever hears of the end can rely on it.
        client.receive_until("terminated")
        assert not helper.home.exists()


def test_a_home_that_nobody_can_remove_now_goes_with_the_close(
    helper: IsolatedLaunch,
) -> None:
    with mock.patch.object(os, "posix_spawn", side_effect=OSError("no memory")):
        assert helper.request(command=["/bin/true"]) == Reply(0, {"ok": True})
    control = helper.guest.control()
    with RawClient(control) as client:
        client.attach()
        client.receive_until("exit")
    assert helper.home.exists()

    helper.guest.close(control)

    assert not helper.home.exists()


def test_a_program_that_does_not_exist_leaves_no_home(helper: IsolatedLaunch) -> None:
    reply = helper.request(command=["/no/such/executable"])

    assert reply == refusal("spawn", "program: No such file or directory")
    assert helper.left_nothing()


@pytest.mark.parametrize(
    ("section", "value"),
    [
        ("profile", "codex"),
        ("profile", "root"),
        ("profile", None),
        ("path", "/attacker/bin"),
        ("home", "/root"),
        ("home", guest_temp_path("opencuria-agent-home-../../root")),
        ("home", None),
        ("config_root", "/workspace/../etc"),
        ("config_root", "relative"),
        ("config_root", 1),
    ],
)
def test_a_changed_isolation_is_refused(
    claude: IsolatedLaunch, section: str, value: object
) -> None:
    def tamper(config: dict[str, dict[str, object]]) -> None:
        config["isolated_agent"][section] = value

    assert claude.request(tamper=tamper) == REFUSAL
    assert claude.left_nothing()


def test_an_isolated_launch_without_its_marker_is_refused(
    helper: IsolatedLaunch,
) -> None:
    with mock.patch.dict("tests.support.guest.ISOLATED", clear=True):
        assert helper.request() == REFUSAL
    assert helper.left_nothing()


@pytest.mark.parametrize(
    "change",
    [
        *({name: value} for name in AGENT_FIXED_ENV for value in (None, "", "2")),
        *({"CLAUDE_AGENT_SDK_VERSION": value} for value in (None, "", "2", "1.0\n")),
        {"ANTHROPIC_API_KEY": None},
        {"ANTHROPIC_API_KEY": " "},
        {"CLAUDE_CODE_OAUTH_TOKEN": "a-second-credential"},
        {"CLAUDE_CONFIG_DIR": None},
        {"DISABLE_AUTOUPDATER": "yes"},
        {"MAX_CONCURRENT_SUBAGENTS": "129"},
        {"MAX_CONCURRENT_SUBAGENTS": "-1"},
        {"MAX_CONCURRENT_SUBAGENTS": "0128"},
        {"DISPLAY": ":1"},
        {"DISPLAY": ":2", "XAUTHORITY": "/root/.Xauthority"},
        {"ANTHROPIC_API_KEY": "x" * 8193},
        {"ANTHROPIC_API_KEY": "x\x00y"},
        {"LD_PRELOAD": "/attacker.so"},
        {"HOME": "/attacker"},
        {"PATH": "/attacker"},
        {"CODEX_HOME": "/attacker"},
    ],
)
def test_another_environment_of_a_claude_agent_is_refused(
    claude: IsolatedLaunch, change: dict[str, str | None]
) -> None:
    changed = {**claude.env, **change}
    environment = {name: value for name, value in changed.items() if value is not None}

    assert claude.request(environment=environment) == REFUSAL
    assert claude.left_nothing()


@pytest.mark.parametrize(
    "change",
    [
        {"CODEX_HOME": guest_temp_path("escape")},
        {"OPENCURIA_CODEX_API_KEY": ""},
        {"ANTHROPIC_API_KEY": "poison"},
        {"OPENAI_API_KEY": "poison"},
        {"HOME": "poison"},
        {"PATH": "poison"},
    ],
)
def test_another_environment_of_a_codex_agent_is_refused(
    codex: IsolatedLaunch, change: dict[str, str]
) -> None:
    assert codex.request(environment={**codex.env, **change}) == REFUSAL
    assert codex.left_nothing()


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "CODEX_HOME", "DISPLAY", "PATH"])
def test_a_helper_gets_no_environment(helper: IsolatedLaunch, name: str) -> None:
    assert helper.request(environment={name: "poison"}) == REFUSAL
    assert helper.left_nothing()


@pytest.mark.parametrize(
    "suffix", ["", "/resume-0123456789abcdef/more", "/resume-invalid", "/../config"]
)
def test_only_the_sessions_own_config_directory_is_accepted(
    claude: IsolatedLaunch, suffix: str
) -> None:
    directory = f"{claude.config}{suffix}" if suffix else str(claude.config.parent)
    environment = {**claude.env, "CLAUDE_CONFIG_DIR": directory}

    assert claude.request(environment=environment) == REFUSAL
    assert claude.left_nothing()


def test_a_resumed_session_has_its_own_config_directory(claude: IsolatedLaunch) -> None:
    resumed = claude.config / "resume-0123456789abcdef"
    resumed.mkdir()
    claude.env["CLAUDE_CONFIG_DIR"] = str(resumed)

    assert claude.request() == Reply(0, {"ok": True})


@pytest.mark.parametrize("depth", [0, 1, 2])
def test_a_symlinked_part_of_the_config_directory_is_refused(
    codex: IsolatedLaunch, depth: int
) -> None:
    part = [codex.config, *codex.config.parents][depth]
    moved = codex.root / "moved"
    part.rename(moved)
    part.symlink_to(moved, target_is_directory=True)

    assert codex.request() == REFUSAL
    assert codex.left_nothing()


def test_a_home_that_is_a_link_is_refused_and_stays(helper: IsolatedLaunch) -> None:
    target = helper.root / "target"
    target.mkdir()
    helper.home.symlink_to(target)
    try:
        assert helper.request() == REFUSAL
        assert target.is_dir()
        assert helper.home.is_symlink()
    finally:
        helper.home.unlink()


@pytest.mark.parametrize("engine", ["claude", "codex", "helper"])
def test_a_windows_agent_gets_the_system_and_its_own_profile(
    guest: LocalGuest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, engine: str
) -> None:
    """The launch runs on Linux; only what it is given is that of Windows."""
    run = guest_agent_env.run
    monkeypatch.setattr(guest_agent_env, "WINDOWS", True)
    monkeypatch.setattr(
        guest_agent_env,
        "run",
        lambda argv: "C:\\home\n" if "cygpath" in argv[0] else run(argv),
    )
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    monkeypatch.setenv("WORKSPACE_SECRET", "hidden")
    launch = make_launch(guest, tmp_path, engine)

    assert launch.request() == Reply(0, {"ok": True})

    seen = launch.seen()
    path = ISOLATED_CODEX_PATH if engine == "codex" else ISOLATED_AGENT_PATH
    assert seen["PATH"] == path + guest_agent_env.WINDOWS_AGENT_PATH
    assert seen["SYSTEMROOT"] == "C:\\Windows"
    assert seen["USERPROFILE"] == "C:\\home"
    assert seen["APPDATA"] == "C:\\home\\AppData\\Roaming"
    assert seen["LOCALAPPDATA"] == "C:\\home\\AppData\\Local"
    assert (launch.home / "AppData/Roaming").is_dir()
    assert (launch.home / "AppData/Local").is_dir()
    assert "WORKSPACE_SECRET" not in seen
    assert ("CLAUDE_CODE_GIT_BASH_PATH" in seen) is (engine == "claude")


def test_the_codex_path_leads_to_its_own_programs_first() -> None:
    assert ISOLATED_CODEX_PATH.startswith(
        f"/opt/opencuria/runtimes/codex-agent/{CODEX_VERSION}/"
    )


def test_a_program_that_fails_is_an_error() -> None:
    with pytest.raises(OSError, match="/bin/false failed"):
        guest_agent_env.run(["/bin/false"])
