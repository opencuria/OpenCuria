"""Waiting for a guest to power off, with a deadline."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import libvirt
import pytest

from src.runtime.qemu.host import wait_shut_off


def _domain(states: list[int]) -> MagicMock:
    domain = MagicMock()
    domain.state.side_effect = [(state, 0) for state in states]
    return domain


@pytest.mark.asyncio
async def test_returns_once_the_guest_is_shut_off() -> None:
    domain = _domain(
        [
            libvirt.VIR_DOMAIN_RUNNING,
            libvirt.VIR_DOMAIN_RUNNING,
            libvirt.VIR_DOMAIN_SHUTOFF,
        ]
    )
    polls: list[int] = []

    async def on_poll() -> None:
        polls.append(domain.state.call_count)

    deadline = asyncio.get_running_loop().time() + 60
    await wait_shut_off(
        domain, deadline, RuntimeError("late"), interval=0, on_poll=on_poll
    )

    assert polls == [1, 2]
    domain.destroy.assert_not_called()


@pytest.mark.asyncio
async def test_destroys_the_guest_and_raises_past_the_deadline() -> None:
    domain = _domain([libvirt.VIR_DOMAIN_RUNNING])
    domain.destroy.side_effect = libvirt.libvirtError("already gone")
    overdue = RuntimeError("Guest did not finish")

    deadline = asyncio.get_running_loop().time() - 1
    with pytest.raises(RuntimeError, match="Guest did not finish"):
        await wait_shut_off(domain, deadline, overdue, interval=0)

    domain.destroy.assert_called_once()
