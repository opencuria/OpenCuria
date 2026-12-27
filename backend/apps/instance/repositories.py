"""Persistence of the instance app; all its ORM access lives here."""

from __future__ import annotations

from datetime import datetime

from apps.instance.models import InstanceUpdateCheck


class UpdateCheckRepository:
    """The one row about the daily check for a newer release."""

    @staticmethod
    def get() -> InstanceUpdateCheck:
        """Return the row, or its defaults while there is none."""
        row = InstanceUpdateCheck.objects.filter(pk=InstanceUpdateCheck.ROW).first()
        return row or InstanceUpdateCheck()

    @staticmethod
    def _row() -> int:
        InstanceUpdateCheck.objects.get_or_create(pk=InstanceUpdateCheck.ROW)
        return InstanceUpdateCheck.ROW

    @classmethod
    def claim(cls, check: InstanceUpdateCheck, now: datetime) -> bool:
        """Take the check that is due in *check*; one of several callers gets it.

        It counts as made from now on, so a check that fails or whose process ends
        is not repeated before the next day.
        """
        return bool(
            InstanceUpdateCheck.objects.filter(
                pk=cls._row(), is_enabled=True, checked_at=check.checked_at
            ).update(checked_at=now)
        )

    @classmethod
    def record(cls, newest_version: str) -> None:
        """Remember the newest release."""
        InstanceUpdateCheck.objects.filter(pk=cls._row()).update(
            newest_version=newest_version
        )

    @classmethod
    def set_enabled(cls, *, enabled: bool) -> None:
        """Switch the check on or off."""
        InstanceUpdateCheck.objects.filter(pk=cls._row()).update(is_enabled=enabled)
