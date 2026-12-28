"""Tests for running parsers of untrusted input in a process of their own."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from common.isolated_worker import WorkerFailedError, run_isolated


def _worker(tmp_path: Path, source: str) -> Path:
    worker = tmp_path / "worker.py"
    worker.write_text(source)
    return worker


async def test_a_worker_answers_on_its_output(tmp_path) -> None:
    worker = _worker(
        tmp_path,
        "import sys\n"
        "sys.stdout.buffer.write(sys.argv[1].encode() + sys.stdin.buffer.read())\n",
    )

    assert await run_isolated(worker, b"payload", "got ", seconds=30) == b"got payload"


async def test_a_worker_sees_no_secret_and_no_module_of_its_directory(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("DJANGO_SECRET_KEY", "server secret")
    (tmp_path / "json.py").write_text("raise SystemExit(1)\n")
    worker = _worker(tmp_path, "import json, os\nprint(json.dumps(sorted(os.environ)))")

    output = await run_isolated(worker, b"", seconds=30)

    assert b"LANG" in output
    assert b"DJANGO_SECRET_KEY" not in output


async def test_a_crashed_worker_is_an_error(tmp_path) -> None:
    worker = _worker(tmp_path, "print('half an answer')\nraise RuntimeError('details')")

    with pytest.raises(WorkerFailedError, match=r"^worker\.py ended with an error$"):
        await run_isolated(worker, b"", seconds=30)


@pytest.mark.parametrize("cancel", [False, True])
async def test_a_worker_never_outlives_its_caller(
    tmp_path, monkeypatch, cancel: bool
) -> None:
    original = asyncio.create_subprocess_exec
    created = asyncio.Event()
    children = []

    async def start(*args, **kwargs):
        process = await original(*args, **kwargs)
        children.append(process)
        created.set()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    worker = _worker(tmp_path, "import time\ntime.sleep(60)\n")
    task = asyncio.create_task(run_isolated(worker, b"", seconds=30 if cancel else 0.1))
    await created.wait()
    if cancel:
        task.cancel()

    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    assert children[0].returncode is not None
