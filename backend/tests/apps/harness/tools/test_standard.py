"""Tests for the standard file/shell/search tools."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from apps.harness.access.base import ExecResult, RunnerAccessorError
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.files import EditTool, ReadArgs, ReadTool, WriteTool
from apps.harness.tools.shell import (
    BASH_MAX_TIMEOUT,
    BashArgs,
    BashTool,
    GlobTool,
    GrepTool,
    ListTool,
)
from tests.apps.harness.fakes import FakeAccessor, make_image


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


async def test_read_happy_path(fake_accessor) -> None:
    """Read returns numbered file text with metadata (0-based)."""
    tool = ReadTool()
    result = await tool.execute({"path": "a.txt"}, _ctx(fake_accessor))
    assert result.output == "0: hello\n1: world"
    assert result.metadata["lines"] == 2
    assert tool.title(ReadArgs(path="a.txt")) == "Read a.txt"


async def test_read_line_range(fake_accessor) -> None:
    """Offset/limit slice the file lines, keeping 0-based numbers."""
    tool = ReadTool()
    result = await tool.execute(
        {"path": "/workspace/a.txt", "offset": 1, "limit": 1},
        _ctx(fake_accessor),
    )
    assert result.output == "1: world"


async def test_read_rejects_binary() -> None:
    """NUL bytes mark a file as binary and are rejected."""
    tool = ReadTool()
    accessor = FakeAccessor(files={"/workspace/b.bin": b"a\x00b"})
    with pytest.raises(ToolError, match="binary"):
        await tool.execute({"path": "/workspace/b.bin"}, _ctx(accessor))


async def test_read_image_detected_from_content_not_extension() -> None:
    """JPEG magic bytes with a .bin name return an image attachment."""

    from apps.harness.media.limits import MAX_MEDIA_INGEST_BYTES

    jpeg = make_image(image_format="JPEG")
    accessor = FakeAccessor(files={"/workspace/image.bin": jpeg})
    result = await ReadTool().execute({"path": "/workspace/image.bin"}, _ctx(accessor))
    assert result.output == "Image read successfully"
    assert result.truncated is False
    assert len(result.attachments) == 1
    attachment = result.attachments[0]
    assert attachment["type"] == "file"
    assert attachment["mime"] == "image/jpeg"
    assert attachment["filename"] == "image.bin"
    url = str(attachment["url"])
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == jpeg
    assert result.metadata["attachments"] == result.attachments
    assert result.metadata["mime"] == "image/jpeg"
    assert MAX_MEDIA_INGEST_BYTES == 20 * 1024 * 1024


async def test_read_pdf_happy_path() -> None:
    """%PDF magic bytes return a PDF attachment."""

    pdf = b"%PDF-1.4\n" + b"x" * 16
    accessor = FakeAccessor(files={"/workspace/doc.pdf": pdf})
    result = await ReadTool().execute({"path": "/workspace/doc.pdf"}, _ctx(accessor))
    assert result.output == "PDF read successfully"
    assert result.truncated is False
    assert result.attachments[0]["mime"] == "application/pdf"
    assert result.attachments[0]["filename"] == "doc.pdf"
    url = str(result.attachments[0]["url"])
    assert url.startswith("data:application/pdf;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == pdf
    assert result.metadata["attachments"] == result.attachments


async def test_read_image_over_ingestion_limit_returns_path() -> None:
    """Oversized images return a usable file reference without an attachment."""
    from apps.harness.access.file_types import FileContent
    from apps.harness.media.limits import MAX_MEDIA_INGEST_BYTES

    jpeg = b"\xff\xd8\xff" + b"x" * 8

    class _HugeAccessor(FakeAccessor):
        async def read_file(self, path: str, max_size=None) -> FileContent:
            full = self.files[path]
            size = MAX_MEDIA_INGEST_BYTES + 1
            shown = full[: int(max_size)] if max_size is not None else full
            return FileContent(content=shown, size=size, truncated=True)

    accessor = _HugeAccessor(files={"/workspace/big.png": jpeg})
    result = await ReadTool().execute({"path": "/workspace/big.png"}, _ctx(accessor))
    assert "/workspace/big.png" in result.output
    assert "Image not loaded" in result.output
    assert not result.attachments


async def test_read_paginates_large_file_instead_of_rejecting() -> None:
    """Files over the default page size return a continue hint, not an error."""
    tool = ReadTool()
    lines = [f"line-{i}" for i in range(3000)]
    accessor = FakeAccessor(files={"/workspace/big.py": ("\n".join(lines)).encode()})
    result = await tool.execute({"path": "/workspace/big.py"}, _ctx(accessor))
    assert "File too large" not in result.output
    assert "Use offset=" in result.output
    assert result.truncated is True
    assert result.output.startswith("0: line-0\n")
    next_offset = result.metadata["next_offset"]
    assert isinstance(next_offset, int)
    assert next_offset > 0
    page2 = await tool.execute(
        {"path": "/workspace/big.py", "offset": next_offset},
        _ctx(accessor),
    )
    assert f"{next_offset}: line-{next_offset}" in page2.output
    assert "0: line-0\n" not in page2.output


async def test_read_truncates_long_lines() -> None:
    """Lines longer than 2000 characters are clipped with a marker."""
    tool = ReadTool()
    accessor = FakeAccessor(files={"/workspace/min.js": ("y" * 5000).encode()})
    result = await tool.execute({"path": "/workspace/min.js"}, _ctx(accessor))
    assert "line truncated to 2000 chars" in result.output
    assert "y" * 2500 not in result.output.split("...", 1)[0]


async def test_read_runner_error_propagates() -> None:
    """Runner failures surface as ToolError."""
    tool = ReadTool()
    accessor = FakeAccessor(error=RunnerAccessorError("read_file failed"))
    with pytest.raises(ToolError, match="read_file failed"):
        await tool.execute({"path": "a.txt"}, _ctx(accessor))


async def test_read_miss_suggests_siblings() -> None:
    """A miss lists up to 3 same-directory basenames (permission edge)."""
    tool = ReadTool()
    accessor = FakeAccessor(
        files={
            "/workspace/notes.md": b"a",
            "/workspace/notice.txt": b"b",
            "/workspace/other.py": b"c",
        }
    )
    with pytest.raises(ToolError, match="Did you mean one of these"):
        await tool.execute({"path": "note.txt"}, _ctx(accessor))


class _UnlistableAccessor(FakeAccessor):
    """Reads miss and listing the directory fails with *error*."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.list_error = error

    async def list_dir(self, path: str):
        raise self.list_error


