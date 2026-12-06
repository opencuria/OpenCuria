import { isRecord } from "@opencuria/chat-core/records";

/** Notification targets are data, never arbitrary URLs or navigation commands. */
export interface NotificationTarget {
  deviceId: string;
  organizationId: string;
  workspaceId: string;
  sessionId: string;
}

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function uuidField(row: Record<string, unknown>, key: string): string | null {
  const value = row[key];
  return typeof value === "string" && uuid.test(value) ? value : null;
}

export function notificationTarget(value: unknown): NotificationTarget | null {
  if (!isRecord(value)) return null;
  const deviceId = uuidField(value, "deviceId");
  const organizationId = uuidField(value, "organizationId");
  const workspaceId = uuidField(value, "workspaceId");
  const sessionId = uuidField(value, "sessionId");
  if (!deviceId || !organizationId || !workspaceId || !sessionId) return null;
  return { deviceId, organizationId, workspaceId, sessionId };
}

const TARGET_KEYS = [
  "deviceId",
  "organizationId",
  "workspaceId",
  "sessionId",
] as const;

export function notificationLink(target: NotificationTarget): string {
  const params = TARGET_KEYS.map(
    (key) => `${key}=${encodeURIComponent(target[key])}`,
  ).join("&");
  return `opencuria:///?${params}`;
}

export function targetFromLink(url: string): NotificationTarget | null {
  try {
    const parsed = new URL(url);
    if (
      parsed.protocol !== "opencuria:" ||
      parsed.hostname ||
      parsed.pathname !== "/"
    )
      return null;
    return notificationTarget(Object.fromEntries(parsed.searchParams));
  } catch {
    return null;
  }
}
