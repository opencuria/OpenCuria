"""JSON guards accept exactly the decoded shapes they name."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from apps.runners.domain.json_guards import is_array, is_mapping, is_object


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"a": 1}, True),
        ({}, True),
        (MappingProxyType({"a": 1}), False),
        ([("a", 1)], False),
        ("{}", False),
        (None, False),
    ],
)
def test_is_object_accepts_only_decoded_objects(value: object, expected: bool):
    assert is_object(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([1, "two"], True),
        ([], True),
        ((1, 2), False),
        ("[]", False),
        ({"0": 1}, False),
    ],
)
def test_is_array_accepts_only_decoded_arrays(value: object, expected: bool):
    assert is_array(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"a": 1}, True),
        (MappingProxyType({"a": 1}), True),
        ([("a", 1)], False),
        ("a=1", False),
    ],
)
def test_is_mapping_accepts_read_only_views_of_objects(value: object, expected: bool):
    assert is_mapping(value) is expected
