"""Outgoing email settings, read from the ``SMTP_*`` environment.

``SMTP_HOST`` turns email on (``common/mail.py``); without it no email leaves
the instance. ``SMTP_SECURITY`` picks STARTTLS (default, port 587), implicit
TLS (``ssl``, port 465) or none (port 25); ``SMTP_PORT`` overrides the port.
``SMTP_SENDER`` is the From address; a user name that is an address serves
when it is empty. Compose passes every variable, empty when unset.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from django.core.exceptions import ImproperlyConfigured

_DEFAULT_PORTS = {"starttls": 587, "ssl": 465, "none": 25}


@dataclass(frozen=True)
class EmailSettings:
    """The SMTP connection Django's email backend uses."""

    host: str
    port: int
    user: str
    password: str
    use_tls: bool
    use_ssl: bool
    sender: str


def email_settings(environ: Mapping[str, str]) -> EmailSettings:
    """Return the email settings of *environ*.

    Raises:
        ImproperlyConfigured: ``SMTP_SECURITY`` or ``SMTP_PORT`` is invalid,
            or email is on without a sender.
    """
    host = environ.get("SMTP_HOST", "").strip()
    security = environ.get("SMTP_SECURITY", "").strip().lower() or "starttls"
    if security not in _DEFAULT_PORTS:
        raise ImproperlyConfigured("SMTP_SECURITY must be starttls, ssl or none.")
    port = environ.get("SMTP_PORT", "").strip()
    if port and not port.isdigit():
        raise ImproperlyConfigured("SMTP_PORT must be a port number.")
    user = environ.get("SMTP_USER", "").strip()
    sender = environ.get("SMTP_SENDER", "").strip() or (user if "@" in user else "")
    if host and not sender:
        raise ImproperlyConfigured(
            "SMTP_SENDER is required with SMTP_HOST, e.g. "
            "'OpenCuria <noreply@example.com>'."
        )
    return EmailSettings(
        host=host,
        port=int(port) if port else _DEFAULT_PORTS[security],
        user=user,
        password=environ.get("SMTP_PASSWORD", ""),
        use_tls=security == "starttls",
        use_ssl=security == "ssl",
        sender=sender,
    )
