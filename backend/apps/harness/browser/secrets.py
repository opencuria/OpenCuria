"""The website-login values a run's tool results must never show.

All chats of a workspace share its browser, so every value a login filled
there is redacted in every run of the workspace. The set reloads when the
usage log records a new fill; ``browser_login`` adds its values at once.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from apps.credentials.services.website_logins import WebsiteLoginSvc
from common.database_outages import outlast_outage_sync


class WorkspaceLoginSecrets:
    """A :data:`~apps.harness.tools.base.SecretSource` for one workspace."""

    def __init__(self, workspace_id: uuid.UUID | str) -> None:
        self.workspace_id = uuid.UUID(str(workspace_id))
        self._values: set[str] = set()
        self._marker: tuple[int, float] | None = None

    def add(self, values: Iterable[str]) -> None:
        """Redact *values* from now on, before the usage log is read again."""
        self._values.update(value for value in values if value)

    async def __call__(self) -> tuple[str, ...]:
        """Return the values to redact, reloading after new fills."""
        service = WebsiteLoginSvc()
        marker = await outlast_outage_sync(service.fill_marker, self.workspace_id)
        if marker != self._marker:
            loaded = await outlast_outage_sync(
                service.workspace_secrets, self.workspace_id
            )
            self._values.update(loaded)
            self._marker = marker
        return tuple(self._values)
