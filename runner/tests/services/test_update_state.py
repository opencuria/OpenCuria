"""The state the updater left is reported, whatever is in its file."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import structlog.testing

from src.services.update_state import read_update_state, write_update_state


def _write(state_dir: Path, text: str) -> None:
    (state_dir / "control").mkdir(exist_ok=True)
    (state_dir / "control" / "update.json").write_text(text)


def test_only_what_the_backend_may_know_is_read(tmp_path: Path) -> None:
    document = {
        "schema": 1,
        "target": "1.44",
        "from": "1.43",
        "state": "failed",
        "reason": "The release is not signed",
        "at": "2026-12-25T10:00:00Z",
    }
    _write(tmp_path, json.dumps(document))
    assert read_update_state(tmp_path) == {
        "state": "failed",
        "target": "1.44",
        "reason": "The release is not signed",
    }
    _write(tmp_path, json.dumps({**document, "state": "done", "reason": None}))
    assert read_update_state(str(tmp_path)) == {"state": "done", "target": "1.44"}


def test_the_state_of_a_later_updater_is_read(tmp_path: Path) -> None:
    document = {"schema": 2, "target": "1.44", "state": "done", "duration": 12}
    _write(tmp_path, json.dumps(document))
    assert read_update_state(tmp_path) == {"state": "done", "target": "1.44"}


def test_what_the_runner_writes_is_private_and_can_be_read(tmp_path: Path) -> None:
    write_update_state(
        tmp_path, {"state": "preparing", "target": "1.44"}, installed="1.43"
    )
    write_update_state(
        tmp_path,
        {"state": "failed", "target": "1.44", "reason": 'No "space"'},
        installed="1.43",
    )
    [path] = (tmp_path / "control").iterdir()
    assert (path.name, path.stat().st_mode & 0o777) == ("update.json", 0o600)
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert read_update_state(tmp_path) == {
        "state": "failed",
        "target": "1.44",
        "reason": 'No "space"',
    }


def test_the_end_of_an_update_keeps_the_version_it_left(tmp_path: Path) -> None:
    write_update_state(
        tmp_path, {"state": "switching", "target": "1.44"}, installed="1.43"
    )
    write_update_state(tmp_path, {"state": "done", "target": "1.44"})
    document = json.loads((tmp_path / "control" / "update.json").read_text())
    assert (document["from"], document["state"]) == ("1.43", "done")


def test_a_runner_that_was_never_updated_has_no_state(tmp_path: Path) -> None:
    with structlog.testing.capture_logs() as logs:
        assert read_update_state(tmp_path) is None
    assert logs == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"schema": 1, "state": "do',
        '{"schema": 1, "state": "exploded", "target": "1.44"}',
        '{"schema": 1, "state": "done"}',
    ],
)
def test_an_unreadable_state_is_logged_and_left_out(tmp_path: Path, text: str) -> None:
    _write(tmp_path, text)
    with structlog.testing.capture_logs() as logs:
        assert read_update_state(tmp_path) is None
    assert [entry["event"] for entry in logs] == ["update_state_unreadable"]
