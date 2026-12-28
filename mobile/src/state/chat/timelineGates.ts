/** Pending permission and question requests as a timeline response lists them. */

import type {
  HarnessPermissionRequest,
  HarnessQuestionRequest,
} from "@opencuria/chat-core/harness";
import { nonEmpty } from "@opencuria/chat-core/text";

/** A request that waits for the user. */
export type Gate = HarnessPermissionRequest | HarnessQuestionRequest;

/** What a timeline response is authoritative for. */
export interface GateScope {
  /** The response's session and the subtasks below it. */
  sessions: ReadonlySet<string>;
  /** Gates known when the request began. */
  knownGates: ReadonlySet<string>;
  /** Gates that are settled for good, however old the response is. */
  settledGates: ReadonlySet<string>;
  /** Agent of a session, for gates that do not name theirs. */
  agentOf: (sessionId: string) => string | undefined;
}

/**
 * Replaces the pending gates of `scope` that were known when the request began
 * with those of a timeline response, which is authoritative for exactly them.
 */
export function syncTimelineGates<T extends Gate>(
  gates: Map<string, T>,
  incoming: readonly T[],
  scope: GateScope,
): void {
  const listed = incoming.filter(
    ({ session_id: sessionId, request_id: id }) =>
      scope.sessions.has(sessionId) &&
      !scope.settledGates.has(id) &&
      (gates.has(id) || !scope.knownGates.has(id)),
  );
  for (const [id, request] of gates) {
    if (scope.sessions.has(request.session_id) && scope.knownGates.has(id))
      gates.delete(id);
  }
  for (const request of listed) {
    gates.set(request.request_id, {
      ...request,
      agent_name:
        nonEmpty(request.agent_name) ?? scope.agentOf(request.session_id),
      status: "pending",
    });
  }
}
