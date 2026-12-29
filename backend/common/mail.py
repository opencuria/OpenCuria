"""Outgoing email: optional, configured with the ``SMTP_*`` settings.

Without ``SMTP_HOST`` the instance sends no email. Features ask
:func:`email_enabled` and offer what works without it, such as a link to copy.
Every mail is an :class:`ActionEmail`: a few paragraphs that lead to one link,
rendered as plain text and as HTML with a button.
"""

from __future__ import annotations

import contextlib
import smtplib
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

import structlog
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.html import escape

from common.exceptions import ServiceError

logger = structlog.get_logger(__name__)

#: Product name in subjects and the mail layout.
PRODUCT_NAME = "OpenCuria"


class EmailNotSentError(ServiceError):
    """Raised when no email could be sent: none configured, or SMTP failed."""

    def __init__(self, message: str = "The email could not be sent.") -> None:
        super().__init__(message=message, code="email_not_sent")


@dataclass(frozen=True)
class ActionEmail:
    """A transactional email that leads its recipient to one link.

    ``kind`` names the mail in logs (``password_reset``, ``invitation``) so
    they never carry recipients or links.
    """

    kind: str
    to: str
    subject: str
    paragraphs: tuple[str, ...]
    action_label: str
    action_url: str
    footer: tuple[str, ...] = ()


def email_enabled() -> bool:
    """Whether this instance sends email (``SMTP_HOST`` is set)."""
    return bool(settings.SMTP_HOST)


def render_text(email: ActionEmail) -> str:
    """Return the plain-text body: paragraphs, the link, then the footer."""
    blocks = [
        *email.paragraphs,
        f"{email.action_label}:\n{email.action_url}",
        *email.footer,
    ]
    return "\n\n".join(blocks) + "\n"


def render_html(email: ActionEmail) -> str:
    """Return the HTML body; every text is escaped, styles are inline."""
    paragraph = '<p style="margin:0 0 16px;font-size:15px;line-height:1.5">{}</p>'
    small = (
        '<p style="margin:16px 0 0;font-size:13px;line-height:1.5;color:#6b7280">{}</p>'
    )
    url = escape(email.action_url)
    label = escape(email.action_label)
    button = (
        f'<p style="margin:24px 0"><a href="{url}" style="display:inline-block;'
        "padding:10px 20px;border-radius:6px;background:#111827;color:#ffffff;"
        f'font-weight:600;text-decoration:none">{label}</a></p>'
        '<p style="margin:0 0 16px;font-size:13px;color:#6b7280">'
        f'Or open this link: <a href="{url}" style="color:#2563eb;'
        f'word-break:break-all">{url}</a></p>'
    )
    body = "".join(
        [
            *(paragraph.format(escape(text)) for text in email.paragraphs),
            button,
            *(small.format(escape(text)) for text in email.footer),
        ]
    )
    return (
        '<!doctype html><html><body style="margin:0;padding:24px;'
        "background:#f3f4f6;font-family:-apple-system,Segoe UI,Roboto,sans-serif;"
        'color:#111827"><div style="max-width:520px;margin:0 auto;padding:32px;'
        'background:#ffffff;border-radius:8px">'
        f'<p style="margin:0 0 24px;font-size:18px;font-weight:700">'
        f"{PRODUCT_NAME}</p>{body}</div></body></html>"
    )


def send_email(email: ActionEmail) -> None:
    """Send *email* now.

    Raises:
        EmailNotSentError: Email is off, or the SMTP server refused or failed.
    """
    if not email_enabled():
        raise EmailNotSentError("This instance does not send email.")
    message = EmailMultiAlternatives(
        subject=email.subject,
        body=render_text(email),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[email.to],
    )
    message.attach_alternative(render_html(email), "text/html")
    try:
        message.send()
    except (smtplib.SMTPException, OSError) as exc:
        logger.warning("email_failed", kind=email.kind, error_type=type(exc).__name__)
        raise EmailNotSentError from exc
    logger.info("email_sent", kind=email.kind)


#: Sends the mails whose callers must not wait for the SMTP server.
_background = ThreadPoolExecutor(max_workers=1, thread_name_prefix="email")


def send_email_later(email: ActionEmail) -> Future[None]:
    """Send *email* in the background; a failure is logged, never raised.

    Callers answer before the SMTP server does, so response times reveal
    nothing about whether a mail went out.
    """
    return _background.submit(_send_quietly, email)


def _send_quietly(email: ActionEmail) -> None:
    with contextlib.suppress(EmailNotSentError):  # send_email logged it.
        send_email(email)
