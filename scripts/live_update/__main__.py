"""``python3 -m live_update --throwaway``, from ``scripts/`` as root."""

from __future__ import annotations

import argparse
import secrets
import sys
import tempfile
from pathlib import Path

from live_update import machine
from live_update.tools import CheckError
from live_update.trial import Trial
from release.tools import ReleaseError, error, say


def _options(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="live_update", description=__doc__)
    parser.add_argument(
        "--throwaway",
        action="store_true",
        help="nobody needs this machine afterwards: OpenCuria is installed and broken",
    )
    parser.add_argument("--seed", type=int, help="repeat a run with its chances")
    parser.add_argument("--logs", type=Path, help="where the logs go")
    parser.add_argument(
        "--images",
        default="live-update",
        help="prefix of images that are built already",
    )
    parser.add_argument("--only", choices=("update",), help="leave out the failures")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Install, load, update, break and check; returns the exit status."""
    options = _options(argv)
    try:
        machine.require(machine.refusal(declared=options.throwaway))
    except ReleaseError as reason:
        error(str(reason))
        return 2
    seed = secrets.randbelow(1 << 32) if options.seed is None else options.seed
    logs = options.logs or Path(tempfile.mkdtemp(prefix="live-update-logs-"))
    say(f"The seed is {seed}; the logs are in {logs}")
    trial = Trial(logs, seed, options.images)
    try:
        trial.run(failures=options.only is None)
    except (CheckError, ReleaseError) as problem:
        error(f"{problem}\nThe logs are in {logs}, the seed was {seed}")
        return 1
    finally:
        trial.end()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
