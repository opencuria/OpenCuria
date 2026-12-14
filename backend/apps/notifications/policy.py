"""Lifetimes and limits of mobile push registrations and deliveries."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils import timezone
from django.utils.crypto import salted_hmac

#: Registrations the app has not refreshed for this long receive nothing.
REGISTRATION_MAX_AGE = timedelta(days=30)
#: Registering another device evicts the member's least recently seen one.
MAX_DEVICES_PER_MEMBER = 10
#: Settled outbox rows are kept this long for idempotency, then pruned.
OUTBOX_RETENTION = timedelta(days=2)
#: A notification older than this is dropped instead of arriving late; it also
#: bounds retries, the proxy's Retry-After and the provider TTL.
DELIVERY_LIFETIME = timedelta(minutes=15)
#: Attempts per delivery, including the first.
MAX_ATTEMPTS = 6
#: Another worker may retry a claimed delivery after this lease.
CLAIM_LEASE = timedelta(seconds=60)
#: iOS ends a Live Activity this long after it started; the next run starts a
#: new one through the device's push-to-start token.
ACTIVITY_MAX_AGE = timedelta(hours=8)
#: A finished run stays checked off on the Live Activity this long, unless its
#: chat is read first.
ACTIVITY_RETENTION = timedelta(minutes=30)


def registration_cutoff(now: datetime | None = None) -> datetime:
    """Oldest ``last_seen_at`` of a registration that may still receive pushes."""
    return (now if now is not None else timezone.now()) - REGISTRATION_MAX_AGE


def activity_cutoff(now: datetime | None = None) -> datetime:
    """Return the time at or before which finished runs leave the activity."""
    return (now if now is not None else timezone.now()) - ACTIVITY_RETENTION


def activity_ended(started_at: datetime, now: datetime | None = None) -> bool:
    """Whether iOS has ended a Live Activity that started at *started_at*."""
    return (now if now is not None else timezone.now()) - started_at >= ACTIVITY_MAX_AGE


def start_may_arrive(started_at: datetime, now: datetime | None = None) -> bool:
    """Whether a push-to-start sent at *started_at* can still reach the device.

    Providers drop a message after its time to live, at most DELIVERY_LIFETIME.
    """
    return (now if now is not None else timezone.now()) - started_at < DELIVERY_LIFETIME


def activity_expiry(finished_at: datetime) -> datetime:
    """When a run that finished at *finished_at* leaves the Live Activity.

    Rounded up to the second, so that one refresh covers every run that
    finished within the same second.
    """
    expiry = finished_at + ACTIVITY_RETENTION
    if expiry.microsecond:
        expiry = expiry.replace(microsecond=0) + timedelta(seconds=1)
    return expiry


def registration_auth_hash(user: AbstractBaseUser) -> str:
    """Binds a registration to the user's current password.

    Changing the password, the remedy for a lost phone, ends every session
    (``AuthBackend.generate_tokens``) and with this every push registration.
    """
    return salted_hmac(
        "opencuria.push.device", user.get_session_auth_hash(), algorithm="sha256"
    ).hexdigest()


def retry_delay(attempts: int, retry_after: int = 0) -> int:
    """Seconds before the next attempt: 5 s doubling up to 2 minutes.

    Never shorter than the proxy's Retry-After.
    """
    return max(min(120, 5 * 2 ** max(attempts - 1, 0)), retry_after)
