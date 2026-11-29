"""Shared fixtures for the harness app tests."""

from __future__ import annotations

import io
import os
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from apps.harness.access.base import ExecResult, WorkspaceAccessor
from apps.harness.access.file_types import DirEntry, FileContent
from apps.harness.access.runner_accessor import RunnerAccessorError
from apps.harness.models import HarnessSession, ProviderConnection
from apps.harness.sessions.session_repository import HarnessSessionRepository
from apps.organizations.models import Organization
from apps.runners.tests.factories import create_workspace

# Allow sync ORM calls from async test functions (Django safety check).
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

def make_image(size: tuple[int, int] = (1, 1), *, format: str = "PNG") -> bytes:
    """Return a complete decodable image instead of a magic-byte stub."""
    output = io.BytesIO()
    Image.new("RGB", size, "white").save(output, format=format)
    return output.getvalue()


TINY_PNG = make_image()


@pytest.fixture
def organization(db) -> Organization:
    """Default organization for harness fixtures."""
    return Organization.objects.create(
        name=f"Harness Org {uuid.uuid4().hex[:6]}",
        slug=f"harness-org-{uuid.uuid4().hex[:10]}",
    )


@pytest.fixture
def provider_account_user(organization: Organization) -> Any:
    """An active administrator for provider-account and catalog tests."""
    from django.contrib.auth import get_user_model

    from apps.organizations.models import Membership, MembershipRole

    admin = get_user_model().objects.create_user(
        email=f"provider-admin-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    Membership.objects.create(
        user=admin, organization=organization, role=MembershipRole.ADMIN
    )
    return admin


@pytest.fixture
def provider_account_factory(
    organization: Organization,
    provider_account_user: Any,
) -> Callable[..., ProviderConnection]:
    """Create shared provider accounts through the current admin-owned API."""
    from apps.harness.provider_accounts.service import ProviderAccountService

    service = ProviderAccountService()

    def create(
        provider: str = "openrouter", **payload: Any
    ) -> ProviderConnection:
        defaults = {"api_key": "sk-test"} if provider == "openrouter" else {}
        return service.save_account(
            organization_id=organization.id,
            user=provider_account_user,
            provider=provider,
            payload={**defaults, **payload, "shared": True},
        )

    return create


