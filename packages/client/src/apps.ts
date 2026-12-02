import type { ApiClient } from "./api";
import type {
  AppFileRequest,
  AppGatewaySession,
  AppManifest,
} from "./types/apps";

/** Opening an app waits at most this long for its gateway session. */
const GATEWAY_SESSION_TIMEOUT_MS = 5000;

function appPath(appId: string, suffix = ""): string {
  return `/apps/${encodeURIComponent(appId)}/${suffix}`;
}

function versionPath(appId: string, versionId: string, suffix: string): string {
  return appPath(appId, `versions/${encodeURIComponent(versionId)}/${suffix}`);
}

/**
 * Expo apps agents published to the signed-in user. Agents publish through
 * the `app_publish` MCP tool; clients list apps, read a version's install
 * manifest and download its content-addressed files.
 *
 * `wsBaseUrl` is the server origin the gateway paths (`/ws/...`) live on.
 */
export function createAppsApi(api: () => ApiClient, wsBaseUrl: string) {
  const origin = wsBaseUrl.replace(/\/+$/, "").replace(/^ws(s?):/, "http$1:");
  return {
    list: (signal?: AbortSignal) => api().get("/apps/", { signal }),
    get: (appId: string, signal?: AbortSignal) =>
      api().get("/apps/{app_id}/", { path: { app_id: appId }, signal }),
    /** Remove the app from the server; installed copies keep working. */
    delete: (appId: string, signal?: AbortSignal) =>
      api().delete("/apps/{app_id}/", { path: { app_id: appId }, signal }),
    manifest: (
      appId: string,
      versionId: string,
      platform: AppManifest["platform"],
      signal?: AbortSignal,
    ) =>
      api().get("/apps/{app_id}/versions/{version_id}/manifest/", {
        path: { app_id: appId, version_id: versionId },
        query: { platform },
        signal,
      }),
    /**
     * Session that routes the app's `http://<process>.opencuria.local`
     * requests to its workspace. Requesting a backend can start its process
     * and resume the workspace.
     */
    gatewaySession: async (
      appId: string,
      signal?: AbortSignal,
    ): Promise<AppGatewaySession> => {
      const session = await api().post("/apps/{app_id}/gateway-session/", {
        path: { app_id: appId },
        signal,
        timeoutMs: GATEWAY_SESSION_TIMEOUT_MS,
      });
      return {
        url: `${origin}${session.path}`,
        token: session.token,
        expires_at: session.expires_at,
        domain: session.domain,
      };
    },
    /**
     * Authenticated request for a version file (bundle, asset or icon) with
     * the current session, for native downloaders. Fetch the manifest first so
     * an expired access token is refreshed.
     */
    fileRequest: (
      appId: string,
      versionId: string,
      sha256: string,
    ): AppFileRequest => {
      const context = api().getContext();
      const headers: Record<string, string> = {};
      if (context.accessToken)
        headers.Authorization = `Bearer ${context.accessToken}`;
      if (context.organizationId)
        headers["X-Organization-Id"] = context.organizationId;
      return {
        url: `${context.baseUrl}${versionPath(appId, versionId, `files/${encodeURIComponent(sha256)}/`)}`,
        headers,
      };
    },
  };
}
