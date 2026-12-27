"""Paths inside workspace guests, never on the runner host."""

from __future__ import annotations

import hashlib

from . import guest_launcher

#: The guest's temporary directory. Files the runner places there carry
#: random names and are created owner-only by the guest command or upload.
GUEST_TMP = "/tmp"  # noqa: S108 -- a directory inside the guest VM, not on this host


def guest_temp_path(name: str) -> str:
    """Return the guest path of *name* in the guest's temporary directory."""
    return f"{GUEST_TMP}/{name}"


#: Guest root of the managed processes' control directories. On Linux it is in
#: memory: a full disk keeps nobody from starting or ending a process, and what a
#: guest's restart ended leaves nothing behind.
GUEST_CONTROL_ROOT = guest_launcher.CONTROL_ROOT


def guest_control_path(name: str) -> str:
    """Return the guest control directory of the managed process *name*."""
    return f"{GUEST_CONTROL_ROOT}/{hashlib.sha256(name.encode()).hexdigest()}"
