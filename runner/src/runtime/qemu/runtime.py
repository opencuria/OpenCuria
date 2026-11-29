"""QEMU/KVM runtime backend: libvirt for guests, asyncssh for guest access.

Workspaces are QCOW2 copy-on-write overlays on published images, each on its
own isolated network; all guest commands run over SSH.
"""

from __future__ import annotations

from ..base import RuntimeBackend
from .artifacts import QemuImageArtifacts
from .observation import QemuObservation


class QemuRuntime(QemuImageArtifacts, QemuObservation, RuntimeBackend):
    """Compose the QEMU responsibilities into one runtime backend."""
