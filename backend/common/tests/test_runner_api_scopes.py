"""Every runner and workspace REST route checks an API-key scope first."""

from __future__ import annotations

import ast
from pathlib import Path

API = Path(__file__).resolve().parents[2] / "apps/runners/api"
VERBS = {"get", "post", "put", "patch", "delete"}


def _first_statement(function: ast.AST) -> ast.stmt | None:
    """Return the first statement after the docstring and local imports."""
    for statement in function.body:
        if isinstance(statement, (ast.Import, ast.ImportFrom)) or (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
        ):
            continue
        return statement
    return None


def _calls(statement: ast.stmt | None, names: set[str]) -> bool:
    return statement is not None and any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in names
        for node in ast.walk(statement)
    )


def test_every_route_checks_an_api_key_scope_first() -> None:
    functions = [
        node
        for path in sorted(API.glob("*.py"))
        for node in ast.parse(path.read_text()).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    routes = [
        function
        for function in functions
        if any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr in VERBS
            for decorator in function.decorator_list
        )
    ]
    checks = {"check_api_key_permission"}
    checks |= {
        function.name
        for function in functions
        if function not in routes and _calls(_first_statement(function), checks)
    }

    unchecked = [
        route.name for route in routes if not _calls(_first_statement(route), checks)
    ]

    assert len(routes) > 40
    assert unchecked == []
