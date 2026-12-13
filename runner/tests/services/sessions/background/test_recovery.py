"""Reattaching background processes after tracking loss and ending them in bulk."""

from __future__ import annotations

import unittest
import unittest.mock
import uuid
from unittest.mock import AsyncMock

import pytest
import structlog

from src.services.sessions.background.guest import (
    BACKGROUND_PROCESS_DIR,
    BACKGROUND_VERIFY_MAX_ENTRIES,
)
from src.services.workspace_targets import WorkspaceTargets
from tests.services.sessions.background.background_fixtures import (
    service_with_workspace,
    start_process,
)


class BackgroundRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """Verify/reattach after tracking loss (e.g. runner restart) and bulk kills."""

    async def test_verify_reattaches_live_process(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        started = await start_process(service, ws_id, "proc-re", "sleep 60")
        pid = started["pid"]
        # Simulate a runner restart: tracking is gone (in-memory only)
        # but the setsid process lives on inside the workspace.
        service.background._background_processes.pop(ws_id, None)
        assert runtime.alive.get(pid)

        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-re",
                    "pid": pid,
                    "log_path": started["log_path"],
                    "exit_path": started["exit_path"],
                }
            ],
        )
        assert len(results) == 1
        assert results[0]["status"] == "running"
        assert results[0]["pid"] == pid
        # Reattached: status lookups work again without an error.
        status = await service.background.get_background_status(ws_id, "proc-re")
        assert status["status"] == "running"

    async def test_verify_is_idempotent(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        started = await start_process(service, ws_id, "proc-idem", "sleep 60")
        candidate = {
            "process_id": "proc-idem",
            "pid": started["pid"],
            "log_path": started["log_path"],
            "exit_path": started["exit_path"],
        }
        service.background._background_processes.pop(ws_id, None)
        first = await service.background.verify_and_reattach_background_processes(
            ws_id, [candidate]
        )
        second = await service.background.verify_and_reattach_background_processes(
            ws_id, [candidate]
        )
        assert first[0]["status"] == "running"
        assert second[0]["status"] == "running"
        assert len(service.background._background_processes[ws_id]) == 1

    async def test_verify_exited_reports_exit_code_without_tracking(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        started = await start_process(service, ws_id, "proc-ex", "exit 3")
        pid = started["pid"]
        runtime.alive[pid] = False
        runtime.exit_codes["proc-ex"] = 3
        service.background._background_processes.pop(ws_id, None)

        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-ex",
                    "pid": pid,
                    "log_path": started["log_path"],
                    "exit_path": started["exit_path"],
                }
            ],
        )
        assert results[0]["status"] == "exited"
        assert results[0]["exit_code"] == 3
        # Dead processes are never reattached.
        assert ws_id not in service.background._background_processes

    async def test_verify_unknown_without_exit_code(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-gone",
                    "pid": 4242,
                    "log_path": f"{BACKGROUND_PROCESS_DIR}/proc-gone.log",
                    "exit_path": f"{BACKGROUND_PROCESS_DIR}/proc-gone.exit",
                }
            ],
        )
        assert results[0]["status"] == "unknown"
        assert results[0]["exit_code"] is None
        assert ws_id not in service.background._background_processes

    async def test_verify_rejects_invalid_process_id_and_pid(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {"process_id": "../evil", "pid": 100},
                {"process_id": "proc-badpid", "pid": "not-a-pid"},
            ],
        )
        assert results[0]["status"] == "unknown"
        assert "error" in results[0]
        assert results[1]["status"] == "unknown"
        assert "error" in results[1]
        assert ws_id not in service.background._background_processes

    async def test_kill_all_has_term_grace_before_kill(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        runtime.ignore_term = True
        await start_process(service, ws_id, "p1", "sleep 10")
        await start_process(service, ws_id, "p2", "sleep 10")
        calls_before = len(runtime.calls)
        with unittest.mock.patch(
            "src.services.sessions.background.guest.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep_mock:
            await service.background.kill_all_background_processes(ws_id, reason="test")
        # Grace polling happened (sleeps) before KILL was sent.
        assert sleep_mock.await_count >= 1
        assert any("TERM" in cmd for cmd in runtime.killed)
        assert any("KILL" in cmd for cmd in runtime.killed)
        assert len(runtime.calls) > calls_before
        assert ws_id not in service.background._background_processes

    async def test_kill_all_unknown_workspace_drops_tracking_without_raising(
        self,
    ) -> None:
        """_kill_all stays best-effort when the cache no longer has the id.

        Regression test for the WorkspaceService decomposition (54c0a70):
        the old body used tolerant ``self._cache.get(...)`` /
        ``self._runtimes.get(...)`` lookups, so orphaned tracking
        (workspace evicted by ``sync_from_runtime`` or a double remove)
        logged ``background_processes_kill_skipped`` and dropped the
        tracking. The split must preserve that: no raise, no runtime
        touch, tracking cleared.
        """
        service, runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p1", "sleep 10")
        assert ws_id in service.background._background_processes
        # Evict the cache entry (e.g. sync_from_runtime dropped it while
        # in-memory background tracking survived the restart window).
        service.registry._cache.pop(ws_id, None)
        calls_before = len(runtime.calls)

        await service.background.kill_all_background_processes(ws_id, reason="test")

        assert ws_id not in service.background._background_processes
        # Nothing left to signal: no runtime probes/kills after eviction.
        assert len(runtime.calls) == calls_before

    async def test_kill_all_propagates_unexpected_lookup_errors(self) -> None:
        """_kill_all does not swallow unexpected errors from the lookups."""
        service, _runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p1", "sleep 10")

        def _boom(_workspace_id: uuid.UUID):
            raise OSError("store exploded")

        service.background._targets = WorkspaceTargets(_boom, _boom)

        with pytest.raises(OSError, match="store exploded"):
            await service.background.kill_all_background_processes(ws_id, reason="test")


def _paths(process_id: str) -> tuple[str, str]:
    """The log and exit file of *process_id*."""
    return (
        f"{BACKGROUND_PROCESS_DIR}/{process_id}.log",
        f"{BACKGROUND_PROCESS_DIR}/{process_id}.exit",
    )


def _candidate(process_id: str, pid: object, **fields: object) -> dict[str, object]:
    """A backend verify candidate with the process files of *process_id*."""
    log_path, exit_path = _paths(process_id)
    return {
        "process_id": process_id,
        "pid": pid,
        "log_path": log_path,
        "exit_path": exit_path,
        **fields,
    }


async def test_a_batch_above_the_limit_is_refused_before_any_probe() -> None:
    service, runtime, workspace_id = service_with_workspace()
    batch: list[object] = [
        _candidate(f"p{i}", 100 + i) for i in range(BACKGROUND_VERIFY_MAX_ENTRIES + 1)
    ]
    with pytest.raises(ValueError, match="at most"):
        await service.background.verify_and_reattach_background_processes(
            workspace_id, batch
        )
    runtime.commands.assert_not_awaited()


@pytest.mark.parametrize("instance_id", [None, ""])
async def test_an_unreachable_workspace_reports_each_candidate_unknown(
    instance_id,
) -> None:
    service, runtime, workspace_id = service_with_workspace()
    if instance_id is None:
        workspace_id = uuid.uuid4()
    else:
        service.registry._cache[workspace_id].instance_id = instance_id
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 100), "not an object", {"pid": 5}]
    )
    assert [r["process_id"] for r in results] == ["p1", "", ""]
    assert {r["status"] for r in results} == {"unknown"}
    assert all(r["error"] and r["pid"] is None for r in results)
    runtime.commands.assert_not_awaited()


