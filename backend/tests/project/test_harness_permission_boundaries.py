"""Security boundary: permission decisions merge only in the permissions package."""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PERMISSIONS_ROOT = BACKEND_ROOT / "apps" / "harness" / "permissions"


def _policy_merge_offenders(tree: ast.Module) -> list[str]:
    """Return local decision-merge helpers and ad-hoc agent evaluators."""
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.lstrip("_") == "combine_decisions":
                offenders.append(f"{node.lineno}: defines {node.name}")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "PermissionEvaluator" and any(
                keyword.arg == "agent_rules" for keyword in node.keywords
            ):
                offenders.append(f"{node.lineno}: builds an agent evaluator")
    return offenders


def test_agent_permission_merging_lives_in_the_permissions_package() -> None:
    """Engines and services merge agent rules only through ``AgentPolicy``."""
    offenders = [
        f"{path.relative_to(BACKEND_ROOT)}:{offender}"
        for path in sorted((BACKEND_ROOT / "apps").rglob("*.py"))
        if not {"tests", "migrations"} & set(path.relative_to(BACKEND_ROOT).parts)
        and not path.is_relative_to(PERMISSIONS_ROOT)
        for offender in _policy_merge_offenders(ast.parse(path.read_text()))
    ]
    assert not offenders, (
        "Use PermissionEvaluator.for_agent() and combine_decisions() from "
        f"apps.harness.permissions.evaluator: {offenders}"
    )
