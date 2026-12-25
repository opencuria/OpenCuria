"""Lifetimes and limits of mobile push registrations and deliveries."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.contrib.auth.base_user import AbstractBaseUser
from django.utils import timezone
from django.utils.crypto import salted_hmac

#: Registrations the app has not refreshed for this long receive nothing.
REGISTRATION_MAX_AGE = timedelta(days=30)
#: A signed-out phone is left alone this long: the one the user changed the
#: password on registers again with its new session. Then its pushes end.
SIGN_OUT_GRACE = timedelta(seconds=5)
#: Registering another device evicts the member's least recently seen one.
MAX_DEVICES_PER_MEMBER = 10
#: Settled outbox rows are kept this long for idempotency, then pruned.
OUTBOX_RETENTION = timedelta(days=2)
#: An alert is worth delivering this long, also to a phone that was offline or
#: through a proxy that was down; the phone's chat shows one alert at most.
ALERT_LIFETIME = timedelta(hours=4)
#: An alert waits this long, so that whoever watches the run in another client
#: can read the answer or decide the request first.
ALERT_GRACE = timedelta(seconds=8)
#: Another worker may retry a claimed delivery after this lease.
CLAIM_LEASE = timedelta(seconds=60)

#: iOS ends a Live Activity eight hours after it started but leaves it on the
#: Lock Screen; the server ends it just before, so that a new one replaces it.
ACTIVITY_MAX_AGE = timedelta(hours=7, minutes=50)
#: A finished run stays checked off on the Live Activity this long, unless its
#: chat is read first.
ACTIVITY_RETENTION = timedelta(minutes=30)
#: The last run stays this much longer after it was read: a follow-up prompt
#: updates the activity instead of ending it and starting another.
ACTIVITY_READ_LINGER = timedelta(minutes=3)
#: The provider holds the newest state this long for a phone that is offline.
ACTIVITY_LIFETIME = timedelta(hours=12)
#: While a run is going the activity is confirmed this often ...
ACTIVITY_HEARTBEAT = timedelta(minutes=20)
#: ... and Android takes it off when this long nothing arrived.
ACTIVITY_STALE = timedelta(minutes=60)
#: Titles and steps wait for each other; phases never wait. On Android every
#: update costs a high-priority message.
ACTIVITY_SPACING = {"ios": timedelta(seconds=10), "android": timedelta(seconds=60)}
#: The app shows a run the moment its message is sent, perhaps before the
#: server knows the run: an activity this new is not ended for being empty.
ACTIVITY_SETTLE = timedelta(seconds=15)
#: The app shows its own runs silently within this time. Only then does the
#: server start a Live Activity, which always makes an iPhone vibrate.
ACTIVITY_START_GRACE = timedelta(seconds=30)
#: How far ahead of the server's a phone's clock may be. iOS dates an activity
#: the app starts by it and ignores pushes with an older timestamp, so the
#: server waits that long. A clock that is off by more does not silence it.
ACTIVITY_CLOCK_SKEW = timedelta(hours=1)
#: How long a push-to-start may take to reach the phone.
ACTIVITY_START_LIFETIME = timedelta(minutes=5)
#: A push-to-start the app never answered may still have put an activity on
#: screen, so the next one waits this long.
ACTIVITY_START_PATIENCE = timedelta(hours=1)


def registration_cutoff(now: datetime | None = None) -> datetime:
    """Oldest ``last_seen_at`` of a registration that may still receive pushes."""
    return (now if now is not None else timezone.now()) - REGISTRATION_MAX_AGE


def activity_cutoff(now: datetime | None = None) -> datetime:
    """Return the time at or before which finished runs leave the activity."""
    return (now if now is not None else timezone.now()) - ACTIVITY_RETENTION


def activity_expiry(finished_at: datetime, read_at: datetime | None = None) -> datetime:
    """When a run that finished at *finished_at* leaves the Live Activity.

    One read since leaves earlier.
    """
    expiry = finished_at + ACTIVITY_RETENTION
    return min(expiry, read_at + ACTIVITY_READ_LINGER) if read_at else expiry


def registration_auth_hash(user: AbstractBaseUser) -> str:
    """Binds a registration to the user's current password.

    Changing the password, the remedy for a lost phone, ends every login
    session (``LoginSession.is_live``) and with this every push registration.
    """
    return salted_hmac(
        "opencuria.push.device", user.get_session_auth_hash(), algorithm="sha256"
    ).hexdigest()


def retry_delay(attempts: int, retry_after: int = 0) -> int:
    """Seconds before the next attempt: 5 s doubling up to 2 minutes.

    Never shorter than the proxy's Retry-After.
    """
    return max(min(120, 5 * 2 ** max(attempts - 1, 0)), retry_after)
