"""Tests for the comparison of the REST API with the real oasdiff."""

import copy
import json
import os
import shutil
from collections.abc import Callable
from typing import Any

import pytest

from contracts.rest import PATH, SEVERITIES, differences
from release.tools import ReleaseError, run
from repo_rules.repository import REPO_ROOT

#: An OpenAPI document, and a change to one.
Document = dict[str, Any]
Edit = Callable[[Document], object]


@pytest.fixture(autouse=True)
def oasdiff():
    """Skip without oasdiff, but never in CI, which installs it."""
    if shutil.which("oasdiff") is None and "CI" not in os.environ:
        pytest.skip("oasdiff is not installed")


def document() -> Document:
    """Return a small API with a request, a parameter and an answer."""
    answer = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "id": {"type": "string"},
            "state": {"type": "string", "enum": ["on", "off"]},
            "note": {"type": "string"},
        },
        "required": ["id", "state"],
    }
    request = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }
    page = {"name": "page", "in": "query", "schema": {"type": "integer"}}
    response = {
        "description": "OK",
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/A"}}},
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "T", "version": "1"},
        "components": {"schemas": {"A": answer, "R": request}},
        "paths": {
            "/things/": {
                "get": {"parameters": [page], "responses": {"200": response}},
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/R"}
                            }
                        },
                    },
                    "responses": {"200": response},
                },
            },
            "/old/": {"get": {"responses": {"200": {"description": "OK"}}}},
        },
    }


def changes(edit: Edit):
    older = document()
    newer = copy.deepcopy(older)
    edit(newer)
    return differences(json.dumps(older), json.dumps(newer))


def schema(api: Document, name: str) -> Document:
    return api["components"]["schemas"][name]


def add_what_clients_may_ignore(api: Document):
    schema(api, "A")["properties"]["fresh"] = {"type": "string"}
    schema(api, "A")["properties"]["certain"] = {"type": "string"}
    schema(api, "A")["required"].append("certain")
    schema(api, "R")["properties"]["fresh"] = {"type": "string"}
    schema(api, "R")["required"].remove("name")
    api["paths"]["/new/"] = copy.deepcopy(api["paths"]["/old/"])


def test_additions_break_nothing():
    assert changes(add_what_clients_may_ignore) == []


def test_the_api_agrees_with_itself():
    text = (REPO_ROOT / PATH).read_text(encoding="utf-8")

    assert differences(text, text) == []


BREAKS: dict[str, tuple[Edit, str]] = {
    "an endpoint is gone": (lambda api: api["paths"].pop("/old/"), "GET /old/:"),
    "a key is demanded": (
        lambda api: (
            schema(api, "R")["properties"].update(fresh={"type": "string"}),
            schema(api, "R")["required"].append("fresh"),
        ),
        "POST /things/: added the new required request property `fresh`",
    ),
    "a key is gone": (
        lambda api: (
            schema(api, "A")["properties"].pop("id"),
            schema(api, "A")["required"].remove("id"),
        ),
        "removed the required property `id`",
    ),
    "a key has another type": (
        lambda api: schema(api, "A")["properties"]["id"].update(type="integer"),
        "`id`",
    ),
    "a value is new": (
        lambda api: schema(api, "A")["properties"]["state"]["enum"].append("asleep"),
        "added the new `asleep` enum value",
    ),
    "a parameter has no effect": (
        lambda api: api["paths"]["/things/"]["get"].pop("parameters"),
        "GET /things/: ",
    ),
    "a request key has no effect": (
        lambda api: (
            schema(api, "R")["properties"].pop("name"),
            schema(api, "R")["required"].remove("name"),
        ),
        "POST /things/: removed the request property `name`",
    ),
}


@pytest.mark.parametrize("name", BREAKS)
def test_what_breaks_a_client_is_listed(name: str):
    edit, finding = BREAKS[name]

    assert any(finding in line for line in changes(edit))


def test_an_announced_removal_waits_for_the_next_major():
    """oasdiff alone lets a removal pass that the older document announced."""
    listing = run(["oasdiff", "checks", "changelog", "--format", "json"])
    known = {check["id"] for check in json.loads(listing)}
    announced = {name for name in known if name.endswith("-with-deprecation")}

    assert announced
    assert announced == {name for name, level in SEVERITIES.items() if level == "err"}
    assert SEVERITIES.keys() <= known


def test_a_document_nobody_can_read_is_an_error():
    with pytest.raises(ReleaseError, match="oasdiff breaking"):
        differences("{", "{}")
