/** Accounts, devices, organizations and their agent activity. */

export interface TokenPair {
  access_token: string;
  refresh_token: string;
}

export interface PushCapabilities {
  ios: boolean;
  android: boolean;
  live_activities: boolean;
}

export interface MobileDeviceRegistration {
  platform: "ios" | "android";
  app_id: string;
  apns_environment: "sandbox" | "production";
  push_token: string;
  notifications_enabled: boolean;
  live_activities_enabled: boolean;
}

export interface MobileDevice {
  id: string;
  notifications_enabled: boolean;
  live_activities_enabled: boolean;
}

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
}

export interface AgentActivitySnapshot {
  organizationId: string;
  deviceId: string;
  activeCount: number;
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
