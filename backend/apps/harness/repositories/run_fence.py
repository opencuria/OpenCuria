"""The write fence of a run: only its current owner changes its rows.

Whoever takes a run over rotates its ``owner_token``. A worker enters the fence
of a run (:func:`common.write_fence.write_fence`) before it writes anything for
it, and every repository method a run writes through holds that fence.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from apps.harness.models.engine_runs import HarnessRun
from common.exceptions import ConflictError


class RunOwnershipLostError(ConflictError):
    """Another worker owns the run; nothing of the failed write was stored."""

    def __init__(self) -> None:
        super().__init__(
            "The run belongs to another execution worker", code="run_ownership_lost"
        )


@dataclass
class RunFence:
    """One owner's authority to write for one run."""

    run_id: uuid.UUID
    owner_token: uuid.UUID
    #: Set once a write or the heartbeat found out that the authority is gone.
    lost: bool = False

    def hold(self) -> None:
        """Lock the run until the current transaction ends.

        Raises:
            RunOwnershipLostError: When the run was taken over or deleted.
        """
        owned = HarnessRun.objects.select_for_update(no_key=True).filter(
            id=self.run_id, owner_token=self.owner_token
        )
        if not owned.values_list("id", flat=True):
            self.lost = True
            raise RunOwnershipLostError
