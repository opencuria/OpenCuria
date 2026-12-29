"""Runs between two workers: given away in one step, adopted in one step."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Protocol

from django.db import transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    ExecutionWorkerState,
    HarnessExecutionHeartbeat,
)
from apps.harness.models.engine_runs import (
    LIVE_RUN_STATUSES,
    HarnessHandoverStatus,
    HarnessRun,
    HarnessRunStatus,
)
from apps.harness.repositories.run_fence import RunOwnershipLostError
from common.utils import encrypt_value
from common.wake_signals import wake_signals

#: Wake signal: runs wait for the active worker.
RUN_READY_SIGNAL = "harness-run-ready"


class LeavingRun(Protocol):
    """A paused run with the state that continues it."""

    @property
    def run_id(self) -> uuid.UUID:
        """The run."""
        ...

    @property
    def owner_token(self) -> uuid.UUID:
        """The token its worker writes with."""
        ...

    @property
    def ready_token(self) -> uuid.UUID:
        """The token nobody writes with until the run is adopted."""
        ...

    @property
    def state(self) -> JsonObject:
        """What the next worker continues from."""
        ...


def _locked(run_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, HarnessRun]:
    """Lock the runs in one order and return them."""
    rows = HarnessRun.objects.select_for_update().filter(id__in=run_ids).order_by("id")
    return {row.id: row for row in rows}


def _is_ready(row: HarnessRun) -> bool:
    return row.handover_status == HarnessHandoverStatus.READY.value


class RunHandoverRepository:
    """Database access for runs that move from one worker to the next."""

    @staticmethod
    def store_ready(runs: Sequence[LeavingRun]) -> None:
        """Give the runs of one tree away, all or none; safe to repeat.

        Their engines have ended, so none holds a runner lease any more.

        Raises:
            RunOwnershipLostError: When one of them is not the caller's any more.
        """
        states = {
            run.run_id: encrypt_value(json.dumps(dict(run.state))) for run in runs
        }
        with transaction.atomic():
            rows = _locked([run.run_id for run in runs])
            for run in runs:
                row = rows.get(run.run_id)
                if row is not None and row.owner_token == run.ready_token:
                    continue  # The first attempt was committed after all.
                if (
                    row is None
                    or row.owner_token != run.owner_token
                    or row.status != HarnessRunStatus.RUNNING.value
                ):
                    raise RunOwnershipLostError
                HarnessRun.objects.filter(id=row.id).update(
                    owner_token=run.ready_token,
                    worker_id=None,
                    lease_id=None,
                    lease_epoch="",
                    handover_status=HarnessHandoverStatus.READY,
                    handover_state_encrypted=states[row.id],
                    heartbeat_at=timezone.now(),
                )
            transaction.on_commit(partial(wake_signals().notify, RUN_READY_SIGNAL))

    @staticmethod
    def _ready() -> QuerySet[HarnessRun]:
        return HarnessRun.objects.filter(
            handover_status=HarnessHandoverStatus.READY, status__in=LIVE_RUN_STATUSES
        )

    @classmethod
    def _lines(cls) -> dict[uuid.UUID, list[uuid.UUID]]:
        """Map the chat of each waiting run to its line of waiting ancestors.

        A line starts with the root and ends with the chat itself.
        """
        parents = dict(
            cls._ready()
            .order_by("created_at", "id")
            .values_list("session_id", "session__parent_id")
        )
        lines: dict[uuid.UUID, list[uuid.UUID]] = {}
        for session_id in parents:
            line = [session_id]
            while (above := parents[line[0]]) is not None and above in parents:
                line.insert(0, above)
            lines[session_id] = line
        return lines

    @classmethod
    def list_ready_roots(cls) -> list[uuid.UUID]:
        """Return the chats whose runs wait for the active worker, without subagents."""
        return [
            session_id for session_id, line in cls._lines().items() if len(line) == 1
        ]

    @classmethod
    def ready_tree(cls, session_id: uuid.UUID) -> list[HarnessRun]:
        """Return the waiting runs that move with the one of a chat, parents first."""
        lines = cls._lines()
        if session_id not in lines:
            return []
        root = lines[session_id][0]
        depths = {chat: len(line) for chat, line in lines.items() if line[0] == root}
        rows = (
            cls._ready()
            .select_related("session", "assistant_message")
            .filter(session_id__in=depths)
        )
        return sorted(rows, key=lambda row: depths[row.session_id])

    @staticmethod
    def may_adopt(worker_id: uuid.UUID) -> bool:
        """Whether *worker_id* is the one that continues waiting runs."""
        return HarnessExecutionHeartbeat.objects.filter(
            owner_id=worker_id, state=ExecutionWorkerState.ACTIVE
        ).exists()

    @staticmethod
    def adopt(worker_id: uuid.UUID, tokens: Mapping[uuid.UUID, uuid.UUID]) -> bool:
        """Make the waiting runs of one tree the active worker's; safe to repeat.

        *tokens* maps each run to the token it is written with from now on. The
        state is deleted: it is used once. Returns False when the worker is not
        the active one or a run does not wait any more.
        """
        with transaction.atomic():
            active = (
                HarnessExecutionHeartbeat.objects.select_for_update(no_key=True)
                .filter(owner_id=worker_id, state=ExecutionWorkerState.ACTIVE)
                .exists()
            )
            rows = _locked(list(tokens))
            if tokens and all(
                run_id in rows and rows[run_id].owner_token == token
                for run_id, token in tokens.items()
            ):
                return True  # The first attempt was committed after all.
            if not active or not all(
                run_id in rows and _is_ready(rows[run_id]) for run_id in tokens
            ):
                return False
            for run_id, token in tokens.items():
                HarnessRun.objects.filter(id=run_id).update(
                    owner_token=token,
                    worker_id=worker_id,
                    handover_status=HarnessHandoverStatus.NONE,
                    handover_requested_at=None,
                    handover_state_encrypted="",
                    handover_count=F("handover_count") + 1,
                    heartbeat_at=timezone.now(),
                )
            return True

    @staticmethod
    def _driven(worker_id: uuid.UUID, status: str) -> QuerySet[HarnessRun]:
        return HarnessRun.objects.filter(
            worker_id=worker_id,
            status__in=LIVE_RUN_STATUSES,
            handover_status=status,
        )

    @classmethod
    def mark_requested(cls, worker_id: uuid.UUID) -> int:
        """Show that the runs of *worker_id* were asked to leave it."""
        return cls._driven(worker_id, HarnessHandoverStatus.NONE).update(
            handover_status=HarnessHandoverStatus.REQUESTED,
            handover_requested_at=timezone.now(),
        )

    @classmethod
    def mark_kept(cls, worker_id: uuid.UUID) -> int:
        """Show that the runs of *worker_id* stay after all."""
        return cls._driven(worker_id, HarnessHandoverStatus.REQUESTED).update(
            handover_status=HarnessHandoverStatus.NONE, handover_requested_at=None
        )
