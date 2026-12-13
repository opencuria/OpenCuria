"""Tests for parsing untrusted JSON into typed values."""

from __future__ import annotations

import pytest

from common.json_values import json_object, parse_json, parse_json_object


def test_parse_json_accepts_text_and_bytes() -> None:
    """Valid JSON of any type parses from str and UTF-8 bytes."""
    assert parse_json('{"a": [1, 2.5, null, true]}') == {"a": [1, 2.5, None, True]}
    assert parse_json(b'"caf\xc3\xa9"') == "café"
    assert parse_json("3") == 3


@pytest.mark.parametrize("raw", ["{", "", "{'a': 1}", b"\xff\xfe", "NaN-ish"])
def test_parse_json_rejects_invalid_input_with_value_error(raw: str | bytes) -> None:
    """Malformed JSON and invalid UTF-8 raise ValueError, not a pydantic error."""
    with pytest.raises(ValueError, match="Invalid JSON"):
        parse_json(raw)


def test_parse_json_object_returns_objects_only() -> None:
    """Objects come back; other JSON values read as None."""
    assert parse_json_object('{"k": "v"}') == {"k": "v"}
    assert parse_json_object("[1]") is None
    assert parse_json_object('"text"') is None
    assert parse_json_object("null") is None


def test_parse_json_object_still_rejects_invalid_json() -> None:
    """Invalid JSON is an error, not a missing object."""
    with pytest.raises(ValueError, match="Invalid JSON"):
        parse_json_object("[1,")


def test_json_object_narrows_parsed_values() -> None:
    """Only dicts are objects."""
    assert json_object({"a": 1}) == {"a": 1}
    assert json_object([{"a": 1}]) is None
    assert json_object("a") is None
    assert json_object(None) is None
