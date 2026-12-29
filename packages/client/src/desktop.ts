import type {
  DesktopStatus,
  DesktopViewerIntent,
  DesktopViewerTransport,
} from "@opencuria/chat-core/desktopViewer";
import type { components } from "@opencuria/chat-core/generated/openapi";
import type { ApiClient } from "./api";

/** The viewer lease after a renewal. */
export type DesktopRenewal = components["schemas"]["DesktopRenewOut"];

/** Whether a user, and this viewer, controls the desktop input. */
export type DesktopControl = components["schemas"]["DesktopControlOut"];

const DESKTOP = "/workspaces/{workspace_id}/desktop/" as const;

function at(workspaceId: string) {
  return { workspace_id: workspaceId };
}

/**
 * KasmVNC desktop of one workspace (same contract as the webapp). `start`,
 * `stop`, `renew` and `status` carry this client's viewer intent and
 * implement the `DesktopViewerTransport` of `@opencuria/chat-core/desktopViewer`.
 */
export function createDesktopApi(api: () => ApiClient) {
  return {
    /** Dispatch the desktop start for this viewer intent (202 acknowledgement). */
    start: (
      workspaceId: string,
      intent: DesktopViewerIntent,
      signal?: AbortSignal,
    ) => api().post(DESKTOP, { path: at(workspaceId), body: intent, signal }),
    /** Release this viewer intent; the desktop stops once nobody holds it. */
    stop: (
      workspaceId: string,
      intent: DesktopViewerIntent,
      signal?: AbortSignal,
    ) =>
      api().post(`${DESKTOP}stop/`, {
        path: at(workspaceId),
        body: intent,
        signal,
      }),
    renew: (
      workspaceId: string,
      intent: DesktopViewerIntent,
      signal?: AbortSignal,
    ) =>
      api().post(`${DESKTOP}renew/`, {
        path: at(workspaceId),
        body: intent,
        signal,
      }),
    /** Desktop state; lease fields describe `viewerClientId`'s own intent. */
    status: (
      workspaceId: string,
      viewerClientId?: string,
      signal?: AbortSignal,
    ): Promise<DesktopStatus> =>
      api().get(`${DESKTOP}status/`, {
        path: at(workspaceId),
        query: viewerClientId ? { viewer_client_id: viewerClientId } : {},
        signal,
      }),
    /** Single-use ticket for the viewer URL; access tokens never enter URLs. */
    ticket: (workspaceId: string, signal?: AbortSignal) =>
      api().post(`${DESKTOP}ticket/`, { path: at(workspaceId), signal }),
    /**
     * Take the desktop input for this viewer; agents' desktop and browser
     * actions wait (never stop) until `releaseControl` or the viewer closes.
     */
    takeControl: (
      workspaceId: string,
      viewerClientId: string,
      signal?: AbortSignal,
    ): Promise<DesktopControl> =>
      api().post(`${DESKTOP}take-control/`, {
        path: at(workspaceId),
        body: { viewer_client_id: viewerClientId },
        signal,
      }),
    /** Give the desktop input back to agents. */
    releaseControl: (
      workspaceId: string,
      viewerClientId: string,
      signal?: AbortSignal,
    ): Promise<DesktopControl> =>
      api().post(`${DESKTOP}release-control/`, {
        path: at(workspaceId),
        body: { viewer_client_id: viewerClientId },
        signal,
      }),
    readClipboard: (workspaceId: string, signal?: AbortSignal) =>
      api().post(`${DESKTOP}clipboard/read/`, {
        path: at(workspaceId),
        signal,
      }),
    writeClipboard: (workspaceId: string, text: string, signal?: AbortSignal) =>
      api().post(`${DESKTOP}clipboard/write/`, {
        path: at(workspaceId),
        body: { text },
        signal,
      }),
  };
}

export type DesktopApi = ReturnType<typeof createDesktopApi>;

/** Adapt the REST group to the shared viewer coordinator's port. */
export function desktopViewerTransport(
  desktop: () => Pick<DesktopApi, "start" | "stop" | "renew" | "status">,
): DesktopViewerTransport {
  return {
    start: (workspaceId, intent, signal) =>
      desktop().start(workspaceId, intent, signal),
    stop: (workspaceId, intent) => desktop().stop(workspaceId, intent),
    renew: (workspaceId, intent, signal) =>
      desktop().renew(workspaceId, intent, signal),
    status: (workspaceId, viewerClientId, signal) =>
      desktop().status(workspaceId, viewerClientId, signal),
  };
}
