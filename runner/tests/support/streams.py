"""Managed-process stream support: guest scripts run as local subprocesses."""

from __future__ import annotations

import asyncio
from pathlib import Path

from src.runtime.agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    isolated_agent_env_preamble,
)
from src.runtime.base import ProcessHandle
from src.runtime.managed_process import managed_argv, managed_close_argv


def current_token() -> dict[str, str]:
    """Return this host's boot identity as the guest token probe would."""
    return {
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "init_starttime": Path("/proc/1/stat")
        .read_text()
        .rsplit(")", 1)[1]
        .split()[19],
    }


class ManagedProcessRuntime:
    """Run the managed-process guest scripts as local subprocesses."""

    supports_managed_process = True

    def __init__(self):
        self.fail_close = False
        self.gate = None
        self.last_argv = None
        self.config_root = ISOLATED_AGENT_CONFIG_ROOT

    async def probe_managed_token(self, instance_id):
        return current_token()

    async def spawn_process(
        self,
        instance_id,
        command,
        workdir=None,
        env=None,
        *,
        control_path=None,
        expected_token=None,
        process_profile=None,
        isolated_home=None,
    ):
        if self.gate:
            await self.gate.wait()
        argv = managed_argv(
            control_path,
            workdir,
            env,
            command,
            expected_token=expected_token or current_token(),
            process_profile=process_profile,
            isolated_home=isolated_home,
            config_root=self.config_root,
        )
        self.last_argv = argv
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if process_profile is not None:
            process.stdin.write(
                isolated_agent_env_preamble(
                    env, config_root=self.config_root, process_profile=process_profile
                )
            )
            await process.stdin.drain()
        return ProcessHandle(instance_id, process, {"control_path": control_path})

    async def close_managed_process(self, instance_id, control_path):
        if self.fail_close:
            raise RuntimeError("offline")
        proc = await asyncio.create_subprocess_exec(
            *managed_close_argv(control_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, error = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(error.decode() or "unverified")
        return True

    async def process_close(self, handle):
        await self.close_managed_process(
            handle.instance_id, handle.metadata["control_path"]
        )
        await asyncio.wait_for(handle.handle.wait(), 10)
        return True
