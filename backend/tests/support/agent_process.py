"""What an execution worker does for an agent: hold its process in the workspace.

``python -m tests.support.agent_process <workspace> <configuration directory>`` starts
a program that numbers the lines it reads, as an agent under a lease of the runner.
Its standard streams are the ones of the program; it ends with the program.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import django

#: Numbers the lines it reads: only one that lives on counts on.
COUNTER = """n=0; echo ready
while read -r line; do n=$((n+1)); echo "$n $line"; done"""


async def hold(workspace_id: str, config: str) -> int:
    """Connect this process with the agent's until that ends; return its exit code."""
    from apps.harness.access.base import WorkspaceByteStream
    from apps.harness.access.process_launch import ProcessStreamLaunch
    from apps.harness.access.runner_accessor import create_harness_accessor
    from apps.harness.computer_use.desktop_leases import DesktopLease
    from apps.harness.engines.catalog import CLAUDE_AGENT_SDK_VERSION
    from apps.harness.engines.claude.runtime_state import ClaudeRuntimeState
    from apps.runners.services.composition import get_runner_service
    from apps.runners.services.reply_routing import (
        start_runner_reply_relay,
        stop_runner_reply_relay,
    )

    async def type_into(stream: WorkspaceByteStream) -> None:
        while line := await asyncio.to_thread(sys.stdin.buffer.readline):
            await stream.send(line)
        await stream.send_eof()

    await start_runner_reply_relay()
    accessor = await create_harness_accessor(get_runner_service(), workspace_id)
    lease = DesktopLease(accessor, kind="agent")
    await lease.reserve()
    # The runner checks each variable: an earlier one has to know what is sent today.
    engine = ClaudeRuntimeState(
        accessor=accessor,
        auth_env={"ANTHROPIC_API_KEY": "not-a-real-secret"},
        root=str(Path(config).parents[1]),
        sdk_version=CLAUDE_AGENT_SDK_VERSION,
    )
    launch = ProcessStreamLaunch(
        ["bash", "-c", COUNTER],
        workdir="/",
        env=engine.cli_environment(config),
        owner=lease.owner,
    )
    stream = await accessor.open_process(launch)
    typing = asyncio.create_task(type_into(stream))
    while data := await stream.receive():
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    code = await stream.wait_closed()
    await typing
    await stream.aclose()
    await lease.aclose()
    await stop_runner_reply_relay()
    return -1 if code is None else code


if __name__ == "__main__":
    django.setup()
    raise SystemExit(asyncio.run(hold(sys.argv[1], sys.argv[2])))