async def test_read_miss_without_listing_has_no_suggestions() -> None:
    """A directory the runner cannot list just reports the miss."""
    accessor = _UnlistableAccessor(RunnerAccessorError("list failed"))
    with pytest.raises(ToolError) as caught:
        await ReadTool().execute({"path": "note.txt"}, _ctx(accessor))
    assert "Did you mean" not in str(caught.value)


async def test_read_miss_does_not_hide_programming_errors() -> None:
    """Only workspace failures skip the suggestions; a bug surfaces."""
    accessor = _UnlistableAccessor(TypeError("bug"))
    with pytest.raises(TypeError, match="bug"):
        await ReadTool().execute({"path": "note.txt"}, _ctx(accessor))


async def test_write_happy_path(fake_accessor) -> None:
    """Write stores content through the accessor."""
    result = await WriteTool().execute(
        {"path": "new.txt", "content": "hi"}, _ctx(fake_accessor)
    )
    assert fake_accessor.files["/workspace/new.txt"] == b"hi"
    assert "Wrote" in result.output


async def test_write_refuses_truncated_existing_file() -> None:
    """A partial read cannot produce a misleading replacement diff."""
    from apps.harness.access.file_types import FileContent

    class TruncatedAccessor(FakeAccessor):
        async def read_file(self, path: str, max_size=None) -> FileContent:
            return FileContent(content=b"prefix", size=100, truncated=True)

    accessor = TruncatedAccessor(files={"/workspace/large.txt": b"x" * 100})
    with pytest.raises(ToolError, match="read was truncated"):
        await WriteTool().execute(
            {"path": "large.txt", "content": "replacement"}, _ctx(accessor)
        )
    assert accessor.written == {}


