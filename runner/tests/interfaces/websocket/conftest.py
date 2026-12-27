"""Fixtures of the tests that restart a runner."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

from src.interfaces.websocket import connection
from tests.support.restarts import Runner


@pytest.fixture
async def runner(tmp_path: Path) -> AsyncIterator[Runner]:
    """Yield a runner of a real guest process holder; it repeats calls quickly."""
    with (
        patch.object(connection, "_FIRST_RETRY", 0.01),
        patch.object(connection, "_LONGEST_RETRY", 0.05),
    ):
        runner = Runner(tmp_path / "state")
        yield runner
        await runner.service.streams.close_owner_streams("lease")
        await runner.stop()
