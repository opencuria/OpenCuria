"""Paths inside workspace guests, never on the runner host."""

from __future__ import annotations

#: The guest's temporary directory. Files the runner places there carry
#: random names and are created owner-only by the guest command or upload.
GUEST_TMP = "/tmp"  # noqa: S108 -- a directory inside the guest VM, not on this host


def guest_temp_path(name: str) -> str:
    """Return the guest path of *name* in the guest's temporary directory."""
    return f"{GUEST_TMP}/{name}"
