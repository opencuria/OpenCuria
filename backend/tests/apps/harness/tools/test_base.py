"""Tests for harness tool ABC and registry."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from apps.harness.tools.base import (
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
)
from tests.apps.harness.support.fakes import FakeAccessor


class _Args(BaseModel):
    """Args for the dummy tool."""

    text: str = Field(default="hi")


class _DummyTool(Tool[_Args]):
    """Minimal tool for registry tests."""

    name = "dummy"
    description = "Dummy tool."
    args_schema = _Args
    permission_key = "dummy"

    def title(self, args: _Args, /) -> str:
        """Return a static title."""
        return "Dummy"

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        """Echo the text argument."""
        return ToolResult(output=self.coerce_args(args).text)


def _ctx(accessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


def test_registry_register_get_list_names(fake_accessor) -> None:
    """Tools register, resolve, list and report names."""
    registry = ToolRegistry()
    tool = _DummyTool()
    registry.register(tool)
    assert registry.get("dummy") is tool
    assert registry.get("DUMMY") is tool
    assert registry.names() == ["dummy"]
    assert registry.list() == [tool]
    assert "dummy" in registry
    assert "nope" not in registry
    assert 123 not in registry


def test_registry_rejects_empty_and_duplicate_names() -> None:
    """Empty names and duplicates are rejected."""
    registry = ToolRegistry()
    nameless = _DummyTool()
    nameless.name = "  "
    with pytest.raises(ValueError, match="non-empty name"):
        registry.register(nameless)
    registry.register(_DummyTool())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(_DummyTool())


async def test_registry_execute_validates_and_runs(fake_accessor) -> None:
    """execute() validates dict args and returns the tool result."""
    registry = ToolRegistry()
    registry.register(_DummyTool())
    result = await registry.execute("dummy", {"text": "hello"}, _ctx(fake_accessor))
    assert result.output == "hello"


async def test_registry_bash_tail_spills_full_output(fake_accessor) -> None:
    """Bash (tail) spills the full output and hints at the spill path."""
    big = "\n".join(f"line-{i}" for i in range(2100))

    class _Bashish(_DummyTool):
        name = "bashish"
        truncate_direction = "tail"

        async def execute(self, args, ctx):
            return ToolResult(output=big)

    registry = ToolRegistry()
    registry.register(_Bashish())
    result = await registry.execute("bashish", {}, _ctx(fake_accessor))
    assert result.truncated is True
    assert result.output.startswith("...")
    assert "Full output: /workspace/.opencuria/tool-output/" in result.output
    assert result.metadata["output_path"].startswith(
        "/workspace/.opencuria/tool-output/"
    )
    assert result.metadata["output_path"].endswith(".log")
    assert fake_accessor.files[result.metadata["output_path"]].decode() == big


async def test_registry_head_default_spills_with_suffix_hint(fake_accessor) -> None:
    """Head tools spill with a suffix hint and truncated metadata."""
    from apps.harness.tools.truncate import MAX_BYTES as _MAX_BYTES

    big = "y" * (_MAX_BYTES + 100)

    class _Headish(_DummyTool):
        name = "headish"

        async def execute(self, args, ctx):
            return ToolResult(output=big)

    registry = ToolRegistry()
    registry.register(_Headish())
    result = await registry.execute("headish", {}, _ctx(fake_accessor))
    assert result.truncated is True
    assert "\n\nFull output: /workspace/.opencuria/tool-output/" in result.output
    assert result.metadata["truncated"] is True
    assert ".log" in result.metadata["output_path"]


async def test_registry_spill_failure_does_not_break_tool(fake_accessor) -> None:
    """Write failures during spill are swallowed; the preview survives."""
    big = "q" * 60000

    class _FailSpill(_DummyTool):
        name = "failspill"

        async def execute(self, args, ctx):
            return ToolResult(output=big)

    class _BrokenAccessor(FakeAccessor):
        async def write_file(self, path, content, mode=0o644):
            raise RuntimeError("disk gone")

    from apps.harness.tools.base import ToolContext

    registry = ToolRegistry()
    registry.register(_FailSpill())
    ctx = ToolContext(session_id="s", workspace_id="w", accessor=_BrokenAccessor())
    result = await registry.execute("failspill", {}, ctx)
    assert result.truncated is True
    assert "Full output:" not in result.output
    assert "output_path" not in result.metadata


async def test_registry_no_spill_when_not_truncated(fake_accessor) -> None:
    """Small outputs never touch the accessor's write path."""
    registry = ToolRegistry()
    registry.register(_DummyTool())
    before = dict(fake_accessor.files)
    result = await registry.execute("dummy", {"text": "hi"}, _ctx(fake_accessor))
    assert result.truncated is False
    assert fake_accessor.files == before


