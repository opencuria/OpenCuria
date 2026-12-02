"""The REST contract: the API's OpenAPI document as the clients' source of truth.

``python manage.py export_openapi`` writes it to ``contracts/openapi.json`` at
the repository root; the TypeScript client types are generated from that
file. Two rules make the document state what the server really sends:

- Responses are serialized in full (no ``exclude_unset``/``exclude_none``), so
  a response field with a default is always present and documented as
  required. Request fields with defaults stay optional.
- Every component name has one definition. Django Ninja renders each
  operation's schemas separately and lets a later definition overwrite an
  earlier one of the same name; a model whose request and response shapes
  differ must use two schema classes instead.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.conf import settings
from ninja import NinjaAPI
from ninja.openapi.schema import REF_TEMPLATE, OpenAPISchema
from ninja.params.models import ParamModel
from ninja.schema import NinjaGenerateJsonSchema
from pydantic.json_schema import JsonSchemaMode
from pydantic_core import core_schema
from typing_extensions import override

CONTRACT_PATH = Path(settings.BASE_DIR).parent / "contracts" / "openapi.json"
REGENERATE_COMMAND = "cd backend && python manage.py export_openapi"
GENERATED_MARKER = (
    f"Generated from the Django Ninja API by `{REGENERATE_COMMAND}`; do not edit."
)


class ContractJsonSchema(NinjaGenerateJsonSchema):
    """Ninja's JSON Schema generator; response fields with defaults are required."""

    @override
    def field_is_required(
        self,
        field: core_schema.ModelField
        | core_schema.DataclassField
        | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        """Mark model fields required in responses, which always contain them."""
        if self.mode == "serialization" and field["type"] != "typed-dict-field":
            return not field.get("serialization_exclude")
        return super().field_is_required(field, total)


class ContractOpenAPISchema(OpenAPISchema):
    """Ninja's OpenAPI document with full responses and unique component names."""

    @override
    def _create_schema_from_model(
        self,
        model: ParamModel,
        by_alias: bool = True,
        remove_level: bool = True,
        mode: JsonSchemaMode = "validation",
    ) -> tuple[dict[str, Any], bool]:
        """Render a body or response model with :class:`ContractJsonSchema`."""
        if hasattr(model, "__ninja_flatten_map__"):
            return super()._create_schema_from_model(
                model, by_alias, remove_level, mode
            )
        schema = model.model_json_schema(
            ref_template=REF_TEMPLATE,
            by_alias=by_alias,
            schema_generator=ContractJsonSchema,
            mode=mode,
        ).copy()
        if schema.get("$defs"):
            self.add_schema_definitions(schema.pop("$defs"))
        if remove_level and len(schema["properties"]) == 1:
            name, details = next(iter(schema["properties"].items()))
            return details, name in schema.get("required", [])
        return schema, True

    @override
    def add_schema_definitions(self, definitions: dict[str, Any]) -> None:
        """Add components; a name with two different definitions is an error."""
        for name, definition in definitions.items():
            existing = self.schemas.get(name)
            if existing is not None and existing != definition:
                msg = (
                    f"OpenAPI component {name!r} has two different definitions "
                    "(its request and response shapes differ); give the "
                    "response its own schema class."
                )
                raise ValueError(msg)
        super().add_schema_definitions(definitions)


class ContractNinjaAPI(NinjaAPI):
    """A Ninja API whose OpenAPI document is the REST contract."""

    @override
    def get_openapi_schema(
        self,
        *,
        path_prefix: str | None = None,
        path_params: dict[str, Any] | None = None,
    ) -> OpenAPISchema:
        """Render the document with :class:`ContractOpenAPISchema`."""
        if path_prefix is None:
            path_prefix = self.get_root_path(path_params or {})
        return ContractOpenAPISchema(self, path_prefix)


def _sorted(value: Any) -> Any:  # noqa: ANN401 -- any JSON value
    """Return a JSON value with the keys of every object sorted."""
    if isinstance(value, dict):
        return {key: _sorted(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_sorted(item) for item in value]
    return value


def render_contract(api: NinjaAPI) -> str:
    """Render the API's OpenAPI document deterministically.

    Keys are sorted at every level, after an ``x-generated`` marker that names
    the regenerate command; two-space indentation, UTF-8, final newline.
    """
    document = _sorted(json.loads(json.dumps(api.get_openapi_schema())))
    marked = {"x-generated": GENERATED_MARKER, **document}
    return json.dumps(marked, indent=2, ensure_ascii=False) + "\n"
