"""Process-wide registration point for the ``HarnessGateway`` port.

The harness app depends on runners, never the other way round. It
registers its gateway implementation from ``HarnessConfig.ready()`` and
the runner service resolves it here, so ``apps.runners`` stays free of
``apps.harness`` imports (guarded by ``tests/test_dependency_direction.py``).
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.runners.services.ports import HarnessGateway


@dataclass
class _Registration:
    """The harness gateway registered in this process, if any."""

    gateway: HarnessGateway | None = None


_registration = _Registration()


def register_harness_gateway(gateway: HarnessGateway) -> None:
    """Install the process-wide harness gateway."""
    _registration.gateway = gateway


def get_harness_gateway() -> HarnessGateway:
    """Return the registered harness gateway.

    Raises:
        RuntimeError: If the harness app has not registered a gateway.
    """
    if _registration.gateway is None:
        raise RuntimeError("No harness gateway registered")
    return _registration.gateway
