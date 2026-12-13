"""The TCP relay guest program and its host and port validation."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import tempfile
import threading
import unittest

import pytest

from src.services.sessions.streams.tcp_relay import (
    TCP_RELAY_CODE,
    validate_stream_host,
    validate_stream_port,
)


class RelayFullDuplexTests(unittest.TestCase):
    def test_relay_uses_os_read_and_survives_stdin_eof(self) -> None:
        # No BufferedReader.read after select (would block past select).
        assert "os.read(stdin_fd" in TCP_RELAY_CODE.replace("_os.read", "os.read")
        assert "fdin.read(" not in TCP_RELAY_CODE
        # stdin EOF half-closes but the loop keeps reading the server.
        assert "SHUT_WR" in TCP_RELAY_CODE
        # Find the stdin-EOF branch and assert no `break` right after
        # shutdown: the relay must keep draining the server reply.
        idx = TCP_RELAY_CODE.index("conn.shutdown(socket.SHUT_WR)")
        after = TCP_RELAY_CODE[idx : idx + 600]
        assert "break" not in after.split("conn_write_closed = True")[1][:200]


async def test_relay_request_halfclose_response() -> None:
    """Run the real relay against a local TCP server in a local process."""
    response = b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nhello"
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received: list[bytes] = []

    def _serve() -> None:
        conn, _ = server.accept()
        with conn:
            data = b""
            conn.settimeout(10)
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            received.append(data)
            conn.sendall(response)
            conn.shutdown(socket.SHUT_WR)

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as fh:
        fh.write(TCP_RELAY_CODE)
        relay_path = fh.name
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            relay_path,
            "--",
            "127.0.0.1",
            str(port),
            "0",
            "127.0.0.1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # communicate() closes stdin after the request: the relay sees EOF.
        out, err = await asyncio.wait_for(
            proc.communicate(b"GET / HTTP/1.0\r\n\r\n"), 20
        )
    finally:
        os.unlink(relay_path)
        server.close()
    assert proc.returncode == 0, f"relay stderr: {err!r}"
    assert out == response
    assert received[0] == b"GET / HTTP/1.0\r\n\r\n"


def test_known_hosts_names_and_addresses_are_accepted() -> None:
    for host in ("localhost", "127.0.0.1", "::1", "example.com", " db.internal "):
        assert validate_stream_host(host) == host.strip()
    assert validate_stream_host("2001:db8::7") == "2001:db8::7"
    assert validate_stream_host("a" + "b" * 253 + "c") == "a" + "b" * 253 + "c"


@pytest.mark.parametrize(
    "host",
    [
        "",
        "   ",
        "a b",
        "x" * 256,
        "a\nb",
        "a\x00b",
        "http://x",
        "-lead",
        "trail-",
        "a_b",
    ],
)
def test_other_hosts_are_refused(host: str) -> None:
    with pytest.raises(ValueError, match="Invalid stream host"):
        validate_stream_host(host)


@pytest.mark.parametrize(
    ("port", "number"),
    [(1, 1), (8080, 8080), (65535, 65535), (443.0, 443), ("5432", 5432), (" 22 ", 22)],
)
def test_ports_arrive_as_json_numbers_or_digit_strings(
    port: object, number: int
) -> None:
    assert validate_stream_port(port) == number


@pytest.mark.parametrize(
    "port",
    [0, 65536, -1, True, False, "x", "", None, [80], {"port": 80}, float("inf"), 1e30],
)
def test_other_ports_are_refused_without_coercion(port: object) -> None:
    with pytest.raises(ValueError, match="Invalid stream port"):
        validate_stream_port(port)
