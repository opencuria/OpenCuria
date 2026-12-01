"""Layering and security boundaries of the backend, checked on the source tree.

Imports are resolved including aliases and function-local imports, so a lazy
import cannot hide a dependency.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
APPS_ROOT = BACKEND_ROOT / "apps"

#: ASGI entry points for runner/frontend Socket.IO, desktop streams, workspace
#: file transfers and published app backends; no other module imports them.
REALTIME_ADAPTERS = (
    "apps.runners.sio_server",
    "apps.runners.frontend_socket",
    "apps.runners.desktop_proxy",
    "apps.mobile_apps.gateway",
    "apps.workspace_files.http",
)
#: Realtime entry points plus the adapter modules only they import.
REALTIME_ADAPTER_MODULES = (*REALTIME_ADAPTERS, "apps.runners.desktop_stream")

#: Foundational bounded contexts and the only other apps each may import.
FOUNDATION_DEPENDENCIES = {
    "apps.accounts": set(),
    "apps.organizations": {"apps.accounts"},
    "apps.credentials": {"apps.accounts", "apps.organizations"},
    "apps.plugins": {"apps.accounts", "apps.organizations", "apps.credentials"},
}

#: Contexts whose repositories are private, with the service to use instead.
PRIVATE_REPOSITORY_CONTEXTS = {
    "apps.credentials": "apps.credentials.services and its OAuth service",
    "apps.organizations": "apps.organizations.services.OrganizationService",
    "apps.plugins": "PluginService, WorkspacePluginService and PluginSkillService",
}

#: Apps whose non-persistence modules reach the ORM only through repositories.
REPOSITORY_ONLY_APPS = {
    "apps.accounts",
    "apps.credentials",
    "apps.harness",
    "apps.mcp_app",
    "apps.mobile_apps",
    "apps.notifications",
    "apps.organizations",
    "apps.plugins",
    "apps.scheduled_tasks",
    "apps.workspace_files",
}

#: Model manager and instance-reload attributes that issue queries.
ORM_QUERY_ATTRIBUTES = {"objects", "_default_manager", "refresh_from_db"}
#: Queryset operations also expose ORM through related managers on loaded models.
QUERYSET_ATTRIBUTES = ORM_QUERY_ATTRIBUTES | {
    "all",
    "filter",
    "exclude",
    "select_related",
    "prefetch_related",
    "select_for_update",
    "order_by",
    "values_list",
    "exists",
    "aexists",
    "annotate",
    "aggregate",
    "bulk_create",
    "bulk_update",
    "raw",
    "arefresh_from_db",
}
#: ``CredentialSvc`` methods that decrypt credential secrets.
CREDENTIAL_RESOLUTION_CALLS = {"resolve_credentials", "resolve_workspace_credentials"}

Graph = dict[str, set[str]]


def _module_name(path: Path) -> str:
    """Return the dotted module name of a backend source file."""
    parts = path.relative_to(BACKEND_ROOT).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imported_modules(path: Path, tree: ast.Module) -> set[str]:
    """Return every module imported anywhere in *tree*, with imported names."""
    package = _module_name(path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *(node.module or "").split(".")]).strip(".")
            imported.add(module)
            # ``from apps.harness import api`` imports the submodule itself.
            imported.update(f"{module}.{alias.name}" for alias in node.names)
    return imported


def _source_files(*roots: Path) -> list[Path]:
    """Return non-test, non-migration modules below *roots*."""
    return [
        path
        for root in roots or (APPS_ROOT,)
        for path in root.rglob("*.py")
        if not {"tests", "migrations"} & set(path.relative_to(BACKEND_ROOT).parts)
    ]


def _within(module: str, namespaces: Iterable[str]) -> bool:
    """Match a namespace and its dotted descendants, not similar names."""
    return any(module == name or module.startswith(f"{name}.") for name in namespaces)


def _defines_ninja_router(tree: ast.Module) -> bool:
    return any(
        isinstance(node, (ast.Assign, ast.AnnAssign))
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", getattr(node.value.func, "attr", ""))
        == "Router"
        for node in tree.body
    )


def _is_persistence(module: str, tree: ast.Module) -> bool:
    """``models`` modules/packages and modules defining a ``*Repository``."""
    return "models" in module.split(".") or any(
        isinstance(node, ast.ClassDef) and node.name.endswith("Repository")
        for node in tree.body
    )


def _is_service_layer(module: str) -> bool:
    """Services, REST routers and agent tools: everything above repositories."""
    return module.startswith("apps.") and any(
        part in {"services", "service", "api", "tools", "harness_service"}
        or part.endswith("_service")
        for part in module.split(".")
    )


@pytest.fixture(scope="module")
def trees() -> dict[str, ast.Module]:
    """Parse one consistent snapshot of the application, by module name."""
    return {
        _module_name(path): ast.parse(path.read_text())
        for path in _source_files(APPS_ROOT, BACKEND_ROOT / "common")
    }


@pytest.fixture(scope="module")
def dependencies(trees: dict[str, ast.Module]) -> Graph:
    paths = {
        _module_name(path): path
        for path in _source_files(APPS_ROOT, BACKEND_ROOT / "common")
    }
    return {
        module: _imported_modules(paths[module], tree) for module, tree in trees.items()
    }


@pytest.fixture(scope="module")
def groups(trees: dict[str, ast.Module]) -> Graph:
    """Discover the source sets the rules talk about."""
    persistence = {m for m, tree in trees.items() if _is_persistence(m, tree)}
    routers = {m for m, tree in trees.items() if _defines_ninja_router(tree)}
    return {
        "all": set(trees),
        "routers": routers,
        "adapters": routers
        | {"apps.accounts.api_auth"}
        | {m for m in trees if _within(m, {"apps.mcp_app"})}
        | set(REALTIME_ADAPTER_MODULES),
        "persistence": persistence,
        "repositories": {
            m
            for m in persistence
            if any(
                isinstance(node, ast.ClassDef) and node.name.endswith("Repository")
                for node in trees[m].body
            )
        },
        "repository_only": {
            m
            for m in trees
            if ".".join(m.split(".")[:2]) in REPOSITORY_ONLY_APPS
            and m not in persistence
            and not m.endswith((".repositories", "_repository"))
        },
        "runner_dependents": {
            m
            for m in trees
            if m.startswith("apps.") and not _within(m, {"apps.runners"})
        },
    }


def _sources(selector: str | tuple[str, ...], groups: Graph) -> set[str]:
    if isinstance(selector, str):
        assert groups[selector], selector
        return groups[selector]
    found = {m for m in groups["all"] if _within(m, selector)}
    assert all(any(_within(m, {s}) for m in found) for s in selector), selector
    return found


def _transitive_violations(
    dependencies: Graph, roots: Iterable[str], forbidden: Callable[[str], bool]
) -> set[str]:
    """Report forbidden edges reachable from *roots* without traversing them."""
    pending, checked, violations = set(roots), set(), set()
    while pending:
        module = pending.pop()
        checked.add(module)
        for imported in dependencies[module]:
            if forbidden(imported):
                violations.add(f"{module} -> {imported}")
            elif imported in dependencies and imported not in checked:
                pending.add(imported)
    return violations


@pytest.mark.parametrize(
    ("sources", "forbidden"),
    [
        ("all", "routers"),
        ("all", REALTIME_ADAPTERS),
        ("adapters", "repositories"),
        (REALTIME_ADAPTER_MODULES, "persistence"),
        (("apps.runners",), ("apps.harness", "apps.scheduled_tasks", "apps.mcp_app")),
        (("apps.harness",), ("apps.scheduled_tasks", "apps.mcp_app")),
        (
            "runner_dependents",
            (
                "apps.runners.models",
                "apps.runners.locking",
                "apps.runners.repositories",
            ),
        ),
        (("common",), ("apps",)),
    ],
    ids=lambda value: value if isinstance(value, str) else ",".join(value)[:60],
)
def test_layers_import_downwards(sources, forbidden, groups, dependencies) -> None:
    """Adapters → services → repositories; contexts depend in one direction."""
    blocked = groups[forbidden] if isinstance(forbidden, str) else set(forbidden)
    exact = forbidden in {"routers", "repositories", "persistence"}
    violations = {
        f"{module} -> {imported}"
        for module in _sources(sources, groups)
        for imported in dependencies[module]
        if imported != module
        and (imported in blocked if exact else _within(imported, blocked))
    }
    assert not violations, "\n".join(sorted(violations))


def test_persistence_never_imports_services(groups, dependencies) -> None:
    """Repositories and models only lock, read and write; policy stays above."""
    violations = {
        f"{module} -> {imported}"
        for module in groups["persistence"]
        for imported in dependencies[module]
        if _is_service_layer(imported) and imported not in groups["persistence"]
    }
    assert not violations, "\n".join(sorted(violations))


@pytest.mark.parametrize(
    ("sources", "forbidden"),
    [
        ("adapters", QUERYSET_ATTRIBUTES | CREDENTIAL_RESOLUTION_CALLS),
        ("repository_only", ORM_QUERY_ATTRIBUTES),
        (("apps.runners.services",), QUERYSET_ATTRIBUTES),
    ],
    ids=["adapters", "repository_only_apps", "runner_services"],
)
def test_only_repositories_query_the_orm(sources, forbidden, groups, trees) -> None:
    """Adapters and services never query models; adapters never decrypt secrets."""
    violations = {
        f"{module}:{node.lineno} -> {node.attr}"
        for module in _sources(sources, groups)
        for node in ast.walk(trees[module])
        if isinstance(node, ast.Attribute) and node.attr in forbidden
    }
    assert not violations, "\n".join(sorted(violations))


def test_foundational_apps_never_import_the_apps_built_on_them(dependencies) -> None:
    violations = []
    for module, imported_modules in dependencies.items():
        app = ".".join(module.split(".")[:2])
        allowed = FOUNDATION_DEPENDENCIES.get(app)
        if allowed is None:
            continue
        violations.extend(
            f"{module} -> {imported}"
            for imported in imported_modules
            if imported.startswith("apps.")
            and ".".join(imported.split(".")[:2]) not in {app, *allowed}
        )
    assert not violations, "\n".join(sorted(violations))


def test_context_repositories_are_private_to_their_context(groups, dependencies):
    """Consumers use the owning context's services, never its repositories."""
    violations = [
        f"{module} -> {imported}: use {service}"
        for context, service in PRIVATE_REPOSITORY_CONTEXTS.items()
        for module, imported_modules in dependencies.items()
        if not _within(module, {context})
        for imported in imported_modules
        if _within(imported, groups["repositories"]) and _within(imported, {context})
    ]
    assert not violations, "\n".join(sorted(violations))


