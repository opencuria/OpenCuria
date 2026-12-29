"""The website logins a workspace offers the harness's ``browser_login``."""

from __future__ import annotations

import uuid

import pytest

from apps.credentials.domain import WebsiteLoginInput
from apps.credentials.models import CredentialService
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.credentials import CredentialSvc
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.runners.services.workspace_logins import WorkspaceLoginService
from apps.runners.services.workspace_plugin_runtime import (
    WorkspacePluginRuntimeService,
)
from common.exceptions import NotFoundError
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

pytestmark = pytest.mark.django_db


def test_lists_the_logins_attached_to_a_workspace() -> None:
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    owner = create_member(organization, create_user("owner"))
    workspace = create_workspace(
        runner=create_runner(organization), created_by=owner, name="dev"
    )
    service = CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID)
    login = CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="GitHub",
        value=WebsiteLoginInput(password="pw", allowed_origins=("https://github.com",)),
        user=owner,
        org_id=organization.id,
    )
    service = WorkspaceLoginService()
    runtime = WorkspacePluginRuntimeService()
    assert not runtime.browser_logins(workspace.id)

    workspace.credentials.add(login)

    found = service.logins(workspace.id)
    assert (found.workspace_name, found.logins) == ("dev", [login])
    assert runtime.browser_logins(workspace.id)
    with pytest.raises(NotFoundError):
        service.logins(uuid.uuid4())
    assert not service.has_logins(uuid.uuid4())
