"""The backend-to-proxy contract: ``contracts/push/proxy.schema.json``.

The document is generated from the request and response models (schemas.py)
and the protocol constants of this package, so the backend's tests check what
it sends and parses against what this proxy accepts and answers, without
importing the proxy. ``python -m push_proxy.contract`` writes it; with
``--check`` it fails when the committed document is stale (also run by
tests/test_contract.py).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

from pydantic import BaseModel

from .app import DELIVERY_TIMEOUT, PUSH_BODY_LIMIT, payload_budget
from .config import ConfigError, public_origin
from .encoding import server_key_thumbprint
from .handles import Destination, HandleSealer
from .schemas import (
    APNS_TOKEN_MAX_LENGTH,
    APP_ID_MAX_LENGTH,
    ERROR_STATUS,
    RETRY_AFTER_CODES,
    TOKEN_MAX_LENGTH,
    ErrorOut,
    MessageType,
    PushIn,
    PushOut,
)
from .vapid import MAX_HEADER_LENGTH, MAX_TOKEN_LIFETIME

CONTRACT_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "push" / "proxy.schema.json"
)
COMMAND = "cd push-proxy && python -m push_proxy.contract"
_MODELS: tuple[type[BaseModel], ...] = (PushIn, PushOut, ErrorOut)

#: Configured proxy URLs; backend and proxy must derive the same VAPID audience
#: from each, or reject it.
ORIGIN_EXAMPLES = (
    "https://push.opencuria.dev",
    "https://push.opencuria.dev/",
    "HTTPS://Push.OpenCuria.dev",
    "https://push.example.com:443",
    "https://push.example.com:8443/",
    "http://127.0.0.1:8090",
    "http://localhost",
    "http://[::1]:80",
    "http://push.example.com",
    "push.example.com",
    "https://push.example.com/v1",
    "https://user@push.example.com",
    "https://push.example.com:99999",
    "https://push.example.com?x",
    "ftp://push.example.com",
)


def longest_handle() -> int:
    """Return the length of the longest handle a registration can produce.

    Handles seal the destination's JSON with AES-SIV, so their length follows
    from the longest field values the registration schema admits.
    """
    sealer = HandleSealer([bytes(64)])
    server = server_key_thumbprint(bytes(65))
    app_id = "a" * APP_ID_MAX_LENGTH
    destinations = (
        Destination(
            "android", app_id, "production", "alert", "t" * TOKEN_MAX_LENGTH, server
        ),
        Destination(
            "ios", app_id, "production", "activity", "a" * APNS_TOKEN_MAX_LENGTH, server
        ),
    )
    return max(len(sealer.seal(destination)) for destination in destinations)


def _origin(url: str) -> str | None:
    """Return the proxy's VAPID audience for *url*; None if it is refused."""
    try:
        return public_origin(url)
    except ConfigError:
        return None


def _definitions() -> dict[str, object]:
    """Return the JSON Schema of every wire model, keyed by model name."""
    definitions: dict[str, object] = {}
    for model in _MODELS:
        schema = model.model_json_schema(ref_template="#/$defs/{model}")
        nested = schema.pop("$defs", {})
        definitions.update(nested)
        definitions[model.__name__] = schema
    return definitions


def build_contract() -> dict[str, object]:
    """Return the contract document."""
    message_types: tuple[MessageType, ...] = get_args(MessageType)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://opencuria.dev/contracts/push/proxy.schema.json",
        "title": "PushProxyProtocol",
        "description": (
            "Push proxy protocol v1 between a backend and the push proxy. "
            "x-endpoints names each request body and answer; x-error-status "
            "gives the one HTTP status of every error code; x-retry-after "
            "lists the codes that always carry a Retry-After header (seconds)."
        ),
        "x-generated": (
            f"Generated from push-proxy/push_proxy by `{COMMAND}`; do not edit."
        ),
        "x-endpoints": {
            "POST /v1/push": {
                "authorization": "vapid t=<ES256 JWT, aud = proxy origin>, k=<server key>",
                "request": {"$ref": "#/$defs/PushIn"},
                "responses": {"200": {"$ref": "#/$defs/PushOut"}},
                "errors": {"$ref": "#/$defs/ErrorOut"},
            },
        },
        "x-error-status": dict(sorted(ERROR_STATUS.items())),
        "x-retry-after": sorted(RETRY_AFTER_CODES),
        "x-constants": {
            "PUSH_BODY_LIMIT": PUSH_BODY_LIMIT,
            "DELIVERY_TIMEOUT": DELIVERY_TIMEOUT,
            "HANDLE_MAX_LENGTH": longest_handle(),
            "VAPID_MAX_TOKEN_LIFETIME": MAX_TOKEN_LIFETIME,
            "VAPID_MAX_HEADER_LENGTH": MAX_HEADER_LENGTH,
            "PAYLOAD_BUDGET": {kind: payload_budget(kind) for kind in message_types},
        },
        "x-origins": [{"url": url, "origin": _origin(url)} for url in ORIGIN_EXAMPLES],
        "$defs": _definitions(),
    }


def render() -> str:
    """Return the document as committed: sorted keys, two-space indent."""
    return json.dumps(build_contract(), indent=2, sort_keys=True) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Write the contract document, or check that the committed one is current."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail on drift")
    args = parser.parse_args(argv)
    document = render()
    if not args.check:
        CONTRACT_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONTRACT_PATH.write_text(document)
        return 0
    current = CONTRACT_PATH.read_text() if CONTRACT_PATH.exists() else ""
    if current == document:
        return 0
    sys.stderr.write(f"{CONTRACT_PATH} is out of date; run `{COMMAND}`.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
