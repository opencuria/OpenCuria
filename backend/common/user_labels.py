"""Privacy-preserving owner labels shared by storage and deletion views.

Workspace names are private to the workspace owner and the members it is
shared with. Views that list other users' workspaces (runner storage, image
deletion, runner activity) show them by owner label only.
"""

from typing import Protocol


class NamedUser(Protocol):
    """The parts of a user an owner label may show."""

    @property
    def pk(self) -> object:
        """Return the primary key."""
        ...

    def get_full_name(self) -> str:
        """Return the display name the user chose."""
        ...


def owner_label(user: NamedUser | None) -> str:
    """Return a safe display name, never an email or authentication identifier."""
    if not user:
        return "Unknown owner"
    name = user.get_full_name().strip()
    return name if name and "@" not in name else f"User {user.pk}"


def private_workspace_name(
    name: str | None, *, owner_id: object, viewer_id: object
) -> str:
    """Return the workspace name for its owner and an empty name for anyone else."""
    if owner_id is None or viewer_id is None or str(owner_id) != str(viewer_id):
        return ""
    return name or ""


def workspace_title(
    name: str | None, *, owner_id: object, owner: str | None, viewer_id: object
) -> str:
    """Title a workspace by name for its owner, otherwise by its owner label."""
    visible = private_workspace_name(name, owner_id=owner_id, viewer_id=viewer_id)
    if visible:
        return visible
    return f"Workspace · {owner}" if owner else "Workspace"
