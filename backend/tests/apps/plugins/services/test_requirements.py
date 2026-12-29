"""Credential links of a plugin: preparation, stored values and persistence."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.credentials.models import Credential, CredentialService
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.organizations.models import MembershipRole, Organization
from apps.plugins.models import (
    SCOPE_ORGANIZATION,
    SCOPE_PERSONAL,
    Plugin,
    PluginCredentialRequirement,
)
from apps.plugins.services.requirements import (
    MAX_VALUE_LENGTH,
    PluginRequirementService,
    PreparedRequirement,
)
from common.exceptions import ConflictError, NotFoundError
from common.utils import decrypt_value
from tests.apps.plugins.personal_fixtures import make_caller, make_org

pytestmark = pytest.mark.django_db


@pytest.fixture
def org() -> Organization:
    return make_org()


@pytest.fixture
def member(org):
    return make_caller(org).user


@pytest.fixture
def admin(org):
    return make_caller(org, role=MembershipRole.ADMIN).user


def org_service(org: Organization, name: str = "Acme token") -> CredentialService:
    return CredentialServiceSvc().create_secret_service(
        name=name, env_var_name="ACME_TOKEN", organization_id=org.id
    )


def personal_service(user: Any, name: str = "My token") -> CredentialService:
    return CredentialServiceSvc().create_secret_service(
        name=name, env_var_name="MY_TOKEN", owner=user
    )


def prepare(
    entries: list[object],
    org: Organization,
    user: Any,
    *,
    scope: str = SCOPE_ORGANIZATION,
) -> list[PreparedRequirement]:
    return PluginRequirementService().prepare(
        entries, org_id=org.id, user=user, scope=scope
    )


def org_plugin(org: Organization) -> Plugin:
    return Plugin.objects.create(
        organization=org, name="Acme", slug=f"acme-{uuid.uuid4().hex[:6]}"
    )


def personal_plugin(user: Any) -> Plugin:
    return Plugin.objects.create(
        owner=user, name="Mine", slug=f"mine-{uuid.uuid4().hex[:6]}"
    )


# -- Preparation ----------------------------------------------------------


def test_requirements_name_a_visible_service_and_default_to_required(org, admin):
    service = org_service(org)
    (prepared,) = prepare(
        [{"key": " acme ", "service_id": str(service.id), "description": " Deploys "}],
        org,
        admin,
    )
    assert prepared == {
        "key": "acme",
        "description": "Deploys",
        "required": True,
        "service": service,
        "credential": None,
        "value": None,
    }
    optional = prepare(
        [{"key": "acme", "service_id": str(service.id), "required": False}], org, admin
    )
    assert optional[0]["required"] is False


def test_new_services_are_created_in_the_plugin_scope(org, member):
    (personal,) = prepare(
        [{"key": "gh", "new_service": {"name": "GitHub", "env_var_name": "GH_TOKEN"}}],
        org,
        member,
        scope=SCOPE_PERSONAL,
    )
    assert (personal["service"].owner_id, personal["service"].organization_id) == (
        member.id,
        None,
    )
    assert personal["service"].env_var_name == "GH_TOKEN"
    (shared,) = prepare([{"key": "npm", "new_service": True}], org, member)
    assert (shared["service"].owner_id, shared["service"].organization_id) == (
        None,
        org.id,
    )
    assert (shared["service"].name, shared["service"].env_var_name) == ("npm", "NPM")


def test_requirements_link_a_credential_of_their_service(org, admin):
    service = org_service(org)
    credential = CredentialSvc().create_org_credential(
        organization_id=org.id, service_id=service.id, name="ci", value="v", user=admin
    )
    (prepared,) = prepare(
        [
            {
                "key": "acme",
                "service_id": str(service.id),
                "credential_id": str(credential.id),
            }
        ],
        org,
        admin,
    )
    assert prepared["credential"] == credential


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"key": "a"}, "needs service_id or new_service"),
        ({"key": "a", "service_id": "nope"}, "needs service_id or new_service"),
        ({"key": "a", "new_service": True, "value": ""}, "needs a non-empty value"),
        ({"key": "a", "new_service": True, "value": 5}, "needs a non-empty value"),
        (
            {"key": "a", "new_service": True, "value": "x" * (MAX_VALUE_LENGTH + 1)},
            "value is too long",
        ),
        ({"key": "a", "new_service": True, "description": "d" * 2001}, "too long"),
        ({"key": "a", "new_service": True, "credential_id": "nope"}, "must be a UUID"),
        ({"key": "a b", "new_service": True}, "stable identifier"),
        ("not an object", "must not be empty"),
    ],
)
def test_malformed_requirements_are_refused(org, admin, entry, message):
    with pytest.raises(ValueError, match=message):
        prepare([entry], org, admin)


def test_keys_and_services_are_unique_per_plugin(org, admin):
    service = org_service(org)
    with pytest.raises(ConflictError, match="Duplicate credential requirement key"):
        prepare(
            [{"key": "a", "new_service": True}, {"key": "a", "new_service": True}],
            org,
            admin,
        )
    with pytest.raises(ConflictError, match="Duplicate credential service"):
        prepare(
            [
                {"key": "a", "service_id": str(service.id)},
                {"key": "b", "service_id": str(service.id)},
            ],
            org,
            admin,
        )


def test_website_logins_are_no_plugin_requirement(org, admin):
    from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID

    with pytest.raises(ValueError, match="filled by browser_login"):
        prepare([{"key": "a", "service_id": str(WEBSITE_LOGIN_SERVICE_ID)}], org, admin)


def test_services_of_other_organizations_are_not_found(org, admin):
    foreign = org_service(make_org("Other"))
    with pytest.raises(NotFoundError):
        prepare([{"key": "a", "service_id": str(foreign.id)}], org, admin)


def test_organization_plugins_never_use_personal_services_or_credentials(org, admin):
    with pytest.raises(ValueError, match="cannot use personal credential services"):
        prepare(
            [{"key": "a", "service_id": str(personal_service(admin).id)}], org, admin
        )
    service = org_service(org)
    personal = CredentialSvc().create_personal_credential(
        service_id=service.id, name="mine", value="v", user=admin, org_id=org.id
    )
    entry = {
        "key": "a",
        "service_id": str(service.id),
        "credential_id": str(personal.id),
    }
    with pytest.raises(ValueError, match="only use organization credentials"):
        prepare([entry], org, admin)
    (linked,) = prepare([entry], org, admin, scope=SCOPE_PERSONAL)
    assert linked["credential"] == personal


def test_linked_credentials_must_belong_to_the_named_service(org, admin):
    other = org_service(org, name="Other")
    credential = CredentialSvc().create_org_credential(
        organization_id=org.id, service_id=other.id, name="ci", value="v", user=admin
    )
    entry = {
        "key": "a",
        "service_id": str(org_service(org).id),
        "credential_id": str(credential.id),
    }
    with pytest.raises(ValueError, match="does not belong to the credential service"):
        prepare([entry], org, admin)


@pytest.mark.parametrize("credential_type", ["mcp_oauth", "ssh_key"])
def test_values_are_refused_for_services_that_connect_elsewhere(
    org, admin, credential_type
):
    service = org_service(org)
    CredentialService.objects.filter(id=service.id).update(
        credential_type=credential_type
    )
    entry = {"key": "a", "service_id": str(service.id), "value": "secret"}
    with pytest.raises(ValueError, match=f"type {credential_type} cannot take a value"):
        prepare([entry], org, admin)


# -- Values and persistence -----------------------------------------------


def test_values_become_organization_credentials_of_organization_plugins(org, admin):
    plugin = org_plugin(org)
    service = org_service(org)
    prepared = prepare(
        [
            {"key": "acme", "service_id": str(service.id), "value": "sk-1"},
            {"key": "plain", "new_service": True},
        ],
        org,
        admin,
    )
    PluginRequirementService().store_values(plugin, prepared, org_id=org.id, user=admin)
    stored = prepared[0]["credential"]
    assert stored is not None
    assert (stored.organization_id, stored.user_id) == (org.id, None)
    assert stored.name == "Acme: ACME_TOKEN"
    assert decrypt_value(stored.encrypted_value) == "sk-1"
    assert prepared[1]["credential"] is None


def test_values_become_personal_credentials_of_personal_plugins(org, member):
    plugin = personal_plugin(member)
    prepared = prepare(
        [{"key": "gh", "new_service": {"env_var_name": ""}, "value": "ghp-1"}],
        org,
        member,
        scope=SCOPE_PERSONAL,
    )
    PluginRequirementService().store_values(
        plugin, prepared, org_id=org.id, user=member
    )
    stored = prepared[0]["credential"]
    assert stored is not None
    assert (stored.organization_id, stored.user_id) == (None, member.id)
    assert stored.name == "Mine: GH"


def test_links_are_created_and_replaced(org, admin):
    plugin = org_plugin(org)
    first, second = org_service(org, "First"), org_service(org, "Second")
    service = PluginRequirementService()
    service.create(
        plugin, prepare([{"key": "a", "service_id": str(first.id)}], org, admin)
    )
    service.replace(
        plugin,
        prepare(
            [{"key": "b", "service_id": str(second.id), "required": False}], org, admin
        ),
    )
    rows = list(
        PluginCredentialRequirement.objects.filter(plugin=plugin).values_list(
            "key", "credential_service_id", "required"
        )
    )
    assert rows == [("b", second.id, False)]
    assert CredentialService.objects.filter(id=first.id).exists()
    assert not Credential.objects.filter(service__in=[first, second]).exists()
