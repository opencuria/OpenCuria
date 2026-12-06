"""Strict base64url encoding."""

from __future__ import annotations

import pytest

from push_proxy.encoding import b64url_decode, b64url_encode


def test_base64url_is_strict():
    assert b64url_decode(b64url_encode(b"\xff\xfe")) == b"\xff\xfe"
    for value in ("a+b", "ab==", "a", "a b"):
        with pytest.raises(ValueError, match="Invalid base64url value"):
            b64url_decode(value)
