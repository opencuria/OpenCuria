"""Fake workspace service and helpers for the harness handler tests."""

from __future__ import annotations

import base64
import os
import tempfile
import unittest
import uuid
from typing import Any
from unittest import mock
from unittest.mock import AsyncMock

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from tests.support.interface import make_interface


def replace_attribute(
    case: unittest.TestCase, target: object, name: str, value: object
) -> None:
    """Replace an attribute of a fake or the interface for the rest of the test."""
    patcher = mock.patch.object(target, name, value)
    patcher.start()
    case.addCleanup(patcher.stop)


class FakeHarnessService:
    """Minimal fake WorkspaceService for harness handler tests."""

    def __init__(self) -> None:
        self.exec_calls: list[dict[str, object]] = []
        self.list_calls: list[tuple[str, str]] = []
        self.find_calls: list[tuple[object, str, object]] = []
        self.read_calls: list[tuple[str, str, object]] = []
        self.write_calls: list[tuple[str, str, str, int]] = []
        self.file_access_calls: list[tuple[str, str, bool]] = []
        self.desktop_action_calls: list[tuple[object, str, object]] = []
        self.wait_result = (0, "out", "err")
        #: Editor reads and saves: awaited with the parsed arguments.
        self.read_editor = AsyncMock(return_value={"ok": True})
        self.save_editor = AsyncMock(return_value={"ok": True})
        # Mirror the manager surfaces used by the real WebSocket handlers.
        self.harness = self._FakeHarness(self)
        self.files = self._FakeFiles(self)
        self.desktop = self._FakeDesktop(self)

    class _FakeHarness:
        def __init__(self, outer: FakeHarnessService) -> None:
            self._outer = outer

        async def exec_harness_command(
            self, workspace_id, command, workdir="/workspace", env=None
        ):
            return await self._outer._exec_harness_command_impl(
                workspace_id, command, workdir=workdir, env=env
            )

    class _FakeFiles:
        def __init__(self, outer: FakeHarnessService) -> None:
            self._outer = outer

        async def read_file(
            self, workspace_id, path, max_size=None, *, allow_external=False
        ):
            return await self._outer._read_file_impl(
                workspace_id, path, max_size=max_size, allow_external=allow_external
            )

        async def write_file_content(
            self, workspace_id, path, content_b64, mode=0o644, *, allow_external=False
        ):
            return await self._outer._write_file_content_impl(
                workspace_id,
                path,
                content_b64,
                mode=mode,
                allow_external=allow_external,
            )

        async def list_files(self, workspace_id, path, *, allow_external=False):
            return await self._outer._list_files_impl(
                workspace_id, path, allow_external=allow_external
            )

        async def find_files(self, workspace_id, query="", limit=50):
            return await self._outer._find_files_impl(
                workspace_id, query=query, limit=limit
            )

        async def read_editor_file(self, workspace_id, path):
            return await self._outer.read_editor(workspace_id, path)

        async def save_editor_file(self, workspace_id, path, content, revision):
            return await self._outer.save_editor(workspace_id, path, content, revision)

    class _FakeDesktop:
        def __init__(self, outer: FakeHarnessService) -> None:
            self._outer = outer
            self._desktop_sessions: dict[object, Any] = {}
            self.epoch = "fake-desktop-epoch"

        async def desktop_action(self, workspace_id, action, args=None):
            return await self._outer._desktop_action_impl(workspace_id, action, args)

        def get_desktop_state_payload(self, workspace_id):
            return self._outer._get_desktop_state_payload_impl(workspace_id)

        def get_desktop_session(self, workspace_id):
            # Sessions as plain sentinels: identity comparison detects restarts.
            return self._desktop_sessions.get(workspace_id)

        def get_desktop_guest_ip(self, workspace_id):
            return "172.22.0.2"

        def get_desktop_network_name(self, workspace_id):
            return f"opencuria-ws-{workspace_id}"

    async def _desktop_action_impl(
        self, workspace_id, action, args: dict[str, Any] | None = None
    ):
        self.desktop_action_calls.append((workspace_id, action, args))
        args = args or {}
        if action == "binding":
            return {"ok": True, "display": ":1", "port": 6901}
        if action == "hold":
            # Hold installs a *new* session object (fresh Xvnc incarnation).
            # Tests asserting the idempotent hold path pre-seed the sentinel
            # and override desktop_action to skip this replacement.
            from unittest.mock import MagicMock

            fresh = MagicMock()
            fresh.port = 6901
            fresh.viewer_held = args.get("kind") == "viewer"
            fresh.computeruse_run_ids = (
                {args.get("run_id", "run-1")}
                if args.get("kind") == "computeruse"
                else set()
            )
            fresh.generation = (
                getattr(
                    self.desktop._desktop_sessions.get(workspace_id), "generation", 0
                )
                + 1
            )
            self.desktop._desktop_sessions[workspace_id] = fresh
            return {
                "ok": True,
                "display": ":1",
                "port": 6901,
                "viewer": fresh.viewer_held,
                "computer_use": bool(fresh.computeruse_run_ids),
                "mcp": False,
                "holder_count": int(fresh.viewer_held) + len(fresh.computeruse_run_ids),
                "generation": fresh.generation,
                "epoch": "fake-desktop-epoch",
            }
        if action == "release":
            session = self.desktop._desktop_sessions.get(workspace_id)
            generation = getattr(session, "generation", 1)
            if session is not None:
                if args.get("kind") == "viewer":
                    session.viewer_held = False
                elif args.get("kind") == "computeruse":
                    session.computeruse_run_ids.discard(args.get("run_id", "run-1"))
                process_alive = bool(session.viewer_held or session.computeruse_run_ids)
                if not process_alive:
                    self.desktop._desktop_sessions.pop(workspace_id, None)
                    session = None
            else:
                process_alive = False
            viewer = bool(session and session.viewer_held)
            runs = len(session.computeruse_run_ids) if session else 0
            return {
                "ok": True,
                "stopped": not process_alive,
                "process_alive": process_alive,
                "viewer": viewer,
                "viewer_held": viewer,
                "computer_use": bool(runs),
                "computer_use_active": bool(runs),
                "mcp": False,
                "holder_count": int(viewer) + runs,
                "generation": generation,
                "epoch": "fake-desktop-epoch",
            }
        if action == "record_start" and args and args.get("fail"):
            raise RuntimeError("Desktop session is not active")
        if action == "record_start" and args and args.get("path") == "/etc/passwd":
            raise ValueError("Path must be under /workspace")
        return {"ok": True, "action": action}

    def _get_desktop_state_payload_impl(self, workspace_id):
        session = self.desktop._desktop_sessions.get(workspace_id)
        if session is None:
            return None
        return {
            "workspace_id": str(workspace_id),
            "port": 6901,
            "guest_ip": "172.22.0.2",
            "viewer": session.viewer_held,
            "computer_use": bool(session.computeruse_run_ids),
            "mcp": False,
            "holder_count": int(session.viewer_held) + len(session.computeruse_run_ids),
            "generation": session.generation,
            "epoch": "fake-desktop-epoch",
        }

    async def _exec_harness_command_impl(
        self, workspace_id, command, workdir="/workspace", env=None
    ):
        self.exec_calls.append(
            {
                "workspace_id": workspace_id,
                "command": command,
                "workdir": workdir,
                "env": env,
            }
        )
        if workdir != "/workspace" and "evil" in str(workdir):
            raise ValueError("Path must be under /workspace")
        return self.wait_result

    @staticmethod
    def _is_external_path(path) -> bool:
        normalized = os.path.normpath(str(path))
        return normalized != "/workspace" and not normalized.startswith("/workspace/")

    async def _read_file_impl(
        self, workspace_id, path, max_size=None, *, allow_external=False
    ):
        self.read_calls.append((workspace_id, path, max_size))
        self.file_access_calls.append(("read", path, allow_external))
        if self._is_external_path(path) and not allow_external:
            raise ValueError("Path must be under /workspace")
        return {
            "content": base64.b64encode(b"hi").decode(),
            "size": 2,
            "truncated": False,
            "mime_type": "text/plain",
        }

    async def _write_file_content_impl(
        self, workspace_id, path, content_b64, mode=0o644, *, allow_external=False
    ):
        self.write_calls.append((workspace_id, path, content_b64, mode))
        self.file_access_calls.append(("write", path, allow_external))
        if self._is_external_path(path) and not allow_external:
            raise ValueError("Path must be under /workspace")

    async def _list_files_impl(self, workspace_id, path, *, allow_external=False):
        self.list_calls.append((workspace_id, path))
        self.file_access_calls.append(("list", path, allow_external))
        if self._is_external_path(path) and not allow_external:
            raise ValueError("Path must be under /workspace")
        return [
            {
                "name": "a.txt",
                "path": "/workspace/a.txt",
                "type": "file",
                "size": 2,
            }
        ]

    async def _find_files_impl(self, workspace_id, query="", limit=50):
        self.find_calls.append((workspace_id, query, limit))
        if ".." in str(query):
            raise ValueError("Invalid find query")
        return {
            "paths": [{"name": "a.txt", "path": "/workspace/a.txt"}],
            "truncated": False,
        }


def harness_interface(
    service: FakeHarnessService,
) -> tuple[WebSocketInterface, AsyncMock]:
    """Return the interface over *service* and the mock recording its emits."""
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    emit = AsyncMock()
    interface._sio.emit = emit
    return interface, emit


def harness_payload(
    workspace_id: uuid.UUID, request_id: str, **extra: object
) -> dict[str, object]:
    return {
        "workspace_id": str(workspace_id),
        "request_id": request_id,
        **extra,
    }
