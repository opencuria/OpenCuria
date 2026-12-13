"""python-socketio packets, as far as the runner's frame limit uses them."""

EVENT: int

class Packet:
    def __init__(self, packet_type: int = ..., data: object = None) -> None: ...
    def encode(self) -> str | bytes | list[str | bytes]: ...
