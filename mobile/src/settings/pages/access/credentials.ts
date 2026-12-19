import type {
  Credential,
  CredentialUpdateInput,
} from "@opencuria/client/types/credentials";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import {
  parseOrigins,
  websiteLoginInput,
  type WebsiteLoginForm,
} from "@opencuria/chat-core/websiteLogins";
import type { NativeFormTone } from "../../../ui/NativeForm.types";

/**
 * Short credential type label: "ENV", "File", "SSH key", "OAuth" or
 * "Website login".
 */
export function credentialTypeLabel(type: string): string {
  switch (type) {
    case "website_login":
      return "Website login";
    case "mcp_oauth":
      return "OAuth";
    case "ssh_key":
      return "SSH key";
    case "file":
      return "File";
    default:
      return "ENV";
  }
}

/** "Organization" or "Personal". */
export function credentialScopeLabel(credential: Credential): string {
  return credential.scope === "organization" ? "Organization" : "Personal";
}

/** The connection state of an OAuth credential and its color. */
export function oauthStatus(credential: Credential): {
  label: string;
  tone: NativeFormTone;
} {
  if (credential.oauth_connected)
    return { label: "Connected", tone: "success" };
  if (credential.oauth_reconnect_required)
    return { label: "Reconnect required", tone: "warning" };
  return { label: "Not connected", tone: "warning" };
}

/** An origin without its scheme, e.g. "github.com". */
function originHost(origin: string): string {
  return origin.replace(/^https:\/\//, "");
}

/**
 * "GitHub · Personal · ENV" for the credentials list; a website login names
 * its user and sites instead: "alice · github.com · Personal".
 */
export function credentialSubtitle(credential: Credential): string {
  if (credential.credential_type === "website_login")
    return [
      credential.username,
      credential.allowed_origins.map(originHost).join(", "),
      credentialScopeLabel(credential),
    ]
      .filter(Boolean)
      .join(" · ");
  return [
    credential.service_name,
    credentialScopeLabel(credential),
    credentialTypeLabel(credential.credential_type),
  ].join(" · ");
}

/** Owners manage personal credentials; admins manage organization credentials. */
export function canManageCredential(
  credential: Credential,
  userId: number,
  isAdmin: boolean,
): boolean {
  return credential.scope === "personal"
    ? credential.created_by_id === userId
    : isAdmin;
}

/** OAuth credentials can be reconnected when disconnected or expired. */
export function canReconnect(credential: Credential): boolean {
  return (
    credential.credential_type === "mcp_oauth" &&
    (credential.oauth_reconnect_required || !credential.oauth_connected)
  );
}

/** OAuth credentials with a (possibly expired) grant can be disconnected. */
export function canDisconnect(credential: Credential): boolean {
  return (
    credential.credential_type === "mcp_oauth" &&
    (credential.oauth_connected || credential.oauth_reconnect_required)
  );
}

/** Only environment and file credentials take a new secret value. */
export function acceptsValue(type: string): boolean {
  return type === "env" || type === "file";
}

/** Whether a website-login edit changes anything; blank secrets keep theirs. */
function websiteLoginChanged(
  credential: Credential,
  login: WebsiteLoginForm,
): boolean {
  return (
    login.username.trim() !== credential.username ||
    parseOrigins(login.origins).join("\n") !==
      credential.allowed_origins.join("\n") ||
    Boolean(login.password) ||
    Boolean(login.totpSeed.trim()) ||
    login.removeTotp
  );
}

/**
 * The fields of an edit that changed: a trimmed new name, a non-empty value
 * and (website logins) the changed login; `null` when nothing would change,
 * the name is empty or a website login would lose all its origins.
 */
export function credentialUpdate(
  credential: Credential,
  name: string,
  value: string,
  login?: WebsiteLoginForm,
): CredentialUpdateInput | null {
  const trimmed = name.trim();
  if (!trimmed) return null;
  const input: CredentialUpdateInput = {};
  if (trimmed !== credential.name) input.name = trimmed;
  if (value && acceptsValue(credential.credential_type)) input.value = value;
  if (login && credential.credential_type === "website_login") {
    if (!parseOrigins(login.origins).length) return null;
    if (websiteLoginChanged(credential, login))
      input.website_login = websiteLoginInput(login, true);
  }
  return Object.keys(input).length ? input : null;
}

/**
 * The webapp page that finishes an OAuth connection: the backend binds the
 * flow to a browser session, so the app hands it over to the browser.
 */
export function oauthHandoffUrl(
  serverUrl: string,
  target: { serviceId: string } | { credentialId: string },
): string {
  const base = serverUrl.replace(/\/+$/, "");
  const query =
    "serviceId" in target
      ? `add_credential=${encodeURIComponent(target.serviceId)}`
      : `reconnect_credential=${encodeURIComponent(target.credentialId)}`;
  return `${base}/?settings=credentials&${query}`;
}

/** Why a preselected service cannot take new credentials, or `null`. */
export function serviceUnavailableReason(
  service: CredentialService | undefined,
): string | null {
  if (!service)
    return "That credential service is unavailable in this organization. Choose an active service or ask an admin.";
  if (!service.is_active)
    return `${service.name} is inactive for this organization. Ask an admin to activate it before creating credentials.`;
  return null;
}
