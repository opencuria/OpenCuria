"""Admission of live runtime calls while a workspace may be captured.

Runtime components guard their calls with :func:`live_interaction`; the
services layer supplies the fence (``services.capture_fence.CaptureFence``).
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import wraps
from types import CoroutineType
from typing import Any, Concatenate, ParamSpec, Protocol, TypeVar

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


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


class FencedComponent(Protocol):
    """A component whose live runtime calls a capture fence may admit."""

    @property
    def capture_fence(self) -> InteractionFence | None:
        """The fence admitting this component's live calls, if any."""
        ...


_Component = TypeVar("_Component", bound=FencedComponent)


def live_interaction(
    method: Callable[Concatenate[_Component, _Params], Coroutine[Any, Any, _Result]],
) -> Callable[Concatenate[_Component, _Params], CoroutineType[Any, Any, _Result]]:
    """Guard live runtime calls, including session-ID writes."""
    signature = inspect.signature(method)

    def workspace(
        component: _Component, args: tuple[object, ...], kwargs: dict[str, object]
    ) -> uuid.UUID | None:
        bound = signature.bind(component, *args, **kwargs).arguments
        if "workspace_id" in bound:
            return bound["workspace_id"]
        for argument, attribute in (
            ("terminal_id", "_terminals"),
            ("connection_id", "_streams"),
        ):
            if argument in bound:
                entry = getattr(component, attribute).get(bound[argument])
                return getattr(entry, "workspace_id", None)
        return None

    @asynccontextmanager
    async def admission(
        component: _Component, args: tuple[object, ...], kwargs: dict[str, object]
    ) -> AsyncGenerator[None, None]:
        fence = component.capture_fence
        ws = workspace(component, args, kwargs)
        if fence is None or ws is None:
            yield
        else:
            async with fence.interaction(ws):
                yield

    @wraps(method)
    async def wrapped(
        component: _Component, *args: _Params.args, **kwargs: _Params.kwargs
    ) -> _Result:
        async with admission(component, args, kwargs):
            return await method(component, *args, **kwargs)

    return wrapped
