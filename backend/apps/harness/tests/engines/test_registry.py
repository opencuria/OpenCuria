"""Extensible harness engine factory registry tests."""

from __future__ import annotations

from typing import Any

import pytest

from apps.harness.contracts.engine import HarnessEngine
from apps.harness.engines.service_runtime import (
    DefaultEngineRegistry,
    default_engine_registry,
)


class StubEngine:
    """Small implementation used to exercise injected engine factories."""

    async def run(
        self,
        prompt: str,
        agent: str,
        model: str,
        mode: str,
        opts: Any,
    ) -> Any:
        raise NotImplementedError


def test_register_creates_engine_with_factory_specific_kwargs() -> None:
    registry = DefaultEngineRegistry()
    expected = StubEngine()
    factory_calls: list[dict[str, Any]] = []

    def factory(**kwargs: Any) -> HarnessEngine:
        factory_calls.append(kwargs)
        return expected

    registry.register("test-harness", factory)
    created = registry.create("test-harness", custom_option="value")

    assert created is expected
    assert factory_calls == [{"custom_option": "value"}]


def test_unknown_engine_is_rejected() -> None:
    registry = DefaultEngineRegistry()

    with pytest.raises(ValueError, match="Unknown harness engine 'missing'"):
        registry.create("missing")


def test_native_factory_preserves_runner_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.harness.native import runner as runner_module

    runner_args: dict[str, Any] = {}
    expected = StubEngine()

    def fake_runner(**kwargs: Any) -> StubEngine:
        runner_args.update(kwargs)
        return expected

    monkeypatch.setattr(runner_module, "HarnessRunner", fake_runner)
    model_resolver = object()
    tools = object()
    accessor = object()
    emit = object()

    created = default_engine_registry().create(
        "native",
        model_resolver=model_resolver,
        tools=tools,
        accessor=accessor,
        emit=emit,
    )

    assert created is expected
    assert runner_args["model_resolver"] is model_resolver
    assert runner_args["tools"] is tools
    assert runner_args["accessor"] is accessor
    assert runner_args["emit"] is emit