async def test_edit_happy_path(fake_accessor) -> None:
    """Exact single replacement rewrites the file."""
    result = await EditTool().execute(
        {
            "path": "a.txt",
            "old_string": "world",
            "new_string": "there",
        },
        _ctx(fake_accessor),
    )
    assert fake_accessor.files["/workspace/a.txt"] == b"hello\nthere\n"
    assert "1" in result.output


async def test_edit_refuses_truncated_existing_file() -> None:
    """An edit cannot use an incomplete file prefix as its current state."""
    from apps.harness.access.file_types import FileContent

    class TruncatedAccessor(FakeAccessor):
        async def read_file(self, path: str, max_size=None) -> FileContent:
            return FileContent(content=b"old", size=100, truncated=True)

    accessor = TruncatedAccessor(files={"/workspace/large.txt": b"x" * 100})
    with pytest.raises(ToolError, match="read was truncated"):
        await EditTool().execute(
            {"path": "large.txt", "old_string": "old", "new_string": "new"},
            _ctx(accessor),
        )
    assert accessor.written == {}


async def test_edit_no_match_fails(fake_accessor) -> None:
    """Missing old_string raises a ToolError."""
    with pytest.raises(ToolError, match="not found"):
        await EditTool().execute(
            {"path": "a.txt", "old_string": "zzz", "new_string": "y"},
            _ctx(fake_accessor),
        )


async def test_edit_ambiguous_without_replace_all() -> None:
    """Multiple hits require replace_all=true."""
    accessor = FakeAccessor(files={"/workspace/a.txt": b"a a a"})
    with pytest.raises(ToolError, match="replace_all"):
        await EditTool().execute(
            {"path": "a.txt", "old_string": "a", "new_string": "b"},
            _ctx(accessor),
        )
    result = await EditTool().execute(
        {
            "path": "a.txt",
            "old_string": "a",
            "new_string": "b",
            "replace_all": True,
        },
        _ctx(accessor),
    )
    assert accessor.files["/workspace/a.txt"] == b"b b b"
    assert "3" in result.output


async def test_bash_happy_path() -> None:
    """Bash returns combined output on exit 0."""
    accessor = FakeAccessor(
        exec_result=ExecResult(exit_code=0, stdout="out", stderr="err")
    )
    result = await BashTool().execute({"command": "echo hi"}, _ctx(accessor))
    assert result.output == "out\nerr"
    assert result.metadata["exit_code"] == 0


async def test_bash_nonzero_raises() -> None:
    """Non-zero exits raise ToolError with the output attached."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=2, stdout="o", stderr="e"))
    with pytest.raises(ToolError, match=r"exit.*2"):
        await BashTool().execute({"command": "false"}, _ctx(accessor))


def test_bash_timeout_rejects_above_max() -> None:
    """Timeouts above 20 minutes fail schema validation."""
    with pytest.raises(ValidationError):
        BashArgs(command="echo hi", timeout=BASH_MAX_TIMEOUT + 1)


async def test_bash_allowed_env_passes_through() -> None:
    """Benign env vars reach the accessor unchanged."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    result = await BashTool().execute(
        {"command": "echo hi", "env": {"FOO": "1", "MY_APP_X": "y"}},
        _ctx(accessor),
    )
    assert result.output == "ok"


async def test_bash_invalid_workdir_rejected() -> None:
    """A workdir with a newline is rejected before exec."""
    accessor = FakeAccessor()
    with pytest.raises(ToolError, match="Invalid workdir"):
        await BashTool().execute(
            {"command": "pwd", "workdir": "/srv\n"}, _ctx(accessor)
        )
    assert accessor.exec_calls == []


