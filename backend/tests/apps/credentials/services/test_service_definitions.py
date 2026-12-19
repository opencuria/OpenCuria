"""Tests for credential service definitions and organization activations."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services.service_definitions import (
    CredentialServiceSvc,
    OrgCredentialServiceActivationSvc,
)
from apps.organizations.models import Organization
from common.exceptions import NotFoundError
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def svc() -> CredentialServiceSvc:
    return CredentialServiceSvc()


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Defs", slug="service-definitions")


_BASE = ServiceDefinition(
    name="Deploy token",
    slug="",
    credential_type=CredentialType.ENV,
    env_var_name="deploy_token",
)


def _definition(**fields: object) -> ServiceDefinition:
    return replace(_BASE, **fields)


def test_env_services_get_a_slug_and_an_upper_case_variable(
    svc: CredentialServiceSvc,
) -> None:
    """The slug derives from the name; only the env field is kept."""
    service = svc.create_service(
        _definition(
            name="  Deploy token ",
            env_var_name=" deploy_token ",
            target_path="~/ignored",
            label=" Token ",
            description=" For CI ",
        )
    )

    assert (service.name, service.slug, service.env_var_name) == (
        "Deploy token",
        "deploy-token",
        "DEPLOY_TOKEN",
    )
    assert (service.target_path, service.oauth_server_url) == ("", "")
    assert (service.label, service.description) == ("Token", "For CI")
    assert service.organization_id is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": "  "}, "Name is required"),
        ({"name": "!!!", "slug": "???"}, "Slug cannot be empty"),
        ({"credential_type": "magic"}, "Invalid credential type"),
        ({"credential_type": CredentialType.PROVIDER_SECRET}, "Invalid credential"),
        ({"credential_type": CredentialType.WEBSITE_LOGIN}, "Invalid credential"),
        ({"env_var_name": ""}, "env_var_name is required"),
        ({"env_var_name": "1TOKEN"}, "valid environment variable"),
        ({"env_var_name": "MY-TOKEN"}, "valid environment variable"),
        ({"oauth_server_url": "https://mcp.example/mcp"}, "only valid for MCP"),
        (
            {"credential_type": CredentialType.MCP_OAUTH, "oauth_server_url": "x"},
            "HTTPS URL",
        ),
        (
            {
                "credential_type": CredentialType.MCP_OAUTH,
                "oauth_server_url": "https://mcp.example/mcp?token=1",
            },
            "HTTPS URL",
        ),
    ],
)
def test_invalid_definitions_are_refused(
    svc: CredentialServiceSvc, fields: dict[str, object], message: str
) -> None:
    """Each type requires its own valid injection field."""
    before = CredentialService.objects.count()

    with pytest.raises(ValueError, match=message):
        svc.create_service(_definition(**fields))

    assert CredentialService.objects.count() == before


@pytest.mark.parametrize(
    "path", ["~/.config/tool/auth.json", "${HOME}/.netrc", "/etc/tool/key.pem"]
)
def test_file_services_accept_home_and_absolute_file_paths(
    svc: CredentialServiceSvc, path: str
) -> None:
    """File targets are kept as given; the env field is dropped."""
    service = svc.create_service(
        _definition(
            name=f"File {path}", credential_type=CredentialType.FILE, target_path=path
        )
    )

    assert (service.target_path, service.env_var_name) == (path, "")


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("", "required"),
        ("~", "point to a file"),
        ("${HOME}", "point to a file"),
        ("/", "point to a file"),
        ("~/.config/", "point to a file"),
        ("~/../etc/passwd", "segments"),
        ("/etc/./passwd", "segments"),
        ("~/a//b", "segments"),
        ("~/a\x00b", "null bytes"),
    ],
)
def test_file_services_refuse_paths_that_are_not_plain_files(
    svc: CredentialServiceSvc, path: str, message: str
) -> None:
    """Directories, traversal, empty or dot segments and NUL bytes are refused."""
    with pytest.raises(ValueError, match=message):
        svc.create_service(
            _definition(credential_type=CredentialType.FILE, target_path=path)
        )


def test_mcp_oauth_services_keep_only_their_server_url(
    svc: CredentialServiceSvc,
) -> None:
    """OAuth services store the validated MCP URL and nothing else."""
    service = svc.create_service(
        _definition(
            credential_type=CredentialType.MCP_OAUTH,
            oauth_server_url="https://mcp.example/mcp",
        )
    )

    assert (service.oauth_server_url, service.env_var_name) == (
        "https://mcp.example/mcp",
        "",
    )


def test_slugs_are_unique_globally_and_per_organization(
    svc: CredentialServiceSvc, organization: Organization
) -> None:
    """A global slug may be reused by an organization, not twice in one scope."""
    svc.create_service(_definition(slug="shared"))
    svc.create_service(_definition(slug="shared"), organization_id=organization.id)

    with pytest.raises(ValueError, match=r"already exists$"):
        svc.create_service(_definition(slug="shared"))
    with pytest.raises(ValueError, match="already exists in this organization"):
        svc.create_service(_definition(slug="shared"), organization_id=organization.id)


def test_secret_services_normalize_their_variable_and_suffix_taken_slugs(
    svc: CredentialServiceSvc,
) -> None:
    """Plugin secrets get a valid variable name and a free slug in their scope."""
    owner = create_user("plugin-owner@example.com")

    first = svc.create_secret_service(
        name="API key", env_var_name="api-key", owner=owner
    )
    second = svc.create_secret_service(
        name="API key", env_var_name="2fa code", owner=owner
    )

    assert (first.slug, first.env_var_name, first.owner_id) == (
        "api-key",
        "API_KEY",
        owner.id,
    )
    assert (second.slug, second.env_var_name) == ("api-key-2", "SECRET_2FA_CODE")
    assert first.organization_id is None


def test_organization_secret_services_are_activated(
    svc: CredentialServiceSvc, organization: Organization
) -> None:
    """An organization's plugin secret is usable right away."""
    service = svc.create_secret_service(
        name="", env_var_name="", organization_id=organization.id
    )

    assert (service.name, service.env_var_name, service.slug) == (
        "SECRET",
        "SECRET",
        "secret",
    )
    assert service.organization_id == organization.id
    assert OrgCredentialServiceActivation.objects.filter(
        organization=organization, credential_service=service
    ).exists()