class _Leaky(Tool[_Args]):
    """Shows a secret in every part of its result, or fails with it."""

    name = "leaky"
    description = "Leaks."
    args_schema = _Args

    def __init__(self, *, fail: Exception | None = None) -> None:
        self.fail = fail

    async def execute(
        self, args: BaseModel | dict[str, Any], ctx: ToolContext
    ) -> ToolResult:
        if self.fail is not None:
            raise self.fail
        import base64

        text = base64.b64encode(b"hunter2-pass in a file").decode()
        return ToolResult(
            output='textbox "Password": hunter2-pass' + "\n" * 2 + "x" * 60_000,
            metadata={"snapshot": ["hunter2-pass"], "count": 1},
            attachments=[
                {
                    "type": "file",
                    "mime": "text/plain",
                    "url": f"data:text/plain;base64,{text}",
                },
                {
                    "type": "file",
                    "mime": "image/png",
                    "url": "data:image/png;base64,aHVudGVyMi1wYXNz",
                },
            ],
            content=[
                {"type": "text", "text": "hunter2-pass"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AAAA"},
                },
            ],
        )


async def test_registry_strips_run_secrets_from_results_before_spilling(
    fake_accessor,
) -> None:
    import base64

    registry = ToolRegistry()
    registry.register(_Leaky())

    async def secrets() -> list[str]:
        return ["hunter2-pass"]

    registry.secrets = secrets
    ctx = ToolContext(session_id="s", workspace_id="w", accessor=fake_accessor)

    result = await registry.execute("leaky", {}, ctx)

    assert "hunter2-pass" not in result.output
    assert result.output.startswith('textbox "Password": [redacted]')
    assert result.metadata["snapshot"] == ["[redacted]"]
    assert result.metadata["count"] == 1
    assert result.content is not None
    assert result.content[0] == {"type": "text", "text": "[redacted]"}
    assert result.content[1]["type"] == "image_url"
    text = result.attachments[0]["url"].split(",", 1)[1]
    assert base64.b64decode(text) == b"[redacted] in a file"
    # Images cannot be redacted and stay as they are.
    assert result.attachments[1]["url"].endswith("aHVudGVyMi1wYXNz")
    spilled = b"".join(fake_accessor.written.values())
    assert b"hunter2-pass" not in spilled
    assert b"[redacted]" in spilled


async def test_registry_strips_run_secrets_from_errors(fake_accessor) -> None:
    from apps.harness.tools.base import ToolError

    async def secrets() -> list[str]:
        return ["hunter2-pass"]

    ctx = ToolContext(session_id="s", workspace_id="w", accessor=fake_accessor)
    for failure in (
        ToolError(
            "bad hunter2-pass",
            tool="leaky",
            content=[{"type": "text", "text": "hunter2-pass"}],
        ),
        RuntimeError("bad hunter2-pass"),
    ):
        registry = ToolRegistry()
        registry.register(_Leaky(fail=failure))
        registry.secrets = secrets
        with pytest.raises(ToolError) as raised:
            await registry.execute("leaky", {}, ctx)
        assert str(raised.value) == "bad [redacted]"
    clean = ToolRegistry()
    clean.register(_Leaky(fail=RuntimeError("nothing secret")))
    clean.secrets = secrets
    with pytest.raises(RuntimeError, match="nothing secret"):
        await clean.execute("leaky", {}, ctx)
