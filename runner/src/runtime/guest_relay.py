"""Guest program that connects its SSH session with a broker's socket.

Only for guests whose SSH server does not open Unix sockets itself: Windows,
where a native server cannot reach the sockets of MSYS2. It prints one byte
once it is connected and exits 3 if nobody listens. It needs Python 3.8.
"""

from __future__ import annotations

import os
import socket
import sys
import threading

CHUNK = 64 * 1024
CONNECTED = b"+"
#: Exit code: no broker serves this socket.
NOBODY = 3


def _copy(source: int, target: int) -> None:
    """Copy bytes until either side ends."""
    try:
        while data := os.read(source, CHUNK):
            view = memoryview(data)
            while view:
                view = view[os.write(target, view) :]
    except OSError:
        return


def _answer(peer: int) -> None:
    """Copy what the broker sends; the relay ends with it."""
    _copy(peer, 1)
    os._exit(0)


def main(arguments: list[str]) -> int:
    """Copy both directions between this session and the socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        try:
            peer.connect(arguments[0])
        except OSError:
            return NOBODY
        os.write(1, CONNECTED)
        answers = threading.Thread(target=_answer, args=(peer.fileno(),), daemon=True)
        answers.start()
        _copy(0, peer.fileno())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
