"""Work that belongs together takes turns, in the order it arrived."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncGenerator, Generator, Hashable
from dataclasses import dataclass, field
from typing import Generic, TypeVar

from common.exceptions import ConflictError

KeyT = TypeVar("KeyT", bound=Hashable)


@dataclass(eq=False)
class _Place:
    """The place of one arrival in its queue."""

    #: Bytes to send, which may go along with those of the place before.
    piece: bytes
    went_along: bool = False
    given_up: bool = False


@dataclass
class _Queue:
    """What has arrived for one key and is not done yet."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    places: list[_Place] = field(default_factory=list[_Place])
    size: int = 0
    #: More arrived than may wait; nothing is taken until the rest is gone.
    overflowed: bool = False

    def admit(self, piece: bytes, max_size: int | None) -> _Place:
        """Return a place at the end.

        Raises:
            ConflictError: Too much is waiting; what waits is given up as well.
        """
        if max_size is not None and self.places:
            self.overflowed |= self.size + len(piece) > max_size
        if self.overflowed:
            self._give_up([each for each in self.places if not each.went_along])
            raise ConflictError("Too much is waiting to be sent")
        place = _Place(piece)
        self.places.append(place)
        self.size += len(piece)
        return place

    def leave(self, place: _Place) -> None:
        """Remove a place whose work is done."""
        self.places.remove(place)
        self.size -= len(place.piece)

    @contextlib.contextmanager
    def pieces(self, place: _Place) -> Generator[bytes]:
        """Yield the bytes to send now that it is the turn of *place*.

        Raises:
            ConflictError: What came before failed.
        """
        if place.given_up:
            raise ConflictError("What came before could not be sent")
        taken = [] if place.went_along else [place, *self._followers(place)]
        for each in taken:
            each.went_along = True
        try:
            yield b"".join(each.piece for each in taken)
        except BaseException as exc:
            # Nobody knows how much of the bytes was sent.
            if place.piece or isinstance(exc, ConflictError):
                self._give_up(self.places)
            raise

    def _followers(self, place: _Place) -> list[_Place]:
        """Return the places right behind *place* whose pieces can go with it."""
        behind = self.places[self.places.index(place) + 1 :] if place.piece else []
        return list(itertools.takewhile(lambda each: bool(each.piece), behind))

    @staticmethod
    def _give_up(places: list[_Place]) -> None:
        for place in places:
            place.given_up = True


class Turns(Generic[KeyT]):
    """Runs the work of each key one after the other (used on one event loop).

    Work that raises ``ConflictError``, or anything while it sends bytes, takes
    along whatever is waiting behind it: the rest of a command must never arrive
    without its beginning.
    """

    def __init__(self, *, max_size: int | None = None) -> None:
        """Let at most *max_size* bytes wait per key; a single piece may be larger."""
        self._max_size = max_size
        self._queues: dict[KeyT, _Queue] = {}

    @contextlib.asynccontextmanager
    async def turn(self, key: KeyT, piece: bytes = b"") -> AsyncGenerator[bytes]:
        """Wait for the turn of this work; yield the bytes to send in it.

        These are *piece* and the ones waiting right behind it, whose own turns
        find nothing left to send.

        Raises:
            ConflictError: Too much is waiting, or what came before failed.
        """
        queue = self._queues.setdefault(key, _Queue())
        place = queue.admit(piece, self._max_size)
        try:
            async with queue.lock:
                with queue.pieces(place) as pieces:
                    yield pieces
        finally:
            queue.leave(place)
            if not queue.places:
                del self._queues[key]
