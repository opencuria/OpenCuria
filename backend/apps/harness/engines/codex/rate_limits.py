"""When a ChatGPT account whose usage limit is reached may be used again."""

from __future__ import annotations

from datetime import UTC, datetime

from django.utils import timezone

from apps.harness.json_types import dict_items, is_object

from .protocol import Message


def _moment(seconds: object) -> datetime | None:
    """Return a Unix time as a moment; None for what is none."""
    if not isinstance(seconds, int):
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _used_up(window: Message) -> bool:
    """Return whether nothing is left of a limit until it resets."""
    used = window.get("usedPercent")
    return isinstance(used, (int, float)) and used >= 100


def limits_in(answer: Message, limit_id: object) -> object:
    """Return the limits *limit_id* names in an ``account/rateLimits/read`` answer.

    An account has several, one per group of models. Without an id it is the common one.
    """
    by_id = answer.get("rateLimitsByLimitId")
    if isinstance(limit_id, str) and is_object(by_id):
        return by_id.get(limit_id)
    return answer.get("rateLimits")


def exhausted_until(limits: object) -> datetime | None:
    """Return when all that is used up in *limits* has reset.

    None when nothing is reported as used up or a reset is unknown or already past:
    the moment is never a guess.
    """
    if not is_object(limits):
        return None
    windows = dict_items([limits.get("primary"), limits.get("secondary")])
    used_up = [window for window in windows if _used_up(window)]
    if limits.get("spendControlReached") is True:
        used_up += dict_items([limits.get("individualLimit")])
    resets = [_moment(limit.get("resetsAt")) for limit in used_up]
    known = [reset for reset in resets if reset is not None]
    if not known or len(known) < len(resets) or max(known) <= timezone.now():
        return None
    return max(known)
