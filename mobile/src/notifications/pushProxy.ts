import { isRecord } from "@opencuria/chat-core/records";
import type { FetchLike } from "@opencuria/client/api";
import {
  postPushRegistration,
  type PushProxyReply,
} from "@opencuria/client/pushProxy";
import type { PushCapabilities } from "@opencuria/client/types/account";

/** What the push proxy needs to seal a native token for one server. */
export interface ProxyRegistration {
  platform: "ios" | "android";
  app_id: string;
  environment: "sandbox" | "production";
  kind: "alert" | "activity";
  token: string;
  server_key: string;
}

/**
 * The push proxy built into this app. It holds the app's APNs/FCM credentials,
 * so a server can only reach this app through the same proxy; it only ever
 * relays ciphertext the app decrypts on the device.
 */
export interface PushProxy {
  readonly url: string;
  /** Exchange a native token for an opaque handle bound to one server key. */
  register(input: ProxyRegistration): Promise<string>;
}

export type PushAvailability = "available" | "off" | "mismatch";

export const PUSH_OFF = "This server has turned off mobile notifications.";

/**
 * Origin of a proxy URL, or "" if it is not a valid http(s) URL.
 * @internal Exported for its tests.
 */
export function proxyOrigin(url: string | null | undefined): string {
  if (!url) return "";
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return "";
    return `${parsed.protocol}//${parsed.host}`.toLowerCase();
  } catch {
    return "";
  }
}

function host(url: string | null | undefined): string {
  return (
    proxyOrigin(url).replace(/^https?:\/\//, "") || "an unknown push service"
  );
}

export function pushAvailability(
  capabilities: PushCapabilities,
  appProxyUrl: string,
): PushAvailability {
  if (!capabilities.proxy_url || !capabilities.server_key) return "off";
  const server = proxyOrigin(capabilities.proxy_url);
  return server && server === proxyOrigin(appProxyUrl)
    ? "available"
    : "mismatch";
}

/** Why notifications cannot be turned on, or null when they can. */
export function availabilityMessage(
  availability: PushAvailability | null,
  capabilities: PushCapabilities | null,
  appProxyUrl: string,
): string | null {
  if (availability === "off") return PUSH_OFF;
  if (availability === "mismatch")
    return `This server sends notifications through ${host(capabilities?.proxy_url)}, but this app uses ${host(appProxyUrl)}.`;
  return null;
}

const HANDLE = /^[A-Za-z0-9_-]{1,8192}$/;

/** The handle of a successful registration, or why the proxy refused it. */
function registeredHandle(reply: PushProxyReply, url: string): string {
  const body = isRecord(reply.body) ? reply.body : {};
  const handle = body["handle"];
  if (reply.status === 201 && typeof handle === "string" && HANDLE.test(handle))
    return handle;
  if (body["error"] === "unsupported_app")
    throw new Error(
      `The push service at ${host(url)} does not support this app build.`,
    );
  if (reply.status === 429)
    throw new Error("The push service is busy. Try again in a minute.");
  throw new Error(
    `The push service at ${host(url)} could not register this device.`,
  );
}

export function createPushProxy(
  url: string,
  fetchImpl?: FetchLike,
  timeoutMs = 15_000,
): PushProxy {
  return {
    url,
    async register(input) {
      const origin = proxyOrigin(url);
      if (!origin)
        throw new Error("This app build has no valid push service URL.");
      let reply: PushProxyReply;
      try {
        reply = await postPushRegistration({
          origin,
          registration: input,
          timeoutMs,
          fetch: fetchImpl,
        });
      } catch {
        throw new Error(`Could not reach the push service at ${host(url)}.`);
      }
      return registeredHandle(reply, url);
    },
  };
}

/**
 * Handles already sealed for this process, oldest dropped first: the proxy
 * sees each native token once per server key, not on every sync.
 */
export class PushHandles {
  private readonly cache = new Map<string, string>();

  constructor(
    private readonly proxy: PushProxy,
    private readonly limit = 8,
  ) {}

  async get(input: ProxyRegistration): Promise<string> {
    const key = [
      input.platform,
      input.app_id,
      input.environment,
      input.kind,
      input.server_key,
      input.token,
    ].join(" ");
    const cached = this.cache.get(key);
    if (cached) return cached;
    const handle = await this.proxy.register(input);
    this.cache.set(key, handle);
    for (const old of this.cache.keys()) {
      if (this.cache.size <= this.limit) break;
      this.cache.delete(old);
    }
    return handle;
  }

  /** Ask the proxy again next time, e.g. after the server rejected a handle. */
  clear(): void {
    this.cache.clear();
  }
}
