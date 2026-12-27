"""Ids of runner requests and streams that name the process waiting for them.

Several backend processes talk to one runner, and its replies reach whichever
API process holds its connection. An id tells which process a reply belongs to,
so that only this one can say for sure that nobody waits for it any more.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

#: This process; every start is a new one, so ids of a dead process stay foreign.
PROCESS_ID = uuid.uuid4().hex[:16]


def new_correlation_id(process_id: str = PROCESS_ID) -> str:
    """Return a unique id of a request or stream of *process_id*."""
    return f"{process_id}-{uuid.uuid4().hex}"


def owning_process(reply: Mapping[str, object]) -> str:
    """Return the process a runner's reply belongs to (empty: to none)."""
    correlation = reply.get("connection_id") or reply.get("request_id")
    if not isinstance(correlation, str):
        return ""
    process_id, separator, _ = correlation.partition("-")
    return process_id if separator else ""
