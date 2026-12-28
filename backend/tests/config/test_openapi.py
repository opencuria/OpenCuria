"""The committed REST contract is current, complete and precise."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, get_args

import pytest
from django.db import models

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.schemas import HarnessScheduledMessageOut
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.schemas import Recurrence, RunStatus
from config.openapi import (
    CONTRACT_PATH,
    REGENERATE_COMMAND,
    ContractOpenAPISchema,
    render_contract,
)
from config.urls import api

SUCCESS_WITHOUT_BODY = "204"

#: Operations whose success response is not JSON, with the reason.
NON_JSON_OPERATIONS: dict[str, str] = {
    "GET /api/v1/apps/{app_id}/versions/{version_id}/files/{sha256}/": (
        "streams one content-addressed app bundle file as bytes"
    ),
    "GET /api/v1/plugins/icons/{sha256}/": (
        "serves one content-addressed plugin icon as SVG or PNG"
    ),
    "GET /api/v1/plugins/{plugin_id}/skills/{skill_id}/file/": (
        "downloads one supporting file of a skill folder as bytes"
    ),
}

_RUNNER_RESULT = (
    "the runner's Git/file RPC result, passed through unchanged; the runner "
    "protocol contract owns its shape"
)
_HARNESS_PAYLOAD = (
    "harness messages, parts and pending requests, the payloads of the "
    "/frontend realtime events; the realtime contract owns their shapes"
)

#: JSON responses whose shape another contract defines, with the reason.
SHAPE_OWNED_ELSEWHERE: dict[str, str] = {
    "GET /api/v1/workspaces/{workspace_id}/files/content/": _RUNNER_RESULT,
    "PUT /api/v1/workspaces/{workspace_id}/files/content/": _RUNNER_RESULT,
    "GET /api/v1/workspaces/{workspace_id}/git/commits/{commit_hash}/": _RUNNER_RESULT,
    "GET /api/v1/workspaces/{workspace_id}/git/file-content/": _RUNNER_RESULT,
    "GET /api/v1/workspaces/{workspace_id}/git/history/": _RUNNER_RESULT,
    "POST /api/v1/workspaces/{workspace_id}/git/operation/": _RUNNER_RESULT,
    "GET /api/v1/workspaces/{workspace_id}/git/repo/": _RUNNER_RESULT,
    "GET /api/v1/workspaces/{workspace_id}/git/repos/": _RUNNER_RESULT,
    "GET /api/v1/harness/sessions/{session_id}/timeline": _HARNESS_PAYLOAD,
    "GET /api/v1/harness/sessions/{session_id}/parts/{part_id}": _HARNESS_PAYLOAD,
}

#: Fields whose value is arbitrary JSON by design, with the reason.
FREE_FORM_FIELDS: dict[str, str] = {
    "AppManifestOut.expo_config": "the published app's own Expo config",
    "OperationSummaryOut.evidence": (
        "the runner journal's report; the runner protocol contract owns it"
    ),
    "ScheduledTaskRunOut.configuration_snapshot": (
        "the task configuration as stored when the run was created; rows keep "
        "the shape of the version that wrote them"
    ),
}

METHODS = ("get", "put", "post", "delete", "patch", "options", "head", "trace")


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    """The live OpenAPI document."""
    return json.loads(render_contract(api))


def operations(document: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield ``"METHOD /path"`` and the operation object of every operation."""
    for path, item in document["paths"].items():
        for method in METHODS:
            if method in item:
                yield f"{method.upper()} {path}", item[method]


def loose(schema: dict[str, Any]) -> bool:
    """Whether a schema accepts any value or any object without naming fields."""
    if not schema:
        return True
    if any(loose(option) for option in schema.get("anyOf", [])):
        return True
    if schema.get("type") == "array":
        if "prefixItems" in schema:
            return any(loose(item) for item in schema["prefixItems"])
        return loose(schema.get("items", {}))
    extra = schema.get("additionalProperties", True)
    if isinstance(extra, dict) and extra:
        return loose(extra)
    return (
        schema.get("type") == "object"
        and "properties" not in schema
        and "$ref" not in schema
        and extra is not False
    )


