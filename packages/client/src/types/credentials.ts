/** Credentials and OpenCuria API keys; secrets never leave the server. */

/** Credential metadata only; secrets never leave the server. */
export interface Credential {
  id: string;
  name: string;
  scope: "personal" | "organization";
  service_id: string;
  service_name: string;
  service_slug: string;
  credential_type: "env" | "file" | "ssh_key" | "mcp_oauth";
  env_var_name: string;
  target_path: string;
  has_public_key: boolean;
  created_by_id: number | null;
  created_at: string;
  updated_at: string;
  oauth_connected: boolean;
  /** "connected", "reconnect_required", "disconnected" or "" (not OAuth). */
  oauth_status: string;
  oauth_reconnect_required: boolean;
  oauth_expires_at: string | null;
}

export interface CredentialCreateInput {
  service_id: string;
  name?: string;
  /** Omitted for SSH keys, which the server generates. */
  value?: string;
  organization_credential?: boolean;
}

/** Only changed fields; an empty value keeps the stored secret. */
export interface CredentialUpdateInput {
  name?: string;
  value?: string;
}

export interface CredentialPublicKey {
  public_key: string;
}

export interface CredentialServiceCreateInput {
  name: string;
  slug?: string;
  description?: string;
  credential_type: "env" | "file" | "ssh_key" | "mcp_oauth";
  env_var_name?: string;
  target_path?: string;
  label?: string;
  oauth_server_url?: string;
}

export interface ApiKeyPermission {
  value: string;
  label: string;
  description: string;
  group: string;
}

/** An API key's metadata; the secret is only returned once on creation. */
export interface ApiKey {
  id: string;
  name: string;
  key_prefix: string;
  is_active: boolean;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  permissions: string[];
}

export interface ApiKeyCreated extends ApiKey {
  key: string;
}

export interface ApiKeyCreateInput {
  name: string;
  /** ISO 8601 with an offset; `null` never expires. */
  expires_at: string | null;
  /** Empty grants every permission that exists at creation. */
  permissions: string[];
}
