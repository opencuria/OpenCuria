"""python-socketio packets, as far as the runner's frame limit uses them."""

from typing import Any

CONNECT: int
DISCONNECT: int
EVENT: int
ACK: int
CONNECT_ERROR: int
BINARY_EVENT: int
BINARY_ACK: int

class Packet:
    packet_type: int
    data: Any
    namespace: str | None
    attachment_count: int
    attachments: list[bytes]
    def __init__(
        self,
        packet_type: int = ...,
        data: object = None,
        namespace: str | None = None,
    ) -> None: ...
    def encode(self) -> str | bytes | list[str | bytes]: ...
    def decode(self, encoded_packet: str | bytes) -> int: ...
    def add_attachment(self, attachment: bytes) -> bool: ...
