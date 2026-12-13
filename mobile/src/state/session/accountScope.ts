import { describeServerUrl } from "./serverConfig";

/**
 * The account an install, a recording or a widget belongs to: server,
 * organization and user.
 */
export function appScope(
  serverUrl: string,
  organizationId: string | null | undefined,
  userId: string | number | null | undefined,
): string {
  return `${serverUrl}|${organizationId ?? ""}|${String(userId ?? "")}`;
}

/** The server of an {@link appScope}, as people know it: "curia.example". */
export function scopeServerLabel(scope: string): string {
  const api = scope.split("|").slice(0, -2).join("|");
  return describeServerUrl(api.replace(/\/api\/v1$/, "")) || "another server";
}
