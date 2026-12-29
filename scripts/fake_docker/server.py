"""Runs the fake ``docker`` of scripts/test-install.sh as one process per worker.

An update calls Docker a few hundred times, and starting Python for each would take
most of the test's time. The ``docker`` in the installer's PATH is a Bash script that
sends its directory, input, environment and arguments here and prints the answer.
"""

from __future__ import annotations

import io
import os
import socketserver
import sys
import traceback
from pathlib import Path

from fake_docker.cli import main


class Command(socketserver.StreamRequestHandler):
    """One command line; the server runs them one after the other."""

    def handle(self) -> None:
        """Run the command with the caller's directory, input and environment."""
        received = bytearray()
        while not received.endswith(b"\3"):
            received += self.connection.recv(1 << 20) or b"\3"
        text: str = received.decode()
        directory, given, variables, arguments, _ = text.split("\1")
        os.chdir(directory)
        if variables:
            os.environ.clear()
            os.environ.update(
                dict(pair.split("=", 1) for pair in variables.split("\2")[:-1])
            )
        sys.stdin = io.StringIO(given)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        status = None
        try:
            status = main(arguments.split("\2")[:-1])
        finally:
            if status is None:  # A mistake in the fake fails the command.
                traceback.print_exc()
            printed = [s.getvalue().encode() for s in (sys.stdout, sys.stderr)]
            code = 2 if status is None else status
            sizes = f"{code} {len(printed[0])} {len(printed[1])}\n"
            self.wfile.write(sizes.encode() + b"".join(printed))


class Server(socketserver.TCPServer):
    """Goes on after a mistake in the fake and when a caller was killed."""

    request_queue_size = 64

    def handle_error(self, request: object, client_address: object) -> None:
        """Ignore a caller that is gone; the others have their answer."""


def serve(port_file: str) -> None:
    """Answer until the end of the test; the file names the port."""
    with Server(("127.0.0.1", 0), Command) as server:
        file = Path(f"{port_file}.new")
        file.write_text(str(server.server_address[1]))
        file.rename(port_file)
        server.serve_forever()
