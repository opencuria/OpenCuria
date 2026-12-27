"""REST schemas of the instance app."""

from __future__ import annotations

from datetime import datetime

from ninja import Schema


class InstanceUpdateOut(Schema):
    """The version of the installation and the hint at a newer one."""

    #: ``0.0-local`` for an installation without a release: it never checks.
    version: str
    #: A newer release of the installed channel, if one is known.
    available: str | None
    #: The changes of ``available``.
    changes_url: str | None
    #: What to run on the host to install ``available``.
    command: str | None
    #: Whether the project's GitHub is asked once a day; it then sees the
    #: address of this server.
    check_enabled: bool
    checked_at: datetime | None
    #: Runs that the release before still finishes after an update.
    finishing_runs: int


class InstanceUpdateIn(Schema):
    """What an instance admin may change."""

    check_enabled: bool
