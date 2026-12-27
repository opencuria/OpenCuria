"""Tests for ids that name the process waiting for a reply."""

from __future__ import annotations

import re

import pytest

from common.correlation_ids import PROCESS_ID, new_correlation_id, owning_process


def test_an_id_is_unique_and_names_its_process():
    first, second = new_correlation_id(), new_correlation_id()
    assert first != second
    assert re.fullmatch(r"[0-9a-f]{16}-[0-9a-f]{32}", first)
    assert owning_process({"request_id": first}) == PROCESS_ID
    other = new_correlation_id("feedfacefeedface")
    assert owning_process({"connection_id": other}) == "feedfacefeedface"


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"request_id": ""},
        {"request_id": 7},
        {"request_id": "0123456789abcdef0123456789abcdef"},
    ],
)
def test_other_ids_belong_to_no_process(reply):
    assert owning_process(reply) == ""