def test_personal_secret_services_ignore_the_organization(
    svc: CredentialServiceSvc, organization: Organization
) -> None:
    """A service with an owner is personal and needs no activation."""
    owner = create_user("personal-secret@example.com")

    service = svc.create_secret_service(
        name="Key", env_var_name="KEY", owner=owner, organization_id=organization.id
    )

    assert (service.owner_id, service.organization_id) == (owner.id, None)
    assert not OrgCredentialServiceActivation.objects.filter(
        credential_service=service
    ).exists()


def test_services_are_read_within_their_visibility(
    svc: CredentialServiceSvc, organization: Organization
) -> None:
    """Other organizations' and other users' services are not found."""
    other = Organization.objects.create(name="Other", slug="other-definitions")
    owner = create_user("visible-owner@example.com")
    foreign = svc.create_service(_definition(slug="foreign"), organization_id=other.id)
    personal = svc.create_secret_service(name="Mine", env_var_name="M", owner=owner)

    assert svc.get_service(foreign.id) == foreign
    with pytest.raises(NotFoundError):
        svc.get_service(foreign.id, org_id=organization.id)
    assert svc.get_service(personal.id, org_id=organization.id, user=owner) == personal
    with pytest.raises(NotFoundError):
        svc.get_service(personal.id, org_id=organization.id)
    with pytest.raises(NotFoundError):
        svc.get_service(uuid.uuid4())
    visible = set(svc.list_services(org_id=organization.id, user=owner))
    assert personal in visible
    assert foreign not in visible
    assert foreign in set(svc.list_services())


def test_activation_can_be_switched_per_organization(
    organization: Organization, svc: CredentialServiceSvc
) -> None:
    """set_activation reports the new state and is idempotent."""
    activations = OrgCredentialServiceActivationSvc()
    service = svc.create_service(_definition(slug="switch"))

    assert activations.set_activation(
        org_id=organization.id, service=service, active=True
    )
    assert activations.set_activation(
        org_id=organization.id, service=service, active=True
    )
    assert service.id in activations.activated_service_ids(organization.id)
    assert not activations.set_activation(
        org_id=organization.id, service=service, active=False
    )
    assert service.id not in activations.activated_service_ids(organization.id)


def test_activating_global_services_skips_organization_services(
    organization: Organization, svc: CredentialServiceSvc
) -> None:
    """Every global service is activated; another org's services are not."""
    other = Organization.objects.create(name="Other", slug="other-activation")
    global_service = svc.create_service(_definition(slug="global-act"))
    foreign = svc.create_service(
        _definition(slug="foreign-act"), organization_id=other.id
    )
    activations = OrgCredentialServiceActivationSvc()

    activations.activate_global_services(organization.id)
    activations.activate_global_services(organization.id)

    active = activations.activated_service_ids(organization.id)
    assert global_service.id in active
    assert foreign.id not in active
