"""Buffer caps of chunked harness reads derived from the realtime contract."""

from __future__ import annotations

import math

from apps.harness.access import runner_files
from common.generated import realtime_runner


def test_largest_read_fits_the_chunk_and_buffer_caps() -> None:
    """A read of the contract's absolute cap fits the buffer and the slice cap."""
    encoded = 4 * math.ceil(runner_files.HARNESS_READ_MAX_BYTES / 3)
    assert encoded <= runner_files.HARNESS_READ_MAX_CHARS
    slices = math.ceil(encoded / realtime_runner.FILE_CHUNK_B64_SIZE)
    assert slices <= realtime_runner.FILE_READ_MAX_CHUNKS
