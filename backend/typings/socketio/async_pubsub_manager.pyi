"""The base of client managers that share events between processes."""

from collections.abc import AsyncGenerator
from typing import Any

from . import AsyncManager

class AsyncPubSubManager(AsyncManager):
    name: str
    channel: str
    def __init__(
        self,
        channel: str = "socketio",
        write_only: bool = False,
        logger: object = None,
        json: object = None,
    ) -> None: ...
    # What a subclass implements: send a message, and yield those of others.
    async def _publish(self, data: dict[str, Any]) -> None: ...
    def _listen(self) -> AsyncGenerator[str]: ...
