"""Outgoing email is optional, escapes what it shows and reports failures."""

from __future__ import annotations

import smtplib

import pytest
from django.core import mail as django_mail
from pytest_django.fixtures import Settings

from common.mail import (
    ActionEmail,
    EmailNotSentError,
    email_enabled,
    render_html,
    render_text,
    send_email,
    send_email_later,
)
from tests.support.mail import TEST_SENDER, enable_email

EMAIL = ActionEmail(
    kind="test",
    to="pat@example.com",
    subject="Join <Acme>",
    paragraphs=("Hello <b>Pat</b> & team.", "Second paragraph."),
    action_label="Join <now>",
    action_url="https://opencuria.test/invite/abc?x=1&y=2",
    footer=("Ignore it if you did not expect it.",),
)


def test_email_is_off_without_an_smtp_host(settings: Settings) -> None:
    settings.SMTP_HOST = ""
    assert email_enabled() is False

    with pytest.raises(EmailNotSentError, match="does not send email"):
        send_email(EMAIL)

    enable_email(settings)
    assert email_enabled() is True


def test_plain_text_lists_paragraphs_link_and_footer() -> None:
    assert render_text(EMAIL) == (
        "Hello <b>Pat</b> & team.\n\nSecond paragraph.\n\n"
        "Join <now>:\nhttps://opencuria.test/invite/abc?x=1&y=2\n\n"
        "Ignore it if you did not expect it.\n"
    )


def test_html_escapes_every_text_and_links_the_button() -> None:
    html = render_html(EMAIL)

    assert "<b>Pat</b>" not in html
    assert "Hello &lt;b&gt;Pat&lt;/b&gt; &amp; team." in html
    assert "Join &lt;now&gt;</a>" in html
    assert html.count('href="https://opencuria.test/invite/abc?x=1&amp;y=2"') == 2
    assert "Ignore it if you did not expect it." in html


def test_send_email_delivers_text_and_html_from_the_sender(
    settings: Settings, mailoutbox: list[django_mail.EmailMessage]
) -> None:
    enable_email(settings)

    send_email(EMAIL)

    assert len(mailoutbox) == 1
    sent = mailoutbox[0]
    assert isinstance(sent, django_mail.EmailMultiAlternatives)
    assert (sent.to, sent.from_email, sent.subject) == (
        ["pat@example.com"],
        TEST_SENDER,
        "Join <Acme>",
    )
    assert sent.body == render_text(EMAIL)
    assert list(sent.alternatives[0]) == [render_html(EMAIL), "text/html"]


@pytest.mark.parametrize(
    "error", [smtplib.SMTPAuthenticationError(535, b"no"), ConnectionRefusedError()]
)
def test_smtp_failures_raise_without_their_text(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    enable_email(settings)

    def refuse(self: object, fail_silently: bool = False) -> int:
        raise error

    monkeypatch.setattr(django_mail.EmailMultiAlternatives, "send", refuse)

    with pytest.raises(EmailNotSentError) as raised:
        send_email(EMAIL)

    assert raised.value.code == "email_not_sent"
    assert raised.value.message == "The email could not be sent."


def test_background_sending_swallows_failures(
    settings: Settings, mailoutbox: list[django_mail.EmailMessage]
) -> None:
    settings.SMTP_HOST = ""

    assert send_email_later(EMAIL).result(timeout=10) is None
    assert mailoutbox == []

    enable_email(settings)
    send_email_later(EMAIL).result(timeout=10)
    assert [m.to for m in mailoutbox] == [["pat@example.com"]]
