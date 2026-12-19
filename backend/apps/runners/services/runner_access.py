"""Who may see, use and manage a runner.

An organization's runner serves only that organization and its admins manage
it. An instance runner (no organization) serves every organization; only
instance admins manage it, and organization admins see no more of it than of
their own workspaces on it.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from apps.accounts.services.admins import is_instance_admin
from apps.organizations.services.organizations import OrganizationService
from apps.runners.exceptions import RunnerNotFoundError
from apps.runners.repositories.runners import RunnerRepository
from common.exceptions import AuthenticationError

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.runners import Runner


class RunnerAccess:
    """Authorize runner reads and changes in the caller's active organization."""

    @staticmethod
    def visible(user: User, organization_id: uuid.UUID, runner_id: uuid.UUID) -> Runner:
        """Return a runner serving the organization to one of its members.

        Raises ``NotFoundError`` for non-members and for runners of other
        organizations, which are indistinguishable from missing ones.
        """
        OrganizationService().require_membership(user, organization_id)
        runner = RunnerRepository.get_by_id(runner_id)
        if runner is None or not runner.serves(organization_id):
            raise RunnerNotFoundError(str(runner_id))
        return runner

    @staticmethod
    def can_manage(user: User, organization_id: uuid.UUID, runner: Runner) -> bool:
        """Whether *user*, acting in the organization, may manage *runner*."""
        if runner.is_instance_runner:
            return is_instance_admin(user)
        return (
            runner.organization_id == organization_id
            and OrganizationService().get_user_role(user, organization_id) == "admin"
        )

    @staticmethod
    def managed(user: User, organization_id: uuid.UUID, runner_id: uuid.UUID) -> Runner:
        """Return a visible runner *user* manages, else raise.

        Raises ``AuthenticationError`` when the caller may only use it.
        """
        runner = RunnerAccess.visible(user, organization_id, runner_id)
        if not RunnerAccess.can_manage(user, organization_id, runner):
            if runner.is_instance_runner:
                raise AuthenticationError("You must be an instance admin")
            raise AuthenticationError("You must be an admin of this organization")
        return runner

    @staticmethod
    def sees_every_workspace(
        user: User, organization_id: uuid.UUID, runner: Runner
    ) -> bool:
        """Whether *user* sees the per-VM facts of every workspace on *runner*.

        Admins of an organization's runner and instance admins of an instance
        runner do; everyone else sees the workspaces visible to them.
        """
        return RunnerAccess.can_manage(user, organization_id, runner)
