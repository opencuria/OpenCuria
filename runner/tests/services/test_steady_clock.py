"""The time of the records goes on evenly, whatever sets the host's clock."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from src.services import steady_clock
from src.services.steady_clock import SteadyClock

HOUR = 3600.0


def _set_clock(monkeypatch: pytest.MonkeyPatch, ahead: float) -> None:
    """Set the wall clock *ahead* seconds from where it is."""
    wall = time.time
    monkeypatch.setattr(time, "time", lambda: wall() + ahead)


def _next_process(state_dir: Path) -> SteadyClock:
    clock = SteadyClock()
    clock.go_on(state_dir)
    return clock


def test_it_starts_with_the_time_of_day(tmp_path: Path) -> None:
    assert SteadyClock().now() == pytest.approx(time.time(), abs=1)
    assert _next_process(tmp_path).now() == pytest.approx(time.time(), abs=1)
    assert (tmp_path / "clock.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("ahead", [HOUR, -HOUR])
def test_a_clock_that_is_set_changes_nothing_also_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ahead: float
) -> None:
    first = _next_process(tmp_path)
    before = first.now()
    _set_clock(monkeypatch, ahead)

    assert first.now() == pytest.approx(before, abs=1)
    assert _next_process(tmp_path).now() == pytest.approx(before, abs=1)
    assert _next_process(tmp_path).now() >= before


def test_it_counts_anew_after_a_boot_of_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _next_process(tmp_path).now()
    boot_id = tmp_path / "boot_id"
    boot_id.write_text("another boot\n")
    monkeypatch.setattr(steady_clock, "_BOOT_ID", boot_id)
    _set_clock(monkeypatch, HOUR)

    assert _next_process(tmp_path).now() == pytest.approx(before + HOUR, abs=1)
    assert json.loads((tmp_path / "clock.json").read_text())["boot_id"] == (
        "another boot"
    )


@pytest.mark.parametrize(
    "content", [b"", b"[]", b"\xff\xfe", b'{"boot_id": "%s"}', b'{"offset": 1}']
)
def test_a_damaged_file_is_replaced(tmp_path: Path, content: bytes) -> None:
    current = Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()
    (tmp_path / "clock.json").write_bytes(content.replace(b"%s", current))

    now = _next_process(tmp_path).now()

    assert now == pytest.approx(time.time(), abs=1)
    assert _next_process(tmp_path).now() == pytest.approx(now, abs=1)