async def test_malformed_candidates_are_unknown_while_the_rest_is_verified() -> None:
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive[101] = True
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id,
        [
            "not an object",
            _candidate("p-zero", 0),
            _candidate("p-negative", -5),
            _candidate("p-none", None),
            _candidate("p-text", "101"),
        ],
    )
    assert results[0] == {
        "process_id": "",
        "status": "unknown",
        "exit_code": None,
        "pid": None,
        "error": "invalid candidate entry",
    }
    assert [(r["pid"], r["error"]) for r in results[1:4]] == [
        (0, "Invalid pid: 0"),
        (-5, "Invalid pid: -5"),
        (None, "Invalid pid: None"),
    ]
    assert results[4] == {
        "process_id": "p-text",
        "status": "running",
        "exit_code": None,
        "pid": 101,
    }


@pytest.mark.parametrize("pid", [True, float("inf"), float("nan"), "1e3", [100]])
async def test_a_pid_that_is_no_json_integer_is_unknown(pid) -> None:
    """Regression: ``true`` counted as PID 1 and infinity failed the whole batch."""
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive[100] = True
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p-bad", pid), _candidate("p-good", 100)]
    )
    assert results[0]["status"] == "unknown"
    assert results[0]["error"] == f"Invalid pid: {pid!r}"
    assert results[1]["status"] == "running"
    assert list(service.background._background_processes[workspace_id]) == ["p-good"]


