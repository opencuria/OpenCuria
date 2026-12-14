"""The web previews of persistent workspace processes: keys, ports, lookups.

Every persistent process gets a random preview key when previews are on and
it starts, or when its owner opens its preview; in port mode it also claims a
port of ``PREVIEW_PORTS``. The preview ingress (``apps.previews``) finds the
process a request's host names here.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.db import IntegrityError

from apps.runners.domain.previews import (
    PreviewMode,
    PreviewRef,
    PreviewSettings,
    new_preview_key,
    preview_label,
    preview_settings,
    preview_url,
)
from apps.runners.services.process_lookup import ProcessLookupService

if TYPE_CHECKING:
    from apps.runners.models.workspaces import WorkspaceProcess
    from apps.runners.repositories.processes import WorkspaceProcessRepository

#: Attempts to draw a key nobody holds (collisions are astronomically rare).
_KEY_ATTEMPTS = 3


@dataclass(frozen=True)
class PreviewTarget:
    """The process a preview shows and the workspace it lives in."""

    key: str
    port: int | None
    process_id: uuid.UUID
    process_name: str
    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    #: The workspace owner; only they open its previews.
    owner_id: int
    #: The workspace port a port view shows; None for the process's pages.
    view: int | None = None

    @property
    def label(self) -> str:
        """The preview's name in hosts, tickets and entry links."""
        return preview_label(self.key, self.view)


class PreviewRegistry:
    """Preview keys and ports of persistent processes."""

    def __init__(
        self,
        *,
        processes: type[WorkspaceProcessRepository],
        configuration: Callable[[], PreviewSettings] = preview_settings,
    ) -> None:
        """Compose the registry over the process repository."""
        self.processes = processes
        self.configuration = configuration

    def ensure(self, process: WorkspaceProcess) -> WorkspaceProcess:
        """Return *process* with its preview key (and port), assigning them.

        Temporary processes and installations without previews get none.
        """
        config = self.configuration()
        if not config.enabled or process.kind != "persistent":
            return process
        changed = False
        if not process.preview_key:
            for _ in range(_KEY_ATTEMPTS):
                try:
                    self.processes.set_preview_key(process.id, new_preview_key())
                except IntegrityError:
                    continue
                changed = True
                break
        port = process.preview_port
        if config.mode is PreviewMode.PORTS and (
            port is None or port not in config.ports
        ):
            self.processes.claim_preview_port(process.id, config.ports)
            changed = True
        if not changed:
            return process
        return self.processes.get_by_id(process.id) or process

    def open(
        self, workspace_id: uuid.UUID, id_or_name: str | uuid.UUID
    ) -> WorkspaceProcess | None:
        """Return the persistent process *id_or_name* with its preview ensured."""
        process = ProcessLookupService(repository=self.processes).resolve(
            workspace_id, id_or_name, kind="persistent"
        )
        return None if process is None else self.ensure(process)

    def url(self, process: WorkspaceProcess) -> str | None:
        """Return the preview URL of *process*, or None without a preview."""
        return preview_url(
            self.configuration(), process.preview_key, process.preview_port
        )

    def match(self, host: str) -> PreviewRef | None:
        """Return the preview a request's ``Host`` names, else None."""
        return self.configuration().match(host)

    def find(self, ref: PreviewRef) -> PreviewTarget | None:
        """Return the preview (or port view) a key or port names, else None."""
        if ref.view is not None and not self.configuration().port_views:
            return None
        process = self.processes.get_by_preview(key=ref.key, port=ref.port)
        if process is None or not process.preview_key:
            return None
        workspace = process.workspace
        return PreviewTarget(
            key=process.preview_key,
            port=process.preview_port,
            process_id=process.id,
            process_name=process.name,
            workspace_id=workspace.id,
            organization_id=workspace.runner.organization_id,
            owner_id=workspace.created_by_id,
            view=ref.view,
        )
