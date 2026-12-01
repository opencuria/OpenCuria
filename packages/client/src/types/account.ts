/** Accounts, devices, organizations and their agent activity. */

export interface TokenPair {
  access_token: string;
  refresh_token: string;
}

/** The push proxy a server sends through and the key it signs with; null: off. */
export interface PushCapabilities {
  proxy_url: string | null;
  server_key: string | null;
}

/** A push proxy handle (never a native token) and the device's RFC 8291 key. */
export interface MobileDeviceRegistration {
  platform: "ios" | "android";
  push_handle: string;
  encryption_key: string;
  auth_secret: string;
  notifications_enabled: boolean;
  live_activities_enabled: boolean;
}

export interface MobileDevice {
  id: string;
  notifications_enabled: boolean;
  live_activities_enabled: boolean;
}

/** One run on the Live Activity: running, waiting or checked off. */
export interface AgentActivityRow {
  sessionId: string;
  workspaceId: string;
  title: string;
  workspaceName: string;
  phase:
    | "running"
    | "waiting_for_approval"
    | "waiting_for_input"
    | "completed"
    | "error"
    | "interrupted";
  /** ISO 8601 time a checked-off run finished; `null` while it runs or waits. */
  finishedAt: string | null;
}

/**
 * The single Live Activity of a device. Rows list running and waiting runs
 * first (attention first), then runs that finished in the last 30 minutes and
 * are still unread, most recent first; the counts include rows left out.
 */
export interface AgentActivitySnapshot {
  organizationId: string;
  deviceId: string;
  /** Running and waiting runs. */
  activeCount: number;
  /** Checked-off runs. */
  finishedCount: number;
  activities: AgentActivityRow[];
  updatedAt: string;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  /** "admin" or "member" in this organization. */
  role: string;
  created_at: string;
  /** Workspace policy; returned by `GET /organizations/{id}/`. */
  workspace_auto_stop_timeout_minutes?: number | null;
  image_versions_to_keep?: number;
}

export interface WorkspacePolicyInput {
  /** `null` keeps inactive workspaces running. */
  workspace_auto_stop_timeout_minutes: number | null;
  image_versions_to_keep: number;
}

export interface AuthUser {
  id: number;
  email: string;
  first_name: string;
  last_name: string;
  organizations: Organization[];
}
