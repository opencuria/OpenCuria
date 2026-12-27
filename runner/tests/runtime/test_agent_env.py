"""Isolated agent environments: private credentials, fixed settings, display access."""

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import pytest

from src.models import WorkspaceInfo
from src.runtime import agent_env
from src.runtime.agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    ISOLATED_CODEX_CONFIG_ROOT,
    isolated_agent_env,
    isolated_agent_env_preamble,
    isolated_agent_profile,
)
from src.runtime.guest_paths import guest_control_path, guest_temp_path
from src.runtime.managed_process import ProcessLaunch
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.guest import attach_client, start_process
from tests.support.runtime import runtime_of
from tests.support.streams import ManagedProcessRuntime, read_line, session_client
from tests.support.waiting import eventually_in_thread

#: Socket of X display :1, which the local host serves as the guest would.
DISPLAY_1_SOCKET = Path(guest_temp_path(".X11-unix/X1"))


@pytest.mark.asyncio
async def test_agent_stream_private_environment_ignores_workspace_credentials(
    tmp_path, monkeypatch
):
    """Agent child accepts SDK env, excludes ambient auth and keeps stdin open."""
    workspace = uuid.uuid4()
    lease_id = str(uuid.uuid4())
    epoch = str(uuid.uuid4())
    runtime = ManagedProcessRuntime()
    runtime.config_root = str(tmp_path / "claude-config")
    (Path(runtime.config_root) / str(workspace) / "config").mkdir(parents=True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "workspace-api-key")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "workspace-oauth")
    info = WorkspaceInfo(workspace, "instance", "running")

    class AgentLeases:
        async def get(self, _lease_id):
            return {
                "kind": "agent",
                "epoch": epoch,
                "expires_at": time.time() + 180,
                "state": "reserved",
                "workspace_id": str(workspace),
                "instance_id": "instance",
            }

    manager = StreamManager(
        WorkspaceTargets(lambda _: info, runtime_of(runtime)),
        state_dir=tmp_path,
        lease_store=AgentLeases(),
        epoch=epoch,
    )
    session = await manager.stream_start_process(
        workspace,
        "agent-private-env",
        [
            sys.executable,
            "-c",
            (
                "import json,os,sys; "
                "first=sys.stdin.readline().strip(); "
                "second=sys.stdin.readline().strip(); "
                "print(json.dumps({'first':first,'second':second,"
                "'env':{k:v for k,v in os.environ.items() "
                "if k.startswith('ANTHROPIC_') or k.startswith('CLAUDE_') "
                "or k.startswith('DISABLE_') or k.startswith('ENABLE_') "
                "or k.startswith('MAX_')}}))"
            ),
        ],
        workdir=str(tmp_path),
        env={
            "ANTHROPIC_API_KEY": "subscription-key",
            "CLAUDE_CONFIG_DIR": f"{runtime.config_root}/{workspace}/config",
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
            "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
            "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
            "DISABLE_UPDATES": "1",
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_FORK_SUBAGENT": "0",
            "CLAUDE_CODE_ENABLE_TASKS": "0",
            "DISABLE_AUTOUPDATER": "1",
            "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS": "0",
            "CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC": "1",
            "ENABLE_CLAUDEAI_MCP_SERVERS": "0",
            "CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING": "1",
            "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "4",
            "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "8",
            "MAX_CONCURRENT_SUBAGENTS": "8",
        },
        owner={"lease_id": lease_id, "epoch": epoch},
    )
    client = session_client(session)
    argv = runtime.last_argv
    assert argv is not None
    config = argv[argv.index("start") + 1]
    assert "subscription-key" not in config
    assert "workspace-api-key" not in config
    await client.write(b'{"type":"sdk-initialize"}\n')
    await client.write(b'{"type":"sdk-next-turn"}\n')
    values = json.loads(await read_line(client))
    assert values["env"]["ANTHROPIC_API_KEY"] == "subscription-key"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in values["env"]
    assert values["env"]["CLAUDE_CODE_ENTRYPOINT"] == "sdk-py"
    assert values["env"]["CLAUDE_AGENT_SDK_VERSION"] == "0.2.201"
    assert values["env"]["CLAUDE_CONFIG_DIR"] == (
        f"{runtime.config_root}/{workspace}/config"
    )
    assert values["env"]["DISABLE_AUTOUPDATER"] == "1"
    assert values["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
    assert values["env"]["CLAUDE_CODE_DISABLE_NON_ESSENTIAL_MODEL_CALLS"] == "0"
    assert values["env"]["CLAUDE_CODE_DISABLE_NON_ESSENTIAL_TRAFFIC"] == "1"
    assert values["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "0"
    assert values["env"]["CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING"] == "1"
    assert values["env"]["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] == "4"
    assert values["env"]["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "8"
    assert values["env"]["MAX_CONCURRENT_SUBAGENTS"] == "8"
    assert values["first"] == '{"type":"sdk-initialize"}'
    assert values["second"] == '{"type":"sdk-next-turn"}'
    await manager.stream_close("agent-private-env")


@pytest.mark.parametrize("key", ["HOME", "PATH"])
def test_isolated_agent_env_rejects_runner_owned_environment(key):
    env = {
        "ANTHROPIC_API_KEY": "private-key",
        "CLAUDE_CONFIG_DIR": f"{ISOLATED_AGENT_CONFIG_ROOT}/{uuid.uuid4()}/config",
        "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_FORK_SUBAGENT": "0",
        "CLAUDE_CODE_ENABLE_TASKS": "0",
        key: "/attacker/controlled",
    }
    with pytest.raises(ValueError, match="Unsupported environment variable"):
        isolated_agent_env(env)


def test_isolated_agent_env_rejects_unmanaged_config_dir():
    env = {
        "ANTHROPIC_API_KEY": "private-key",
        "CLAUDE_CONFIG_DIR": guest_temp_path("claude-config"),
        "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_FORK_SUBAGENT": "0",
        "CLAUDE_CODE_ENABLE_TASKS": "0",
    }
    with pytest.raises(ValueError, match="Claude config directory"):
        isolated_agent_env(env)


def test_isolated_agent_env_requires_exactly_one_authentication_value():
    env = {
        "ANTHROPIC_API_KEY": "key",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
        "CLAUDE_CONFIG_DIR": f"{ISOLATED_AGENT_CONFIG_ROOT}/{uuid.uuid4()}/config",
        "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_FORK_SUBAGENT": "0",
        "CLAUDE_CODE_ENABLE_TASKS": "0",
    }
    with pytest.raises(ValueError, match="Exactly one Claude authentication"):
        isolated_agent_env(env)


def _claude_env(config_dir: str, **extra: str) -> dict[str, str]:
    """Build a minimal valid explicit Claude SDK environment for tests."""
    return {
        "ANTHROPIC_API_KEY": "private-key",
        "CLAUDE_CONFIG_DIR": config_dir,
        "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
        "CLAUDE_AGENT_SDK_VERSION": "0.2.201",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
        "DISABLE_UPDATES": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_FORK_SUBAGENT": "0",
        "CLAUDE_CODE_ENABLE_TASKS": "0",
        **extra,
    }


#: Fixed Claude settings with values the runner must refuse (None: missing).
_FIXED_SETTING_VIOLATIONS = [
    *(("CLAUDE_CODE_FORK_SUBAGENT", value) for value in (None, "1", "true", "2")),
    *(("CLAUDE_CODE_ENABLE_TASKS", value) for value in (None, "1", "true")),
    *(
        ("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS", value)
        for value in (None, "0", "true")
    ),
]


@pytest.mark.parametrize(("key", "value"), _FIXED_SETTING_VIOLATIONS)
def test_host_rejects_missing_or_changed_fixed_settings(key, value):
    env = _claude_env(f"{ISOLATED_AGENT_CONFIG_ROOT}/{uuid.uuid4()}/config")
    if value is None:
        env.pop(key)
    else:
        env[key] = value
    with pytest.raises(ValueError, match="fixed Claude SDK environment"):
        isolated_agent_env(env)


@pytest.mark.parametrize("version", ["0.2.202", "1.0.0rc1", "2.0.1.post3"])
def test_a_later_backend_may_have_a_newer_sdk(version: str) -> None:
    env = _claude_env(_CONFIG_DIR, CLAUDE_AGENT_SDK_VERSION=version)
    assert isolated_agent_env(env) == env


def _codex_env(**extra: object) -> dict[str, object]:
    session = "5f7d1f0e-4f86-4e5c-9d0e-0d6c37a1a0aa"
    return {"CODEX_HOME": f"{ISOLATED_CODEX_CONFIG_ROOT}/{session}/config", **extra}


_CONFIG_DIR = f"{ISOLATED_AGENT_CONFIG_ROOT}/session-0123456789ab/config"


@pytest.mark.parametrize(
    ("env", "problem"),
    [
        (["HOME"], "Invalid isolated agent environment"),
        ({1: "x"}, "Invalid isolated agent environment"),
        (_claude_env(_CONFIG_DIR, ANTHROPIC_API_KEY="x" * 8193), "agent environment"),
        (_claude_env(_CONFIG_DIR, ANTHROPIC_API_KEY="a\0b"), "agent environment"),
        (_claude_env(_CONFIG_DIR, ANTHROPIC_API_KEY=" "), "must not be empty"),
        (_claude_env(f"{_CONFIG_DIR}/../../x"), "config directory"),
        (_claude_env(_CONFIG_DIR, CLAUDE_AGENT_SDK_VERSION=""), "SDK version"),
        (_claude_env(_CONFIG_DIR, CLAUDE_AGENT_SDK_VERSION="1.0\n"), "SDK version"),
        (
            {"ANTHROPIC_API_KEY": "private-key"},
            "Claude config directory is required",
        ),
        (
            _claude_env(
                _CONFIG_DIR, CLAUDE_CODE_ENABLE_FINE_GRAINED_TOOL_STREAMING="2"
            ),
            "feature flag",
        ),
        (_claude_env(_CONFIG_DIR, MAX_CONCURRENT_SUBAGENTS="129"), "agent limit"),
        (_claude_env(_CONFIG_DIR, MAX_CONCURRENT_SUBAGENTS="-1"), "agent limit"),
        (_codex_env(ANTHROPIC_API_KEY="private-key"), "Unsupported environment"),
        (_codex_env(OPENCURIA_CODEX_API_KEY=" "), "must not be empty"),
        (_codex_env(OPENCURIA_CODEX_API_KEY=7), "environment"),
        (
            {"CODEX_HOME": f"{ISOLATED_CODEX_CONFIG_ROOT}/session-0123456789ab/config"},
            "Codex config",
        ),
    ],
)
def test_an_invalid_environment_never_reaches_the_guest(
    env: object, problem: str
) -> None:
    with pytest.raises((ValueError, TypeError), match=problem) as refused:
        isolated_agent_env(env)

    assert "private-key" not in str(refused.value)


def test_a_profile_is_chosen_only_from_a_managed_config_directory() -> None:
    claude, codex = _claude_env(_CONFIG_DIR), _codex_env()
    assert isolated_agent_profile(claude) == ("claude", ISOLATED_AGENT_CONFIG_ROOT)
    assert isolated_agent_profile(codex) == ("codex", ISOLATED_CODEX_CONFIG_ROOT)
    helper = isolated_agent_profile({}, process_profile="helper")
    assert helper == ("helper", ISOLATED_AGENT_CONFIG_ROOT)
    assert isolated_agent_env({}, process_profile="helper") == {}
    assert isolated_agent_env_preamble(None, process_profile="helper") == b"\0\0\0\2{}"

    with pytest.raises(ValueError, match="Claude config directory"):
        isolated_agent_profile({"CLAUDE_CONFIG_DIR": "/etc"})
    with pytest.raises(ValueError, match="config root"):
        isolated_agent_profile(claude, "relative/root")
    with pytest.raises(TypeError, match="environment"):
        isolated_agent_profile(None)
    with pytest.raises(ValueError, match="empty environment"):
        isolated_agent_profile(claude, process_profile="helper")


def test_the_preamble_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_env, "ISOLATED_ENV_LIMIT", 64)

    with pytest.raises(ValueError, match="too large"):
        isolated_agent_env_preamble(_claude_env(_CONFIG_DIR))


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["claude", "codex"])
@pytest.mark.parametrize("real_display", [False, True])
async def test_isolated_agents_pass_display_to_native_shell_children(
    tmp_path, profile, real_display
):
    """The real guest supervisor must preserve binding across another shell spawn."""
    import shutil

    config_root = tmp_path / "config-root"
    config = config_root / str(uuid.uuid4()) / "config"
    config.mkdir(parents=True)
    env = (
        _claude_env(str(config)) if profile == "claude" else {"CODEX_HOME": str(config)}
    )
    env.update(DISPLAY=":1", XAUTHORITY="/root/.Xauthority")
    home = guest_temp_path("opencuria-agent-home-" + uuid.uuid4().hex)
    marker = tmp_path / "shell-env.json"
    if real_display and (
        not shutil.which("Xvfb")
        or not shutil.which("xdpyinfo")
        or await asyncio.to_thread(DISPLAY_1_SOCKET.exists)
    ):
        pytest.skip("Real display test needs Xvfb, xdpyinfo and an unused :1")
    shell = 'printf "%s|%s" "$DISPLAY" "$XAUTHORITY"'
    if real_display:
        shell += "; xdpyinfo >/dev/null"
    script = (
        "import json,subprocess,sys; print('ready',flush=True); "
        "sys.stdin.readline(); "
        f"result=subprocess.check_output(['/bin/bash','-c',{shell!r}]); "
        f"open({str(marker)!r},'w').write(json.dumps(result.decode()))"
    )
    control = guest_control_path("shell")
    launch = ProcessLaunch(
        command=[sys.executable, "-c", script],
        workdir=str(tmp_path),
        env=env,
        control_path=control,
        process_profile="agent",
        isolated_home=home,
    )
    display = None
    try:
        started = await start_process(launch, config_root=str(config_root))
        assert started == {"ok": True}
        client = await attach_client(control)
        assert await read_line(client) == b"ready\n"
        # The agent already exists before the display starts. Its later native
        # Bash child must connect without changing the agent's environment.
        if real_display:
            display = await asyncio.create_subprocess_exec(
                "Xvfb",
                ":1",
                "-screen",
                "0",
                "640x480x24",
                "-ac",
                "-nolisten",
                "tcp",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            assert await eventually_in_thread(
                DISPLAY_1_SOCKET.exists, timeout=2, interval=0.02
            )
        await client.write(b"\n")
        code = await asyncio.wait_for(client.wait(), 10)
        assert code == 0, (await client.output("stderr", 65536)).data
        assert json.loads(marker.read_text()) == ":1|/root/.Xauthority"
        await client.release()
    finally:
        if display is not None and display.returncode is None:
            display.terminate()
            await asyncio.wait_for(display.wait(), 5)


@pytest.mark.parametrize("profile", ["claude", "codex"])
@pytest.mark.parametrize(
    "desktop",
    [
        {"DISPLAY": ":99", "XAUTHORITY": "/root/.Xauthority"},
        {"DISPLAY": ":1", "XAUTHORITY": "/attacker/authority"},
        {"DISPLAY": ":1"},
        {"XAUTHORITY": "/root/.Xauthority"},
    ],
)
def test_isolated_agent_rejects_unmanaged_display_binding(profile, desktop):
    config = f"/workspace/.opencuria/harness/{profile}/{uuid.uuid4()}/config"
    env = _claude_env(config) if profile == "claude" else {"CODEX_HOME": config}
    with pytest.raises(ValueError, match="managed desktop"):
        isolated_agent_env({**env, **desktop})
