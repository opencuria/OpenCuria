"""Codex managed stdin isolation without subscription auth in the environment."""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.runtime.agent_env import (
    ISOLATED_CODEX_CONFIG_ROOT,
    isolated_agent_env,
    isolated_agent_env_preamble,
)
from src.runtime.guest_agent_env import ISOLATED_CODEX_PATH
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch, managed_argv, managed_input
from src.services.sessions.streams.manager import StreamManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.guest import current_token
from tests.support.runtime import running, runtime_of
from tests.support.streams import (
    ManagedProcessRuntime,
    intents,
    read_line,
    session_client,
)

#: A fixed session id: parametrize ids must be equal in every xdist worker.
SESSION = "7102957c-b99e-497e-a345-0815176dea51"


def codex_env():
    return {"CODEX_HOME": f"{ISOLATED_CODEX_CONFIG_ROOT}/{uuid.uuid4()}/config"}


@pytest.mark.parametrize("api_key", [False, True])
def test_codex_profile_requires_only_explicit_config_and_optional_openrouter_key(
    api_key,
):
    env = codex_env()
    if api_key:
        env["OPENCURIA_CODEX_API_KEY"] = "private-openrouter-key"
    assert isolated_agent_env(env) == env
    preamble = isolated_agent_env_preamble(env)
    assert struct.unpack("!I", preamble[:4])[0] == len(preamble) - 4
    assert json.loads(preamble[4:]) == env
    launch = ProcessLaunch(
        command=["/bin/true"],
        workdir="/workspace",
        env=env,
        control_path=guest_temp_path("control"),
        expected_token=current_token(),
        process_profile="agent",
        isolated_home=guest_temp_path("opencuria-agent-home-" + uuid.uuid4().hex),
    )
    argv = managed_argv(launch)
    assert managed_input(launch).startswith(preamble)
    assert "private-openrouter-key" not in " ".join(argv)
    config = json.loads(argv[argv.index("start") + 1])
    assert config["isolated_agent"]["profile"] == "codex"
    assert config["isolated_agent"]["config_root"] == ISOLATED_CODEX_CONFIG_ROOT
    assert config["isolated_agent"]["path"] == ISOLATED_CODEX_PATH


@pytest.mark.parametrize(
    "key",
    [
        "HOME",
        "PATH",
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CONFIG_DIR",
        "OPENAI_API_KEY",
        "OPENCURIA_ISOLATED_AGENT",
        "LD_PRELOAD",
        "CODEX_API_KEY",
        "DISABLE_UPDATES",
    ],
)
def test_codex_profile_rejects_other_env_and_cannot_disable_claude_auth(key):
    env = codex_env()
    env[key] = "untrusted"
    with pytest.raises(ValueError, match="Unsupported environment variable"):
        isolated_agent_env_preamble(env)


@pytest.mark.parametrize(
    "suffix",
    [
        "session/config",
        "../config",
        f"{SESSION}/config/../../escape",
        f"{SESSION}/config/",
        f"{SESSION}/config/resume-not-valid",
    ],
)
def test_codex_profile_requires_uuid_session_and_clean_config_path(suffix):
    with pytest.raises(ValueError, match="Invalid Claude config directory"):
        isolated_agent_env_preamble(
            {"CODEX_HOME": ISOLATED_CODEX_CONFIG_ROOT + "/" + suffix}
        )


@pytest.mark.parametrize("value", [guest_temp_path("config"), "", None, "\x00"])
def test_codex_profile_rejects_wrong_config_root(value):
    with pytest.raises(ValueError, match="Invalid Claude config directory"):
        isolated_agent_env_preamble({"CODEX_HOME": value})


