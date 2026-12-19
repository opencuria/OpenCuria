"""The backend starts the shared browser on the desktop through its launcher."""

from __future__ import annotations

import pytest
from typing_extensions import override

from apps.harness.access.base import ExecResult
from apps.harness.browser.shared import (
    CDP_PORT,
    SharedBrowserError,
    ensure_shared_browser,
)
from tests.apps.harness.support.fakes import FakeAccessor


class Launcher(FakeAccessor):
    """Records the environment commands run with."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exec_result=ExecResult(exit_code=exit_code))
        self.envs: list[object] = []

    @override
    def exec_wait(self, command, workdir="/workspace", env=None, timeout=None):
        self.envs.append(env)
        return super().exec_wait(command, workdir, env, timeout)


async def test_starts_the_launcher_on_the_desktop_display() -> None:
    accessor = Launcher(0)

    await ensure_shared_browser(accessor, {"DISPLAY": ":1", "XAUTHORITY": "/x"})

    assert accessor.exec_calls == [
        (["/usr/local/bin/opencuria-browser", "--ensure"], "/workspace")
    ]
    assert accessor.envs == [{"DISPLAY": ":1", "XAUTHORITY": "/x"}]
    assert CDP_PORT == 39222


async def test_a_browser_that_does_not_start_fails_with_advice() -> None:
    accessor = Launcher(1)

    with pytest.raises(SharedBrowserError, match="restart the desktop"):
        await ensure_shared_browser(accessor, {"DISPLAY": ":1"})
