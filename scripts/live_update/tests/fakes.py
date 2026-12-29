"""Servers of the tests: one that speaks WebSocket, one that answers requests."""

import contextlib
import http.server
import json
import queue
import socket
import struct
import threading
from dataclasses import dataclass, field


class Peer:
    """The server's end of one WebSocket connection."""

    def __init__(self, connection):
        self._connection = connection
        self._stream = connection.makefile("rb")
        self.request = self._stream.readline().decode()
        while self._stream.readline() not in (b"\r\n", b""):
            pass

    def accept(self):
        self._connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")

    def refuse(self, status="502 Bad Gateway"):
        self._connection.sendall(f"HTTP/1.1 {status}\r\n\r\n".encode())
        self.close()

    def raw(self, data):
        self._connection.sendall(data)

    def send(self, text, *, kind=0x1, last=True):
        data = text.encode()
        head = struct.pack(">B", (0x80 if last else 0) | kind)
        if len(data) < 126:
            head += struct.pack(">B", len(data))
        elif len(data) < 1 << 16:
            head += struct.pack(">BH", 126, len(data))
        else:
            head += struct.pack(">BQ", 127, len(data))
        self.raw(head + data)

    def receive(self):
        """Return kind and text of the next frame, which has to be masked."""
        first, second = self._stream.read(2)
        assert second & 0x80, "clients mask what they send"
        size = second & 0x7F
        if size == 126:
            (size,) = struct.unpack(">H", self._stream.read(2))
        elif size == 127:
            (size,) = struct.unpack(">Q", self._stream.read(8))
        mask = self._stream.read(4)
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(self._stream.read(size)))
        return first & 0x0F, data.decode()

    def close(self):
        with contextlib.suppress(OSError):
            self._connection.shutdown(socket.SHUT_RDWR)
        self._stream.close()
        self._connection.close()


class Sockets:
    """Accepts connections; the test takes them one by one."""

    def __init__(self):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._peers = queue.Queue()
        self._all = []
        self._thread = threading.Thread(target=self._accept)
        self._thread.start()

    def _accept(self):
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            connection.settimeout(10)
            self._all.append(Peer(connection))
            self._peers.put(self._all[-1])

    def next(self):
        return self._peers.get(timeout=10)

    def close(self):
        self._listener.shutdown(socket.SHUT_RDWR)
        self._listener.close()
        self._thread.join()
        for peer in self._all:
            peer.close()


class Programs:
    """Programs as shell scripts that note how they were called."""

    def __init__(self, directory):
        self.directory = directory
        self._calls = directory / "calls"
        directory.mkdir()

    def add(self, name, script=""):
        """Add a program; *script* sees its arguments as ``$*``."""
        program = self.directory / name
        note = f"echo \"{name} $*\" >>'{self._calls}'"
        program.write_text(f"#!/bin/sh\n{note}\n{script}\n")
        program.chmod(0o755)

    @property
    def calls(self):
        """The calls so far, in order."""
        return self._calls.read_text().splitlines() if self._calls.exists() else []


@dataclass
class Asked:
    """A request that arrived."""

    method: str
    path: str
    headers: dict[str, str]
    body: object


@dataclass
class Web:
    """Answers requests with what the test prepared, else with an empty object."""

    #: What to answer, by method and path, one after the other; the last one stays. A
    #: status of 0 hangs up without an answer.
    answers: dict[tuple[str, str], list[tuple[int, object]]] = field(
        default_factory=dict[tuple[str, str], list[tuple[int, object]]]
    )
    asked: list[Asked] = field(default_factory=list[Asked])

    def __post_init__(self):
        web = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self._answer()

            def do_POST(self):
                self._answer()

            def do_PUT(self):
                self._answer()

            def do_PATCH(self):
                self._answer()

            def log_request(self, code="-", size="-"):
                pass

            def _answer(self):
                size = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(size) or b"null")
                asked = Asked(self.command, self.path, dict(self.headers), body)
                web.asked.append(asked)
                waiting = web.answers.get((self.command, self.path), [(200, {})])
                status, document = waiting.pop(0) if len(waiting) > 1 else waiting[0]
                if callable(document):
                    document = document(asked)
                if status:
                    content = json.dumps(document).encode()
                    self.send_response(status)
                    self.send_header("content-length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, args=[0.01])
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()
