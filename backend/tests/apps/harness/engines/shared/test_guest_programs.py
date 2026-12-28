"""Programs that work on the files of a chat, run with the workspace's Python."""

from __future__ import annotations

from pathlib import Path

import pytest

from apps.harness.engines.shared.guest_programs import run_guest_program
from tests.apps.harness.support.local_guest import LocalGuest


@pytest.fixture
def guest(tmp_path: Path) -> LocalGuest:
    """Return a workspace on this machine."""
    return LocalGuest(tmp_path / "workspace")


async def test_a_program_answers_with_what_it_prints(guest):
    program = "import sys; print(*sys.argv[1:], sep='|')"
    assert await run_guest_program(guest, program, "act", "a b", "") == "act|a b|"


async def test_a_program_never_loads_modules_of_the_workspace(guest):
    """Whatever the user or a model put there must not run in its place."""
    (guest.root / "json.py").write_text("raise SystemExit('planted')")
    assert await run_guest_program(guest, "import json; print(json.dumps(1))", "x")


async def test_a_failure_names_the_action_and_nothing_of_the_chat(guest):
    program = "raise ValueError('private words of the user')"
    with pytest.raises(RuntimeError, match="failed: find") as raised:
        await run_guest_program(guest, program, "find")
    assert "private" not in str(raised.value)
