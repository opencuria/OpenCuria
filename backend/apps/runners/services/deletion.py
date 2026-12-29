"""Authorization boundary for image deletion commands."""

from __future__ import annotations

import builtins
import uuid
from typing import TYPE_CHECKING

from apps.accounts.services.admins import is_instance_admin, require_instance_admin
from apps.organizations.services.organizations import OrganizationService
from apps.runners.domain.deletion import DeletionGraph, DeletionTarget, GraphEntity
from apps.runners.models.images import CapturedImage, ImageInstance
from apps.runners.repositories.deletion import DeletionRepository, DeletionRequestView
from apps.runners.repositories.deletion_graph import (
    DeletionGraphRepository,
    DeletionSubject,
)
from apps.runners.repositories.image_lines import ImageLineRepository
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.user_labels import private_workspace_name

if TYPE_CHECKING:
    from apps.accounts.models import User

#: Target kinds whose owner may defer deletion without admin rights.
OWNER_DELETABLE = {"image", "captured_image"}


def _owner_may_delete(user: User, subject: DeletionSubject) -> bool:
    """Owners may defer the deletion of their own captures."""
    if isinstance(subject, ImageInstance):
        return (
            subject.created_by_id == user.id
            and subject.origin_type == "workspace_capture"
        )
    if isinstance(subject, CapturedImage):
        return subject.created_by_id == user.id
    return False


def _owners(user: User, organization_id: uuid.UUID) -> builtins.list[uuid.UUID | None]:
    """Owners whose deletions *user* reaches in the organization.

    Instance admins also reach the instance's (owner ``None``).
    """
    return [organization_id, *([None] if is_instance_admin(user) else [])]


class DeletionService:
    """Owners may defer their captures; only org admins approve cascades.

    Targets are requested in the caller's organization. An instance admin's
    target that the organization does not own may be the instance's: a global
    recipe's build on an instance runner or one of its versions.
    """

    @staticmethod
    def authorize(
        user: User, target: DeletionTarget, *, force: bool = False
    ) -> DeletionSubject:
        """Return the target subject if *user* may delete it, else raise.

        The instance's targets (owner ``None``) need an instance admin; the
        caller checked the membership in the organization acting for it.
        """
        if target.organization_id is None:
            require_instance_admin(user)
            return DeletionGraphRepository.resolve(target).subject
        orgs = OrganizationService()
        orgs.require_membership(user, target.organization_id)
        subject = DeletionGraphRepository.resolve(target).subject
        admin = orgs.get_user_role(user, target.organization_id) in ["owner", "admin"]
        if force or target.kind not in OWNER_DELETABLE:
            orgs.require_admin(user, target.organization_id)
        elif not admin and not _owner_may_delete(user, subject):
            raise AuthenticationError(
                "Only the capture owner or organization admin may delete this image"
            )
        return subject

    @staticmethod
    def owned(user: User, target: DeletionTarget) -> DeletionTarget:
        """Return the target scoped to its owner among those *user* reaches.

        Raises ``NotFoundError`` when no reachable owner holds the target.
        """
        if target.organization_id is None:
            raise NotFoundError("Deletion target", str(target.target_id))
        OrganizationService().require_membership(user, target.organization_id)
        for owner in _owners(user, target.organization_id):
            scoped = DeletionTarget(owner, target.kind, target.target_id)
            try:
                DeletionGraphRepository.resolve(scoped)
            except NotFoundError:
                continue
            return scoped
        raise NotFoundError("Deletion target", str(target.target_id))

    def preview(self, user: User, target: DeletionTarget) -> DeletionGraph:
        """Return the cascade a forced deletion would remove (admins only)."""
        target = self.owned(user, target)
        self.authorize(user, target, force=True)
        return self._graph_for(user, DeletionRepository.preview(target))

    def request(
        self,
        user: User,
        target: DeletionTarget,
        *,
        mode: str = "deferred",
        fingerprint: str = "",
    ) -> DeletionRequestView:
        """Retire the target now and persist the approved deletion."""
        target = self.owned(user, target)
        subject = self.authorize(user, target, force=mode == "force")
        if isinstance(subject, ImageInstance) and subject.captured_image_id:
            latest = ImageLineRepository.latest_for(subject)
            if latest is not None and latest.id == subject.id:
                raise ConflictError(
                    "The latest version can only be removed by deleting the image"
                )
        return self._request_for(
            user,
            DeletionRepository.request(
                target, user, mode=mode, fingerprint=fingerprint
            ),
        )

    def list(
        self,
        user: User,
        organization_id: uuid.UUID,
        request_id: uuid.UUID | None = None,
    ) -> builtins.list[DeletionRequestView]:
        """List the requests whose targets *user* may delete.

        Instance admins also see the instance's requests.
        """
        return [
            self._request_for(user, row)
            for _owner, row in self._visible(user, organization_id, request_id)
        ]

    def _visible(
        self,
        user: User,
        organization_id: uuid.UUID,
        request_id: uuid.UUID | None = None,
    ) -> builtins.list[tuple[uuid.UUID | None, DeletionRequestView]]:
        """Return the reachable requests with their owners."""
        OrganizationService().require_membership(user, organization_id)
        # Listing another owner's request requires the same target permission.
        visible: builtins.list[tuple[uuid.UUID | None, DeletionRequestView]] = []
        for owner in _owners(user, organization_id):
            for row in DeletionRepository.list(owner, request_id):
                target = DeletionTarget(
                    owner, row["target_type"], uuid.UUID(row["target_id"])
                )
                try:
                    self.authorize(user, target)
                except AuthenticationError:
                    continue
                visible.append((owner, row))
        if request_id and not visible:
            raise NotFoundError("Deletion request", str(request_id))
        return visible

    def cancel(
        self, user: User, organization_id: uuid.UUID, request_id: uuid.UUID
    ) -> DeletionRequestView:
        """Cancel a request before any physical child was released."""
        owner, row = self._visible(user, organization_id, request_id)[0]
        self.authorize(
            user,
            DeletionTarget(owner, row["target_type"], uuid.UUID(row["target_id"])),
        )
        return self._request_for(user, DeletionRepository.cancel(owner, request_id))

    @staticmethod
    def _workspaces_for(
        user: User, workspaces: builtins.list[GraphEntity]
    ) -> builtins.list[GraphEntity]:
        """Show workspace names in a deletion graph to their owner only.

        Admins review other users' workspaces by owner label; the stored
        approval and its fingerprint stay unchanged.
        """
        return [
            {
                **workspace,
                "name": private_workspace_name(
                    workspace["name"],
                    owner_id=workspace["owner_id"],
                    viewer_id=user.id,
                ),
            }
            for workspace in workspaces
        ]

    @classmethod
    def _graph_for(cls, user: User, graph: DeletionGraph) -> DeletionGraph:
        if not graph["workspaces"]:
            return graph
        return {**graph, "workspaces": cls._workspaces_for(user, graph["workspaces"])}

    @classmethod
    def _request_for(
        cls, user: User, request: DeletionRequestView
    ) -> DeletionRequestView:
        """Present a deletion request with its approval graph for *user*."""
        return {**request, "approval": cls._graph_for(user, request["approval"])}
