"""What identifies an execution worker to the others and to the database."""

from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class WorkerIdentity:
    """What one worker lifetime calls itself."""

    owner_id: uuid.UUID
    release: str = ""
    version: str = ""


def database_client_name(owner_id: uuid.UUID) -> str:
    """Name a worker's PostgreSQL connections, so that others can end them."""
    return f"opencuria-execution-{owner_id}"


class NoSuchWorkerError(LookupError):
    """No live worker matches what should become active."""
