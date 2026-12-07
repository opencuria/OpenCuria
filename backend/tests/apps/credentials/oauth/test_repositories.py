"""Tests for the persistence of MCP OAuth registrations, states and grants."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.credentials.enums import CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from apps.credentials.oauth.repositories import McpOAuthRepository, RegistrationValues
from apps.organizations.models import Organization
from common.utils import encrypt_value
from tests.apps.credentials.oauth_fixtures import create_registration, create_state


def _registration_values(client_id: str) -> RegistrationValues:
    return {
        "server_url": "https://mcp.example/mcp",
        "callback_url": "https://app.example/cb/",
        "issuer": "https://auth.example",
        "client_id": client_id,
        "encrypted_client_secret": "",
        "authorization_endpoint": "https://auth.example/authorize",
        "token_endpoint": "https://auth.example/token",
        "registration_endpoint": "https://auth.example/register",
        "token_endpoint_auth_method": "none",
        "scopes_supported": ["mcp"],
    }


@pytest.mark.django_db
def test_a_registration_is_stored_once_per_endpoint_callback_and_issuer() -> None:
    """A second save keeps the first client; lookups match all three keys."""
    first = McpOAuthRepository.save_registration(_registration_values("first"))
    second = McpOAuthRepository.save_registration(_registration_values("second"))

    assert second.id == first.id
    assert McpOAuthClientRegistration.objects.get().client_id == "first"
    assert (
        McpOAuthRepository.registration(
            "https://mcp.example/mcp", "https://app.example/cb/", "https://auth.example"
        )
        == first
    )
    assert (
        McpOAuthRepository.registration(
            "https://mcp.example/mcp",
            "https://other.example/cb/",
            "https://auth.example",
        )
        is None
    )
    assert McpOAuthRepository.get_registration(first.id, lock=True) == first
    assert McpOAuthRepository.get_registration(uuid.uuid4()) is None


@pytest.mark.django_db
def test_purge_removes_consumed_and_expired_states_only(context) -> None:
    """Pending states survive; the count of removed rows is returned."""
    now = timezone.now()
    create_state(context, expires_at=now - timedelta(seconds=1))
    create_state(context, consumed_at=now)
    create_state(context, expires_at=now)
    pending = create_state(context)

    assert McpOAuthRepository.purge_finished_states(now=now) == 3
    assert list(McpOAuthAuthorizationState.objects.all()) == [pending]


@pytest.mark.django_db
def test_a_state_is_consumed_once_with_the_matching_browser_binding(context) -> None:
    """The first callback consumes the state; a replay finds nothing."""
    state = create_state(context)
    now = timezone.now()

    consumed, matched = McpOAuthRepository.consume_state_and_match_binding(
        state_hash=state.state_hash, binding_hash=state.browser_binding_hash, now=now
    )
    replay, replay_matched = McpOAuthRepository.consume_state_and_match_binding(
        state_hash=state.state_hash, binding_hash=state.browser_binding_hash, now=now
    )

    assert consumed == state
    assert matched is True
    assert (replay, replay_matched) == (None, False)
    state.refresh_from_db()
    assert state.consumed_at == now


@pytest.mark.django_db
def test_a_wrong_browser_binding_still_burns_the_state(context) -> None:
    """A mismatched cookie never leaves the state usable for another try."""
    state = create_state(context)

    consumed, matched = McpOAuthRepository.consume_state_and_match_binding(
        state_hash=state.state_hash, binding_hash="0" * 64, now=timezone.now()
    )

    assert consumed == state
    assert matched is False
    state.refresh_from_db()
    assert state.consumed_at is not None


@pytest.mark.django_db
def test_expired_or_unknown_states_are_not_consumed(context) -> None:
    """Only pending, unexpired states can be consumed."""
    now = timezone.now()
    expired = create_state(context, expires_at=now)

    assert McpOAuthRepository.consume_state(state_hash=expired.state_hash, now=now) is (
        None
    )
    assert McpOAuthRepository.consume_state_and_match_binding(
        state_hash="unknown", binding_hash="x", now=now
    ) == (None, False)
    expired.refresh_from_db()
    assert expired.consumed_at is None


@pytest.mark.django_db
def test_service_visibility_and_activation_are_per_organization(context) -> None:
    """Org services are visible to their org only; activation is explicit."""
    _, org, service, _, _, _ = context
    other = Organization.objects.create(name="Other", slug="other-oauth-org")
    global_service = CredentialService.objects.create(
        name="Global OAuth",
        slug="global-oauth-repo",
        credential_type=CredentialType.MCP_OAUTH,
    )

    assert McpOAuthRepository.service_visible_to_org(service.id, org.id)
    assert not McpOAuthRepository.service_visible_to_org(service.id, other.id)
    assert McpOAuthRepository.service_visible_to_org(global_service.id, other.id)
    assert McpOAuthRepository.service_active_for_org(service.id, org.id, lock=True)
    assert not McpOAuthRepository.service_active_for_org(global_service.id, org.id)
    assert McpOAuthRepository.get_service(service.id, lock=True) == service
    assert McpOAuthRepository.get_service(uuid.uuid4()) is None


def _grant(context, value: str = "v1") -> Credential:
    user, _, service, _, server, _ = context
    return McpOAuthRepository.create_grant(
        {
            "user_id": user.id,
            "organization_id": None,
            "service": service,
            "name": "Grant",
            "oauth_server_url": server.url,
            "oauth_resource": server.url,
            "oauth_registration": create_registration(server),
            "encrypted_value": value,
            "created_by_id": user.id,
        }
    )


def _env_credential(context) -> Credential:
    user, _, _, _, _, _ = context
    service = CredentialService.objects.create(
        name="Env", slug="env-oauth-repo", credential_type=CredentialType.ENV
    )
    return Credential.objects.create(
        user=user, service=service, name="Env", encrypted_value=encrypt_value("x")
    )


@pytest.mark.django_db
def test_grants_are_created_connected_and_read_only_as_oauth(context) -> None:
    """get_credential sees MCP OAuth credentials only; reconnect sees any."""
    grant = _grant(context)
    env = _env_credential(context)

    assert grant.oauth_status == "connected"
    assert McpOAuthRepository.get_credential(grant.id, lock=True) == grant
    assert McpOAuthRepository.get_credential(env.id) is None
    assert McpOAuthRepository.get_reconnect_target(env.id, lock=True) == env
    assert McpOAuthRepository.get_reconnect_target(uuid.uuid4()) is None


@pytest.mark.django_db
def test_replace_grant_swaps_only_the_expected_connected_value(context) -> None:
    """A refresh never overwrites a grant that changed or disconnected meanwhile."""
    grant = _grant(context, "v1")

    assert not McpOAuthRepository.replace_grant(
        grant.id, expected="stale", encrypted_value="v2"
    )
    assert McpOAuthRepository.replace_grant(
        grant.id, expected="v1", encrypted_value="v2"
    )
    grant.refresh_from_db()
    assert grant.encrypted_value == "v2"

    McpOAuthRepository.update_oauth(grant.id, oauth_status="reconnect_required")
    assert not McpOAuthRepository.replace_grant(
        grant.id, expected="v2", encrypted_value="v3"
    )
    grant.refresh_from_db()
    assert grant.encrypted_value == "v2"


@pytest.mark.django_db
def test_oauth_writes_never_touch_other_credential_types(context) -> None:
    """update_oauth and replace_grant are scoped to MCP OAuth credentials."""
    env = _env_credential(context)
    value = env.encrypted_value

    assert McpOAuthRepository.update_oauth(env.id, encrypted_value="x") == 0
    assert not McpOAuthRepository.replace_grant(
        env.id, expected=value, encrypted_value="y"
    )
    env.refresh_from_db()
    assert env.encrypted_value == value


@pytest.mark.django_db
def test_update_locked_grant_writes_the_given_columns(context) -> None:
    """Locked writes persist the named fields."""
    grant = _grant(context)

    with McpOAuthRepository.grant_transaction():
        locked = McpOAuthRepository.get_credential(grant.id, lock=True)
        assert locked is not None
        McpOAuthRepository.update_locked_grant(
            locked, name="Renamed", encrypted_value=json.dumps({"a": 1})
        )

    grant.refresh_from_db()
    assert (grant.name, grant.encrypted_value) == ("Renamed", '{"a": 1}')


@pytest.mark.django_db(transaction=True)
def test_consume_oauth_state_locks_only_state_row_with_nullable_credential(context):
    """PostgreSQL can consume state when its optional credential is NULL."""
    from django.db import connection, transaction

    if connection.vendor != "postgresql":
        pytest.skip("Regression covers PostgreSQL nullable-join row locking")

    state = create_state(context)

    with transaction.atomic():
        consumed, matched = McpOAuthRepository.consume_state_and_match_binding(
            state_hash=state.state_hash,
            binding_hash=state.browser_binding_hash,
            now=timezone.now(),
        )

    assert matched is True
    assert consumed is not None
    assert consumed.pk == state.pk
    consumed.refresh_from_db()
    assert consumed.consumed_at is not None