def test_application_code_never_looks_up_models_in_the_app_registry(trees) -> None:
    """``get_model`` would hide ORM access to another context from these rules."""
    violations = sorted(
        f"{module}:{node.lineno}"
        for module, tree in trees.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", "")) == "get_model"
    )
    assert not violations, "\n".join(violations)


def test_runners_leave_credential_classification_to_credentials(trees) -> None:
    """Runners never decide which credentials are server-side secrets."""
    violations = sorted(
        f"{module}:{node.lineno}"
        for module, tree in trees.items()
        if _within(module, {"apps.runners"})
        for node in ast.walk(tree)
        if (isinstance(node, ast.Attribute) and node.attr == "credential_type")
        or (isinstance(node, ast.keyword) and "credential_type" in (node.arg or ""))
        or (
            isinstance(node, ast.Constant)
            and node.value in {"mcp_oauth", "provider_secret"}
        )
    )
    assert not violations, (
        "Use ResolvedCredentials.material_ids/has_material or "
        "CredentialSvc.workspace_material_credential_ids:\n" + "\n".join(violations)
    )


def test_oauth_egress_stays_pinned(trees, dependencies) -> None:
    """Only the leaf transport opens OAuth connections, through pinned egress."""
    internal = ("apps", "common", "config", "django")
    leaves = {"apps.credentials.exceptions", "common.public_egress"}
    violations = [
        f"{module} -> {imported}"
        for module in ("apps.credentials.oauth.transport", "common.public_egress")
        for imported in dependencies[module]
        if imported.split(".")[0] in internal
        and not _within(imported, leaves - {module})
    ]
    for name in ("discovery", "flow", "tokens", "service", "grants"):
        module = f"apps.credentials.oauth.{name}"
        violations.extend(
            f"{module} -> {imported}"
            for imported in dependencies[module]
            if imported.split(".")[0] in {"httpcore", "socket", "ssl", "ipaddress"}
            or imported in {"httpx.Client", "httpx.HTTPTransport"}
        )
        violations.extend(
            f"{module}:{node.lineno} -> {node.attr}"
            for node in ast.walk(trees[module])
            if isinstance(node, ast.Attribute)
            and node.attr
            in {"Client", "HTTPTransport", "ConnectionPool", "getaddrinfo"}
        )
    assert not violations, "\n".join(sorted(violations))


