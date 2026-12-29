"""Serves the stand-in model to every engine, and the files of the releases."""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import socket
from typing import cast

from live_update.model import chat, messages, responses
from live_update.model.script import Answer, Piece

#: The model of the native engine and of Codex; Claude has names of its own.
NATIVE_MODEL = "stand-in/native"
CODEX_MODEL = "stand-in/codex"
_MODELS = (NATIVE_MODEL, CODEX_MODEL)

Request = socket | tuple[bytes, socket]


class Handler(SimpleHTTPRequestHandler):
    """One request of an engine, or of somebody who wants a file."""

    def __init__(
        self, request: Request, client_address: object, server: StandIn
    ) -> None:
        self._owner = server
        super().__init__(
            request, client_address, server, directory=str(server.directory)
        )

    def do_GET(self) -> None:
        """Answer with the list of models or a file."""
        if self.path.partition("?")[0] == "/v1/models":
            document = {
                "data": chat.catalog(_MODELS),
                "models": responses.catalog([CODEX_MODEL]),
            }
            self._send(200, json.dumps(document).encode())
        elif self.path.startswith("/releases/"):
            super().do_GET()
        else:
            self._send(200, b"{}")

    def do_POST(self) -> None:
        """Answer a conversation with what comes next in it."""
        size = int(self.headers.get("content-length") or 0)
        body = cast("dict[str, object]", json.loads(self.rfile.read(size) or b"{}"))
        path = self.path.partition("?")[0]
        reply: Iterator[Piece]
        if path == "/v1/chat/completions":
            answer = chat.answer(body)
            reply = chat.stream(answer)
        elif path == "/v1/messages":
            answer = messages.answer(body)
            reply = messages.stream(answer)
        elif path == "/v1/responses":
            whole = responses.answer(body)
            answer, reply = whole.answer, responses.stream(whole)
        else:
            self._send(200, b"{}")
            return
        self._note(path, answer)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close")
        self.end_headers()
        try:
            for pause, data in reply:
                self._owner.clock.wait(pause)
                self.wfile.write(data)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self._note(f"{path} left", answer)

    def _send(self, status: int, content: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _note(self, path: str, answer: Answer) -> None:
        """Write down who was told what: never what came with the request."""
        entry = {
            "at": round(time.time(), 2),
            "path": path,
            "name": answer.name,
            "says": "".join(answer.words[:1] + answer.words[-1:]),
            "calls": [call_id for call_id, _ in answer.calls],
        }
        with self._owner.journal.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(entry) + "\n")

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Say nothing: the journal has what matters."""


class StandIn(ThreadingHTTPServer):
    """The server, listening; ``serve_forever`` runs it."""

    #: Nobody sets it: whoever waits for it lets time pass.
    clock = threading.Event()

    def __init__(self, host: str, port: int, directory: Path, journal: Path) -> None:
        self.directory, self.journal = directory, journal
        super().__init__((host, port), Handler)

    def finish_request(self, request: Request, client_address: object) -> None:
        """Let a handler of this server answer."""
        Handler(request, client_address, self)


def main(argv: list[str]) -> None:
    """Serve on ``HOST PORT`` the files of ``DIRECTORY``, with ``JOURNAL``."""
    host, port, directory, journal = argv
    StandIn(host, int(port), Path(directory), Path(journal)).serve_forever()


if __name__ == "__main__":
    main(sys.argv[1:])