async def test_a_failing_guest_probe_fails_only_its_candidate() -> None:
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive[102] = True
    dispatch = runtime.commands.side_effect

    async def probe_fails_for_101(instance_id, command):
        if command.argv[-1].startswith("kill -0 101 "):
            raise RuntimeError("guest agent restarting")
        return await dispatch(instance_id, command)

    runtime.commands.side_effect = probe_fails_for_101
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 101), _candidate("p2", 102)]
    )
    assert results[0] == {
        "process_id": "p1",
        "status": "unknown",
        "exit_code": None,
        "pid": 101,
        "error": "guest agent restarting",
    }
    assert results[1]["status"] == "running"


async def test_a_tracked_process_reports_its_own_status() -> None:
    service, runtime, workspace_id = service_with_workspace()
    started = await start_process(service, workspace_id, "p1", "sleep 60")
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 999)]
    )
    assert results[0]["pid"] == started["pid"]
    assert results[0]["status"] == "running"
    runtime.alive[started["pid"]] = False
    runtime.exit_codes["p1"] = 7
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 999)]
    )
    assert (results[0]["status"], results[0]["exit_code"]) == ("exited", 7)


async def test_a_reattached_process_keeps_safe_metadata() -> None:
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive.update({101: True, 102: True, 103: True})
    results = await service.background.verify_and_reattach_background_processes(
        workspace_id,
        [
            _candidate("p1", 101, command="  npm run dev  ", name="web", workdir="app"),
            _candidate("p2", 102, command=5, name=None, workdir="bad\nworkdir"),
            _candidate("p3", 103, workdir=None),
        ],
    )
    assert [r["status"] for r in results] == ["running"] * 3
    tracked = service.background._background_processes[workspace_id]
    assert {
        e.process_id: (e.command, e.name, e.workdir, e.log_path, e.exit_path)
        for e in tracked.values()
    } == {
        process_id: (command, name, workdir, *_paths(process_id))
        for process_id, command, name, workdir in (
            ("p1", "npm run dev", "web", "/workspace/app"),
            ("p2", "", "", "/workspace"),
            ("p3", "", "", "/workspace"),
        )
    }


async def test_a_workdir_that_is_no_text_is_refused() -> None:
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive[101] = True
    [result] = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 101, workdir=["/workspace"])]
    )
    assert (result["status"], result["error"]) == ("unknown", "workdir must be text")
    assert workspace_id not in service.background._background_processes


async def test_a_concurrent_start_keeps_its_slot_over_a_reattach() -> None:
    service, runtime, workspace_id = service_with_workspace()
    runtime.alive[101] = True
    dispatch = runtime.commands.side_effect
    winner: dict[str, object] = {}

    async def start_during_probe(instance_id, command):
        if command.argv[-1].startswith("kill -0 101 ") and not winner:
            winner.update(await start_process(service, workspace_id, "p1", "sleep 9"))
        return await dispatch(instance_id, command)

    runtime.commands.side_effect = start_during_probe
    [result] = await service.background.verify_and_reattach_background_processes(
        workspace_id, [_candidate("p1", 101)]
    )
    assert result["pid"] == winner["pid"] != 101
    tracked = service.background._background_processes[workspace_id]["p1"]
    assert (tracked.pid, tracked.command) == (winner["pid"], "sleep 9")


