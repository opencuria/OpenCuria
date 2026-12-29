/** Requests that got no answer because their connection failed. */

export type FetchLike = typeof fetch;

/** The connection was cut or never came about. */
export class ConnectionError extends Error {
  /** As a file transfer names it. */
  readonly code = "network";

  constructor(cause?: unknown) {
    super("The server did not answer. Check your connection and try again.", {
      cause,
    });
    this.name = "ConnectionError";
  }
}

/** The reason the caller aborted with; an AbortError when it gave none. */
export function abortReason(signal: AbortSignal): Error {
  const reason: unknown = signal.reason;
  if (reason instanceof Error) return reason;
  const error = new Error("The operation was aborted.");
  error.name = "AbortError";
  return error;
}

/**
 * `fetch` whose failure says what happened. Runtimes disagree: browsers throw
 * a `TypeError`, Expo an `Error` of its own, even for an aborted request.
 */
export async function connect(
  fetchImpl: FetchLike,
  input: string,
  init: RequestInit,
): Promise<Response> {
  try {
    return await fetchImpl(input, init);
  } catch (error) {
    if (init.signal?.aborted) throw abortReason(init.signal);
    throw new ConnectionError(error);
  }
}
