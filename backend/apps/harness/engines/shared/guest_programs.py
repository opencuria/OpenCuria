"""Run a standalone Python program on files in the workspace of a chat."""

from __future__ import annotations

from apps.harness.access.base import WorkspaceAccessor

_TIMEOUT = 60.0


async def run_guest_program(
    accessor: WorkspaceAccessor, program: str, action: str, *args: str
) -> str:
    """Run one *action* of *program* in the workspace and return what it prints.

    Raises:
        RuntimeError: When it failed; what it reported may quote the chat.
    """
    result = await accessor.exec_wait(
        ["python3", "-I", "-c", program, action, *args], timeout=_TIMEOUT
    )
    if result.exit_code:
        raise RuntimeError(f"A program on the files of a chat failed: {action}")
    return result.stdout.strip()
