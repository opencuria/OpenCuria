"""Website logins: origins, TOTP, encrypted material, usage log and redaction."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.credentials.domain import CredentialUse, WebsiteLoginInput
from apps.credentials.models import Credential, CredentialService, CredentialUsage
from apps.credentials.services.catalog import WEBSITE_LOGIN_SERVICE_ID
from apps.credentials.services.credentials import CredentialChange, CredentialSvc
from apps.credentials.services.service_definitions import (
    OrgCredentialServiceActivationSvc,
)
from apps.credentials.services.website_logins import (
    WebsiteLoginSvc,
    normalize_origin,
    normalize_origins,
    normalize_totp_seed,
    totp_code,
)
from common.exceptions import ConflictError
from common.utils import decrypt_value
from tests.apps.runners.factories import (
    create_member,
    create_org,
    create_runner,
    create_user,
    create_workspace,
)

#: RFC 6238 test secret "12345678901234567890" in base32.
RFC_SEED = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("raw", "origin"),
    [
        ("https://GitHub.com", "https://github.com"),
        (" https://github.com/ ", "https://github.com"),
        ("https://github.com:443", "https://github.com"),
        ("https://intra.test:8443", "https://intra.test:8443"),
        ("https://bücher.example", "https://xn--bcher-kva.example"),
        ("https://[::1]:9000", "https://[::1]:9000"),
    ],
)
def test_origins_normalize_to_what_the_browser_reports(raw: str, origin: str) -> None:
    assert normalize_origin(raw) == origin


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("http://github.com", "must start with https"),
        ("github.com", "must start with https"),
        ("https://github.com/login", "Enter only the origin"),
        ("https://github.com/?a=1", "Enter only the origin"),
        ("https://user:pw@github.com", "must not contain credentials"),
        ("https://", "has no host"),
        ("https://github.com:99999", "invalid port"),
    ],
)
def test_origins_reject_anything_but_a_bare_https_origin(
    raw: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_origin(raw)


def test_origin_lists_need_one_to_twenty_distinct_origins() -> None:
    assert normalize_origins(["https://a.test", "https://A.test/"]) == [
        "https://a.test"
    ]
    with pytest.raises(ValueError, match="at least one"):
        normalize_origins([])
    with pytest.raises(ValueError, match="at most 20"):
        normalize_origins([f"https://{index}.test" for index in range(21)])


def test_totp_codes_follow_rfc_6238() -> None:
    # RFC 6238, appendix B (SHA1), truncated to 6 digits.
    assert totp_code(RFC_SEED, 59) == "287082"
    assert totp_code(RFC_SEED, 1111111109) == "081804"
    assert totp_code(RFC_SEED, 1234567890) == "005924"


def test_totp_seeds_accept_spaced_base32_and_otpauth_links() -> None:
    spaced = " ".join(RFC_SEED[i : i + 4] for i in range(0, len(RFC_SEED), 4))
    assert normalize_totp_seed(spaced.lower()) == RFC_SEED
    link = f"otpauth://totp/Example:me?secret={RFC_SEED}&issuer=Example"
    assert normalize_totp_seed(link) == RFC_SEED
    for invalid, message in (
        ("not base32 !", "not valid base32"),
        ("ABCDEFGH", "too short"),
        ("otpauth://hotp/x?secret=" + RFC_SEED, "Only otpauth://totp"),
        (f"otpauth://totp/x?secret={RFC_SEED}&digits=8", "6 digits"),
        (f"otpauth://totp/x?secret={RFC_SEED}&algorithm=SHA256", "SHA1"),
    ):
        with pytest.raises(ValueError, match=message):
            normalize_totp_seed(invalid)


@pytest.fixture
def world(db):
    """A member's Linux workspace and the built-in website login service."""
    organization = create_org()
    OrgCredentialServiceActivationSvc().activate_global_services(organization.id)
    owner = create_member(organization, create_user("owner"))
    runner = create_runner(organization)
    workspace = create_workspace(runner=runner, created_by=owner, name="dev")
    service = CredentialService.objects.get(id=WEBSITE_LOGIN_SERVICE_ID)
    return owner, organization, workspace, service


def _login(owner, organization, service, *, origins=("https://github.com",), **kw):
    login = WebsiteLoginInput(
        username=kw.pop("username", "me@example.com"),
        password=kw.pop("password", "hunter2-secret"),
        totp_seed=kw.pop("totp_seed", None),
        allowed_origins=tuple(origins),
    )
    return CredentialSvc().create_personal_credential(
        service_id=service.id,
        name=kw.pop("name", "GitHub"),
        value=login,
        user=owner,
        org_id=organization.id,
    )


def test_a_website_login_keeps_secrets_encrypted_and_shows_name_and_origins(
    world,
) -> None:
    owner, organization, _workspace, service = world
    credential = _login(owner, organization, service, totp_seed=RFC_SEED)

    assert credential.username == "me@example.com"
    assert credential.allowed_origins == ["https://github.com"]
    assert "hunter2" not in credential.encrypted_value
    assert json.loads(decrypt_value(credential.encrypted_value)) == {
        "password": "hunter2-secret",
        "totp_seed": RFC_SEED,
    }
    unlocked = WebsiteLoginSvc.unlock(credential, at=59)
    assert (unlocked.username, unlocked.password, unlocked.totp_code) == (
        "me@example.com",
        "hunter2-secret",
        "287082",
    )
    assert unlocked.secrets == ["hunter2-secret", "287082"]


