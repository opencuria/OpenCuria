/** Accounts, devices, organizations and their agent activity. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

export type TokenPair = Schemas["TokenOut"];

export type LoginInput = Schemas["LoginIn"];

export type RefreshInput = Schemas["RefreshIn"];

export type SsoCallbackInput = Schemas["SsoCallbackIn"];

/** The organization's single sign-on provider, when configured. */
export type SsoProvider = Schemas["SsoProviderOut"];

/** Sign-in methods the server offers. */
export type AuthProviders = Schemas["AuthProvidersOut"];

/** The push proxy a server sends through and the key it signs with; null: off. */
export type PushCapabilities = Schemas["PushCapabilitiesOut"];

/** A push proxy handle (never a native token) and the device's RFC 8291 key. */
export type MobileDeviceRegistration = Schemas["DeviceRegistrationIn"];

export type MobileDevice = Schemas["DeviceOut"];

/** One run on the Live Activity: running, waiting or checked off. */
export type AgentActivityRow = Schemas["ActivityRowOut"];

/**
 * The single Live Activity of a device. Rows list running and waiting runs
 * first (attention first), then runs that finished in the last 30 minutes and
 * are still unread, most recent first; the counts include rows left out.
 */
export type AgentActivitySnapshot = Schemas["ActivitySnapshotOut"];

/** An organization of the signed-in user and their role in it. */
export type Organization = Schemas["UserOrgOut"];

/** An organization with its workspace policy (`GET /organizations/{id}/`). */
export type OrganizationDetail = Schemas["OrganizationOut"];

export type WorkspacePolicyInput =
  Schemas["OrganizationWorkspacePolicyUpdateIn"];

export type AuthUser = Schemas["UserWithOrgsOut"];

/** A new first or last name of the signed-in user; omitted names stay. */
export type ProfileUpdateInput = Schemas["ProfileUpdateIn"];

export type PasswordChangeInput = Schemas["PasswordChangeIn"];

/** A new password set through a reset link's token. */
export type PasswordResetInput = Schemas["PasswordResetIn"];

/** The account a password reset link is for. */
export type PasswordResetAccount = Schemas["PasswordResetOut"];

/** A role in an organization. */
export type MemberRole = Schemas["MemberOut"]["role"];

/** A member of an organization as its admins see them. */
export type Member = Schemas["MemberOut"];

/** An address and role to invite into an organization. */
export type InvitationInput = Schemas["InvitationCreateIn"];

/** An open invitation; expired ones stay until renewed or revoked. */
export type Invitation = Schemas["InvitationOut"];

/** An invitation with its new link, shown once, and whether it was mailed. */
export type IssuedInvitation = Schemas["IssuedInvitationOut"];

/** What an invitation link offers before joining. */
export type InvitationPreview = Schemas["InvitationPreviewOut"];

/** The account an invited person creates while joining. */
export type InvitationRegisterInput = Schemas["InvitationRegisterIn"];

/** The organization the signed-in user joined through a link. */
export type InvitationAccepted = Schemas["InvitationAcceptedOut"];

/** A device the user is signed in on, `current` for the asking one. */
export type LoginSession = Schemas["LoginSessionOut"];

/** An app (Claude, Claude Code, ...) with access to the user's account through OAuth. */
export type ConnectedApp = Schemas["ConnectedAppOut"];

/** An app's sign-in request waiting for the user's decision on the consent page. */
export type OAuthConsent = Schemas["ConsentOut"];

/** The signed-in user without their organizations. */
export type User = Omit<AuthUser, "organizations">;