class FakeAccessor(WorkspaceAccessor):
    """In-memory WorkspaceAccessor for tool tests (no network)."""

    def __init__(
        self,
        workspace_id: str = "ws-1",
        *,
        files: dict[str, bytes] | None = None,
        error: Exception | None = None,
        exec_result: ExecResult | None = None,
        desktop_result: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(workspace_id)
        self.files: dict[str, bytes] = dict(files or {})
        self.error = error
        self.exec_result = exec_result
        self.desktop_result = desktop_result
        self.written: dict[str, bytes] = {}
        self.exec_calls: list[tuple] = []
        self.desktop_calls: list[tuple] = []
        self.processes: dict[str, dict[str, Any]] = {}

    def _maybe_fail(self) -> None:
        if self.error is not None:
            raise self.error

    def _desktop_payload(
        self, action: str, args: dict[str, Any] | None
    ) -> dict[str, Any]:
        if self.desktop_result is not None:
            return dict(self.desktop_result)
        if action == "binding":
            return {
                "ok": True,
                "display": ":1",
                "xauthority": "/root/.Xauthority",
                "epoch": "epoch",
                "protocol_version": 2,
            }
        if action == "hold":
            return {
                "ok": True,
                "display": ":1",
                "port": 5900,
                "viewer": False,
                "computer_use": True,
            }
        if action == "release":
            return {
                "ok": True,
                "stopped": True,
                "process_alive": False,
                "viewer_held": False,
                "computer_use_active": False,
            }
        if action == "record_start":
            run_id = str((args or {}).get("run_id") or "run")
            path = f"/workspace/.opencuria/computeruse/{run_id}/session.mp4"
            self.files[path] = b"fake-mp4"
            return {"ok": True, "path": path, "run_id": run_id}
        if action == "record_stop":
            run_id = str((args or {}).get("run_id") or "run")
            path = f"/workspace/.opencuria/computeruse/{run_id}/session.mp4"
            return {"ok": True, "path": path}
        return {"ok": True}

    async def exec_wait(
        self,
        command,
        workdir="/workspace",
        env=None,
        timeout=None,
    ) -> ExecResult:
        """Return the canned result or run a tiny fake shell."""
        self._maybe_fail()
        self.exec_calls.append((command, workdir))
        if self.exec_result is not None:
            return self.exec_result
        text = command if isinstance(command, str) else " ".join(command)
        if "rg --files" in text or text.startswith("find "):
            paths = sorted(self.files)
            return ExecResult(exit_code=0, stdout="\n".join(paths))
        if "rg " in text or "grep " in text:
            return ExecResult(exit_code=0, stdout="")
        return ExecResult(exit_code=0, stdout="ok")

    async def read_file(self, path: str, max_size=None) -> FileContent:
        """Read from the in-memory file map."""
        self._maybe_fail()
        if path not in self.files:
            raise RunnerAccessorError(f"read_file failed: not found {path}")
        content = self.files[path]
        size = len(content)
        truncated = max_size is not None and size > int(max_size)
        shown = content[: int(max_size)] if truncated else content
        return FileContent(
            content=shown,
            size=size,
            truncated=truncated,
        )

    async def read_file_no_follow(self, path: str, max_size=None) -> FileContent:
        """Media-read counterpart for the in-memory fake (no symlinks exist)."""
        return await self.read_file(path, max_size)

    async def write_file(self, path: str, content: bytes, mode=0o644) -> None:
        """Write into the in-memory file map."""
        self._maybe_fail()
        self.files[path] = bytes(content)
        self.written[path] = bytes(content)

    async def list_dir(self, path: str) -> list[DirEntry]:
        """List files with the given prefix."""
        self._maybe_fail()
        prefix = path.rstrip("/") + "/"
        entries = []
        for full, content in sorted(self.files.items()):
            if full.startswith(prefix):
                rest = full[len(prefix) :]
                if "/" not in rest:
                    entries.append(
                        DirEntry(
                            name=rest,
                            path=full,
                            is_dir=False,
                            size=len(content),
                        )
                    )
        return entries

    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Return the canned desktop action result."""
        self._maybe_fail()
        self.desktop_calls.append((action, args, timeout))
        return self._desktop_payload(action, args or {})

    async def process_start(
        self,
        command: str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        name: str = "",
        *,
        session_id: str | None = None,
        kind: str = "persistent",
    ) -> dict[str, Any]:
        """Return a canned started-process record (upsert by name)."""
        self._maybe_fail()
        cleaned_name = (name or "").strip()
        cleaned_kind = (kind or "persistent").strip().lower() or "persistent"
        if cleaned_kind == "temp":
            if not (session_id or "").strip():
                from apps.harness.access.runner_accessor import (
                    RunnerAccessorError as _AccessorError,
                )

                raise _AccessorError("process_start failed: session required")
            for record in self.processes.values():
                if (
                    record.get("name") == cleaned_name
                    and record.get("kind") == "temp"
                    and str(record.get("session_id") or "") == session_id
                ):
                    run_count = int(record.get("run_count") or 1) + 1
                    record.update(
                        {
                            "command": command,
                            "workdir": workdir,
                            "pid": 1234 + run_count,
                            "log_path": (
                                "/workspace/.opencuria/processes/"
                                f"{record['process_id']}_r{run_count}.log"
                            ),
                            "status": "running",
                            "exit_code": None,
                            "run_count": run_count,
                        }
                    )
                    return dict(record)
            record = {
                "process_id": f"proc-{len(self.processes) + 1}",
                "workspace_id": self.workspace_id,
                "name": cleaned_name,
                "command": command,
                "workdir": workdir,
                "pid": 1234,
                "log_path": (
                    "/workspace/.opencuria/processes/"
                    f"proc-{len(self.processes) + 1}.log"
                ),
                "status": "running",
                "exit_code": None,
                "run_count": 1,
                "kind": "temp",
                "session_id": session_id,
            }
            self.processes[record["process_id"]] = record
            return dict(record)
        if cleaned_name:
            for record in self.processes.values():
                if record.get("name") == cleaned_name and record.get(
                    "kind", "persistent"
                ) == "persistent":
                    run_count = int(record.get("run_count") or 1) + 1
                    record.update(
                        {
                            "command": command,
                            "workdir": workdir,
                            "pid": 1234 + run_count,
                            "log_path": (
                                "/workspace/.opencuria/processes/"
                                f"{record['process_id']}_r{run_count}.log"
                            ),
                            "status": "running",
                            "exit_code": None,
                            "run_count": run_count,
                        }
                    )
                    return dict(record)
        record = {
            "process_id": f"proc-{len(self.processes) + 1}",
            "workspace_id": self.workspace_id,
            "name": cleaned_name,
            "command": command,
            "workdir": workdir,
            "pid": 1234,
            "log_path": (
                f"/workspace/.opencuria/processes/proc-{len(self.processes) + 1}.log"
            ),
            "status": "running",
            "exit_code": None,
            "run_count": 1,
            "kind": "persistent",
            "session_id": None,
        }
        self.processes[record["process_id"]] = record
        return dict(record)

    async def process_list(
        self, *, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return canned process records (own temps + persistent)."""
        self._maybe_fail()
        if not session_id:
            return [dict(record) for record in self.processes.values()]
        return [
            dict(record)
            for record in self.processes.values()
            if record.get("kind", "persistent") != "temp"
            or str(record.get("session_id") or "") == session_id
        ]

    def _resolve_process_record(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Resolve a canned record by id or exact name (temp scoped)."""
        key = (process_id or "").strip()
        if key in self.processes:
            record = self.processes[key]
            if record.get("kind") == "temp" and session_id is not None:
                if str(record.get("session_id") or "") != session_id:
                    raise RunnerAccessorError(
                        f"process lookup failed: unknown process {process_id}"
                    )
            return record
        cands = [
            record
            for record in self.processes.values()
            if record.get("name") == key
        ]
        if session_id is not None:
            for record in cands:
                if (
                    record.get("kind") == "temp"
                    and str(record.get("session_id") or "") == session_id
                ):
                    return record
        for record in cands:
            if record.get("kind", "persistent") != "temp":
                return record
        if cands and session_id is None:
            return cands[0]
        raise RunnerAccessorError(
            f"process lookup failed: unknown process {process_id}"
        )

    async def process_get(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Return one canned process record (id or name)."""
        self._maybe_fail()
        return dict(self._resolve_process_record(process_id, session_id=session_id))

    async def process_stop(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Mark a canned process record stopped (id or name)."""
        self._maybe_fail()
        record = self._resolve_process_record(process_id, session_id=session_id)
        record["status"] = "exited"
        record["exit_code"] = 0
        return dict(record)

    async def process_restart(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Restart a canned record: run_count+1, new pid/log (id or name)."""
        self._maybe_fail()
        record = self._resolve_process_record(process_id, session_id=session_id)
        run_count = int(record.get("run_count") or 1) + 1
        record.update(
            {
                "pid": 1234 + run_count,
                "log_path": (
                    "/workspace/.opencuria/processes/"
                    f"{record['process_id']}_r{run_count}.log"
                ),
                "status": "running",
                "exit_code": None,
                "run_count": run_count,
            }
        )
        return dict(record)

    async def process_delete(self, process_id: str) -> dict[str, Any]:
        """Delete a canned record (id or name)."""
        self._maybe_fail()
        record = self._resolve_process_record(process_id)
        removed = self.processes.pop(record["process_id"])
        return {"process_id": removed["process_id"], "deleted": True}

    async def open_process(self, command, workdir="/workspace", env=None, timeout=None):  # type: ignore[no-untyped-def]
        """Not supported by the in-memory fake (no runner transport)."""
        raise NotImplementedError("FakeAccessor does not support open_process")

    async def open_tcp(self, host, port, tls=False, server_hostname=None, timeout=None):  # type: ignore[no-untyped-def]
        """Not supported by the in-memory fake (no runner transport)."""
        raise NotImplementedError("FakeAccessor does not support open_tcp")


@pytest.fixture
def fake_accessor() -> FakeAccessor:
    """Default fake accessor with one text file."""
    return FakeAccessor(files={"/workspace/a.txt": b"hello\nworld\n"})


@pytest.fixture
def harness_workspace(db, organization):
    """A running runners.Workspace for harness persistence tests."""
    import uuid as _uuid

    from django.contrib.auth import get_user_model

    from apps.runners.enums import RunnerStatus, WorkspaceStatus
    from apps.runners.models import Runner
    from common.utils import hash_token

    user_model = get_user_model()
    user = user_model.objects.create_user(
        email=f"harness-{_uuid.uuid4().hex[:8]}@example.com",
        password="secret",
    )
    from apps.organizations.models import Membership, MembershipRole

    Membership.objects.create(
        user=user, organization=organization, role=MembershipRole.MEMBER
    )
    runner = Runner.objects.create(
        name="harness-runner",
        api_token_hash=hash_token(f"harness-{_uuid.uuid4().hex}"),
        status=RunnerStatus.ONLINE,
        sid=f"harness-sid-{_uuid.uuid4().hex[:8]}",
        organization=organization,
    )
    return create_workspace(
        runner=runner,
        name="Harness Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=user,
    )


@pytest.fixture
def harness_session(harness_workspace) -> HarnessSession:
    """A persisted session for tools that read or write session state."""
    return HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="Harness Session",
    )
