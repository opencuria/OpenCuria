"""Attach to what an earlier process of the runner started in a guest."""

from __future__ import annotations

from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.managed_process import ProcessGoneError, ProcessState


async def attach_if_started(
    runtime: RuntimeBackend,
    instance_id: str,
    control_path: str,
    guest_token: dict[str, str] | None,
) -> ProcessHandle | None:
    """Attach to a process; None if its guest never got the start.

    Only the guest boot the start was meant for (*guest_token*) can tell: one
    that booted since then has forgotten everything of it.

    Raises:
        ProcessGoneError: It is over, or nobody can tell whether it ever ran.
    """
    try:
        return await runtime.attach_process(instance_id, control_path)
    except ProcessGoneError as gone:
        if gone.state.status != "absent":
            raise
        if await runtime.probe_managed_token(instance_id) != guest_token:
            raise ProcessGoneError(ProcessState("gone")) from gone
        return None
