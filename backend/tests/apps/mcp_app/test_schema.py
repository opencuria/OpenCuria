"""Tests for the strict JSON Schema builders of the MCP tool inputs."""

from __future__ import annotations

import jsonschema
import pytest
from pydantic import JsonValue

from apps.mcp_app.schema import (
    OFFSET,
    WAIT_SECONDS,
    boolean,
    enum,
    integer,
    limit,
    obj,
    string,
    string_list,
)

SCHEMA = obj(
    {
        "name": string("A name.", minLength=1),
        "count": integer("A count.", minimum=0),
        "dry_run": boolean("Only check."),
        "mode": enum(["build", "plan"], "The mode."),
        "tags": string_list("Tags."),
        "limit": limit(20, 100),
        "offset": OFFSET,
        "wait_seconds": WAIT_SECONDS,
    },
    required=("name",),
)


def _errors(arguments: dict[str, JsonValue]) -> list[str]:
    validator = jsonschema.Draft202012Validator(SCHEMA)
    return [error.message for error in validator.iter_errors(arguments)]


def test_valid_arguments_pass() -> None:
    """Every builder accepts its own kind of value."""
    assert (
        _errors(
            {
                "name": "x",
                "count": 2,
                "dry_run": True,
                "mode": "plan",
                "tags": ["a"],
                "limit": 100,
                "offset": 0,
                "wait_seconds": 120,
            }
        )
        == []
    )


@pytest.mark.parametrize(
    "arguments",
    [
        {"name": "x", "nmae": "typo"},
        {},
        {"name": ""},
        {"name": "x", "count": -1},
        {"name": "x", "count": 1.5},
        {"name": "x", "mode": "yolo"},
        {"name": "x", "tags": [""]},
        {"name": "x", "tags": "a"},
        {"name": "x", "limit": 0},
        {"name": "x", "limit": 101},
        {"name": "x", "offset": -1},
        {"name": "x", "wait_seconds": 121},
        {"name": "x", "dry_run": "yes"},
    ],
)
def test_invalid_or_unknown_arguments_fail(arguments: dict[str, JsonValue]) -> None:
    """Objects are closed; bounds, enums and required fields are enforced."""
    assert _errors(arguments)


def test_objects_without_required_fields_omit_the_list() -> None:
    """``required`` appears only when there is something to require."""
    assert "required" not in obj({"a": string("A.")})
    assert obj({}, required=("a",))["required"] == ["a"]


def test_limits_describe_their_default() -> None:
    """The page size names its default in the description."""
    assert limit(20, 100) == {
        "type": "integer",
        "description": "Maximum number of items to return (default 20).",
        "minimum": 1,
        "maximum": 100,
        "default": 20,
    }
