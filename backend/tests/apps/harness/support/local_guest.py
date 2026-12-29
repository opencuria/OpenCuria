"""The programs of a workspace, run on a folder of this machine that stands for it."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

from typing_extensions import override

from apps.harness.access.base import ExecResult
from tests.apps.harness.support.fakes import FakeAccessor


async def run_in_guest(root: Path, command: Sequence[str]) -> ExecResult:
    """Run *command* as in a workspace that lies at *root*, and never beside it."""
    process = await asyncio.create_subprocess_exec(
        *(part.replace("/workspace", str(root)) for part in command),
        cwd=root,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await process.communicate()
    return ExecResult(
        exit_code=process.returncode or 0,
        stdout=out.replace(str(root).encode(), b"/workspace").decode(),
        stderr=err.decode(),
    )


class LocalGuest(FakeAccessor):
    """A workspace on this machine that runs programs to their end."""

    def __init__(self, root: Path) -> None:
        """Keep the workspace in the new folder *root*."""
        super().__init__()
        self.root = root
        root.mkdir(parents=True)

    def path(self, path: str) -> Path:
        """Return where *path* of the workspace lies on this machine."""
        if path != "/workspace" and not path.startswith("/workspace/"):
            return Path(path)
        return self.root / path.removeprefix("/workspace").lstrip("/")

    @override
    async def exec_wait(
        self,
        command: list[str] | str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        """Run the program there."""
        assert isinstance(command, list)
        return await run_in_guest(self.root, command)
