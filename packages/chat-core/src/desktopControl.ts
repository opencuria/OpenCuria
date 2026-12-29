/** Agents asking the user to take the workspace desktop over. */

import type { HarnessPart } from "./harness";

/** A `desktop` tool call with `request_user_control`. */
export interface DesktopControlRequest {
  /** What the agent asks the user to do, e.g. "Solve the captcha". */
  reason: string;
  /** The agent still waits for the user to take over and give control back. */
  waiting: boolean;
}

/**
 * The request a desktop tool part makes, read from the server's bounded
 * `display.desktop_control` projection; null for any other part.
 */
export function desktopControlRequest(
  part: HarnessPart,
): DesktopControlRequest | null {
  if (part.type !== "tool") return null;
  const request = part.display?.["desktop_control"];
  if (!request || typeof request !== "object" || Array.isArray(request))
    return null;
  const reason = (request as Readonly<Record<string, unknown>>)["reason"];
  return {
    reason: typeof reason === "string" ? reason : "",
    waiting: part.state === "pending" || part.state === "running",
  };
}