def test_provider_wire_adapters_stay_below_the_control_plane(trees, dependencies):
    """Provider streams never reach Django, other apps or each other."""
    package = "apps.harness.providers"
    adapters = {
        module
        for module, tree in trees.items()
        if module.startswith(f"{package}.")
        and module != f"{package}.resolver"
        and any(
            isinstance(node, ast.ClassDef)
            and any(getattr(base, "id", "") == "ProviderAdapter" for base in node.bases)
            for node in tree.body
        )
    }
    assert {f"{package}.chatgpt", f"{package}.openai_compatible"} <= adapters
    violations = _transitive_violations(
        dependencies,
        adapters | {f"{package}.models_catalog"},
        lambda imported: (
            (imported.startswith("apps.") and not _within(imported, {package}))
            or _within(imported, {"django"})
        ),
    )
    for adapter in adapters:
        violations |= _transitive_violations(
            dependencies, {adapter}, lambda imported: imported in adapters - {adapter}
        )
    assert not violations, "\n".join(sorted(violations))


def _route_functions(path: Path, marker: str) -> list[ast.AsyncFunctionDef]:
    return [
        node
        for node in ast.parse(path.read_text()).body
        if isinstance(node, ast.AsyncFunctionDef)
        and any(
            isinstance(decorator, ast.Call)
            and decorator.args
            and isinstance(decorator.args[0], ast.Constant)
            and marker in str(decorator.args[0].value)
            for decorator in node.decorator_list
        )
    ]


