"""Entities both contracts carry have one shape in REST and in realtime events.

Steers, scheduled messages and todos travel as REST responses
(``contracts/openapi.json``) and inside /frontend events
(``contracts/realtime/frontend.schema.json``); permission and question
decisions are REST results and realtime event fields. Clients use one type
for each, so the two documents must agree.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
REST: dict[str, Any] = json.loads((CONTRACTS / "openapi.json").read_text())[
    "components"
]["schemas"]
REALTIME: dict[str, Any] = json.loads(
    (CONTRACTS / "realtime" / "frontend.schema.json").read_text()
)["$defs"]

#: (REST component, realtime definition) of the same entity.
ENTITIES = [
    ("HarnessSteerOut", "HarnessSteer"),
    ("HarnessScheduledMessageOut", "HarnessScheduledMessage"),
    ("HarnessTodoOut", "HarnessTodo"),
]
#: REST results whose fields a realtime event repeats.
RESULTS = [
    ("HarnessPermissionOut", "HarnessPermissionDecided"),
    ("HarnessQuestionOut", "HarnessQuestionSettled"),
]
#: Realtime fields that use a REST enum, as (definition, field, REST enum).
ENUMS = [
    ("ProcessStatusChanged", "status", "ProcessStatus"),
    ("HarnessTodo", "status", "TodoStatus"),
    ("WorkspaceStatusChanged", "status", "WorkspaceStatus"),
]
#: Nullable realtime fields whose non-null value is a REST enum.
NULLABLE_ENUMS = [
    ("WorkspaceOperationChanged", "active_operation", "WorkspaceOperation"),
]
#: REST annotations that do not change what a client receives.
ANNOTATIONS = {"title", "description", "format", "default"}


def _resolve(schema: dict[str, Any], definitions: dict[str, Any]) -> dict[str, Any]:
    """Follow a local ``$ref`` (``#/components/schemas/X`` or ``#/$defs/X``)."""
    reference = schema.get("$ref")
    if reference is None:
        return schema
    return _resolve(definitions[reference.rsplit("/", 1)[1]], definitions)


def _shape(schema: dict[str, Any], definitions: dict[str, Any]) -> object:
    """Return what a client sees of *schema*: types, enums and nested shapes."""
    schema = _resolve(schema, definitions)
    if "anyOf" in schema:
        return sorted(
            (json.dumps(_shape(item, definitions)) for item in schema["anyOf"]),
        )
    if "enum" in schema:
        return {"enum": sorted(schema["enum"])}
    shape: dict[str, object] = {
        key: value for key, value in schema.items() if key not in ANNOTATIONS
    }
    if "items" in schema:
        shape["items"] = _shape(schema["items"], definitions)
    if "properties" in schema:
        shape["properties"] = {
            name: _shape(field, definitions)
            for name, field in schema["properties"].items()
        }
        shape["required"] = sorted(schema.get("required", []))
    return shape


@pytest.mark.parametrize(("rest", "realtime"), ENTITIES)
def test_shared_entities_have_one_shape(rest: str, realtime: str) -> None:
    entity, result = REALTIME[realtime], REST[rest]
    # Events of an older server lack the fields that came later: only there are they
    # optional (``python3 -m contracts``).
    assert set(entity["required"]) <= set(result["required"])

    same = {**entity, "required": result["required"]}
    assert _shape(same, REALTIME) == _shape(result, REST)


@pytest.mark.parametrize(("rest", "realtime"), RESULTS)
def test_realtime_events_repeat_rest_results_unchanged(
    rest: str, realtime: str
) -> None:
    rest_fields = REST[rest]["properties"]
    realtime_fields = REALTIME[realtime]["properties"]
    shared = sorted(set(rest_fields) & set(realtime_fields))

    assert "request_id" in shared
    for field in shared:
        rest_shape = _shape(rest_fields[field], REST)
        realtime_shape = _shape(realtime_fields[field], REALTIME)
        if isinstance(realtime_shape, dict) and "enum" in realtime_shape:
            # A realtime event may name the values a REST string carries.
            assert rest_shape == {"type": "string"}, field
            continue
        assert realtime_shape == rest_shape, field


@pytest.mark.parametrize(("realtime", "field", "rest"), ENUMS)
def test_realtime_fields_use_the_rest_enums(
    realtime: str, field: str, rest: str
) -> None:
    realtime_shape = _shape(REALTIME[realtime]["properties"][field], REALTIME)

    assert realtime_shape == _shape(REST[rest], REST)


@pytest.mark.parametrize(("realtime", "field", "rest"), NULLABLE_ENUMS)
def test_nullable_realtime_fields_use_the_rest_enums(
    realtime: str, field: str, rest: str
) -> None:
    alternatives = REALTIME[realtime]["properties"][field]["anyOf"]
    values = [item for item in alternatives if item != {"type": "null"}]

    assert len(values) == 1
    assert _shape(values[0], REALTIME) == _shape(REST[rest], REST)
