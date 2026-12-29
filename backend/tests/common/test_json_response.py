"""Directly serialized JSON answers equal what the standard encoder sends."""

from __future__ import annotations

import json
import uuid

from ninja.responses import NinjaJSONEncoder

from common.json_response import trusted_json_response


def test_body_equals_the_standard_encoding() -> None:
    payload = {
        "id": uuid.UUID(int=7),
        "text": "Grüße \U0001f600 </script>",
        "rows": [{"cost": 0.25, "done": None}, {"cost": 1, "done": True}],
        3: "int keys become strings",
    }

    response = trusted_json_response(payload)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/json; charset=utf-8"
    assert json.loads(response.content) == json.loads(
        json.dumps(payload, cls=NinjaJSONEncoder)
    )


def test_half_an_emoji_does_not_fail_the_answer() -> None:
    response = trusted_json_response({"id": uuid.UUID(int=7), "text": "cut \ud83d"})

    assert json.loads(response.content) == {
        "id": str(uuid.UUID(int=7)),
        "text": "cut \ud83d",
    }
