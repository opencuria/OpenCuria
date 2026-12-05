"""File service containment: traversal, symlink escapes, quoting, external paths."""

import base64
import io
import tarfile
import tempfile
import unittest
import uuid

import pytest

from src.config import RunnerSettings


class HarnessServiceSandboxTests(unittest.IsolatedAsyncioTestCase):
    async def test_write_file_content_rejects_traversal(self) -> None:
        from src.service import WorkspaceService

        service = WorkspaceService(
            runtime={}, settings=RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        with pytest.raises(ValueError, match="Path must be under /workspace"):
            await service.files.write_file_content(
                uuid.uuid4(), "/etc/passwd", base64.b64encode(b"x").decode()
            )

    async def test_file_manager_rejects_external_paths_by_default(self) -> None:
        from src.models import WorkspaceInfo
        from src.service import WorkspaceService

        class UnusedRuntime:
            async def exec_command_wait(
                self,
                instance_id,
                command,
                workdir=None,
                env=None,
                *,
                max_output: int,
            ):
                raise AssertionError(
                    "external paths must be rejected before runtime access"
                )

        workspace_id = uuid.uuid4()
        service = WorkspaceService(
            runtime=UnusedRuntime(),
            settings=RunnerSettings(state_dir=tempfile.mkdtemp()),
        )
        service.registry._cache[workspace_id] = WorkspaceInfo(
            workspace_id=workspace_id,
            instance_id="instance-1",
            status="running",
        )
        content = base64.b64encode(b"x").decode()

        for operation in (
            service.files.read_file(workspace_id, "/etc/passwd"),
            service.files.write_file_content(workspace_id, "/etc/passwd", content),
            service.files.list_files(workspace_id, "/etc"),
        ):
            with (
                self.subTest(operation=operation),
                pytest.raises(ValueError, match="Path must be under /workspace"),
            ):
                await operation

    def test_parse_exec_output_splits_streams(self) -> None:
        from src.services.harness_exec import HarnessExecService

        stdout_b64 = base64.b64encode(b"out").decode()
        stderr_b64 = base64.b64encode(b"err").decode()
        output = (
            f"OPENCURIA_STDOUT\n{stdout_b64}\nOPENCURIA_STDERR\n{stderr_b64}\nEXIT:0"
        )
        stdout, stderr = HarnessExecService._parse_harness_exec_output(output)
        assert (stdout, stderr) == ("out", "err")


class HarnessServiceQuoteInjectionTests(unittest.IsolatedAsyncioTestCase):
    """Quote-injection: a ``'`` in the path must not break shell quoting."""

    def _service(self) -> tuple:
        from src.models import WorkspaceInfo
        from src.service import WorkspaceService

        captured: list[list[str]] = []

        class FakeRuntime:
            async def exec_command_wait(
                self,
                instance_id,
                command,
                workdir=None,
                env=None,
                *,
                max_output: int,
            ):
                if command[:2] == ["realpath", "-m"]:
                    return 0, command[2] + "\n"
                captured.append(command)
                if command[:2] == ["sh", "-c"]:
                    return 0, "missing"
                if command[:2] == ["test", "-d"]:
                    return 1, ""
                return 0, ""

        runtime = FakeRuntime()
        service = WorkspaceService(
            runtime=runtime, settings=RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        workspace_id = uuid.uuid4()
        service.registry._cache[workspace_id] = WorkspaceInfo(
            workspace_id=workspace_id,
            instance_id="instance-1",
            status="running",
        )
        return service, captured, workspace_id

    async def test_read_file_quotes_single_quote_path(self) -> None:
        import shlex

        service, captured, workspace_id = self._service()
        evil = "/workspace/x'; touch /tmp/pwned; echo '"
        with pytest.raises((RuntimeError, FileNotFoundError)):
            await service.files.read_file(workspace_id, evil)
        shell_cmd = next(c[2] for c in captured if c[:2] == ["sh", "-c"])
        assert shlex.quote(evil) in shell_cmd
        assert "'x'; touch" not in shell_cmd.replace(shlex.quote(evil), "")


class HarnessServiceSymlinkEscapeTests(unittest.IsolatedAsyncioTestCase):
    """Symlink containment: realpath escapes fail closed with ValueError."""

    def _service(self, resolved: str):
        from src.models import WorkspaceInfo
        from src.service import WorkspaceService

        class FakeRuntime:
            def __init__(self) -> None:
                self.calls = 0
                self.commands: list[list[str]] = []
                self.archives: list[tuple[str, bytes]] = []

            async def exec_command_wait(
                self,
                instance_id,
                command,
                workdir=None,
                env=None,
                *,
                max_output: int,
            ):
                self.calls += 1
                self.commands.append(command)
                if command[:2] == ["realpath", "-m"]:
                    return 0, resolved + "\n"
                if command[0] == "find":
                    return 0, "f\t3\t/etc/target.txt\n"
                if command[0] == "sh" and "test -f" in command[2]:
                    return 0, "3\ntext/plain\nYWJj\n"
                return 0, ""

            async def put_archive(self, instance_id, path, archive):
                self.archives.append((path, archive))

        runtime = FakeRuntime()
        service = WorkspaceService(
            runtime=runtime, settings=RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        workspace_id = uuid.uuid4()
        service.registry._cache[workspace_id] = WorkspaceInfo(
            workspace_id=workspace_id,
            instance_id="instance-1",
            status="running",
        )
        return service, runtime, workspace_id

    async def test_read_file_rejects_symlink_escape(self) -> None:
        service, _runtime, workspace_id = self._service("/etc/shadow")
        with pytest.raises(ValueError, match="Path escapes /workspace"):
            await service.files.read_file(workspace_id, "/workspace/link")

    async def test_list_files_rejects_symlink_escape(self) -> None:
        service, _runtime, workspace_id = self._service("/etc")
        with pytest.raises(ValueError, match="Path escapes /workspace"):
            await service.files.list_files(workspace_id, "/workspace/link")

    async def test_write_file_content_rejects_symlink_escape(self) -> None:
        service, _runtime, workspace_id = self._service("/etc/cron.d/evil")
        with pytest.raises(ValueError, match="Path escapes /workspace"):
            await service.files.write_file_content(
                workspace_id,
                "/workspace/link",
                base64.b64encode(b"x").decode(),
            )

    async def test_external_and_symlink_paths_allowed_when_requested(self) -> None:
        """All file operations can use external paths only when opted in."""
        for requested_path in ("/etc/target.txt", "/workspace/link"):
            with self.subTest(path=requested_path):
                service, runtime, workspace_id = self._service("/etc/target.txt")
                manager = service.files
                encoded = base64.b64encode(b"written externally").decode()

                read_result = await manager.read_file(
                    workspace_id, requested_path, allow_external=True
                )
                listed = await manager.list_files(
                    workspace_id, requested_path, allow_external=True
                )
                await manager.write_file_content(
                    workspace_id,
                    requested_path,
                    encoded,
                    mode=0o600,
                    allow_external=True,
                )

                assert base64.b64decode(read_result["content"]) == b"abc"
                assert read_result["size"] == 3
                assert listed[0]["path"] == "/etc/target.txt"
                assert [
                    "find",
                    "/etc/target.txt",
                    "-maxdepth",
                    "1",
                    "-mindepth",
                    "1",
                    "-printf",
                    r"%y\t%s\t%p\n",
                ] in runtime.commands
                assert any(
                    command[0] == "sh" and "test -f /etc/target.txt" in command[2]
                    for command in runtime.commands
                )
                assert ["chmod", "600", "/etc/target.txt"] in runtime.commands
                assert ["mkdir", "-p", "/etc"] in runtime.commands
                assert len(runtime.archives) == 1
                archive_path, archive_data = runtime.archives[0]
                assert archive_path == "/etc"
                with tarfile.open(
                    fileobj=io.BytesIO(archive_data), mode="r:"
                ) as archive:
                    member = archive.getmember("target.txt")
                    assert archive.extractfile(member).read() == b"written externally"
