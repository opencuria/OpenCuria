"""The last update of this runner, in a file of its state directory.

The runner writes the first states of an update it starts itself, and the end of one
that nobody works on any more. The installer writes all others. Whichever version of
the runner runs reports them.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import PayloadContractError, conform
from src.runtime.json_values import is_dict
from src.runtime.qemu.storage import write_private_file

logger = structlog.get_logger(__name__)

_FILE = "control/update.json"
_SCHEMA = 1


def read_update_state(state_dir: str | Path) -> protocol.RunnerUpdateState | None:
    """Return the progress or outcome of the last update; None without one.

    A file nobody can read is no reason to stay away from the backend.
    """
    path = Path(state_dir).expanduser() / _FILE
    try:
        return _parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("update_state_unreadable", error=str(exc))
        return None


def write_update_state(
    state_dir: str | Path,
    update: protocol.RunnerUpdateState,
    *,
    installed: str | None = None,
) -> None:
    """Replace the state; *installed* is the version that the update leaves.

    Without it, that is what the state so far says.
    """
    path = Path(state_dir).expanduser() / _FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    document = {
        "schema": _SCHEMA,
        "target": update["target"],
        "from": _version_left(path) if installed is None else installed,
        "state": update["state"],
        "reason": update.get("reason"),
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    write_private_file(path, json.dumps(document) + "\n")


def _version_left(path: Path) -> object:
    document: object = json.loads(path.read_text(encoding="utf-8"))
    return document.get("from") if is_dict(document) else None


def _parse(text: str) -> protocol.RunnerUpdateState:
    """Return what the file tells; raise ``ValueError`` if it is something else."""
    document: object = json.loads(text)
    if not is_dict(document):
        raise PayloadContractError("The update state is not an object")
    # Fields that a later version added are not part of the contract.
    return conform(
        protocol.RUNNER_UPDATE_STATUS,
        {name: value for name, value in document.items() if value is not None},
    )
