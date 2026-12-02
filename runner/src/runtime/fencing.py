"""Admission of live runtime calls while a workspace may be captured.

Runtime components guard their calls with :func:`live_interaction`; the
services layer supplies the fence (``services.capture_fence.CaptureFence``).
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import wraps
from typing import Any, Protocol, TypeVar

Method = TypeVar("Method", bound=Callable[..., Any])


class InteractionFence(Protocol):
    """Admits live calls to a workspace and rejects calls made stale."""

    def interaction(
        self, workspace_id: uuid.UUID, *, coordinated: bool = False
    ) -> AbstractAsyncContextManager[None]:
        """Admit one live call to *workspace_id* for the context's duration."""
        ...

    def check_current(self, workspace_id: uuid.UUID) -> None:
        """Reject admitted work made stale while waiting for a manager lock."""
        ...


def live_interaction(method: Method) -> Method:
    """Guard live runtime calls, including session-ID writes."""
    signature = inspect.signature(method)

    def workspace(
        self: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> uuid.UUID | None:
        bound = signature.bind(self, *args, **kwargs).arguments
        if "workspace_id" in bound:
            return bound["workspace_id"]
        for argument, attribute in (
            ("terminal_id", "_terminals"),
            ("connection_id", "_streams"),
        ):
            if argument in bound:
                entry = getattr(self, attribute).get(bound[argument])
                return getattr(entry, "workspace_id", None)
        return None

    @asynccontextmanager
    async def admission(
        self: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> AsyncIterator[None]:
        fence = self.capture_fence
        ws = workspace(self, args, kwargs)
        if fence is None or ws is None:
            yield
        else:
            async with fence.interaction(ws):
                yield

    @wraps(method)
    async def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
        async with admission(self, args, kwargs):
            return await method(self, *args, **kwargs)

    return wrapped  # type: ignore[return-value]
