"""A steering channel that records the batches it delivers."""

from __future__ import annotations

from apps.harness.contracts.steering import SteerEntry, SteeringChannel


def recording_channel() -> tuple[SteeringChannel, list[list[str]]]:
    """Return a channel and the contents of every batch it delivered."""
    batches: list[list[str]] = []

    async def deliver(entries: list[SteerEntry]) -> None:
        batches.append([entry.content for entry in entries])

    return SteeringChannel(deliver=deliver), batches
