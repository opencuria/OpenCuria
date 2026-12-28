"""Invitations: one link per address, mailed when email is on, used once to join."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.core import mail as django_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.organizations.models import (
    Invitation,
    Membership,
    MembershipRole,
    Organization,
)
from apps.organizations.services.invitations import (
    INVITATION_LIFETIME,
    InvitationService,
)
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    LinkInvalidError,
    NotFoundError,
)
from common.mail import EmailNotSentError
from common.utils import hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.organizations.factories import add_member, create_organization
from tests.support.mail import enable_email

pytestmark = pytest.mark.django_db

PASSWORD = "a-strong-passphrase-42"


@pytest.fixture(autouse=True)
def _public_url(settings: Settings) -> None:
    settings.PUBLIC_URL = "https://opencuria.test"
    settings.SMTP_HOST = ""


@pytest.fixture
def org() -> Organization:
    return create_organization("Acme")


@pytest.fixture
def admin(org: Organization) -> User:
    return add_member(
        org, "admin@example.com", MembershipRole.ADMIN, first_name="Ada", last_name="L"
    )


def token_of(url: str) -> str:
    prefix = "https://opencuria.test/invite/"
    assert url.startswith(prefix), url
    return url.removeprefix(prefix)


def test_invitations_store_only_the_hash_of_a_seven_day_link(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, " Pat@Example.COM ", "admin")

    invitation = Invitation.objects.get()
    assert (invitation.email, invitation.role, invitation.invited_by) == (
        "Pat@example.com",
        "admin",
        admin,
    )
    assert invitation.token_hash == hash_token(token_of(issued.url))
    remaining = invitation.expires_at - timezone.now()
    assert INVITATION_LIFETIME - timedelta(minutes=1) < remaining
    assert remaining <= INVITATION_LIFETIME
    assert issued.email_sent is False


def test_invitations_go_out_by_mail_when_email_is_on(
    settings: Settings,
    org: Organization,
    admin: User,
    mailoutbox: list[django_mail.EmailMessage],
) -> None:
    enable_email(settings)

    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")

    assert issued.email_sent is True
    assert len(mailoutbox) == 1
    sent = mailoutbox[0]
    assert sent.to == ["pat@example.com"]
    assert sent.subject == "Ada L invited you to Acme on OpenCuria"
    assert issued.url in str(sent.body)
    assert "as a member" in str(sent.body)


def test_failed_mail_still_returns_the_link(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    org: Organization,
    admin: User,
) -> None:
    enable_email(settings)

    def refuse(_email: object) -> None:
        raise EmailNotSentError

    monkeypatch.setattr("apps.organizations.services.invitations.send_email", refuse)

    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")

    assert (issued.email_sent, Invitation.objects.count()) == (False, 1)


def test_inviting_an_invited_address_renews_its_invitation(
    org: Organization, admin: User
) -> None:
    first = InvitationService().invite(admin, org.id, "pat@example.com", "member")

    second = InvitationService().invite(admin, org.id, "PAT@example.com", "admin")

    invitation = Invitation.objects.get()
    assert (invitation.id, invitation.role) == (first.invitation.id, "admin")
    with pytest.raises(LinkInvalidError):
        InvitationService().preview(token_of(first.url))
    assert InvitationService().preview(token_of(second.url)).role == "admin"


def test_one_invitation_per_address_and_organization_in_any_case(
    org: Organization, admin: User
) -> None:
    InvitationService().invite(admin, org.id, "pat@example.com", "member")

    with pytest.raises(IntegrityError), transaction.atomic():
        Invitation.objects.create(
            organization=org,
            email="PAT@EXAMPLE.COM",
            token_hash="other",
            expires_at=timezone.now(),
        )


@pytest.mark.parametrize(
    ("email", "role", "error", "message"),
    [
        ("not-an-address", "member", InvalidRequestError, "valid email"),
        ("pat@example.com", "owner", InvalidRequestError, "admin or member"),
        ("ADMIN@example.com", "member", ConflictError, "member already"),
    ],
)
def test_invalid_addresses_roles_and_members_are_refused(
    org: Organization,
    admin: User,
    email: str,
    role: str,
    error: type[Exception],
    message: str,
) -> None:
    with pytest.raises(error, match=message):
        InvitationService().invite(admin, org.id, email, role)

    assert not Invitation.objects.exists()


def test_only_admins_manage_invitations(org: Organization, admin: User) -> None:
    member = add_member(org, "member@example.com")
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    invitation_id = issued.invitation.id
    service = InvitationService()

    with pytest.raises(AuthenticationError):
        service.invite(member, org.id, "x@example.com", "member")
    with pytest.raises(AuthenticationError):
        service.list_invitations(member, org.id)
    with pytest.raises(AuthenticationError):
        service.resend(member, org.id, invitation_id)
    with pytest.raises(AuthenticationError):
        service.revoke(member, org.id, invitation_id)
    other_org = create_organization("Other")
    other_admin = add_member(other_org, "other@example.com", MembershipRole.ADMIN)
    with pytest.raises(NotFoundError):
        service.revoke(other_admin, other_org.id, invitation_id)
    assert Invitation.objects.count() == 1


def test_resending_replaces_the_link_and_extends_an_expired_invitation(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "admin")
    Invitation.objects.update(expires_at=timezone.now() - timedelta(days=1))
    second_admin = add_member(org, "second@example.com", MembershipRole.ADMIN)

    renewed = InvitationService().resend(second_admin, org.id, issued.invitation.id)

    invitation = Invitation.objects.get()
    assert invitation.expires_at > timezone.now() + timedelta(days=6)
    assert (invitation.role, invitation.invited_by) == ("admin", second_admin)
    with pytest.raises(LinkInvalidError):
        InvitationService().preview(token_of(issued.url))
    assert InvitationService().preview(token_of(renewed.url)).email == (
        "pat@example.com"
    )
    assert [i.id for i in InvitationService().list_invitations(admin, org.id)] == [
        invitation.id
    ]


def test_revoked_links_stop_working(org: Organization, admin: User) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")

    InvitationService().revoke(admin, org.id, issued.invitation.id)

    assert not Invitation.objects.exists()
    with pytest.raises(LinkInvalidError):
        InvitationService().preview(token_of(issued.url))
    with pytest.raises(NotFoundError):
        InvitationService().resend(admin, org.id, uuid.uuid4())


def test_previews_show_the_offer_and_whether_to_sign_in(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    preview = InvitationService().preview(token_of(issued.url))

    assert (
        preview.organization_name,
        preview.email,
        preview.role,
        preview.invited_by,
        preview.account_exists,
    ) == ("Acme", "pat@example.com", "member", "Ada L", False)

    create_user(email="PAT@example.com", password="whatever-pass-1")
    assert InvitationService().preview(token_of(issued.url)).account_exists is True
    admin.delete()
    assert InvitationService().preview(token_of(issued.url)).invited_by == ""


def test_expired_and_unknown_links_are_invalid(org: Organization, admin: User) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    Invitation.objects.update(expires_at=timezone.now())

    for token in (token_of(issued.url), "unknown"):
        with pytest.raises(LinkInvalidError):
            InvitationService().preview(token)


@pytest.mark.parametrize("lost", ["membership", "role", "account"])
def test_links_of_people_who_are_no_admins_anymore_are_invalid(
    org: Organization, admin: User, lost: str
) -> None:
    """However the role went, also outside the member settings."""
    token = token_of(
        InvitationService().invite(admin, org.id, "pat@example.com", "admin").url
    )
    pat = create_user(email="pat@example.com")
    if lost == "membership":
        Membership.objects.filter(user=admin).delete()
    elif lost == "role":
        Membership.objects.filter(user=admin).update(role=MembershipRole.MEMBER)
    else:
        User.objects.filter(id=admin.id).update(is_active=False)

    with pytest.raises(LinkInvalidError):
        InvitationService().accept(pat, token)
    with pytest.raises(LinkInvalidError):
        InvitationService().register(
            token, first_name="", last_name="", password=PASSWORD
        )

    assert not Membership.objects.filter(user=pat).exists()


def test_the_invited_account_accepts_once_with_the_offered_role(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "admin")
    pat = create_user(email="Pat@Example.com", password="whatever-pass-1")

    joined = InvitationService().accept(pat, token_of(issued.url))

    assert joined == org
    assert Membership.objects.get(user=pat, organization=org).role == "admin"
    with pytest.raises(LinkInvalidError):
        InvitationService().accept(pat, token_of(issued.url))


def test_members_accepting_again_keep_their_role(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "admin")
    pat = add_member(org, "pat@example.com")

    InvitationService().accept(pat, token_of(issued.url))

    assert Membership.objects.get(user=pat, organization=org).role == "member"
    assert not Invitation.objects.exists()


def test_other_accounts_cannot_accept(org: Organization, admin: User) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    eve = create_user(email="eve@example.com", password="whatever-pass-1")

    with pytest.raises(AuthenticationError, match=r"for pat@example\.com"):
        InvitationService().accept(eve, token_of(issued.url))

    assert not Membership.objects.filter(user=eve).exists()
    assert Invitation.objects.count() == 1


def test_registering_creates_the_invited_account_as_a_member(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")

    pat = InvitationService().register(
        token_of(issued.url), first_name="Pat", last_name="Doe", password=PASSWORD
    )

    assert (pat.email, pat.get_full_name()) == ("pat@example.com", "Pat Doe")
    assert pat.check_password(PASSWORD)
    assert Membership.objects.get(user=pat, organization=org).role == "member"
    assert not Invitation.objects.exists()


def test_registering_needs_a_new_address_and_a_good_password(
    org: Organization, admin: User
) -> None:
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    token = token_of(issued.url)

    with pytest.raises(InvalidRequestError, match="too short"):
        InvitationService().register(token, first_name="", last_name="", password="x")
    create_user(email="pat@example.com", password="whatever-pass-1")
    with pytest.raises(ConflictError) as raised:
        InvitationService().register(
            token, first_name="", last_name="", password=PASSWORD
        )

    assert raised.value.code == "account_exists"
    assert Invitation.objects.count() == 1
    assert Membership.objects.filter(organization=org).count() == 1
