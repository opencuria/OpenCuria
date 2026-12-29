"""Where website and test logins may go, and which ones fit a tab."""

from __future__ import annotations

import pytest

from apps.credentials.domain import WebsiteLoginInput
from apps.credentials.models import CredentialService
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.harness.browser.choices import (
    TabLogins,
    local_login_scope,
    local_login_values,
    website_scope,
    website_values,
)
from apps.harness.browser.local_logins import TestLogin
from tests.apps.runners.factories import create_member, create_org, create_user

pytestmark = pytest.mark.django_db
ADMIN = TestLogin("Admin", "http://localhost:5173", "admin@example.com", "admin")


@pytest.fixture
def github(db):
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    owner = create_member(organization, create_user("owner"))
    return CredentialSvc().create_personal_credential(
        service_id=CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID).id,
        name="GitHub",
        value=WebsiteLoginInput(
            username="octo",
            password="gh-secret",
            totp_seed="GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ",
            allowed_origins=("https://github.com", "https://gist.github.com"),
        ),
        user=owner,
        org_id=organization.id,
    )


def test_a_website_login_goes_to_its_https_origins_only(github) -> None:
    scope = website_scope(github)

    assert scope.pages == {"https://github.com", "https://gist.github.com"}
    assert scope.action_allowed("https://github.com")
    assert not scope.action_allowed("http://localhost:5173")
    values = website_values(github)
    assert (values["username"], values["password"]) == ("octo", "gh-secret")
    assert values["totp"].isdigit()


def test_a_test_login_goes_to_its_local_origin_and_posts_locally() -> None:
    scope = local_login_scope(ADMIN, "http://127.0.0.1:5173")

    assert scope.pages == {"http://127.0.0.1:5173"}
    assert scope.action_allowed("http://localhost:8000")
    assert not scope.action_allowed("https://evil.test")
    assert local_login_scope(ADMIN, "http://localhost:3000").pages == frozenset()
    assert local_login_values(ADMIN)() == {
        "username": "admin@example.com",
        "password": "admin",
    }


def test_keeps_the_logins_that_fit_a_tab(github) -> None:
    viewer = TestLogin("Viewer", "http://localhost:3000", "v", "v")

    local = TabLogins.of("http://localhost:5173", [github], [ADMIN, viewer])
    site = TabLogins.of("https://github.com", [github], [ADMIN])

    assert (local.website, local.test, local.names) == ([], [ADMIN], ["Admin"])
    assert (site.website, site.test, site.names) == ([github], [], ["GitHub"])
