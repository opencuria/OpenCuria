/** What a failed request says to the user, the same in every client. */

import { ApiRequestError, isUnanswered, isUnreached } from "./api";

/** The message of `error` for display, or `fallback` when it has none. */
export function errorMessage(
  error: unknown,
  fallback = "Something went wrong. Please try again.",
): string {
  if (isUnreached(error))
    return "The server did not answer. Check your connection and try again.";
  return error instanceof Error && error.message ? error.message : fallback;
}

/**
 * What a list or chat says after loading it failed; null keeps what is `shown`
 * without a word. A server that is away for a moment is no news: everything is
 * loaded again once it is back, and a longer absence shows as offline.
 */
export function loadFailure(
  error: unknown,
  fallback: string,
  shown: boolean,
): string | null {
  return shown && isUnanswered(error) ? null : errorMessage(error, fallback);
}

/** What a message that did not get through says; its text is offered again. */
export function deliveryError(error: unknown): string {
  const silent =
    isUnreached(error) ||
    (error instanceof ApiRequestError && error.code === "timeout");
  return silent
    ? "The server did not answer. Your text is kept; try again."
    : errorMessage(error, "Your message could not be sent. Please try again.");
}