def body_schemas(
    document: dict[str, Any],
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """Yield operation, location and schema of request bodies and successes."""
    for name, operation in operations(document):
        for media, content in (
            operation.get("requestBody", {}).get("content", {}).items()
        ):
            yield name, f"{name} request {media}", content["schema"]
        for status, response in operation["responses"].items():
            if status.startswith("2"):
                for media, content in response.get("content", {}).items():
                    yield name, f"{name} {status} {media}", content["schema"]


def test_committed_contract_matches_the_live_schema() -> None:
    committed = (
        CONTRACT_PATH.read_text(encoding="utf-8") if CONTRACT_PATH.exists() else ""
    )

    if committed != render_contract(api):
        pytest.fail(f"{CONTRACT_PATH} is out of date; run `{REGENERATE_COMMAND}`")


def test_every_operation_documents_its_success_response(
    document: dict[str, Any],
) -> None:
    missing = []
    for name, operation in operations(document):
        success = {
            status: response
            for status, response in operation["responses"].items()
            if status.startswith("2")
        }
        documented = success and all(
            status == SUCCESS_WITHOUT_BODY
            or any(
                content.get("schema")
                for content in response.get("content", {}).values()
            )
            for status, response in success.items()
        )
        if not documented and name not in NON_JSON_OPERATIONS:
            missing.append(name)

    assert missing == []


def test_listed_exceptions_are_real_operations(document: dict[str, Any]) -> None:
    names = {name for name, _ in operations(document)}

    assert sorted(set(NON_JSON_OPERATIONS) - names) == []
    assert sorted(set(SHAPE_OWNED_ELSEWHERE) - names) == []


def test_bodies_and_components_name_their_fields(document: dict[str, Any]) -> None:
    findings = []
    owned_elsewhere = set()
    for operation, location, schema in body_schemas(document):
        if not loose(schema):
            continue
        if operation in SHAPE_OWNED_ELSEWHERE:
            owned_elsewhere.add(operation)
        else:
            findings.append(location)
    used_free_form = set()
    for component, schema in document["components"]["schemas"].items():
        for field, field_schema in schema.get("properties", {}).items():
            location = f"{component}.{field}"
            if loose(field_schema):
                if location in FREE_FORM_FIELDS:
                    used_free_form.add(location)
                else:
                    findings.append(location)

    assert findings == []
    assert sorted(set(SHAPE_OWNED_ELSEWHERE) - owned_elsewhere) == []
    assert sorted(set(FREE_FORM_FIELDS) - used_free_form) == []


@pytest.mark.parametrize(
    ("literal", "choices"),
    [
        (Recurrence, ScheduledTask.Recurrence),
        (RunStatus, ScheduledTaskRun.Status),
        (
            HarnessScheduledMessageOut.model_fields["status"].annotation,
            HarnessScheduledMessage.Status,
        ),
    ],
)
def test_contract_literals_match_their_model_choices(
    literal: object, choices: type[models.TextChoices]
) -> None:
    # Nested ``Status`` choices would collide as OpenAPI component names, so
    # the contract spells their values out; they must stay the model's values.
    assert set(get_args(literal)) == set(choices.values)


def test_a_name_with_two_definitions_is_an_error() -> None:
    """Otherwise the later one replaces the earlier in the document unnoticed."""
    document = ContractOpenAPISchema(api, "")
    document.add_schema_definitions({"Shape": {"type": "string"}})
    document.add_schema_definitions({"Shape": {"type": "string"}})

    with pytest.raises(ValueError, match="'Shape' has two different definitions"):
        document.add_schema_definitions({"Shape": {"type": "integer"}})


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({}, True),
        ({"type": "object"}, True),
        ({"type": "object", "additionalProperties": True}, True),
        ({"type": "array", "items": {}}, True),
        ({"anyOf": [{"type": "object"}, {"type": "null"}]}, True),
        ({"type": "object", "additionalProperties": {"type": "string"}}, False),
        ({"type": "object", "additionalProperties": {}}, True),
        ({"type": "object", "properties": {"a": {"type": "string"}}}, False),
        ({"$ref": "#/components/schemas/X"}, False),
        ({"type": "string"}, False),
        ({"type": "array", "items": {"type": "integer"}}, False),
        ({"type": "array", "prefixItems": [{"type": "number"}]}, False),
        ({"type": "array", "prefixItems": [{}]}, True),
    ],
)
def test_loose_recognizes_unnamed_structures(
    schema: dict[str, Any], *, expected: bool
) -> None:
    assert loose(schema) is expected
