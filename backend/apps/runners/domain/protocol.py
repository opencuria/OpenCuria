"""Wire limits of the runner file channel shared by the backend layers.

The runner daemon defines its own copies; ``common/tests/test_runner_protocol.py``
keeps them equal.
"""

from __future__ import annotations

#: Base64 characters per ``harness:read_file_chunk`` slice: the runner's
#: ``CHUNK_B64_SIZE`` in ``runner/src/interfaces/file_transfers.py``.
FILE_CHUNK_B64_SIZE = 256 * 1024

#: Max slices of one chunked read. 100 MiB of raw bytes encode to ~534
#: slices; the cap leaves headroom for padding while rejecting unbounded
#: ``total_chunks`` announcements.
FILE_READ_MAX_CHUNKS = 560
