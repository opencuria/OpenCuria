"""Tests for the standard file/shell/search tools."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from apps.harness.access.base import ExecResult
from apps.harness.access.runner_accessor import RunnerAccessorError
from apps.harness.tests.conftest import TINY_PNG, FakeAccessor, make_image
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.files import EditTool, ReadArgs, ReadTool, WriteTool
from apps.harness.tools.shell import (
    BASH_DEFAULT_TIMEOUT,
    BASH_MAX_TIMEOUT,
    BashArgs,
    BashTool,
    GlobTool,
    GrepTool,
    ListTool,
    truncate_output,
)
from apps.harness.tools.subagents import TaskTool


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


async def test_default_registry_has_standard_tools_plus_webfetch() -> None:
    """The default registry exposes all standard tools."""
    registry = default_tool_registry()
    assert registry.names() == [
        "read",
        "write",
        "edit",
        "bash",
        "glob",
        "grep",
        "list",
        "todowrite",
        "question",
        "task",
        "webfetch",
        "process_start",
        "process_list",
        "process_get",
        "process_stop",
        "process_restart",
        "process_delete",
    ]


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
    import base64

    from apps.harness.media.limits import MAX_MEDIA_INGEST_BYTES

    jpeg = make_image(format="JPEG")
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


async def test_read_png_happy_path() -> None:
    """PNG magic bytes return an image attachment."""
    import base64

    png = TINY_PNG
    accessor = FakeAccessor(files={"/workspace/cat.png": png})
    result = await ReadTool().execute({"path": "/workspace/cat.png"}, _ctx(accessor))
    assert result.output == "Image read successfully"
    assert result.truncated is False
    assert result.attachments[0]["mime"] == "image/png"
    url = str(result.attachments[0]["url"])
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == png


async def test_read_pdf_happy_path() -> None:
    """%PDF magic bytes return a PDF attachment."""
    import base64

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
        async def read_file(  # type: ignore[override]
            self, path: str, max_size=None
        ) -> FileContent:
            full = self.files[path]
            size = MAX_MEDIA_INGEST_BYTES + 1
            shown = full[: int(max_size)] if max_size is not None else full
            return FileContent(content=shown, size=size, truncated=True)

    accessor = _HugeAccessor(files={"/workspace/big.png": jpeg})
    result = await ReadTool().execute({"path": "/workspace/big.png"}, _ctx(accessor))
    assert "/workspace/big.png" in result.output
    assert "Image not loaded" in result.output
    assert not result.attachments


async def test_read_unsupported_image_mime_falls_through_to_text() -> None:
    """BMP bytes (unsupported) are read as text, not attachments."""
    tool = ReadTool()
    accessor = FakeAccessor(files={"/workspace/photo.bmp": b"BM text content"})
    result = await tool.execute({"path": "/workspace/photo.bmp"}, _ctx(accessor))
    assert result.attachments == []
    assert "BM text content" in result.output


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
    assert isinstance(next_offset, int) and next_offset > 0
    page2 = await tool.execute(
        {"path": "/workspace/big.py", "offset": next_offset},
        _ctx(accessor),
    )
    assert f"{next_offset}: line-{next_offset}" in page2.output
    assert "0: line-0\n" not in page2.output


async def test_read_caps_page_bytes_with_continue_hint() -> None:
    """A byte-heavy page is capped at 50 KB, not rejected."""
    tool = ReadTool()
    chunk = "x" * 2000
    body = "\n".join(chunk for _ in range(30))
    accessor = FakeAccessor(files={"/workspace/wide.py": body.encode()})
    result = await tool.execute({"path": "/workspace/wide.py"}, _ctx(accessor))
    assert "File too large" not in result.output
    assert "Output capped at 50 KB" in result.output
    assert "Use offset=" in result.output
    preview = result.output.split("\n\n(", 1)[0]
    assert len(preview.encode("utf-8")) <= 50 * 1024


async def test_read_truncates_long_lines() -> None:
    """Lines longer than 2000 characters are clipped with a marker."""
    tool = ReadTool()
    accessor = FakeAccessor(files={"/workspace/min.js": ("y" * 5000).encode()})
    result = await tool.execute({"path": "/workspace/min.js"}, _ctx(accessor))
    assert "line truncated to 2000 chars" in result.output
    assert "y" * 2500 not in result.output.split("...", 1)[0]


async def test_read_offset_out_of_range() -> None:
    """Offsets past the last line raise ToolError."""
    tool = ReadTool()
    accessor = FakeAccessor(files={"/workspace/a.txt": b"hello\nworld"})
    with pytest.raises(ToolError, match="out of range"):
        await tool.execute({"path": "/workspace/a.txt", "offset": 5}, _ctx(accessor))


async def test_read_external_env_file() -> None:
    """Read can fetch an external secret file via the accessor."""
    accessor = FakeAccessor(files={"/etc/app.env": b"KEY=value"})
    result = await ReadTool().execute({"path": "/etc/app.env"}, _ctx(accessor))
    assert result.output == "0: KEY=value"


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


async def test_read_miss_without_siblings_has_no_suggestion() -> None:
    """A miss in an empty directory stays a plain not-found error."""
    tool = ReadTool()
    accessor = FakeAccessor(files={})
    with pytest.raises(ToolError, match="not found"):
        await tool.execute({"path": "missing.txt"}, _ctx(accessor))


async def test_write_happy_path(fake_accessor) -> None:
    """Write stores content through the accessor."""
    result = await WriteTool().execute(
        {"path": "new.txt", "content": "hi"}, _ctx(fake_accessor)
    )
    assert fake_accessor.files["/workspace/new.txt"] == b"hi"
    assert "Wrote" in result.output


async def test_write_external_path(fake_accessor) -> None:
    """Write resolves traversing relative paths and forwards absolute ones."""
    await WriteTool().execute(
        {"path": "../evil.txt", "content": "x"}, _ctx(fake_accessor)
    )
    assert fake_accessor.written["/evil.txt"] == b"x"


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


async def test_write_runner_error_propagates() -> None:
    """Runner write failures surface as ToolError."""
    accessor = FakeAccessor(error=RunnerAccessorError("write failed"))
    with pytest.raises(ToolError, match="write failed"):
        await WriteTool().execute({"path": "a.txt", "content": "x"}, _ctx(accessor))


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


async def test_edit_external_path() -> None:
    """Edit changes existing files outside /workspace."""
    accessor = FakeAccessor(files={"/etc/x": b"a"})
    await EditTool().execute(
        {"path": "/etc/x", "old_string": "a", "new_string": "b"}, _ctx(accessor)
    )
    assert accessor.written["/etc/x"] == b"b"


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
    with pytest.raises(ToolError, match="exit.*2"):
        await BashTool().execute({"command": "false"}, _ctx(accessor))


async def test_bash_timeout_propagates() -> None:
    """Accessor timeouts surface as ToolError."""
    accessor = FakeAccessor(error=TimeoutError("slow"))
    with pytest.raises(ToolError, match="timed out"):
        await BashTool().execute({"command": "sleep 9"}, _ctx(accessor))


def test_bash_timeout_defaults_to_three_minutes() -> None:
    """Omitted timeout uses the 3-minute default."""
    args = BashArgs(command="echo hi")
    assert args.timeout == BASH_DEFAULT_TIMEOUT == 180.0


def test_bash_timeout_accepts_twenty_minute_max() -> None:
    """The agent may request the 20-minute ceiling."""
    args = BashArgs(command="echo hi", timeout=BASH_MAX_TIMEOUT)
    assert args.timeout == 1200.0


def test_bash_timeout_rejects_above_max() -> None:
    """Timeouts above 20 minutes fail schema validation."""
    with pytest.raises(ValidationError):
        BashArgs(command="echo hi", timeout=BASH_MAX_TIMEOUT + 1)


async def test_bash_runner_error_propagates() -> None:
    """Runner errors surface as ToolError."""
    accessor = FakeAccessor(error=RunnerAccessorError("exec failed"))
    with pytest.raises(ToolError, match="exec failed"):
        await BashTool().execute({"command": "ls"}, _ctx(accessor))


async def test_bash_allowed_env_passes_through() -> None:
    """Benign env vars reach the accessor unchanged."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    result = await BashTool().execute(
        {"command": "echo hi", "env": {"FOO": "1", "MY_APP_X": "y"}},
        _ctx(accessor),
    )
    assert result.output == "ok"


