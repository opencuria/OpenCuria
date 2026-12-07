"""Pin the REST endpoint module a test file exercises."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import ModuleType

import pytest
from django.http import HttpRequest
from ninja.operation import Operation, PathView


def served_by(*modules: ModuleType) -> Callable[..., Iterator[list[str]]]:
    """Return an autouse fixture that fails a test whose requests reach other endpoints.

    Bind it in a test module (``served = served_by(sessions_api)``): every
    Ninja operation that answers a request during one of the module's tests
    must be defined in one of *modules*, so a file named after an API module
    keeps testing that module's endpoints when routes move. The fixture value
    lists the modules the test reached, in request order.
    """
    allowed = {module.__name__ for module in modules}

    @pytest.fixture(autouse=True)
    def served_endpoints(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
        reached: list[str] = []
        find = PathView._find_operation

        def recording(path_view: PathView, request: HttpRequest) -> Operation | None:
            operation = find(path_view, request)
            if operation is not None:
                reached.append(operation.view_func.__module__)
            return operation

        monkeypatch.setattr(PathView, "_find_operation", recording)
        yield reached
        foreign = sorted({module for module in reached if module not in allowed})
        assert not foreign, (
            f"reached {foreign} beside {sorted(set(reached) - set(foreign))}"
        )

    return served_endpoints
