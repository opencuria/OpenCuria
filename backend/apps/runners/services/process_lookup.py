"""Process identity and session-scoping rules, independent of live runner I/O."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from apps.runners.repositories.processes import WorkspaceProcessRepository

if TYPE_CHECKING:
    from apps.runners.models.workspaces import WorkspaceProcess


class ProcessLookupService:
    """Resolve workspace processes with shared UUID/name and session precedence."""

    def __init__(
        self, *, repository: type[WorkspaceProcessRepository] | None = None
    ) -> None:
        """Inject process persistence without constructing runner execution."""
        self.repository = repository or WorkspaceProcessRepository

    def resolve(
        self,
        workspace_id: uuid.UUID,
        id_or_name: str | uuid.UUID,
        *,
        kind: str | None = None,
        session_id: uuid.UUID | None = None,
    ) -> WorkspaceProcess | None:
        """Resolve a process by UUID first, then by exact name.

        A UUID match wins when admitted by the supplied kind and session scope.
        Without a session, user controls may address temp rows by UUID. Temp
        names require a session and take precedence over persistent names.

        Never raises on unparsable UUIDs — falls back to name lookup.
        """
        by_id = self._by_id(workspace_id, id_or_name, kind=kind, session_id=session_id)
        if by_id is not None:
            return by_id
        name = str(id_or_name)
        if kind == "temp":
            if session_id is None:
                return None
            return self.repository.get_temp_by_name(workspace_id, name, session_id)
        if kind == "persistent":
            return self.repository.get_by_name(workspace_id, name, kind="persistent")
        if session_id is not None:
            temp = self.repository.get_temp_by_name(workspace_id, name, session_id)
            if temp is not None:
                return temp
        return self.repository.get_by_name(workspace_id, name)

    def _by_id(
        self,
        workspace_id: uuid.UUID,
        id_or_name: str | uuid.UUID,
        *,
        kind: str | None,
        session_id: uuid.UUID | None,
    ) -> WorkspaceProcess | None:
        """Return the process the value names by UUID, if the scope admits it."""
        try:
            parsed = (
                id_or_name
                if isinstance(id_or_name, uuid.UUID)
                else uuid.UUID(str(id_or_name))
            )
        except ValueError:
            return None
        candidate = self.repository.get_for_workspace(parsed, workspace_id)
        if candidate is None:
            return None
        if str(candidate.kind or "") == "temp":
            foreign = session_id is not None and candidate.session_id != session_id
            return None if foreign or kind == "persistent" else candidate
        return None if kind == "temp" else candidate
