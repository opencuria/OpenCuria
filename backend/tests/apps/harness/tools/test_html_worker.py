"""Tests for the isolated HTML converter: its formats and its limits."""

from __future__ import annotations

import io
import resource
from types import SimpleNamespace

import pytest

from apps.harness.tools import html_worker

PAGE = (
    "<html><head><style>.a{}</style><script>alert('x')</script></head>"
    "<body><h1>Hello</h1><ul><li>one</li></ul>w&ouml;rld</body></html>"
)


def _run_main(monkeypatch, fmt: str, payload: bytes) -> tuple[bytes, list[object]]:
    """Run the worker in this process; return its output and what it did."""
    events: list[object] = []
    output = io.BytesIO()

    class Stdin(io.BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            events.append("read")
            return super().read(size)

    monkeypatch.setattr(
        html_worker.resource,
        "setrlimit",
        lambda limit, values: events.append((limit, values)),
    )
    monkeypatch.setattr(
        html_worker.os, "nice", lambda more: events.append(("nice", more))
    )
    monkeypatch.setattr(html_worker.sys, "argv", ["html_worker.py", fmt])
    monkeypatch.setattr(
        html_worker.sys, "stdin", SimpleNamespace(buffer=Stdin(payload))
    )
    monkeypatch.setattr(html_worker.sys, "stdout", SimpleNamespace(buffer=output))
    html_worker.main()
    return output.getvalue(), events


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [("markdown", "# Hello\n\n- one\n\nwörld"), ("text", "Helloonewörld")],
)
def test_a_page_is_converted_to_the_asked_format(monkeypatch, fmt, expected) -> None:
    output, _ = _run_main(monkeypatch, fmt, PAGE.encode())

    assert output.decode().strip() == expected


def test_limits_are_applied_before_any_input_is_read(monkeypatch) -> None:
    _, events = _run_main(monkeypatch, "text", b"ok")

    assert events == [
        (resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024)),
        (resource.RLIMIT_CPU, (30, 31)),
        (resource.RLIMIT_FSIZE, (0, 0)),
        (resource.RLIMIT_NOFILE, (32, 32)),
        ("nice", 10),
        "read",
    ]


def test_undecodable_bytes_are_replaced(monkeypatch) -> None:
    output, _ = _run_main(monkeypatch, "text", b"caf\xe9")

    assert output.decode() == "caf�"


def test_the_output_is_limited(monkeypatch) -> None:
    monkeypatch.setattr(html_worker, "MAX_OUTPUT", 4)
    assert _run_main(monkeypatch, "text", b"1234")[0] == b"1234"
    with pytest.raises(SystemExit, match="output limit"):
        _run_main(monkeypatch, "text", b"12345")
