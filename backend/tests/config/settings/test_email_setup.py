"""SMTP settings: off without a host, STARTTLS by default, always with a sender."""

from __future__ import annotations

import pytest
from django.core.exceptions import ImproperlyConfigured

from config.settings.email_setup import EmailSettings, email_settings

SENDER = "OpenCuria <noreply@example.com>"


def test_no_host_means_no_email_and_needs_no_sender() -> None:
    assert email_settings({}) == EmailSettings(
        host="",
        port=587,
        user="",
        password="",
        use_tls=True,
        use_ssl=False,
        sender="",
    )


@pytest.mark.parametrize(
    ("security", "port", "use_tls", "use_ssl"),
    [
        ("", 587, True, False),
        ("starttls", 587, True, False),
        (" SSL ", 465, False, True),
        ("none", 25, False, False),
    ],
)
def test_security_picks_the_encryption_and_its_default_port(
    security: str, port: int, use_tls: bool, use_ssl: bool
) -> None:
    settings = email_settings(
        {
            "SMTP_HOST": " mail.example.com ",
            "SMTP_SECURITY": security,
            "SMTP_SENDER": SENDER,
        }
    )

    assert (settings.host, settings.port, settings.use_tls, settings.use_ssl) == (
        "mail.example.com",
        port,
        use_tls,
        use_ssl,
    )


def test_an_explicit_port_wins_and_the_password_is_kept_verbatim() -> None:
    settings = email_settings(
        {
            "SMTP_HOST": "mail.example.com",
            "SMTP_PORT": " 2525 ",
            "SMTP_USER": " apikey ",
            "SMTP_PASSWORD": " s3cret ",
            "SMTP_SENDER": SENDER,
        }
    )

    assert (settings.port, settings.user, settings.password, settings.sender) == (
        2525,
        "apikey",
        " s3cret ",
        SENDER,
    )


def test_a_user_name_that_is_an_address_is_the_sender() -> None:
    settings = email_settings(
        {"SMTP_HOST": "mail.example.com", "SMTP_USER": "bot@x.io"}
    )

    assert settings.sender == "bot@x.io"


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"SMTP_SECURITY": "tls"}, "SMTP_SECURITY must be starttls, ssl or none"),
        ({"SMTP_PORT": "smtp"}, "SMTP_PORT must be a port number"),
        (
            {"SMTP_HOST": "mail.example.com", "SMTP_USER": "apikey"},
            "SMTP_SENDER is required with SMTP_HOST",
        ),
    ],
)
def test_invalid_settings_stop_the_start(environ: dict[str, str], message: str) -> None:
    with pytest.raises(ImproperlyConfigured, match=message):
        email_settings(environ)
