"""Wire limits that the backend and the runner daemon each define stay equal."""

from __future__ import annotations

import ast
import math
from pathlib import Path

import pytest

from apps.harness.access import runner_files
from apps.runners.domain import protocol
from apps.runners.services.domains.process_state import ProcessStateService

RUNNER_SRC = Path(__file__).resolve().parents[3] / "runner" / "src"
_ARITHMETIC = (ast.Expression, ast.Constant, ast.BinOp, ast.Mult, ast.Add, ast.Pow)


def _runner_constant(relative_path: str, name: str) -> int:
    """Evaluate a module-level integer constant of the runner source."""
    tree = ast.parse((RUNNER_SRC / relative_path).read_text())
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(getattr(target, "id", None) == name for target in targets):
            expression = ast.Expression(node.value)
            assert all(isinstance(n, _ARITHMETIC) for n in ast.walk(expression))
            return eval(compile(expression, relative_path, "eval"), {})
    raise AssertionError(f"{name} not found in runner/src/{relative_path}")


#: Backend value, runner module below ``runner/src`` and the runner's name.
RUNNER_COPIES = [
    (protocol.FILE_CHUNK_B64_SIZE, "interfaces/file_transfers.py", "CHUNK_B64_SIZE"),
    (runner_files.HARNESS_WRITE_MAX_BYTES, "services/files.py", "FILE_UPLOAD_MAX_SIZE"),
    (
        runner_files.HARNESS_READ_MAX_BYTES,
        "services/files.py",
        "FILE_READ_ABSOLUTE_MAX_SIZE",
    ),
    (
        runner_files.HARNESS_READ_DEFAULT_BYTES,
        "services/files.py",
        "FILE_READ_DEFAULT_MAX_SIZE",
    ),
    (
        ProcessStateService.VERIFY_BATCH_SIZE,
        "services/sessions/background/guest.py",
        "_BACKGROUND_VERIFY_MAX_ENTRIES",
    ),
]


@pytest.mark.parametrize(
    ("backend", "runner_path", "runner_name"),
    RUNNER_COPIES,
    ids=[name for _, _, name in RUNNER_COPIES],
)
def test_backend_limit_equals_the_runner_copy(backend, runner_path, runner_name):
    assert backend == _runner_constant(runner_path, runner_name)


def test_largest_read_fits_the_chunk_and_buffer_caps() -> None:
    encoded = 4 * math.ceil(runner_files.HARNESS_READ_MAX_BYTES / 3)
    assert encoded <= runner_files.HARNESS_READ_MAX_CHARS
    assert (
        math.ceil(encoded / protocol.FILE_CHUNK_B64_SIZE)
        <= protocol.FILE_READ_MAX_CHUNKS
    )
