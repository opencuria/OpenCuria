/** Organizations REST API service: the organization, its members and invitations. */
import { createMembersApi } from '@opencuria/client/members'
import { createOrganizationsApi } from '@opencuria/client/settings'
import { getApiClient } from './api'

export const {
  create: createOrganization,
  get: getOrganization,
  updateWorkspacePolicy: updateOrganizationWorkspacePolicy,
} = createOrganizationsApi(getApiClient)

export const {
  list: listMembers,
  changeRole: changeMemberRole,
  remove: removeMember,
  passwordResetLink: createPasswordResetLink,
  invitations: listInvitations,
  invite: inviteMember,
  resendInvitation,
  revokeInvitation,
} = createMembersApi(getApiClient)
