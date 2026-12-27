"""Desktop session cache: runner epoch and generation fences, stop tombstones."""

from __future__ import annotations

import pytest

from apps.runners.services.infra.session_store import (
    DesktopObservation,
    SessionStoreService,
)
from apps.runners.services.session_state import InteractiveSessionState

WS = "w-1"
RUNNER = "r-1"


def _desktop(generation: int, epoch: str = "e1", **fields: object) -> dict[str, object]:
    return {
        "port": 5901,
        "guest_ip": "10.0.0.2",
        "viewer": True,
        "computer_use": False,
        "mcp": False,
        "holder_count": 1,
        "generation": generation,
        "epoch": epoch,
        "secret_lease_id": "never cached",
        **fields,
    }


@pytest.fixture
def store() -> SessionStoreService:
    store = SessionStoreService(state=InteractiveSessionState())
    store.set_runner_epochs(RUNNER, desktop="e1", process="p1")
    return store


def test_an_active_desktop_is_cached_without_extra_runner_fields(store):
    assert store.record_active_desktop(WS, _desktop(1), runner_id=RUNNER)
    assert store.get_desktop_info(WS) is not None
    info = store.get_desktop_info(WS)
    assert info is not None
    assert "secret_lease_id" not in info
    assert store.state.desktop_runners[WS] == RUNNER
    assert store.desktop_public_summary(WS) == {
        "viewer_held": True,
        "mcp_active": False,
        "holder_count": 1,
        "generation": 1,
        "epoch": "e1",
    }


def test_an_unknown_desktop_summarizes_as_idle(store):
    assert store.get_desktop_info(WS) is None
    assert store.desktop_public_summary(WS) == {
        "viewer_held": False,
        "mcp_active": False,
        "holder_count": 0,
    }


@pytest.mark.parametrize(
    "desktop",
    [
        _desktop(1, epoch="old"),
        _desktop(1, epoch=""),
        _desktop(-1),
        _desktop(True),  # bool is not a generation
    ],
)
def test_reports_from_another_epoch_or_without_a_generation_are_stale(store, desktop):
    assert not store.record_active_desktop(WS, desktop, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is None


def test_an_unadvertised_runner_epoch_fences_everything(store):
    assert not store.record_active_desktop(WS, _desktop(1), runner_id="r-2")
    assert store.get_desktop_info(WS) is None


def test_older_generations_never_replace_newer_ones(store):
    assert store.record_active_desktop(WS, _desktop(3), runner_id=RUNNER)
    assert not store.record_active_desktop(
        WS, _desktop(2, holder_count=9), runner_id=RUNNER
    )
    assert store.record_active_desktop(
        WS, _desktop(3, holder_count=2), runner_id=RUNNER
    )
    assert store.desktop_public_summary(WS)["holder_count"] == 2


def test_a_stop_tombstone_is_not_resurrected_by_a_late_announcement(store):
    store.record_active_desktop(WS, _desktop(2), runner_id=RUNNER)
    stopped = DesktopObservation(None, "e1", 2, session_tracked=False)
    store.sync_desktop_state_from_heartbeat(WS, stopped, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is None
    assert store.state.desktop_versions[WS] == (RUNNER, "e1", 2, False)
    assert not store.record_active_desktop(WS, _desktop(2), runner_id=RUNNER)
    assert store.record_active_desktop(WS, _desktop(3), runner_id=RUNNER)


def test_a_new_runner_epoch_or_runner_starts_over(store):
    store.record_active_desktop(WS, _desktop(5), runner_id=RUNNER)
    store.set_runner_epochs(RUNNER, desktop="e2", process="p1")
    assert store.record_active_desktop(WS, _desktop(1, epoch="e2"), runner_id=RUNNER)
    # The same epoch name, but another runner.
    store.set_runner_epochs("r-2", desktop="e2", process="p1")
    assert store.record_active_desktop(WS, _desktop(0, epoch="e2"), runner_id="r-2")
    assert store.state.desktop_runners[WS] == "r-2"


def test_the_first_report_of_a_restarted_runner_is_believed(store):
    store.set_runner_epochs("r-2", desktop="e1", process="p1")
    store.record_active_desktop(WS, _desktop(5), runner_id=RUNNER)
    store.record_active_desktop("other", _desktop(5), runner_id="r-2")

    # The same process on a new connection: nothing starts over.
    store.set_runner_epochs(RUNNER, desktop="e1", process="p1")
    assert not store.record_active_desktop(WS, _desktop(1), runner_id=RUNNER)

    store.set_runner_epochs(RUNNER, desktop="e1", process="p2")
    assert store.get_desktop_info(WS) is not None  # Until the runner says otherwise.
    assert store.record_active_desktop(WS, _desktop(1), runner_id=RUNNER)
    assert not store.record_active_desktop("other", _desktop(1), runner_id="r-2")


def test_a_missing_desktop_counts_only_on_the_session_that_told_them_all(store):
    """Told on another session, for example to another API process, it may run."""
    assert not store.knows_desktops(RUNNER, "s1")
    store.note_desktop_report(RUNNER, "s1")
    assert store.knows_desktops(RUNNER, "s1")
    assert not store.knows_desktops(RUNNER, "s2")
    # Its desktops were dropped: nothing is known of its epoch yet.
    store.note_desktop_report("unregistered", "s3")
    assert not store.knows_desktops("unregistered", "s3")


def test_heartbeats_record_desktops_but_cannot_prove_an_unprobed_stop(store):
    seen = DesktopObservation(_desktop(1), "e1", 1, session_tracked=True)
    store.sync_desktop_state_from_heartbeat(WS, seen, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is not None
    unprobed = DesktopObservation({}, "e1", 2, session_tracked=True)
    store.sync_desktop_state_from_heartbeat(WS, unprobed, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is not None
    without_generation = DesktopObservation(None, "e1", None, session_tracked=False)
    store.sync_desktop_state_from_heartbeat(WS, without_generation, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is not None
    stale_stop = DesktopObservation(None, "e1", 0, session_tracked=False)
    store.sync_desktop_state_from_heartbeat(WS, stale_stop, runner_id=RUNNER)
    assert store.get_desktop_info(WS) is not None


def test_cleanup_forgets_the_desktop_but_keeps_its_incarnation(store):
    store.record_active_desktop(WS, _desktop(4), runner_id=RUNNER)
    store.cleanup_desktop_state(WS)
    store.cleanup_desktop_state(WS)
    assert store.get_desktop_info(WS) is None
    assert WS not in store.state.desktop_runners
    assert store.state.desktop_versions[WS] == (RUNNER, "e1", 4, True)
