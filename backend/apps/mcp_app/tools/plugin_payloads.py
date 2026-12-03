"""Plugin payloads of the MCP tools and translation of their component arguments."""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from typing import Any

from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.results import compact, preview
from apps.plugins.services.validation import placeholder_keys

_EXACT_PLACEHOLDER = re.compile(r"^\{\{\s*credential\.([A-Za-z0-9_.-]{1,128})\s*\}\}$")


def plugin_summary(plugin: Mapping[str, Any], *, admin: bool = True) -> dict[str, Any]:
    """Summarize a plugin; organization release is an admin setting."""
    shared = plugin["scope"] != "personal"
    return compact(
        {
            "plugin_id": plugin["id"],
            "name": plugin["name"],
            "slug": plugin["slug"],
            "description": preview(plugin["description"], 200),
            "scope": plugin["scope"],
            "editable": plugin["editable"] or None,
            "active_in_organization": plugin["org_enabled"]
            if admin and shared
            else None,
            "skills": [skill["name"] for skill in plugin["skills"]],
            "mcp_servers": [server["name"] for server in plugin["mcp_servers"]],
            "required_credentials": [
                requirement["service_name"]
                for requirement in plugin["credential_requirements"]
                if requirement["required"]
            ],
        }
    )


def _bound(mapping: dict[str, str]) -> dict[str, str]:
    """Variables whose whole value is one credential: name -> requirement key."""
    return {
        name: match.group(1)
        for name, value in (mapping or {}).items()
        if (match := _EXACT_PLACEHOLDER.match(value or ""))
    }


def _describe_credential(requirement: dict[str, Any] | None) -> str:
    if requirement is None:
        return "missing credential"
    if requirement.get("credential_name"):
        return f"credential '{requirement['credential_name']}'"
    return (
        f"each workspace attaches its own credential of '{requirement['service_name']}'"
    )


