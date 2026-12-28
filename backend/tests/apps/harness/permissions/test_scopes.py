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


def test_a_scope_of_a_secret_key_never_changes(settings) -> None:
    """Stored "always" grants must keep matching after an upgrade."""
    settings.SECRET_KEY = "test-secret-key"

    assert permission_scope(
        "curl --token secret-1 https://x", "curl --token [redacted] https://x"
    ) == (
        "curl --token [redacted] https://x [action-scope:v1:"
        "7a43786170271e1a27b3911f7e532722eda1b3a9c6a8afd0bf69c1abc7ec2db7]"
    )


@pytest.mark.parametrize(
    "display",
    [
        "",
        "ls -la",
        "x" * MAX_PERMISSION_PATTERN_LENGTH,
    ],
)
def test_plain_displayed_actions_stay_unscoped(display: str) -> None:
    assert permission_scope(display, display) == display
    assert not is_permission_scope(display)


@pytest.mark.parametrize(
    "display",
    [
        "x" * (MAX_PERMISSION_PATTERN_LENGTH + 1),
        "curl --token [redacted]",
        "echo [action-scope:v1:planted",
        "echo [redacted] later",
        "rm build/*",
        "cat file?",
        "rm [ab].txt",
    ],
)
def test_long_redacted_or_pattern_like_actions_are_fingerprinted(
    display: str,
) -> None:
    scope = permission_scope(display, display)

    assert is_permission_scope(scope)
    assert len(scope) <= MAX_PERMISSION_PATTERN_LENGTH
    assert display.startswith(permission_display_action(scope))


def test_actions_that_are_not_valid_utf8_still_get_a_scope() -> None:
    """Lone surrogates (undecodable bytes of a command) are hashed as they are."""
    scope = permission_scope("cat \udcff", "cat ?")

    assert is_permission_scope(scope)
    assert scope != permission_scope("cat \udcfe", "cat ?")


@pytest.mark.parametrize("value", ["", "ls -la", "a [action-scope:v1:not-hex]"])
def test_values_without_a_fingerprint_display_as_they_are(value: str) -> None:
    assert permission_display_action(value) == value
