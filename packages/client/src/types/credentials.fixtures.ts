/**
 * Complete credential REST values for tests;
 * each test overrides what it checks.
 */
import type { Credential } from "./credentials";

const AT = "2026-01-01T00:00:00Z";

/** @internal Test fixture. */
export function buildCredential(
  overrides: Partial<Credential> = {},
): Credential {
  return {
    id: "credential-1",
    name: "Credential",
    scope: "personal",
    service_id: "service-1",
    service_name: "Service",
    service_slug: "service",
    credential_type: "env",
    env_var_name: "",
    target_path: "",
    has_public_key: false,
    oauth_connected: false,
    oauth_expires_at: null,
    oauth_reconnect_required: false,
    oauth_status: "",
    username: "",
    allowed_origins: [],
    created_by_id: null,
    created_at: AT,
    updated_at: AT,
    ...overrides,
  };
}
