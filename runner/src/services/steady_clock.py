"""The time of the runner's records: goes on evenly, whatever sets the clock.

A clock that is corrected, by hand or after a boot, would end every lease at once
or none for hours. So records count from one moment of the wall clock, which the
state directory keeps for as long as the host runs. No guest process outlives
that: after a boot of the host the wall clock counts anew.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import structlog

from src.runtime.json_values import is_json_object
from src.runtime.qemu.storage import write_private_file

logger = structlog.get_logger(__name__)

_FILE = "clock.json"
_SCHEMA = 1
_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


class SteadyClock:
    """Seconds like those of the wall clock when the host's records began."""

    def __init__(self) -> None:
        self._offset = time.time() - time.monotonic()

    def now(self) -> float:
        """Return the time; it never jumps."""
        return self._offset + time.monotonic()

    def go_on(self, state_dir: str | Path) -> None:
        """Continue the time of the runner's last process on this boot of the host."""
        path = Path(state_dir).expanduser() / _FILE
        boot_id = _BOOT_ID.read_text(encoding="ascii").strip()
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if is_json_object(document) and document["boot_id"] == boot_id:
                self._offset = float(document["offset"])
                return
        except FileNotFoundError:
            logger.debug("runner_clock_starts")
        except (ValueError, TypeError, KeyError):
            logger.exception("runner_clock_invalid")
        self._offset = time.time() - time.monotonic()
        document = {"schema": _SCHEMA, "boot_id": boot_id, "offset": self._offset}
        write_private_file(path, json.dumps(document))


#: Of this process; the composition root lets it go on before the first record.
CLOCK = SteadyClock()
