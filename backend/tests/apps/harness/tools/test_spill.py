"""Spilling full tool output into the workspace is best effort."""

from __future__ import annotations

import pytest

from apps.harness.access.base import RunnerAccessorError
from apps.harness.tools.base import ToolContext
from apps.harness.tools.spill import SPILL_DIR, spill_full_output
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="s", workspace_id="w", accessor=accessor)


async def test_spill_writes_the_full_output() -> None:
    accessor = FakeAccessor()
    path = await spill_full_output(_ctx(accessor), "full output")
    assert path is not None
    assert path.startswith(f"{SPILL_DIR}/")
    assert accessor.written[path] == b"full output"


@pytest.mark.parametrize("error", [RunnerAccessorError("disk full"), TimeoutError()])
async def test_spill_failures_keep_the_preview(error: Exception) -> None:
    assert await spill_full_output(_ctx(FakeAccessor(error=error)), "x") is None


async def test_spill_does_not_hide_programming_errors() -> None:
    with pytest.raises(TypeError, match="bug"):
        await spill_full_output(_ctx(FakeAccessor(error=TypeError("bug"))), "x")


async def test_a_failed_spill_logs_the_error_type_without_its_text() -> None:
    accessor = FakeAccessor(error=RunnerAccessorError(f"disk full: {SECRET}"))

    with rendered_logs() as logs:
        assert await spill_full_output(_ctx(accessor), "x") is None

    logs.assert_type_only("tool_output_spill_failed", "RunnerAccessorError")