@pytest.mark.parametrize(
    "key", ["LD_PRELOAD", "PATH", "PYTHONPATH", "HOME", "ld_preload"]
)
async def test_bash_blocked_env_rejected(key: str) -> None:
    """Shell/runtime search-path overrides are blocked with a clear error."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    with pytest.raises(ToolError, match=key.split("_")[0]):
        await BashTool().execute(
            {"command": "echo hi", "env": {key: "evil"}}, _ctx(accessor)
        )
    assert accessor.exec_calls == []


def test_detect_external_directory_cases() -> None:
    """External paths gate; workspace paths and devices do not."""
    from apps.harness.tools.shell import detect_external_directory

    assert detect_external_directory("cat /etc/passwd") is True
    assert detect_external_directory("ls /workspace/foo") is False
    assert detect_external_directory("echo hi") is False
    assert detect_external_directory("cat /workspace/../etc/passwd") is True
    assert detect_external_directory("cat /dev/null < /workspace/a") is False
    assert detect_external_directory("") is False


async def test_glob_happy_path(fake_accessor) -> None:
    """Glob lists matching files via the fake find output."""
    result = await GlobTool().execute({"pattern": "**/*.txt"}, _ctx(fake_accessor))
    assert "/workspace/a.txt" in result.output


async def test_grep_happy_path() -> None:
    """Grep returns runner search lines."""
    accessor = FakeAccessor(
        exec_result=ExecResult(exit_code=0, stdout="/workspace/a.txt:1:hello")
    )
    result = await GrepTool().execute({"pattern": "hello"}, _ctx(accessor))
    assert "hello" in result.output
    external = await GrepTool().execute(
        {"pattern": "KEY", "path": "/etc"}, _ctx(accessor)
    )
    assert external.metadata["path"] == "/etc"


async def test_list_happy_path(fake_accessor) -> None:
    """List returns directory entries."""
    result = await ListTool().execute({"path": "/workspace"}, _ctx(fake_accessor))
    assert "file a.txt" in result.output
    assert result.metadata["count"] == 1


def test_detect_external_directory_windows_guest() -> None:
    """Windows drive/UNC paths outside C:\\workspace gate; MSYS aliases do not."""
    from apps.harness.access.guest import WINDOWS_GUEST
    from apps.harness.tools.shell import detect_external_directory

    def external(command: str) -> bool:
        return detect_external_directory(command, WINDOWS_GUEST)

    assert external('type "C:\\Users\\root\\.ssh\\id_rsa"') is True
    assert external("powershell.exe -c Get-Content D:/data/x") is True
    assert external("dir '\\\\server\\share\\x'") is True
    assert external('type "C:\\workspace\\..\\Windows\\win.ini"') is True
    assert external("cat /c/Users/root/.bashrc") is True
    assert external("cat /etc/passwd") is True
    assert external("ls /c/workspace/src") is False
    assert external('type "C:\\workspace\\src\\a.py"') is False
    assert external("cat c:/Workspace/a.py /workspace/b.py") is False
    assert external("git log --format=%H:%s") is False
    # Linux guests keep today's detection.
    assert detect_external_directory('type "C:\\Users\\root\\x"') is False
    assert detect_external_directory("ls /c/workspace/src") is True


def test_dispatcher_flags_windows_external_paths_for_the_guest() -> None:
    """The permission gate detects external paths with the run's guest."""
    from apps.harness.access.guest import WINDOWS_GUEST
    from apps.harness.tools.invocation import _detect_external_directory

    action = 'type "C:\\Users\\root\\x"'
    assert _detect_external_directory("bash", action, WINDOWS_GUEST) is True
    assert _detect_external_directory("process_start", action, WINDOWS_GUEST) is True
    assert _detect_external_directory("read", action, WINDOWS_GUEST) is False
    assert _detect_external_directory("bash", action) is False


