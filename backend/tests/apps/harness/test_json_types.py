"""Decoded JSON shapes of persisted harness columns."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from apps.harness.json_types import dict_items, is_array, is_object, parse_object


def test_documents_must_be_objects():
    assert parse_object('{"a": [1, {"b": null}]}') == {"a": [1, {"b": None}]}
    for raw in ("[1]", '"text"', "3", "not json"):
        with pytest.raises(ValidationError):
            parse_object(raw)


def test_shape_guards_and_object_items():
    assert is_object({})
    assert not is_object([])
    assert is_array([])
    assert not is_array({})
    assert dict_items([{"a": 1}, 2, "x", {"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert dict_items({"a": 1}) == []
    assert dict_items(None) == []
