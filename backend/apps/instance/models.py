"""What the installation remembers about its updates."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import models

from common.models import blank_char, optional_timestamp

#: GitHub sees the address of the server, so it is asked this rarely.
CHECK_INTERVAL = timedelta(days=1)


class InstanceUpdateCheck(models.Model):
    """The daily question which release is the newest; one row per installation.

    The row exists since the first question or change; without one the defaults
    apply.
    """

    ROW = 1

    id: models.PositiveSmallIntegerField[int, int] = models.PositiveSmallIntegerField(
        primary_key=True, default=ROW, editable=False
    )
    is_enabled: models.BooleanField[bool, bool] = models.BooleanField(
        default=True, db_default=True
    )
    #: When it was asked last, whether an answer came or not.
    checked_at = optional_timestamp()
    #: The newest release of the installed channel at the last answer.
    newest_version = blank_char(64)

    class Meta:
        db_table = "instance_update_check"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1), name="instance_update_check_one_row"
            )
        ]

    def __str__(self) -> str:
        """Return the newest known version and when it was asked for."""
        return f"InstanceUpdateCheck({self.newest_version}, {self.checked_at})"

    def is_due(self, now: datetime) -> bool:
        """Whether to ask again; a clock that was wrong does not stop it for good."""
        if not self.is_enabled:
            return False
        return (
            self.checked_at is None
            or self.checked_at > now
            or now - self.checked_at >= CHECK_INTERVAL
        )