def test_shell_permission_action_covers_workdir_and_env() -> None:
    """Rules for a bare command never cover another directory or environment."""
    from apps.harness.tools.shell import shell_permission_action

    assert shell_permission_action({"command": "git status"}) == "git status"
    assert (
        shell_permission_action({"command": "git status", "workdir": "/workspace/"})
        == "git status"
    )
    assert (
        shell_permission_action(
            {"command": "git status", "workdir": "/workspace/app"},
            cwd="/workspace/app",
        )
        == "git status"
    )
    assert (
        shell_permission_action({"command": "git status", "workdir": "/srv/repo x"})
        == "cd '/srv/repo x' && git status"
    )
    assert (
        shell_permission_action(
            {"command": "git status", "env": {"NODE_OPTIONS": "--require /x.js"}}
        )
        == "env NODE_OPTIONS='--require /x.js' git status"
    )


async def test_file_tools_map_windows_paths_on_windows_guests() -> None:
    """Read/write/edit/list accept C:\\workspace spellings on Windows guests."""
    from apps.harness.access.guest import WINDOWS_GUEST

    accessor = FakeAccessor(files={"/workspace/src/a.txt": b"hello\n"})
    accessor.guest = WINDOWS_GUEST
    ctx = _ctx(accessor)
    read = await ReadTool().execute({"path": "C:\\workspace\\src\\a.txt"}, ctx)
    assert read.metadata["path"] == "/workspace/src/a.txt"
    await WriteTool().execute({"path": "/c/workspace/b.txt", "content": "x"}, ctx)
    assert accessor.written["/workspace/b.txt"] == b"x"
    await EditTool().execute(
        {
            "path": "c:/workspace/src/a.txt",
            "old_string": "hello",
            "new_string": "bye",
        },
        ctx,
    )
    assert accessor.files["/workspace/src/a.txt"] == b"bye\n"
    listed = await ListTool().execute({"path": "C:\\workspace\\src"}, ctx)
    assert "a.txt" in listed.output


async def test_file_tools_reject_windows_paths_outside_the_workspace() -> None:
    """A Windows path outside C:\\workspace never reaches the runner."""
    from apps.harness.access.guest import WINDOWS_GUEST

    accessor = FakeAccessor(files={"/workspace/C:\\Users\\x": b"secret"})
    accessor.guest = WINDOWS_GUEST
    with pytest.raises(ValueError, match="outside /workspace"):
        await ReadTool().execute({"path": "C:\\Users\\x"}, _ctx(accessor))
    with pytest.raises(ValueError, match="outside /workspace"):
        await WriteTool().execute(
            {"path": "\\\\server\\share\\x", "content": "x"}, _ctx(accessor)
        )
    assert accessor.written == {}


async def test_bash_maps_windows_workdirs_on_windows_guests() -> None:
    """The bash workdir accepts the native workspace spelling."""
    from apps.harness.access.guest import WINDOWS_GUEST

    accessor = FakeAccessor()
    accessor.guest = WINDOWS_GUEST
    await BashTool().execute(
        {"command": "ls", "workdir": "C:\\workspace\\app"}, _ctx(accessor)
    )
    assert accessor.exec_calls[-1][1] == "/workspace/app"
    with pytest.raises(ToolError, match="Invalid workdir"):
        await BashTool().execute(
            {"command": "ls", "workdir": "C:\\Users"}, _ctx(accessor)
        )


def test_file_locks_fold_case_only_for_case_insensitive_guests() -> None:
    """Windows paths differing in case share one read-modify-write lock."""
    from apps.harness.tools.file_locks import get_lock

    assert get_lock("/workspace/A.txt") is not get_lock("/workspace/a.txt")
    assert get_lock("/workspace/B.txt", case_sensitive=False) is get_lock(
        "/workspace/b.txt", case_sensitive=False
    )


async def test_write_tool_emits_patch_metadata() -> None:
    """Write tool returns unified diff metadata."""
    accessor = FakeAccessor(files={"/workspace/a.txt": b"old\n"})
    tool = WriteTool()
    ctx = ToolContext(session_id="s", workspace_id="w", accessor=accessor)
    result = await tool.execute({"path": "a.txt", "content": "new\n"}, ctx)
    assert "unified_diff" in result.metadata
    assert "-old" in result.metadata["unified_diff"]
    assert "+new" in result.metadata["unified_diff"]
