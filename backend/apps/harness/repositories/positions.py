"""Position allocation shared by the ordered harness tables."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from django.db import IntegrityError, models, transaction

POSITION_ATTEMPTS = 5

_T = TypeVar("_T")
_M = TypeVar("_M", bound=models.Model)


def next_position(rows: models.QuerySet[_M]) -> int:
    """Return ``max(position) + 1`` over *rows* (0 when there are none)."""
    top = rows.aggregate(top=models.Max("position"))["top"]
    return int(top) + 1 if top is not None else 0


def atomic_with_retries(
    operation: Callable[[], _T], *, attempts: int = POSITION_ATTEMPTS
) -> _T:
    """Run *operation* in its own transaction, rerun whole after an IntegrityError.

    Positions are allocated as ``max(position) + 1``; a concurrent writer can
    win the unique position, so the entire transaction runs again (never a
    partial write). The error of the last attempt propagates.
    """
    for _ in range(attempts - 1):
        try:
            with transaction.atomic():
                return operation()
        except IntegrityError:
            continue
    with transaction.atomic():
        return operation()
