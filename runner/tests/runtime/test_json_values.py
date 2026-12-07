"""Narrowing of decoded JSON values."""

from __future__ import annotations

import json

import pytest

from src.runtime.json_values import is_dict, is_json_array, is_json_object


@pytest.mark.parametrize(
    ("text", "object_", "array"),
    [
        ('{"format": "qcow2"}', True, False),
        ("{}", True, False),
        ("[1, 2]", False, True),
        ("[]", False, True),
        ('"text"', False, False),
        ("12", False, False),
        ("null", False, False),
        ("true", False, False),
    ],
)
def test_decoded_json_is_narrowed_by_its_type(text, object_, array):
    value = json.loads(text)

    assert is_json_object(value) is object_
    assert is_dict(value) is object_
    assert is_json_array(value) is array


def test_dicts_with_any_keys_are_dicts_and_tuples_are_no_arrays():
    assert is_dict({1: "a"})
    assert not is_json_array((1, 2))
    assert not is_json_object([("key", "value")])
