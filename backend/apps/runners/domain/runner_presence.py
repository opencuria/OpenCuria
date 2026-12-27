"""Whether a runner is connected, away for a moment, or gone.

A connection ends for some seconds whenever the runner, the API server or the
network between them restarts. A runner that resumes its work (streams, pending
requests) is *away* for ``RUNNER_RECONNECT_GRACE_SECONDS`` then: what uses it
waits. After that, and at once for runners before 1.0, it is *gone*.
"""

from __future__ import annotations

import enum
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings

from .runner_update import NO_UPDATE, ReportedUpdate

#: What a runner must support so that nothing ends with its connection.
RESUMING_CAPABILITIES = frozenset({"streams.resume", "requests.replay"})

#: What a runner must support so that clients can return to their terminals.
_ATTACHING_CAPABILITY = "terminals.attach"

#: Runners report every 15 s. After this silence a runner counts as away, even if
#: the API server that held its connection could not record that.
RUNNER_SILENCE = timedelta(seconds=60)

#: After this silence the recovery process records the runner as disconnected.
RECORDED_SILENCE = timedelta(seconds=90)


class RunnerPresence(enum.Enum):
    """What a runner's row says about its connection."""

    CONNECTED = "connected"
    AWAY = "away"
    GONE = "gone"


@dataclass(frozen=True)
class RunnerRegistration:
    """What a runner tells about itself after it connected."""

    #: Identity of the runner process; every start of the runner has its own.
    process_epoch: str
    #: Empty for runners before 1.0.
    version: str = ""
    capabilities: tuple[str, ...] = ()
    #: Empty for a host whose runner was never updated by itself.
    update: ReportedUpdate = NO_UPDATE


@dataclass(frozen=True)
class RunnerSession:
    """What is recorded about a runner's connection."""

    #: Recorded as connected.
    connected: bool
    #: Its streams and requests outlive a connection.
    resumes: bool
    #: Its process (empty: connected, but not registered yet).
    process_epoch: str
    connected_at: datetime | None
    disconnected_at: datetime | None
    last_heartbeat_at: datetime | None


def resumes_work(capabilities: Collection[str]) -> bool:
    """Return whether a runner's streams and requests outlive a connection."""
    return RESUMING_CAPABILITIES.issubset(capabilities)


def attaches_terminals(capabilities: Collection[str]) -> bool:
    """Return whether terminals go on without a client, which can return to them."""
    return _ATTACHING_CAPABILITY in capabilities


def presence(session: RunnerSession, *, now: datetime) -> RunnerPresence:
    """Return the presence of a runner at *now*."""
    if not session.resumes:
        # LEGACY(runner-without-capabilities): work ends with the connection.
        return RunnerPresence.CONNECTED if session.connected else RunnerPresence.GONE
    if not session.connected:
        since = session.disconnected_at
    elif not session.process_epoch:
        since = session.connected_at
    elif session.last_heartbeat_at is None or (
        now - session.last_heartbeat_at > RUNNER_SILENCE
    ):
        # Not gone, however long ago that was: after a jump of the clock or an
        # outage of the database every runner looks silent until its next
        # heartbeat. The recovery process records a lasting silence.
        return RunnerPresence.AWAY
    else:
        return RunnerPresence.CONNECTED
    grace = timedelta(seconds=settings.RUNNER_RECONNECT_GRACE_SECONDS)
    if since is None or now - since >= grace:
        return RunnerPresence.GONE
    return RunnerPresence.AWAY