def test_new_website_logins_need_their_own_input(world) -> None:
    owner, organization, _workspace, service = world
    svc = CredentialSvc()
    with pytest.raises(ValueError, match="needs website_login"):
        svc.create_personal_credential(
            service_id=service.id, name="x", value="plain", user=owner
        )
    with pytest.raises(ValueError, match="needs a password"):
        _login(owner, organization, service, password="")
    with pytest.raises(ValueError, match="must start with https"):
        _login(owner, organization, service, origins=("http://github.com",))
    env = CredentialService.objects.create(
        name="Env", slug="env-x", credential_type="env", env_var_name="X"
    )
    with pytest.raises(ValueError, match="Only website logins"):
        svc.create_personal_credential(
            service_id=env.id,
            name="x",
            value=WebsiteLoginInput(password="p", allowed_origins=("https://a.b",)),
            user=owner,
        )


def test_editing_keeps_what_is_left_out_and_removes_the_seed_on_request(world):
    owner, organization, _workspace, service = world
    credential = _login(owner, organization, service, totp_seed=RFC_SEED)
    svc = CredentialSvc()

    def change(
        login: WebsiteLoginInput | None,
        *,
        name: str | None = None,
        value: str | None = None,
    ) -> Credential:
        return svc.update_credential(
            credential.id,
            CredentialChange(name=name, value=value, website_login=login),
            org_id=organization.id,
            user=owner,
            is_admin=False,
        )

    renamed = change(None, name="GitHub bot")
    assert renamed.name == "GitHub bot"
    edited = change(
        WebsiteLoginInput(username="bot", allowed_origins=("https://gist.github.com",))
    )
    assert (edited.username, edited.allowed_origins) == (
        "bot",
        ["https://gist.github.com"],
    )
    assert json.loads(decrypt_value(edited.encrypted_value))["totp_seed"] == RFC_SEED
    cleared = change(WebsiteLoginInput(password="new-pw", totp_seed=""))
    assert json.loads(decrypt_value(cleared.encrypted_value)) == {
        "password": "new-pw",
        "totp_seed": "",
    }
    with pytest.raises(ValueError, match="change through website_login"):
        change(None, value="plain")


def test_website_logins_are_never_written_into_a_workspace_and_may_be_several(
    world,
) -> None:
    owner, organization, workspace, service = world
    first = _login(owner, organization, service)
    second = _login(owner, organization, service, name="GitHub bot")
    workspace.credentials.set([first, second])

    resolved = CredentialSvc().resolve_workspace_credentials(workspace)

    assert (resolved.env_vars, resolved.files, resolved.ssh_keys) == ({}, [], [])
    assert resolved.material_ids == set()
    assert not resolved.has_material
    assert CredentialSvc().workspace_material_credential_ids(workspace.id) == set()
    assert CredentialSvc().workspace_website_logins(workspace) == [first, second]


def test_workspace_logins_fail_closed_on_foreign_attachments(world) -> None:
    _owner, organization, workspace, service = world
    stranger = create_user("stranger")
    foreign = _login(stranger, organization, service)
    workspace.credentials.set([foreign])

    with pytest.raises(Exception, match="Credential"):
        CredentialSvc().workspace_website_logins(workspace)
    with pytest.raises(ConflictError):
        CredentialSvc().workspace_website_logins(object())


def test_the_usage_log_holds_no_values_and_shows_members_their_own(world) -> None:
    owner, organization, workspace, service = world
    credential = CredentialSvc().create_org_credential(
        organization_id=organization.id,
        service_id=service.id,
        name="Shared",
        value=WebsiteLoginInput(
            username="team", password="team-pw", allowed_origins=("https://a.test",)
        ),
        user=owner,
    )
    member = create_member(organization, create_user("member"))
    svc = WebsiteLoginSvc()
    for user, result in ((owner, "submitted"), (member, "origin_not_allowed")):
        svc.record(
            CredentialUse(
                credential_id=credential.id,
                user_id=user.id,
                workspace_id=workspace.id,
                workspace_name=workspace.name,
                chat_id=uuid.uuid4(),
                origin="https://a.test",
                result=result,
            )
        )

    assert [
        use.result for use in svc.usage(credential, user=owner, can_see_all=True)
    ] == [
        "origin_not_allowed",
        "submitted",
    ]
    assert [
        use.user_id for use in svc.usage(credential, user=member, can_see_all=False)
    ] == [member.id]
    stored = CredentialUsage.objects.values()
    assert all("team-pw" not in str(row) for row in stored)


def test_workspace_secrets_cover_every_fill_and_its_totp_window(world) -> None:
    owner, organization, workspace, service = world
    credential = _login(owner, organization, service, totp_seed=RFC_SEED)
    unused = _login(
        owner, organization, service, name="Unused", password="never-filled"
    )
    svc = WebsiteLoginSvc()
    assert svc.workspace_secrets(workspace.id) == []
    assert svc.fill_marker(workspace.id) == (0, 0.0)
    use = svc.record(
        CredentialUse(
            credential_id=credential.id,
            user_id=owner.id,
            workspace_id=workspace.id,
            workspace_name="dev",
            chat_id=None,
            origin="https://github.com",
            result="submitted",
        )
    )
    svc.record(
        CredentialUse(
            credential_id=unused.id,
            user_id=owner.id,
            workspace_id=workspace.id,
            workspace_name="dev",
            chat_id=None,
            origin="http://evil.test",
            result="origin_not_allowed",
        )
    )
    moment = timezone.now() - timedelta(minutes=5)
    CredentialUsage.objects.filter(id=use.id).update(created_at=moment)

    secrets = svc.workspace_secrets(workspace.id)

    at = moment.timestamp()
    assert set(secrets) == {
        "hunter2-secret",
        totp_code(RFC_SEED, at - 30),
        totp_code(RFC_SEED, at),
        totp_code(RFC_SEED, at + 30),
    }
    assert "never-filled" not in secrets
    assert svc.fill_marker(workspace.id) == (1, moment.timestamp())