async def test_bash_empty_env_ok() -> None:
    """Missing/empty env is treated as {} and executes normally."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    result = await BashTool().execute({"command": "echo hi"}, _ctx(accessor))
    assert result.output == "ok"


async def test_bash_external_workdir_allowed() -> None:
    """workdir outside /workspace is forwarded to the accessor."""
    accessor = FakeAccessor(exec_result=ExecResult(exit_code=0, stdout="ok", stderr=""))
    result = await BashTool().execute(
        {"command": "pwd", "workdir": "/tmp"}, _ctx(accessor)
    )
    assert result.output == "ok"
    assert accessor.exec_calls[0][1] == "/tmp"


async def test_bash_invalid_workdir_rejected() -> None:
    """A workdir with a newline is rejected before exec."""
    accessor = FakeAccessor()
    with pytest.raises(ToolError, match="Invalid workdir"):
        await BashTool().execute(
            {"command": "pwd", "workdir": "/tmp\n"}, _ctx(accessor)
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


def test_truncate_output_caps_lines_and_bytes() -> None:
    """Truncation keeps output within OpenCode-style limits."""
    text = "\n".join(f"line-{i}" for i in range(3000))
    clipped, truncated = truncate_output(text)
    assert truncated is True
    assert len(clipped.splitlines()) == 2000
    clipped2, truncated2 = truncate_output("short")
    assert (clipped2, truncated2) == ("short", False)


async def test_glob_happy_path(fake_accessor) -> None:
    """Glob lists matching files via the fake find output."""
    result = await GlobTool().execute({"pattern": "**/*.txt"}, _ctx(fake_accessor))
    assert "/workspace/a.txt" in result.output


async def test_glob_external_path(fake_accessor) -> None:
    """Glob searches directories outside /workspace."""
    result = await GlobTool().execute(
        {"pattern": "**", "path": "/etc"}, _ctx(fake_accessor)
    )
    assert result.metadata["path"] == "/etc"
    assert "rg --files /etc" in fake_accessor.exec_calls[-1][0]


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


async def test_grep_runner_error_propagates() -> None:
    """Runner failures surface as ToolError."""
    accessor = FakeAccessor(error=RunnerAccessorError("grep failed"))
    with pytest.raises(ToolError, match="grep failed"):
        await GrepTool().execute({"pattern": "x"}, _ctx(accessor))


async def test_list_happy_path(fake_accessor) -> None:
    """List returns directory entries."""
    result = await ListTool().execute({"path": "/workspace"}, _ctx(fake_accessor))
    assert "file a.txt" in result.output
    assert result.metadata["count"] == 1


async def test_list_external_path() -> None:
    """List returns entries in directories outside /workspace."""
    accessor = FakeAccessor(files={"/etc/app.env": b"secret"})
    result = await ListTool().execute({"path": "/etc"}, _ctx(accessor))
    assert "file app.env" in result.output


async def test_task_tool_without_wiring_rejected(fake_accessor) -> None:
    """TaskTool requires the persistent service callback in its context."""
    ctx = _ctx(fake_accessor)
    with pytest.raises(ToolError) as raised:
        await TaskTool().execute({"description": "d", "prompt": "p"}, ctx)
    assert str(raised.value) == (
        "Subagent execution is not wired (no run_subagent in ToolContext)."
    )


async def test_read_missing_file_is_tool_error(fake_accessor) -> None:
    """Unknown files raise ToolError (runner 404 propagated)."""
    with pytest.raises(ToolError, match="not found"):
        await ReadTool().execute({"path": "missing.txt"}, _ctx(fake_accessor))


def test_base64_roundtrip_helper() -> None:
    """Sanity: runner file payloads survive base64 transport."""
    assert base64.b64decode(base64.b64encode(b"hi")) == b"hi"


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
        shell_permission_action({"command": "git status", "workdir": "/tmp/repo x"})
        == "cd '/tmp/repo x' && git status"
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
