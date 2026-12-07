"""Effort strategies pick from the model catalog's effort levels."""

from __future__ import annotations

import pytest

from apps.harness.agents.effort_strategy import resolve_strategy_effort

EFFORTS = ["low", "medium", "high", "max"]


@pytest.mark.parametrize(
    ("strategy", "effort"),
    [
        ("lowest", "low"),
        ("medium", "high"),
        ("highest", "max"),
        ("inherit", ""),
        ("fixed", ""),
    ],
)
def test_strategies_map_to_catalog_positions(strategy, effort):
    assert resolve_strategy_effort(EFFORTS, strategy) == effort


def test_the_middle_of_an_odd_catalog_and_blank_entries():
    assert resolve_strategy_effort(["low", " ", "medium", "high"], "medium") == "medium"
    assert resolve_strategy_effort([" low "], "highest") == "low"


def test_models_without_efforts_have_none():
    assert resolve_strategy_effort([], "highest") == ""
    assert resolve_strategy_effort(["", "  "], "lowest") == ""
