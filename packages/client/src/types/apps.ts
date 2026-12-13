/** Apps published by agents and their gateway sessions. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** An Expo app published to the signed-in user, with its newest version. */
export type PublishedApp = Schemas["AppOut"];

/** Everything a device downloads to install one version on one platform. */
export type AppManifest = Schemas["AppManifestOut"];

/** URL and headers for downloading an app file with a native downloader. */
export interface AppFileRequest {
  url: string;
  headers: Record<string, string>;
}

/**
 * Lets a running app reach processes of its workspace. Requests it sends to
 * `http://<process>.<domain>[:port]/<path>` go to
 * `<url>/<process>/<port or 80>/<path>` with `token` in the
 * `X-OpenCuria-App-Session` header.
 */
export interface AppGatewaySession {
  /** Absolute gateway URL of the app on the server. */
  url: string;
  token: string;
  expires_at: string;
  /** Domain whose subdomains name processes: `opencuria.local`. */
  domain: string;
}