def test_adapters_leave_authorization_to_services() -> None:
    """Session, desktop and process routes never decide ownership inline."""
    access_fields = {"harness_id", "created_by_id", "parent_id"}
    violations = []
    session_adapters = [
        *sorted((APPS_ROOT / "harness" / "api").glob("*.py")),
        APPS_ROOT / "mcp_app" / "tools" / "chats.py",
    ]
    for path in session_adapters:
        violations.extend(
            f"{path.name}:{node.lineno}: session ownership in an adapter"
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Compare)
            and any(
                (isinstance(child, ast.Attribute) and child.attr in access_fields)
                or (
                    isinstance(child, ast.Call)
                    and getattr(child.func, "id", "") == "getattr"
                    and len(child.args) >= 2
                    and getattr(child.args[1], "value", None) in access_fields
                )
                for child in ast.walk(node)
            )
        )
    desktop_routes = _route_functions(
        APPS_ROOT / "runners" / "api" / "interactive_sessions.py", "/desktop/"
    )
    assert {"take_desktop_control", "desktop_clipboard_read"} <= {
        route.name for route in desktop_routes
    }
    desktop_services = [
        ast.parse((APPS_ROOT / "runners/services/domains" / name).read_text())
        for name in ("desktop_sessions.py", "desktop_events.py")
    ]
    violations.extend(
        f"desktop:{node.lineno}: {node.attr}"
        for tree in [*desktop_routes, *desktop_services]
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr
        in {"created_by_id", "get_user_role", "require_membership", "role"}
    )
    process_routes = _route_functions(
        APPS_ROOT / "runners" / "api" / "processes.py", "/processes/"
    )
    assert len(process_routes) == 4
    for route in process_routes:
        nodes = list(ast.walk(route))
        if not any(
            isinstance(node, ast.Call)
            and getattr(node.func, "id", "") == "ProcessControlService"
            for node in nodes
        ):
            violations.append(f"{route.name} must use ProcessControlService")
        violations.extend(
            f"{route.name}:{node.lineno}: {node.attr}"
            for node in nodes
            if isinstance(node, ast.Attribute)
            and node.attr in {"get_process", "get_workspace_for_user", "kind"}
        )
    assert not violations, "\n".join(violations)


#: Routes that every API key may call whatever its scopes, with the reason.
SCOPE_FREE_API_KEY_ROUTES = {
    "apps.organizations.member_profile_api.me": "identity: who the key acts for",
}
_ROUTE_VERBS = {"get", "post", "put", "patch", "delete", "api_operation"}
#: Bodies that only run when called later; their calls are not "first".
_DEFERRED_NODES = (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _calls_in_evaluation_order(node: ast.AST):
    """Yield called names roughly in evaluation order (arguments first)."""
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, _DEFERRED_NODES):
            yield from _calls_in_evaluation_order(child)
    if isinstance(node, ast.Call):
        yield getattr(node.func, "id", getattr(node.func, "attr", ""))


