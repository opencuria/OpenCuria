"""A WebSocket client (RFC 6455), as small as the browser of this test needs it."""

from __future__ import annotations

import base64
import contextlib
import os
import socket
import struct

_TEXT, _CLOSE, _PING, _PONG = 0x1, 0x8, 0x9, 0xA
#: Seconds until a connection has to be there.
_CONNECT = 15


class ClosedError(ConnectionError):
    """The connection is over, by the other side or by an error."""


class WebSocket:
    """An open connection."""

    def __init__(self, host: str, port: int, path: str) -> None:
        """Connect to ``ws://host:port/path``.

        Raises:
            OSError: Nobody answers there, or not with a WebSocket.
        """
        self._socket = socket.create_connection((host, port), _CONNECT)
        self._early = b""
        try:
            self._upgrade(authority(host, port), path)
        except BaseException:
            self._socket.close()
            raise

    def _upgrade(self, host: str, path: str) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: http://{host}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self._socket.sendall(request.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            data = self._socket.recv(4096)
            if not data:
                raise ClosedError("The server hung up instead of an answer")
            head += data
        head, _, self._early = head.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in f"{status} ":
            raise ClosedError(f"No WebSocket: {status}")

    def _exactly(self, size: int) -> bytes:
        data, self._early = self._early[:size], self._early[size:]
        while len(data) < size:
            more = self._socket.recv(size - len(data))
            if not more:
                raise ClosedError("The connection ended")
            data += more
        return data

    def _frame(self) -> tuple[bool, int, bytes]:
        first, second = self._exactly(2)
        size = second & 0x7F
        if size == 126:
            (size,) = struct.unpack(">H", self._exactly(2))
        elif size == 127:
            (size,) = struct.unpack(">Q", self._exactly(8))
        return bool(first & 0x80), first & 0x0F, self._exactly(size)

    def _put(self, kind: int, data: bytes) -> None:
        size = len(data)
        if size < 126:
            head = struct.pack(">BB", 0x80 | kind, 0x80 | size)
        elif size < 1 << 16:
            head = struct.pack(">BBH", 0x80 | kind, 0x80 | 126, size)
        else:
            head = struct.pack(">BBQ", 0x80 | kind, 0x80 | 127, size)
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[at & 3] for at, byte in enumerate(data))
        self._socket.sendall(head + mask + masked)

    def send(self, text: str) -> None:
        """Send a message; one thread at a time.

        Raises:
            OSError: The connection is over.
        """
        self._put(_TEXT, text.encode())

    def receive(self, seconds: float) -> str:
        """Return the next message.

        Raises:
            ClosedError: The connection is over.
            TimeoutError: Nothing came within *seconds*.
        """
        self._socket.settimeout(seconds)
        whole = b""
        while True:
            last, kind, data = self._frame()
            if kind == _CLOSE:
                raise ClosedError(
                    f"The server closed: {data[2:].decode('utf-8', 'replace')}"
                )
            if kind == _PING:
                self._put(_PONG, data)
            elif kind != _PONG:
                whole += data
                if last:
                    return whole.decode()

    def close(self) -> None:
        """End the connection at once; whoever receives gets ``ClosedError``."""
        with contextlib.suppress(OSError):
            self._socket.shutdown(socket.SHUT_RDWR)
        self._socket.close()


def authority(host: str, port: int) -> str:
    """Return host and port as a browser writes them: the server compares its origin."""
    return host if port == 80 else f"{host}:{port}"
