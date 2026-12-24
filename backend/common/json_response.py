"""Fast JSON answers for large bodies the server built itself."""

from __future__ import annotations

import json

from django.http import HttpResponse
from ninja.responses import NinjaJSONEncoder
from pydantic_core import PydanticSerializationError, to_json

_CONTENT_TYPE = "application/json; charset=utf-8"


def trusted_json_response(payload: object) -> HttpResponse:
    """Return *payload* as a 200 answer without validating it once more.

    Ninja copies a ``dict`` answer twice (validate, dump) before the standard
    encoder runs, which dominates multi-megabyte bodies. Use this only for
    payloads assembled from typed rows or schemas, and keep the endpoint's
    declared ``response`` in step with them.
    """
    try:
        body = to_json(payload)
    except PydanticSerializationError:
        # A lone surrogate (half an emoji from a model) has no UTF-8 form; the
        # standard encoder escapes it.
        body = json.dumps(payload, cls=NinjaJSONEncoder).encode()
    return HttpResponse(body, content_type=_CONTENT_TYPE)
