"""Authorization boundary for image deletion commands."""

from apps.organizations.services import OrganizationService
from apps.runners.repositories.deletion import DeletionRepository
from apps.runners.repositories.deletion_graph import DeletionGraphRepository
from apps.runners.repositories.image_lines import ImageLineRepository
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.user_labels import private_workspace_name


class DeletionService:
    """Owners may defer their captures; only org admins approve cascades."""

    @staticmethod
    def authorize(user, org_id, kind, target_id, force=False):
        orgs = OrganizationService()
        orgs.require_membership(user, org_id)
        target, _, _ = DeletionGraphRepository.target(org_id, kind, target_id)
        admin = orgs.get_user_role(user, org_id) in ["owner", "admin"]
        if force or kind not in {"image", "captured_image"}:
            orgs.require_admin(user, org_id)
        elif not admin and (
            target.created_by_id != user.id
            or (kind == "image" and target.origin_type != "workspace_capture")
        ):
            raise AuthenticationError(
                "Only the capture owner or organization admin may delete this image"
            )
        return target

    def preview(self, user, org_id, kind, target_id):
        self.authorize(user, org_id, kind, target_id, force=True)
        return self._graph_for(
            user, DeletionRepository.preview(org_id, kind, target_id)
        )

    def request(self, user, org_id, kind, target_id, mode="deferred", fingerprint=""):
        target = self.authorize(user, org_id, kind, target_id, force=mode == "force")
        if kind == "image" and target.captured_image_id:
            latest = ImageLineRepository.latest_for(target)
            if latest is not None and latest.id == target.id:
                raise ConflictError(
                    "The latest version can only be removed by deleting the image"
                )
        return self._request_for(
            user,
            DeletionRepository.request(
                org_id, user, kind, target_id, mode, fingerprint
            ),
        )

    def list(self, user, org_id, request_id=None):
        OrganizationService().require_membership(user, org_id)
        rows = DeletionRepository.list(org_id, request_id)
        # Listing another owner's request requires the same target permission.
        visible = []
        for row in rows:
            try:
                self.authorize(user, org_id, row["target_type"], row["target_id"])
            except AuthenticationError:
                continue
            visible.append(self._request_for(user, row))
        if request_id and not visible:
            raise NotFoundError("Deletion request", str(request_id))
        return visible

    def cancel(self, user, org_id, request_id):
        row = self.list(user, org_id, request_id)[0]
        self.authorize(user, org_id, row["target_type"], row["target_id"])
        return self._request_for(user, DeletionRepository.cancel(org_id, request_id))

    @staticmethod
    def _graph_for(user, graph: dict) -> dict:
        """Show workspace names in a deletion graph to their owner only.

        Admins review other users' workspaces by owner label; the stored
        approval and its fingerprint stay unchanged.
        """
        if not graph.get("workspaces"):
            return graph
        return {
            **graph,
            "workspaces": [
                {
                    **workspace,
                    "name": private_workspace_name(
                        workspace.get("name"),
                        owner_id=workspace.get("owner_id"),
                        viewer_id=user.id,
                    ),
                }
                for workspace in graph["workspaces"]
            ],
        }

    @classmethod
    def _request_for(cls, user, request: dict) -> dict:
        """Present a deletion request with its approval graph for *user*."""
        return {**request, "approval": cls._graph_for(user, request["approval"])}
