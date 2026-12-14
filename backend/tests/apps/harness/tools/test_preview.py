"""preview_show: the agent points the user at an element of a web preview."""

from __future__ import annotations

import pytest

from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.process_launch import BackgroundProcessLaunch
from apps.harness.tools.base import ToolContext, ToolError
from apps.harness.tools.preview import PreviewShowTool
from tests.apps.harness.support.fakes import FakeAccessor

URL = "https://k3x7.preview.test/"


def _ctx(accessor: FakeAccessor) -> ToolContext:
    return ToolContext(session_id="sess-1", workspace_id="ws-1", accessor=accessor)


async def _with_web(preview_url: str | None = URL) -> FakeAccessor:
    accessor = FakeAccessor()
    record = await accessor.process_start(
        BackgroundProcessLaunch("npm run dev", name="web", workdir="/workspace")
    )
    accessor.processes[record["process_id"]]["preview_url"] = preview_url
    return accessor


async def test_show_names_the_element_for_the_web_app() -> None:
    tool = PreviewShowTool()
    result = await tool.execute(
        {
            "process": "web",
            "selector": "[data-testid=add]",
            "note": "Tap here to add a todo",
            "path": "/todos",
        },
        _ctx(await _with_web()),
    )
    assert URL in result.output
    assert result.metadata == {
        "process_id": "proc-1",
        "name": "web",
        "preview_url": URL,
        "selector": "[data-testid=add]",
        "text": "",
        "note": "Tap here to add a todo",
        "path": "/todos",
    }
    args = tool.coerce_args({"process": "web", "text": "Save"})
    assert tool.title(args) == "Show Save in web"


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ({"process": "web"}, "Name a selector"),
        ({"process": "web", "text": "x", "path": "//evil"}, "single '/'"),
        ({"process": "web", "text": "x", "path": "todos"}, "single '/'"),
        ({"process": "web", "text": "x", "colour": "red"}, "colour"),
    ],
)
async def test_show_needs_a_target_and_a_local_path(args, error) -> None:
    with pytest.raises(ToolError, match=error):
        await PreviewShowTool().execute(args, _ctx(await _with_web()))


async def test_show_needs_a_process_with_a_preview() -> None:
    with pytest.raises(ToolError, match="has no web preview"):
        await PreviewShowTool().execute(
            {"process": "web", "text": "Save"}, _ctx(await _with_web(None))
        )
    failing = await _with_web()
    failing.error = RunnerAccessorError("process_get failed: no such process")
    with pytest.raises(ToolError, match="no such process"):
        await PreviewShowTool().execute({"process": "api", "text": "x"}, _ctx(failing))
