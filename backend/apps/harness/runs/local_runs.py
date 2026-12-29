"""The runs this process drives, as its execution worker answers for them."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterator

import structlog

from apps.harness.engines.runs import RunOwnership
from apps.harness.repositories.run_fence import RunFence

from .state import ActiveRun, RunRegistry

log = structlog.get_logger(__name__)


def _ownership(run: ActiveRun) -> RunOwnership | None:
    return (run.context or {}).get("ownership")


class LocalRuns:
    """Which runs are owned here, and what happens when one is taken over."""

    def __init__(
        self, registry: RunRegistry, cancel_owned_task: Callable[[str], None]
    ) -> None:
        self._registry = registry
        self._cancel_owned_task = cancel_owned_task

    def _driven(self) -> Iterator[tuple[str, RunOwnership]]:
        """Yield the runs a task of this process still works on."""
        for key, run in tuple(self._registry.records.items()):
            ownership = _ownership(run)
            if ownership is not None and (run.task or run.admission):
                yield key, ownership

    def owned(self) -> dict[uuid.UUID, uuid.UUID]:
        """Return each driven run with the owner token it writes with."""
        return {
            ownership.run_id: ownership.owner_token
            for _, ownership in self._driven()
            if not ownership.lost
        }

    def lose(self, run_ids: Collection[uuid.UUID]) -> None:
        """Stop driving runs that belong to another worker now."""
        for key, ownership in self._driven():
            if ownership.run_id in run_ids:
                log.warning(
                    "harness_run_ownership_lost",
                    session_id=key,
                    run_id=str(ownership.run_id),
                )
                ownership.fence.lost = True
        self.end_lost()

    def end_lost(self) -> None:
        """Stop driving every run a refused write told to be lost.

        An engine goes on when the display of its work fails, so the refusal
        alone does not end it. Safe to repeat while the runs end.
        """
        for key, ownership in self._driven():
            if ownership.lost:
                self._cancel_owned_task(key)

    def fence_of(self, session_id: uuid.UUID) -> RunFence | None:
        """Return the write fence of the run that drives *session_id*, if any.

        An external engine drives its subagents' sessions inside its own run.
        """
        key: str | None = str(session_id)
        seen: set[str] = set()
        while key is not None and key not in seen:
            seen.add(key)
            run = self._registry.get(key)
            if run is None:
                return None
            ownership = _ownership(run)
            if ownership is not None:
                return ownership.fence
            key = (run.context or {}).get("external_parent_session_id")
        return None

    @property
    def busy(self) -> bool:
        """Whether any run is admitted, driven or settled here."""
        return any(run.task or run.admission for run in self._registry.records.values())
