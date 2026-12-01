"""QEMU/KVM runtime backend: libvirt for guests, asyncssh for guest access.

Workspaces are QCOW2 copy-on-write overlays on published images, each on its
own isolated network; all guest commands run over SSH.
"""

from __future__ import annotations

from src.runtime.base import RuntimeBackend

from .image_instances import QemuImageInstances
from .observation import QemuObservation


class QemuRuntime(QemuImageInstances, QemuObservation, RuntimeBackend):
    """Compose the QEMU responsibilities into one runtime backend."""
