import type { ApiClient } from "./api";
import type { InvitationInput, MemberRole } from "./types/account";

/**
 * An organization's members and invitations (admins, signed-in sessions only).
 * Links to join or set a password are returned once and never listed.
 */
export function createMembersApi(getApi: () => ApiClient) {
  const members = "/organizations/{org_id}/members/" as const;
  const member = `${members}{user_id}/` as const;
  const invitations = "/organizations/{org_id}/invitations/" as const;
  const invitation = `${invitations}{invitation_id}/` as const;
  return {
    list: (organizationId: string, signal?: AbortSignal) =>
      getApi().get(members, { path: { org_id: organizationId }, signal }),
    /** Rejected (409 `own_membership`) for one's own membership. */
    changeRole: (
      organizationId: string,
      userId: number,
      role: MemberRole,
      signal?: AbortSignal,
    ) =>
      getApi().patch(member, {
        path: { org_id: organizationId, user_id: userId },
        body: { role },
        signal,
      }),
    remove: async (
      organizationId: string,
      userId: number,
      signal?: AbortSignal,
    ) => {
      await getApi().delete(member, {
        path: { org_id: organizationId, user_id: userId },
        signal,
      });
    },
    /** A one-day link that lets the member set a new password. */
    passwordResetLink: (
      organizationId: string,
      userId: number,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${member}password-reset-link/`, {
        path: { org_id: organizationId, user_id: userId },
        signal,
      }),
    invitations: (organizationId: string, signal?: AbortSignal) =>
      getApi().get(invitations, { path: { org_id: organizationId }, signal }),
    /** Invites an address; an open invitation of it gets a new link. */
    invite: (
      organizationId: string,
      input: InvitationInput,
      signal?: AbortSignal,
    ) =>
      getApi().post(invitations, {
        path: { org_id: organizationId },
        body: input,
        signal,
      }),
    /** A new link for 7 days, mailed again when the server sends email. */
    resendInvitation: (
      organizationId: string,
      invitationId: string,
      signal?: AbortSignal,
    ) =>
      getApi().post(`${invitation}resend/`, {
        path: { org_id: organizationId, invitation_id: invitationId },
        signal,
      }),
    revokeInvitation: async (
      organizationId: string,
      invitationId: string,
      signal?: AbortSignal,
    ) => {
      await getApi().delete(invitation, {
        path: { org_id: organizationId, invitation_id: invitationId },
        signal,
      });
    },
  };
}