def _api_key_routes(tree: ast.Module) -> tuple[list[str], list[str]]:
    """Return a module's API-key reachable routes and those checked too late.

    A route is reachable with API keys unless its route or local router
    ``auth`` names no ``APIKey*`` class (``auth=None`` or ``JWTAuth()``). Its
    first call must be ``check_api_key_permission`` or a module function
    whose first call is, recursively.
    """
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    router_auth = {
        target.id: next(
            (kw.value for kw in node.value.keywords if kw.arg == "auth"), None
        )
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", "") == "Router"
        for target in node.targets
        if isinstance(target, ast.Name)
    }

    def accepts_api_keys(function: ast.AST) -> bool | None:
        for decorator in function.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in _ROUTE_VERBS
            ):
                continue
            auth = next(
                (kw.value for kw in decorator.keywords if kw.arg == "auth"),
                router_auth.get(getattr(decorator.func.value, "id", "")),
            )
            return auth is None or any(
                getattr(node, "id", getattr(node, "attr", "")).startswith("APIKey")
                for node in ast.walk(auth)
            )
        return None  # Not a route.

    def checks_first(function: ast.AST, seen: frozenset[str]) -> bool:
        first = next(
            (
                name
                for statement in function.body
                if not isinstance(statement, _DEFERRED_NODES)
                for name in _calls_in_evaluation_order(statement)
            ),
            None,
        )
        if first == "check_api_key_permission":
            return True
        helper = functions.get(first or "")
        return (
            first not in seen
            and helper is not None
            and checks_first(helper, seen | {first})
        )

    reachable = [
        function for function in functions.values() if accepts_api_keys(function)
    ]
    return (
        [route.name for route in reachable],
        [
            route.name
            for route in reachable
            if not checks_first(route, frozenset({route.name}))
        ],
    )


def test_api_key_scope_guard_flags_routes_that_work_before_the_check() -> None:
    tree = ast.parse(
        """
router = Router()
jwt_router = Router(auth=JWTAuth())

def _authorized(request):
    permission = APIKeyPermission.HARNESS_RUN
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)

@router.get("/checked/")
def checked(request):
    for permission in (READ, WRITE):
        if not check_api_key_permission(request, permission):
            return api_key_permission_denied(permission.value)

@router.get("/helper/")
async def via_helper(request):
    async def later():
        return Service().run()
    return await _authorized(request, lambda: Service().run())

@router.get("/unchecked/")
def unchecked(request):
    return Service().list(request.user)

@router.post("/late/")
def checks_late(request):
    Service().delete(request.user)
    if not check_api_key_permission(request, WRITE):
        return api_key_permission_denied(WRITE.value)

@router.get("/jwt/", auth=JWTAuth())
def jwt_only(request):
    return Service().list(request.user)

@jwt_router.get("/session/")
def session_only(request):
    return Service().list(request.user)

@router.get("/keys/", auth=[JWTAuth(), APIKeyBearer()])
def api_key_auth(request):
    return Service().list(request.user)
"""
    )

    reachable, unchecked = _api_key_routes(tree)

    assert reachable == [
        "checked",
        "via_helper",
        "unchecked",
        "checks_late",
        "api_key_auth",
    ]
    assert unchecked == ["unchecked", "checks_late", "api_key_auth"]


def test_every_api_key_route_checks_an_api_key_scope_first(trees) -> None:
    """Scoped API keys are checked before any work, on every Ninja route."""
    modules = {m: tree for m, tree in trees.items() if _defines_ninja_router(tree)}
    assert {
        "apps.credentials.api",
        "apps.credentials.oauth.api",
        "apps.harness.api.sessions",
        "apps.harness.voice.api",
        "apps.mobile_apps.api",
        "apps.plugins.api",
        "apps.runners.api.workspaces",
    } <= modules.keys()
    route_count = 0
    unchecked: list[str] = []
    for module, tree in sorted(modules.items()):
        routes, late = _api_key_routes(tree)
        route_count += len(routes)
        unchecked.extend(f"{module}.{name}" for name in late)
    assert route_count > 140
    assert unchecked == sorted(SCOPE_FREE_API_KEY_ROUTES)
