"""Permission scope fingerprints never double as signatures or appear in logs."""

from __future__ import annotations

import hashlib
import hmac
from unittest.mock import Mock

import pytest
from django.conf import settings

from apps.accounts.auth_backends import jwt_signing_key
from apps.harness.access.base import MissingAccessor
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.codex.tools import ManagedToolInvoker
from apps.harness.permissions.scopes import (
    MAX_PERMISSION_PATTERN_LENGTH,
    is_permission_scope,
    permission_display_action,
    permission_scope,
)
from apps.harness.tools import default_tool_registry
from apps.harness.tools.invocation import PermissionAsk

LONG_ACTION = "echo " + "a" * (MAX_PERMISSION_PATTERN_LENGTH + 100)


def _digest(scope: str) -> str:
    return scope.rsplit(":", 1)[1].rstrip("]")


def test_scope_is_stable_and_not_a_mac_of_another_feature() -> None:
    scope = permission_scope(LONG_ACTION, LONG_ACTION)

    assert is_permission_scope(scope)
    assert scope == permission_scope(LONG_ACTION, LONG_ACTION)
    digest = _digest(scope)
    raw = LONG_ACTION.encode()
    for key in (settings.SECRET_KEY.encode(), jwt_signing_key()):
        assert digest != hmac.new(key, raw, hashlib.sha256).hexdigest()


async def _noop(event: dict[str, object]) -> None:
    return None


@pytest.mark.parametrize("auto_approve", [False, True])
async def test_permission_logs_show_the_display_action_only(auto_approve: bool) -> None:
    invoker = ManagedToolInvoker(default_tool_registry(), MissingAccessor("ws"), _noop)
    invoker._log = Mock()

    async def permission(**kwargs: object) -> str:
        return "once"

    approved = await invoker._resolve_ask(
        PermissionAsk("bash", LONG_ACTION, "run", "call"),
        RunOptions(on_permission=permission, auto_approve=auto_approve),
    )

    assert approved
    logged = [call.kwargs["action"] for call in invoker._log.info.call_args_list]
    assert logged
    scope = permission_scope(LONG_ACTION, LONG_ACTION)
    assert logged == [permission_display_action(scope)] * len(logged)
    assert not any("action-scope" in action for action in logged)
