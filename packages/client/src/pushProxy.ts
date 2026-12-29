/** Registrations at a push proxy (`push-proxy/`), the relay for mobile pushes. */
import type { FetchLike } from "./connection";

/** The proxy's answer: HTTP status and JSON body (`{}` when it is not JSON). */
export interface PushProxyReply {
  status: number;
  body: unknown;
}

export interface PushProxyRegistrationRequest {
  /** Origin of the proxy, for example `https://push.example.test`. */
  origin: string;
  /** The registration, sent as the JSON body. */
  registration: object;
  /** The request is aborted when the proxy has not answered by then. */
  timeoutMs: number;
  /** Transport; the global fetch at call time when absent. */
  fetch?: FetchLike | undefined;
}

/**
 * Posts a registration to `<origin>/v1/registrations`. Rejects when the proxy
 * cannot be reached or does not answer within the timeout.
 */
export async function postPushRegistration(
  request: PushProxyRegistrationRequest,
): Promise<PushProxyReply> {
  const transport = request.fetch ?? globalThis.fetch;
  const abort = new AbortController();
  const timer = setTimeout(() => {
    abort.abort();
  }, request.timeoutMs);
  let response: Response;
  try {
    response = await transport(`${request.origin}/v1/registrations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request.registration),
      signal: abort.signal,
    });
  } finally {
    clearTimeout(timer);
  }
  const body: unknown = await response.json().catch(() => ({}));
  return { status: response.status, body };
}
