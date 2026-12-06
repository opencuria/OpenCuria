import asyncio
import tempfile
import unittest
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.base import GuestCommand
from src.service import WorkspaceService
from src.services.sessions.desktop.lease_store import LeaseIntent
from tests.support.interface import make_interface
from tests.support.mocks import mocked
from tests.support.runtime import FakeRuntime


class _Runtime(FakeRuntime):
    def __init__(self) -> None:
        self.commands = AsyncMock(return_value=(0, "snapshot"))

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return await self.commands(instance_id, command.argv)


class DesktopClipboardSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runtime = _Runtime()
        self.state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.state_dir.cleanup)
        self.service = WorkspaceService(
            self.runtime,
            RunnerSettings(state_dir=self.state_dir.name),
        )
        self.service.configure_desktop_leases(self.state_dir.name, "clipboard-epoch")
        self.workspace_id = uuid.uuid4()
        self.service.registry._cache[self.workspace_id] = WorkspaceInfo(
            self.workspace_id,
            "guest",
            "running",
        )
        self.service.desktop._is_desktop_session_live = AsyncMock(return_value=True)
        self.service.desktop._exec_desktop_shell = AsyncMock(
            return_value=(0, "fresh unicode 🧪")
        )

    async def test_default_read_preserves_existing_snapshot_operation(self):
        result = await self.service.desktop.read_desktop_clipboard(self.workspace_id)
        assert result == "snapshot"
        assert self.runtime.commands.await_args is not None
        args = self.runtime.commands.await_args.args
        assert "xclip -selection clipboard -o" in args[1][2]
        mocked(self.service.desktop._exec_desktop_shell).assert_not_awaited()

    async def test_selection_copy_uses_bounded_local_python_and_returns_fresh_text(
        self,
    ):
        result = await self.service.desktop.read_desktop_clipboard(
            self.workspace_id, copy_selection=True, shift=True
        )
        assert result == "fresh unicode 🧪"
        mocked(self.service.desktop._exec_desktop_shell).assert_awaited_once()
        shell = mocked(self.service.desktop._exec_desktop_shell).await_args
        assert shell is not None
        command = shell.args[1]
        assert "timeout --signal=TERM 2.5s python3 -c" in command
        assert command.endswith(" shift")
        assert "apt-get" not in command

    async def test_invalid_argument_types_and_shift_without_copy_fail_closed(self):
        cases: tuple[dict[str, Any], ...] = (
            {"copy_selection": 1},
            {"copy_selection": True, "shift": 1},
            {"shift": True},
        )
        for kwargs in cases:
            with (
                self.subTest(kwargs=kwargs),
                pytest.raises(
                    ValueError, match=r"must be a boolean|shift requires copy_selection"
                ),
            ):
                await self.service.desktop.read_desktop_clipboard(
                    self.workspace_id, **kwargs
                )
        mocked(self.service.desktop._exec_desktop_shell).assert_not_awaited()

    async def test_unactivated_agent_and_computeruse_leases_block_keyboard(self):
        for kind in ("agent", "computeruse"):
            with self.subTest(kind=kind):
                await self.service.desktop.lease_store.reserve(
                    LeaseIntent(
                        str(self.workspace_id),
                        "guest",
                        f"{kind}-lease",
                        kind,
                        f"{kind}-run",
                        "epoch",
                        1,
                    ),
                    180,
                )
                with pytest.raises(RuntimeError, match="during computer use"):
                    await self.service.desktop.read_desktop_clipboard(
                        self.workspace_id, copy_selection=True
                    )
        mocked(self.service.desktop._exec_desktop_shell).assert_not_awaited()

    async def test_guest_failure_and_outer_timeout_are_generic(self):
        mocked(self.service.desktop._exec_desktop_shell).return_value = (
            1,
            "previous clipboard secret",
        )
        with pytest.raises(
            RuntimeError, match="Failed to copy desktop selection"
        ) as exc:
            await self.service.desktop.read_desktop_clipboard(
                self.workspace_id, copy_selection=True
            )
        assert "secret" not in str(exc.value)

        async def hang(*args):
            await asyncio.sleep(4)

        mocked(self.service.desktop._exec_desktop_shell).side_effect = hang
        with pytest.raises(RuntimeError, match="Failed to copy desktop selection"):
            await self.service.desktop.read_desktop_clipboard(
                self.workspace_id, copy_selection=True
            )

    async def test_capture_admission_rejects_copy_without_keyboard_input(self):
        self.service.capture_fence._capturing.add(self.workspace_id)
        try:
            with pytest.raises(RuntimeError, match="capturing"):
                await self.service.desktop.read_desktop_clipboard(
                    self.workspace_id, copy_selection=True
                )
        finally:
            self.service.capture_fence._capturing.discard(self.workspace_id)
        mocked(self.service.desktop._exec_desktop_shell).assert_not_awaited()


class _Desktop:
    def __init__(self):
        self.read_desktop_clipboard = AsyncMock(return_value="fresh")


class _Service:
    def __init__(self):
        self.desktop = _Desktop()


class ClipboardReadRpcTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.service = _Service()
        self.interface = make_interface(
            self.service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        self.handler = self.interface._sio.handlers["/"]["desktop:clipboard_read"]
        self.workspace_id = uuid.uuid4()

    async def test_plain_read_passes_no_options(self):
        result = await self.handler({"workspace_id": str(self.workspace_id)})
        assert result == {"ok": True, "text": "fresh"}
        self.service.desktop.read_desktop_clipboard.assert_awaited_once_with(
            self.workspace_id
        )

    async def test_selection_options_are_strict_and_shift_requires_copy(self):
        result = await self.handler(
            {
                "workspace_id": str(self.workspace_id),
                "copy_selection": True,
                "shift": True,
            }
        )
        assert result == {"ok": True, "text": "fresh"}
        self.service.desktop.read_desktop_clipboard.assert_awaited_once_with(
            self.workspace_id, copy_selection=True, shift=True
        )

        for extra in (
            {"copy_selection": 1},
            {"copy_selection": True, "shift": "true"},
            {"shift": True},
        ):
            self.service.desktop.read_desktop_clipboard.reset_mock()
            result = await self.handler(
                {"workspace_id": str(self.workspace_id), **extra}
            )
            assert not result["ok"]
            self.service.desktop.read_desktop_clipboard.assert_not_awaited()