async def test_kill_all_without_tracked_processes_touches_nothing() -> None:
    service, runtime, workspace_id = service_with_workspace()
    with structlog.testing.capture_logs() as logs:
        await service.background.kill_all_background_processes(workspace_id, reason="t")
    runtime.commands.assert_not_awaited()
    assert logs == []


async def test_kill_all_without_an_instance_only_drops_tracking() -> None:
    service, runtime, workspace_id = service_with_workspace()
    await start_process(service, workspace_id, "p1", "sleep 60")
    service.registry._cache[workspace_id].instance_id = ""
    calls = runtime.commands.await_count
    with structlog.testing.capture_logs() as logs:
        await service.background.kill_all_background_processes(
            workspace_id, reason="stop"
        )
    assert runtime.commands.await_count == calls
    assert workspace_id not in service.background._background_processes
    assert [e["event"] for e in logs] == [
        "background_processes_kill_skipped",
        "background_processes_killed",
    ]
    assert logs[1]["kill_attempted"] is False


async def test_kill_all_steps_survive_failures_and_survivors_are_logged() -> None:
    service, runtime, workspace_id = service_with_workspace()
    first = await start_process(service, workspace_id, "p1", "sleep 60")
    second = await start_process(service, workspace_id, "p2", "sleep 60")
    dispatch = runtime.commands.side_effect

    async def broken_guest(instance_id, command):
        shell = command.argv[-1]
        if shell.startswith(f"kill -TERM -{first['pid']} "):
            raise RuntimeError("signal channel closed")
        if f"-{second['pid']} " in shell and "kill -" in shell and "-0" not in shell:
            return 0, ""  # p2 ignores every signal and survives
        return await dispatch(instance_id, command)

    runtime.commands.side_effect = broken_guest
    with (
        unittest.mock.patch(
            "src.services.sessions.background.recovery.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep,
        structlog.testing.capture_logs() as logs,
    ):
        await service.background.kill_all_background_processes(
            workspace_id, reason="remove"
        )
    assert sleep.await_count == 11  # the full grace, p2 never exits
    assert runtime.alive[first["pid"]] is False  # KILL still ran after TERM failed
    assert runtime.alive[second["pid"]] is True
    events = [(e["event"], e.get("process_id"), e["log_level"]) for e in logs]
    assert ("background_process_kill_failed", "p1", "error") in events
    survivors = [
        e[1:] for e in events if e[0] == "background_process_survived_kill_all"
    ]
    assert survivors == [("p2", "warning")]
    assert workspace_id not in service.background._background_processes


async def test_kill_all_treats_failing_probes_as_alive_and_still_kills() -> None:
    service, runtime, workspace_id = service_with_workspace()
    started = await start_process(service, workspace_id, "p1", "sleep 60")
    dispatch = runtime.commands.side_effect
    probes = 0

    async def flaky_probe(instance_id, command):
        nonlocal probes
        if command.argv[-1].startswith("kill -0 "):
            probes += 1
            if probes == 2:  # the first grace poll
                raise RuntimeError("probe timed out")
        return await dispatch(instance_id, command)

    runtime.commands.side_effect = flaky_probe
    runtime.ignore_term = True
    with unittest.mock.patch(
        "src.services.sessions.background.recovery.asyncio.sleep",
        new_callable=AsyncMock,
    ) as sleep:
        await service.background.kill_all_background_processes(
            workspace_id, reason="stop"
        )
    assert sleep.await_count >= 1
    assert runtime.alive[started["pid"]] is False
    assert any("kill -KILL" in shell for shell in runtime.killed)
