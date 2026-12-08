"""Subagent results: bounded previews whose full text stays recoverable."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator

import pytest

from apps.harness.access.file_types import FileContent
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import ChatOptions, Delta, LLMMessage, ToolSchema
from apps.harness.tools.base import ToolContext
from apps.harness.tools.spill import SPILL_DIR
from apps.harness.tools.subagents import (
    TASK_OUTPUT_MAX_CHARS,
    build_task_result,
    render_task_output,
)
from tests.apps.harness.support.fakes import (
    FakeAccessor,
    FakeProvider,
    message_text,
    tool_step,
)
from tests.apps.harness.support.helpers import acreate_session, make_service
from tests.apps.harness.support.subagents import (
    assistant_for,
    children,
    finish,
    start,
    task_parts,
)

pytestmark = pytest.mark.django_db(transaction=True)
CONCLUSION = "The conclusion beyond the preview is now available."
CHILD_OUTPUT = "\n".join(
    [*(f"Finding {i}: supporting evidence." for i in range(400)), CONCLUSION]
)


class SpillReadingProvider(FakeProvider):
    """Delegate once, then read the omitted conclusion from the returned file."""

    def __init__(self) -> None:
        super().__init__([])
        self.path = ""

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        """Use the spill path exactly as a parent model would."""
        prompt = next(message_text(m) for m in reversed(messages) if m.role == "user")
        if prompt == "child":
            yield Delta(text=CHILD_OUTPUT)
            return
        if prompt != "parent":
            yield Delta(text="summary")
            return
        outputs = [m for m in messages if m.role == "tool"]
        if not outputs:
            step = tool_step(
                "task",
                {"description": "research", "prompt": "child", "agent": "explore"},
                call_id="delegate",
            )
        elif len(outputs) == 1:
            match = re.search(r"Full output: (\S+\.log)\.", message_text(outputs[0]))
            if match is None:
                yield Delta(text="Missing full output path")
                return
            self.path = match.group(1)
            step = tool_step(
                "read",
                {"path": self.path, "offset": 400, "limit": 1},
                call_id="recover",
            )
        else:
            yield Delta(text=message_text(outputs[-1]))
            return
        for delta in step:
            yield delta


@pytest.mark.parametrize("mode", ["build", "plan"])
@pytest.mark.parametrize("read_allowed", [True, False])
async def test_persistent_parent_can_recover_output_subject_to_read_permissions(
    harness_workspace, mode: str, read_allowed: bool
) -> None:
    """A real parent/child run persists the preview and gates recovery normally."""
    provider = SpillReadingProvider()
    service, _, _ = make_service(provider=provider)

    class ReadTrackingAccessor(FakeAccessor):
        """Record actual reads to distinguish execution from permission denial."""

        def __init__(self) -> None:
            super().__init__(str(harness_workspace.id))
            self.reads: list[str] = []

        async def read_file(
            self, path: str, max_size: int | None = None
        ) -> FileContent:
            if path.startswith(f"{SPILL_DIR}/"):
                self.reads.append(path)
            return await super().read_file(path, max_size)

    accessor = ReadTrackingAccessor()

    async def workspace_accessor(workspace_id: str) -> FakeAccessor:
        assert workspace_id == str(harness_workspace.id)
        return accessor

    service.accessor_factory = workspace_accessor
    service.permissions.evaluator = PermissionEvaluator(
        global_rules={"*": "allow", "read": "allow" if read_allowed else "deny"}
    )
    service.runner_factory = lambda **kwargs: HarnessRunner(
        evaluator=service.permissions.evaluator, **kwargs
    )
    parent = await acreate_session(harness_workspace)
    parent.mode = mode
    parent.save(update_fields=["mode"])
    assistant, task = await start(service, parent)
    await finish(task)

    assistant.refresh_from_db()
    assert assistant.finish == "stop", assistant.error
    child = children(parent)[0]
    assert child.agent_name == "explore"
    assert child.mode == mode
    assert assistant_for(child).content == CHILD_OUTPUT
    assert accessor.written == {provider.path: CHILD_OUTPUT.encode("utf-8")}
    delegate = next(p for p in task_parts(parent) if p.call_id == "delegate")
    assert delegate.state == "completed"
    assert f'<task id="{child.id}" state="completed">' in delegate.output
    assert f"Full output: {provider.path}." in delegate.output
    assert CONCLUSION not in delegate.output
    recovery = next(p for p in task_parts(parent) if p.call_id == "recover")
    if read_allowed:
        assert recovery.state == "completed"
        assert CONCLUSION in assistant.content
        assert accessor.reads == [provider.path]
    else:
        assert recovery.state == "error"
        assert "denied" in assistant.content.lower()
        assert CONCLUSION not in assistant.content
        assert not accessor.reads

    history = await service.history.build(parent)
    assert any(
        m.role == "tool" and f"Full output: {provider.path}." in message_text(m)
        for m in history
    )


def test_child_text_is_wrapped_in_a_resumable_task_envelope() -> None:
    assert render_task_output("t-1", "done", state="error") == (
        '<task id="t-1" state="error">\n<task_result>\ndone\n</task_result>\n</task>'
    )


def _context(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="s", workspace_id="w", accessor=accessor)


async def test_a_short_child_answer_is_kept_whole_without_a_file() -> None:
    accessor = FakeAccessor()
    answer = "x" * TASK_OUTPUT_MAX_CHARS

    result = await build_task_result(
        "t-1", answer, _context(accessor), agent="explore", metadata={"k": 1}
    )

    assert result.output == render_task_output("t-1", answer)
    assert result.truncated is False
    assert result.metadata == {"k": 1}
    assert accessor.written == {}


async def test_a_long_child_answer_is_clipped_and_kept_in_a_workspace_file() -> None:
    accessor = FakeAccessor()
    answer = "y" * (TASK_OUTPUT_MAX_CHARS + 1)

    result = await build_task_result(
        "t-2", answer, _context(accessor), agent="build", metadata={}
    )

    ((path, written),) = accessor.written.items()
    assert written == answer.encode()
    assert path.startswith(f"{SPILL_DIR}/")
    preview = "y" * TASK_OUTPUT_MAX_CHARS + f"\n…[truncated {len(answer)} chars total]"
    assert result.output.startswith(render_task_output("t-2", preview))
    assert f"Full output: {path}." in result.output
    assert result.truncated is True
    assert result.metadata == {"truncated": True, "output_path": path}


async def test_a_computer_use_answer_keeps_its_recording_when_clipped() -> None:
    accessor = FakeAccessor()
    video = "![Computer use](/workspace/.opencuria/computeruse/run-1/session.mp4)"
    answer = "z" * (TASK_OUTPUT_MAX_CHARS * 2) + "\n\n" + video

    result = await build_task_result(
        "t-3", answer, _context(accessor), agent="computeruse", metadata={}
    )

    assert result.truncated is True
    assert video in result.output
    assert result.output.index(video) < result.output.index("</task>")
    assert list(accessor.written.values()) == [answer.encode()]