def _server(
    server: dict[str, Any],
    *,
    full: bool,
    requirements: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Present an MCP server; configuration only for those who maintain it."""
    if not full:
        return {"name": server["name"], "slug": server["slug"]}
    stdio = server["transport"] == "stdio"
    mapping = server["env"] if stdio else server["headers"]
    bound = _bound(mapping)
    plain = {name: value for name, value in mapping.items() if name not in bound}
    secrets = {
        name: _describe_credential((requirements or {}).get(key))
        for name, key in bound.items()
    }
    return compact(
        {
            "name": server["name"],
            "slug": server["slug"],
            "transport": server["transport"],
            "command": " ".join(
                [server["command"], *[_quote(arg) for arg in server["args"]]]
            )
            if stdio and server["command"]
            else None,
            "env": plain if stdio else None,
            "url": server["url"],
            "headers": None if stdio else plain,
            "secrets": secrets or None,
            "auth_type": None if server["auth_type"] == "none" else server["auth_type"],
            "oauth_requirement_key": server["oauth_requirement_key"],
        }
    )


def _quote(arg: str) -> str:
    """Shell-quote one argument for display."""
    return shlex.quote(arg)


def plugin_details(plugin: Mapping[str, Any], *, admin: bool = True) -> dict[str, Any]:
    data = plugin_summary(plugin, admin=admin)
    data["description"] = plugin["description"]
    full_config = admin or plugin["scope"] == "personal"
    data["skills"] = [
        compact(
            {
                "skill_id": skill["id"],
                "name": skill["name"],
                "description": skill["description"],
                "body": skill["body"],
            }
        )
        for skill in plugin["skills"]
    ]
    requirements = {
        requirement["key"]: requirement
        for requirement in plugin["credential_requirements"]
    }
    data["mcp_servers"] = [
        _server(server, full=full_config, requirements=requirements)
        for server in plugin["mcp_servers"]
    ]
    data["credential_requirements"] = [
        compact(
            {
                "key": requirement["key"],
                "service": requirement["service_name"],
                "service_slug": requirement["service_slug"],
                "credential": requirement.get("credential_name") or None,
                "description": requirement["description"],
                "required": requirement["required"],
            }
        )
        for requirement in plugin["credential_requirements"]
    ]
    return data


def _pick_service(ctx: ToolContext, ref: str) -> Any:
    services = list(
        CredentialServiceSvc().list_services(org_id=ctx.organization_id, user=ctx.user)
    )
    return resolve.pick(
        services,
        ref,
        kind="credential service",
        list_tool="workspace_options",
        id_of=lambda s: s.id,
        names_of=lambda s: [s.name, s.slug],
    )


def _pick_credential(ctx: ToolContext, ref: str) -> Any:
    return resolve.pick(
        resolve.list_credentials(ctx),
        ref,
        kind="credential",
        list_tool="workspace_options",
        id_of=lambda c: c.id,
        names_of=lambda c: [c.name],
    )


def _requirements(ctx: ToolContext, items: list[dict[str, Any]]) -> dict[str, dict]:
    """Translate model-facing requirements (names) to service/credential IDs."""
    result: dict[str, dict] = {}
    for item in items:
        entry: dict[str, Any] = {
            "key": item["key"],
            "description": item.get("description", ""),
            "required": item.get("required", True),
            "service_id": _pick_service(ctx, item["service"]).id,
        }
        if item.get("credential"):
            entry["credential_id"] = _pick_credential(ctx, item["credential"]).id
        result[item["key"]] = entry
    return result


def secret_key(name: str) -> str:
    """Requirement key of a secret variable: ``GITHUB_TOKEN`` -> github_token."""
    key = re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_-")
    return key or "secret"


def _credential_plan(
    ctx: ToolContext,
    args: dict[str, Any],
    servers: list[dict[str, Any]] | None,
    current: Mapping[str, Any] | None,
    plugin_name: str,
) -> list[dict] | None:
    """Turn server ``secrets`` into placeholders plus credential requirements.

    Each secret becomes one requirement (key from its name): with a value a
    new credential service and credential (personal or organization, like
    the plugin), with ``credential`` a link to an existing credential, with
    ``per_user`` no credential of its own. ``servers`` are edited in place.
    Returns the full requirement list, or ``None`` to keep the stored one.
    """
    explicit = args.get("credential_requirements")
    if servers is None and explicit is None:
        return None
    stored = {
        requirement["key"]: requirement
        for requirement in (current or {}).get("credential_requirements", [])
    }
    if explicit is not None:
        plan = _requirements(ctx, explicit)
    else:
        plan = {
            key: {
                "key": key,
                "description": requirement["description"],
                "required": requirement["required"],
                "service_id": requirement["service_id"],
                "credential_id": requirement.get("credential_id"),
            }
            for key, requirement in stored.items()
        }
    for server in servers or []:
        secrets = server.pop("secrets", None) or {}
        target = "env" if server.get("transport", "stdio") == "stdio" else "headers"
        mapping = dict(server.get(target) or {})
        for name, spec in secrets.items():
            key = secret_key(name)
            known = plan.get(key) or stored.get(key)
            mapping[name] = "{{credential." + key + "}}"
            entry: dict[str, Any] = {
                "key": key,
                "description": (known or {}).get("description", ""),
                "required": True,
            }
            if known is not None:
                entry["service_id"] = known["service_id"]
            else:
                entry["new_service"] = {
                    "name": f"{name} ({plugin_name})",
                    "env_var_name": name,
                }
            if spec is None:
                if known is None:
                    raise ToolError(
                        f"Secret '{name}' has nothing saved yet; pass its value."
                    )
                entry["credential_id"] = known.get("credential_id")
            elif isinstance(spec, str):
                entry["credential_id"] = (known or {}).get("credential_id")
                entry["value"] = spec
            elif spec.get("credential"):
                credential = _pick_credential(ctx, spec["credential"])
                entry.pop("new_service", None)
                entry["service_id"] = credential.service_id
                entry["credential_id"] = credential.id
            else:
                entry["credential_id"] = None
            plan[key] = entry
        server[target] = mapping
    if servers is not None and explicit is None:
        # Secrets removed from every server drop their requirement.
        used = {
            key
            for server in servers
            for value in [
                *(server.get("env") or {}).values(),
                *(server.get("headers") or {}).values(),
            ]
            for key in placeholder_keys(value)
        } | {server.get("oauth_requirement_key") for server in servers}
        retired = {
            key
            for server in (current or {}).get("mcp_servers", [])
            for key in _bound(
                server["env"] if server["transport"] == "stdio" else server["headers"]
            ).values()
        }
        for key in retired - used:
            plan.pop(key, None)
    return list(plan.values())


def _servers(
    items: list[dict[str, Any]], current: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Keep stored server identities by name."""
    by_name = {server["name"].casefold(): server["id"] for server in current or []}
    by_slug = {server["slug"]: server["id"] for server in current or []}
    result = []
    for item in items:
        server = dict(item)
        known = by_name.get(str(server.get("name", "")).casefold()) or by_slug.get(
            server.get("slug", "")
        )
        if known is not None:
            server["id"] = known
        result.append(server)
    return result


def plugin_components(
    ctx: ToolContext, args: dict[str, Any], current: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Return create/update keyword arguments for the given component fields."""
    values: dict[str, Any] = {}
    if "skills" in args:
        known = {
            skill["name"].casefold(): skill["id"]
            for skill in (current or {}).get("skills", [])
        }
        values["skills"] = [
            {
                **skill,
                "position": index,
                **(
                    {"id": known[skill["name"].casefold()]}
                    if skill["name"].casefold() in known
                    else {}
                ),
            }
            for index, skill in enumerate(args["skills"])
        ]
    if "mcp_servers" in args:
        values["mcp_servers"] = _servers(
            args["mcp_servers"], (current or {}).get("mcp_servers")
        )
    requirements = _credential_plan(
        ctx,
        args,
        values.get("mcp_servers"),
        current,
        args.get("name") or (current or {}).get("name", ""),
    )
    if requirements is not None:
        values["credential_requirements"] = requirements
    return values
