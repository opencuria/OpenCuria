"""Isolated agent environments: private credentials, fixed settings, display access."""

import asyncio
import json
import struct
import sys
import time
import uuid
from pathlib import Path

import pytest

from src.models import WorkspaceInfo
from src.runtime.agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    isolated_agent_env,
    isolated_agent_env_preamble,
)
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch, managed_isolated_argv
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.local_runtime import pipes
from tests.support.runtime import runtime_of
from tests.support.streams import ManagedProcessRuntime, current_token, session_process
from tests.support.waiting import eventually_in_thread

#: Socket of X display :1, which the local host serves as the guest would.
DISPLAY_1_SOCKET = Path(guest_temp_path(".X11-unix/X1"))


@pytest.fixture(autouse=True)
def local_control_root(tmp_path, monkeypatch):
    """Use real scripts without requiring root guest-filesystem permissions."""
    monkeypatch.setattr(
        "src.services.sessions.streams.admission.STREAM_CONTROL_ROOT",
        str(tmp_path / "guest-streams"),
    )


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
    handle = pipes(session_process(session))
    argv = runtime.last_argv
    assert argv is not None
    config = argv[argv.index("start") + 1]
    assert "subscription-key" not in config
    assert "workspace-api-key" not in config
    handle.stdin.write(b'{"type":"sdk-initialize"}\n')
    await handle.stdin.drain()
    handle.stdin.write(b'{"type":"sdk-next-turn"}\n')
    await handle.stdin.drain()
    output = await asyncio.wait_for(handle.stdout.readline(), 10)
    values = json.loads(output)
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


@pytest.mark.asyncio
@pytest.mark.parametrize(("key", "value"), _FIXED_SETTING_VIOLATIONS)
async def test_guest_supervisor_rejects_missing_or_changed_fixed_settings(
    tmp_path, key, value
):
    config_root = tmp_path / "claude-root"
    config = config_root / str(uuid.uuid4()) / "config"
    config.mkdir(parents=True)
    env = _claude_env(str(config))
    if value is None:
        env.pop(key)
    else:
        env[key] = value
    marker = tmp_path / "child-ran"
    home = guest_temp_path("opencuria-agent-home-" + uuid.uuid4().hex)
    argv = managed_isolated_argv(
        ProcessLaunch(
            command=[
                sys.executable,
                "-c",
                f"open({str(marker)!r}, 'w').write('executed')",
            ],
            workdir=str(tmp_path),
            env=_claude_env(str(config)),
            control_path=str(tmp_path / "control"),
            expected_token=current_token(),
            isolated_home=home,
        ),
        config_root=str(config_root),
    )
    payload = json.dumps(env).encode()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate(struct.pack("!I", len(payload)) + payload)
    assert proc.returncode == 125
    assert not marker.exists()
    assert not await asyncio.to_thread(Path(home).exists)


@pytest.mark.asyncio
async def test_guest_supervisor_forwards_fixed_settings(tmp_path):
    config_root = tmp_path / "claude-root"
    config = config_root / str(uuid.uuid4()) / "config"
    config.mkdir(parents=True)
    env = _claude_env(str(config))
    marker = tmp_path / "child-env.json"
    command = [
        sys.executable,
        "-c",
        (
            f"import json,os; open({str(marker)!r}, 'w').write("
            "json.dumps(dict(os.environ)))"
        ),
    ]
    proc = await asyncio.create_subprocess_exec(
        *managed_isolated_argv(
            ProcessLaunch(
                command=command,
                workdir=str(tmp_path),
                env=env,
                control_path=str(tmp_path / "control"),
                expected_token=current_token(),
                isolated_home=guest_temp_path(
                    "opencuria-agent-home-" + uuid.uuid4().hex
                ),
            ),
            config_root=str(config_root),
        ),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    preamble = isolated_agent_env_preamble(env, config_root=str(config_root))
    _stdout, stderr = await proc.communicate(preamble)
    assert proc.returncode == 0, stderr.decode()
    child_env = json.loads(marker.read_text())
    assert child_env["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
    assert child_env["CLAUDE_CODE_ENABLE_TASKS"] == "0"
    assert child_env["CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"] == "1"
    assert child_env["CLAUDE_AGENT_SDK_VERSION"] == "0.2.201"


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
    display = process = None
    try:
        argv = managed_isolated_argv(
            ProcessLaunch(
                command=[sys.executable, "-c", script],
                workdir=str(tmp_path),
                env=env,
                control_path=str(tmp_path / "control"),
                expected_token=current_token(),
                isolated_home=home,
            ),
            config_root=str(config_root),
        )
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        process_pipes = pipes(process)
        process_pipes.stdin.write(
            isolated_agent_env_preamble(env, config_root=str(config_root))
        )
        await process_pipes.stdin.drain()
        assert await asyncio.wait_for(process_pipes.stdout.readline(), 5) == b"ready\n"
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
        _, stderr = await asyncio.wait_for(process.communicate(b"\n"), 10)
        assert process.returncode == 0, stderr.decode()
        assert json.loads(marker.read_text()) == ":1|/root/.Xauthority"
    finally:
        for child in (process, display):
            if child is not None and child.returncode is None:
                child.terminate()
                await asyncio.wait_for(child.wait(), 5)
        shutil.rmtree(home, ignore_errors=True)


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
