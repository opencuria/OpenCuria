"""The identity by which the runner recognizes what its last process left."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import structlog

from src.runtime.json_values import is_dict
from src.runtime.qemu.storage import write_private_file

logger = structlog.get_logger(__name__)

_FILE = "runner-identity.json"
_SCHEMA = 1


def load_lease_epoch(state_dir: str | Path) -> str:
    """Return the epoch of this state directory's leases; the first call sets it.

    It outlives the process: leases of the same epoch are taken over after a
    restart. Without a readable identity nothing that was left is recognized,
    so everything is closed as foreign.
    """
    path = Path(state_dir).expanduser() / _FILE
    try:
        epoch = _parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        epoch = None
    except ValueError:
        logger.exception("runner_identity_invalid")
        epoch = None
    if epoch is None:
        epoch = str(uuid.uuid4())
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private_file(path, json.dumps({"schema": _SCHEMA, "epoch": epoch}))
    return epoch


def _parse(text: str) -> str:
    """Return the epoch of an identity file; raise ``ValueError`` without one."""
    document: object = json.loads(text)
    epoch = document.get("epoch") if is_dict(document) else None
    return str(uuid.UUID(str(epoch)))