@pytest.mark.parametrize("api_key", [False, True])
@pytest.mark.asyncio
async def test_codex_agent_owner_stream_minimal_env_private_stdin_and_cleanup(
    tmp_path, monkeypatch, guest_control_root, api_key
):
    for key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENCURIA_CODEX_API_KEY",
    ):
        monkeypatch.setenv(key, "ambient-secret")
    runtime = ManagedProcessRuntime()
    runtime.config_root = str(tmp_path / "codex-config")
    session_id = uuid.uuid4()
    config_dir = Path(runtime.config_root) / str(session_id) / "config"
    config_dir.mkdir(parents=True)
    env = {"CODEX_HOME": str(config_dir)}
    if api_key:
        env["OPENCURIA_CODEX_API_KEY"] = "private-openrouter"
    workspace, lease_id, epoch = uuid.uuid4(), str(uuid.uuid4()), str(uuid.uuid4())

    class AgentLease:
        async def get(self, _):
            return {
                "kind": "agent",
                "epoch": epoch,
                "expires_at": time.time() + 60,
                "state": "reserved",
                "workspace_id": str(workspace),
                "instance_id": "instance",
            }

    manager = StreamManager(
        WorkspaceTargets(running("instance"), runtime_of(runtime)),
        state_dir=tmp_path,
        lease_store=AgentLease(),
        epoch=epoch,
    )
    session = await manager.stream_start_process(
        workspace,
        "codex",
        [
            sys.executable,
            "-c",
            (
                "import json,os,sys; first=sys.stdin.readline(); "
                "print(json.dumps({'env':dict(os.environ),'first':first}),flush=True); "
                "sys.stdin.readline()"
            ),
        ],
        workdir=str(tmp_path),
        env=env,
        owner={"lease_id": lease_id, "epoch": epoch},
    )
    client = session_client(session)
    # Subscription access token arrives only after start, via ordinary app-server stdin.
    await client.write(
        b'{"method":"account/login/start","accessToken":"private-chatgpt"}\n'
    )
    output = json.loads(await read_line(client))
    child_env = output["env"]
    # CPython may add LC_CTYPE to an otherwise minimal environment.
    assert set(child_env) <= {
        "HOME",
        "PATH",
        "CODEX_HOME",
        "OPENCURIA_CODEX_API_KEY",
        "LC_CTYPE",
    }
    assert child_env["CODEX_HOME"] == str(config_dir)
    assert child_env["PATH"] == ISOLATED_CODEX_PATH
    assert "ambient-secret" not in str(output)
    assert "private-chatgpt" in output["first"]
    home = Path(child_env["HOME"])
    assert await asyncio.to_thread(home.is_dir)
    assert "private-openrouter" not in " ".join(runtime.last_argv or [])
    for path in guest_control_root.rglob("*"):
        if path.is_file():
            assert "private-openrouter" not in path.read_text()
            assert "private-chatgpt" not in path.read_text()
    stored = intents(manager).path.read_bytes().decode(errors="replace")
    assert "private-chatgpt" not in stored
    assert "private-openrouter" not in stored
    await client.write(b"exit\n")
    assert await asyncio.wait_for(client.wait(), 5) == 0
    assert not await asyncio.to_thread(home.exists)
    await manager.stream_close("codex")


@pytest.mark.parametrize("provider", ["chatgpt", "openrouter"])
@pytest.mark.parametrize("readonly", [False, True])
def test_actual_backend_codex_argv_passes_production_stream_boundary(
    provider, readonly
):
    """Exercise the real backend launch builder against runner RPC validation."""
    import runpy

    root = Path(__file__).resolve().parents[3]
    configuration = runpy.run_path(
        str(root / "backend/apps/harness/engines/codex/configuration.py")
    )
    auth = SimpleNamespace(provider_id=provider, base_url="")
    settings, _, _ = configuration["runtime_settings"](
        auth, f"{provider}/test-model", readonly=readonly
    )
    settings["projects"] = {"/workspace": {"trust_level": "untrusted"}}
    binary = "/opt/opencuria/runtimes/codex-agent/0.179.0/bin/codex-app-server"
    argv = configuration["runtime_argv"](binary, settings)
    assert len(argv) <= 64
    assert StreamManager._sanitize_stream_command(argv) == argv
    features = [part for part in argv if part.startswith("features=")]
    assert len(features) == 1
    # Native agents keep their CLI defaults; compacting the feature table must
    # retain the host required for exec/wait and the read-only shell policy.
    assert '"multi_agent"' not in features[0]
    assert '"code_mode_host" = true' in features[0]
    assert f'"shell_tool" = {str(not readonly).lower()}' in features[0]
