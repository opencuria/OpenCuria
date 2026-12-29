"""What the runner tells systemd about itself (``sd_notify``)."""

from __future__ import annotations

import asyncio
import os
import socket

import structlog

logger = structlog.get_logger(__name__)


def notify(state: str) -> None:
    """Send *state* to systemd; without one (started by hand) do nothing."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(
            socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK
        ) as client:
            client.sendto(state.encode(), address)
    except OSError as exc:
        logger.warning("systemd_not_notified", state=state, error=str(exc))


async def feed_watchdog() -> None:
    """Show systemd that the event loop turns, if the unit asks for that.

    It needs neither the disk nor the backend: only a runner that does nothing
    at all any more is ended and started again.
    """
    limit = int(os.environ.get("WATCHDOG_USEC") or 0) / 1_000_000
    while limit:
        notify("WATCHDOG=1")
        await asyncio.sleep(limit / 4)
