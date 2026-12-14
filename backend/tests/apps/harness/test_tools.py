"""The standard tool registry of a harness run."""

from __future__ import annotations

from apps.harness.access.guest import LINUX_GUEST, WINDOWS_GUEST
from apps.harness.tools import default_tool_registry


def test_the_registry_holds_every_standard_tool_once_in_order() -> None:
    assert default_tool_registry().names() == [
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
        "preview_show",
    ]


def test_process_stop_describes_how_the_workspace_guest_ends_a_process() -> None:
    linux = default_tool_registry().get("process_stop").description
    windows = default_tool_registry(WINDOWS_GUEST).get("process_stop").description

    assert LINUX_GUEST.process_stop in linux
    assert WINDOWS_GUEST.process_stop in windows
    assert LINUX_GUEST.process_stop not in windows
