"""Helpers shared by the config tests."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]


def run_python(code: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run *code* in a fresh interpreter in ``backend/`` with only PATH and *env*.

    Settings and logging are process-wide; a fresh interpreter starts from
    nothing, like the ASGI server or a ``manage.py`` command.
    """
    return subprocess.run(  # noqa: S603 -- this interpreter running test code, no shell
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env={"PATH": os.environ.get("PATH", ""), **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
