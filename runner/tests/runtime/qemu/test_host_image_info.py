"""Disk image inspection: ``qemu-img info`` must answer one JSON object."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.runtime.qemu import host
from tests.support.qemu import bare_runtime, host_tools, qcow


def _qemu_img(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, output: bytes
) -> AsyncMock:
    process = SimpleNamespace(
        returncode=code, communicate=AsyncMock(return_value=(output, b"stderr"))
    )
    spawn = AsyncMock(return_value=process)
    monkeypatch.setenv("PATH", host_tools(tmp_path / "bin", "qemu-img"))
    monkeypatch.setattr(host.asyncio, "create_subprocess_exec", spawn)
    return spawn


async def test_the_inspection_reads_shared_images_as_json(
    tmp_path, monkeypatch
) -> None:
    spawn = _qemu_img(
        tmp_path, monkeypatch, 0, b'{"virtual-size": 1024, "format": "qcow2"}'
    )
    info = await bare_runtime(tmp_path)._image_info(tmp_path / "disk.qcow2")
    assert info == {"virtual-size": 1024, "format": "qcow2"}
    assert spawn.await_args is not None
    assert spawn.await_args.args == (
        str(tmp_path / "bin" / "qemu-img"),
        "info",
        "--force-share",
        "--output=json",
        str(tmp_path / "disk.qcow2"),
    )


@pytest.mark.parametrize("output", [b"[]", b'"qcow2"', b"null", b"1024"])
async def test_an_answer_that_is_no_object_is_refused(
    tmp_path, monkeypatch, output
) -> None:
    """PY-runner-1: callers index the answer, so anything else fails here."""
    _qemu_img(tmp_path, monkeypatch, 0, output)
    with pytest.raises(ValueError, match="returned no object"):
        await bare_runtime(tmp_path)._image_info(tmp_path / "disk.qcow2")


async def test_a_failed_inspection_hides_the_tool_output(tmp_path, monkeypatch) -> None:
    _qemu_img(tmp_path, monkeypatch, 1, b'{"virtual-size": 1}')
    with pytest.raises(RuntimeError, match=r"^Image inspection failed$"):
        await bare_runtime(tmp_path)._image_info(tmp_path / "disk.qcow2")


@pytest.mark.skipif(not shutil.which("qemu-img"), reason="requires qemu-img")
async def test_a_real_image_reports_its_virtual_size(tmp_path) -> None:
    disk = tmp_path / "disk.qcow2"
    qcow(disk)
    info = await bare_runtime(tmp_path)._image_info(disk)
    assert info["virtual-size"] == 8 * 1024**2
    assert info["format"] == "qcow2"
