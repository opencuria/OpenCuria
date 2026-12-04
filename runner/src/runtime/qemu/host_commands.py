"""Host programs the QEMU runtime runs (qemu-img, ssh-keygen, nft, ip, ...).

The one place that starts a blocking host process: an argv list, never a
shell; the program resolved to an absolute path; always bounded by a
timeout; output captured as text.
"""

from __future__ import annotations

import errno
import os
import shutil
import subprocess
from collections.abc import Sequence


def host_program(name: str, *, search_path: str | None = None) -> str:
    """Return the absolute path of host program *name* on ``PATH``.

    ``search_path`` replaces ``PATH`` (for example to add sbin directories).
    A missing program raises ``FileNotFoundError``, like starting it would.
    """
    found = shutil.which(name, path=search_path)
    if found is None:
        raise FileNotFoundError(errno.ENOENT, f"Host program not found: {name}", name)
    return found


def host_search_path(*extra_dirs: str) -> str:
    """Return ``PATH`` extended by *extra_dirs* for ``host_program``."""
    return os.pathsep.join([os.environ.get("PATH", ""), *extra_dirs])


def run_host_program(
    argv: Sequence[str], *, timeout: float, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a host program to completion; a nonzero exit raises.

    Raises ``subprocess.CalledProcessError`` (with the captured output),
    ``subprocess.TimeoutExpired`` or ``OSError``.
    """
    return subprocess.run(  # noqa: S603 -- argv list of a resolved host program, no shell
        list(argv),
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
        timeout=timeout,
    )
