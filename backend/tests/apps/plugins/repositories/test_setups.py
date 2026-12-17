"""Setup rows record per workspace and plugin which stamp ran and how it went.

A request marks a setup as due unless it is ready, running or already
pending for the same stamp (``force`` reruns a ready one). A claim takes a
setup for a lease; a live lease blocks other workers, an expired one is
taken over. Finishing records the outcome only while the stamp is the one
claimed. Resets, re-requests and deletions keep other workspaces' rows.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.plugins.models import Plugin, WorkspacePluginSetup
from apps.plugins.repositories.setups import (
    FAILED,
    PENDING,
    READY,
    RUNNING,
    SetupKey,
    WorkspacePluginSetupRepository,
)
from apps.runners.models.workspaces import Workspace
from tests.apps.runners.factories import create_runner, create_user, create_workspace

pytestmark = pytest.mark.django_db

LEASE = timedelta(minutes=5)
Repo = WorkspacePluginSetupRepository


def _workspace() -> Workspace:
    return create_workspace(runner=create_runner(), created_by=create_user())


def _plugin(slug: str, *, linux: str = "", windows: str = "") -> Plugin:
    return Plugin.objects.create(
        name=slug,
        slug=f"setups-repo-{slug}",
        setup_script_linux=linux,
        setup_script_windows=windows,
    )


def _row(
    workspace: Workspace, plugin: Plugin, **fields: object
) -> WorkspacePluginSetup:
    return WorkspacePluginSetup.objects.create(
        workspace=workspace, plugin=plugin, **fields
    )


@pytest.fixture
def workspace() -> Workspace:
    return _workspace()


@pytest.fixture
def plugin() -> Plugin:
    return _plugin("tools", linux="echo hi\n")


def test_request_creates_a_pending_row(workspace: Workspace, plugin: Plugin) -> None:
    Repo.request(workspace.id, plugin.id, stamp="s1", force=False)

    row = Repo.get(workspace.id, plugin.id)
    assert row is not None
    assert (row.stamp, row.status, row.attempts) == ("s1", PENDING, 0)
    assert Repo.for_workspace(workspace.id) == {plugin.id: row}


@pytest.mark.parametrize(
    ("status", "stamp", "force", "expected"),
    [
        (READY, "s1", False, (READY, "s1", 3)),
        (READY, "s1", True, (PENDING, "s1", 0)),
        (RUNNING, "s1", True, (RUNNING, "s1", 3)),
        (PENDING, "s1", True, (PENDING, "s1", 3)),
        (FAILED, "s1", False, (PENDING, "s1", 0)),
        (READY, "s0", False, (PENDING, "s1", 0)),
        (RUNNING, "s0", False, (PENDING, "s1", 0)),
    ],
)
def test_request_marks_setups_due_unless_settled_for_the_stamp(
    workspace: Workspace,
    plugin: Plugin,
    status: str,
    stamp: str,
    force: bool,
    expected: tuple[str, str, int],
) -> None:
    row = _row(workspace, plugin, status=status, stamp=stamp, attempts=3)

    Repo.request(workspace.id, plugin.id, stamp="s1", force=force)

    row.refresh_from_db()
    assert (row.status, row.stamp, row.attempts) == expected


def test_claim_takes_a_setup_for_one_lease(
    workspace: Workspace, plugin: Plugin
) -> None:
    now = timezone.now()
    _row(workspace, plugin, stamp="s1", status=FAILED, log="old", exit_code=2)

    assert Repo.claim(workspace.id, plugin.id, stamp="s1", lease=LEASE, now=now)
    assert not Repo.claim(
        workspace.id, plugin.id, stamp="s1", lease=LEASE, now=now + LEASE / 2
    )

    row = Repo.get(workspace.id, plugin.id)
    assert row is not None
    assert (row.status, row.attempts, row.log, row.exit_code) == (RUNNING, 1, "", None)
    assert (row.started_at, row.claimed_until, row.finished_at) == (
        now,
        now + LEASE,
        None,
    )
    assert Repo.claim(workspace.id, plugin.id, stamp="s2", lease=LEASE, now=now + LEASE)
    row.refresh_from_db()
    assert (row.stamp, row.attempts) == ("s2", 2)


def test_claim_creates_a_missing_row(workspace: Workspace, plugin: Plugin) -> None:
    assert Repo.claim(workspace.id, plugin.id, stamp="s1", lease=LEASE)

    row = Repo.get(workspace.id, plugin.id)
    assert row is not None
    assert (row.stamp, row.status, row.attempts) == ("s1", RUNNING, 1)


@pytest.mark.parametrize(("ready", "status"), [(True, READY), (False, FAILED)])
def test_finish_records_the_outcome_of_the_claimed_stamp(
    workspace: Workspace, plugin: Plugin, ready: bool, status: str
) -> None:
    Repo.claim(workspace.id, plugin.id, stamp="s1", lease=LEASE)

    Repo.finish(
        SetupKey(workspace.id, plugin.id, "s1"),
        ready=ready,
        exit_code=0 if ready else 7,
        log="done",
    )

    row = Repo.get(workspace.id, plugin.id)
    assert row is not None
    assert (row.status, row.exit_code, row.log) == (status, 0 if ready else 7, "done")
    assert row.claimed_until is None
    assert row.finished_at is not None


def test_finish_ignores_a_stamp_that_moved_on(
    workspace: Workspace, plugin: Plugin
) -> None:
    Repo.claim(workspace.id, plugin.id, stamp="s1", lease=LEASE)
    Repo.request(workspace.id, plugin.id, stamp="s2", force=False)

    Repo.finish(
        SetupKey(workspace.id, plugin.id, "s1"), ready=True, exit_code=0, log=""
    )

    row = Repo.get(workspace.id, plugin.id)
    assert row is not None
    assert (row.stamp, row.status, row.exit_code) == ("s2", PENDING, None)


def test_due_returns_pending_and_expired_runs(workspace: Workspace) -> None:
    now = timezone.now()
    rows = {
        name: _row(workspace, _plugin(name), status=status, claimed_until=until)
        for name, status, until in [
            ("pending", PENDING, None),
            ("expired", RUNNING, now - timedelta(seconds=1)),
            ("live", RUNNING, now + LEASE),
            ("ready", READY, None),
            ("failed", FAILED, None),
        ]
    }

    due = {row.id for row in Repo.due(now=now)}

    assert due == {rows["pending"].id, rows["expired"].id}
    assert len(Repo.due(now=now, limit=1)) == 1


def test_postpone_moves_only_pending_rows_back(workspace: Workspace) -> None:
    pending = _row(workspace, _plugin("waits"), status=PENDING)
    ready = _row(workspace, _plugin("done"), status=READY)
    before = {row.id: row.updated_at for row in (pending, ready)}

    for row in (pending, ready):
        Repo.postpone(workspace.id, row.plugin_id)

    pending.refresh_from_db()
    ready.refresh_from_db()
    assert pending.updated_at > before[pending.id]
    assert ready.updated_at == before[ready.id]


def test_reset_forgets_one_workspaces_setups(
    workspace: Workspace, plugin: Plugin
) -> None:
    other = _workspace()
    mine = _row(workspace, plugin, stamp="s1", status=READY, attempts=2)
    theirs = _row(other, plugin, stamp="s1", status=READY, attempts=2)

    assert Repo.reset_for_workspace(workspace.id) == 1

    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert (mine.stamp, mine.status, mine.attempts) == ("", PENDING, 0)
    assert (theirs.stamp, theirs.status) == ("s1", READY)


def test_request_again_reruns_a_plugin_everywhere(
    workspace: Workspace, plugin: Plugin
) -> None:
    rows = [
        _row(target, plugin, stamp="s1", status=status, attempts=1)
        for target, status in ((workspace, READY), (_workspace(), FAILED))
    ]
    untouched = _row(workspace, _plugin("other"), status=READY)

    assert Repo.request_again(plugin.id) == 2

    for row in rows:
        row.refresh_from_db()
        assert (row.status, row.stamp, row.attempts) == (PENDING, "s1", 0)
    untouched.refresh_from_db()
    assert untouched.status == READY


def test_request_enabled_queues_plugins_with_a_setup_script(
    workspace: Workspace,
) -> None:
    linux, windows = _plugin("linux", linux="apt-get"), _plugin("win", windows="choco")
    without = _plugin("plain")
    _row(workspace, linux, stamp="s1", status=READY, attempts=4)

    Repo.request_enabled(workspace.id, [linux.id, windows.id, without.id])

    rows = Repo.for_workspace(workspace.id)
    assert set(rows) == {linux.id, windows.id}
    assert all(
        (row.stamp, row.status, row.attempts) == ("", PENDING, 0)
        for row in rows.values()
    )


def test_delete_for_and_delete_except_drop_rows_of_one_workspace(
    workspace: Workspace,
) -> None:
    first, second, third = _plugin("a"), _plugin("b"), _plugin("c")
    other = _workspace()
    for plugin in (first, second, third):
        _row(workspace, plugin)
    _row(other, first)

    Repo.delete_for(workspace.id, [first.id])
    assert set(Repo.for_workspace(workspace.id)) == {second.id, third.id}

    Repo.delete_except(workspace.id, [third.id])
    assert set(Repo.for_workspace(workspace.id)) == {third.id}
    assert set(Repo.for_workspace(other.id)) == {first.id}
