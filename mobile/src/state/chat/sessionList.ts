/** A workspace's chats as a list response names them. */

import type { HarnessSession } from "@opencuria/chat-core/harness";

/** What happened to the chats while the list was on its way. */
interface ListedSince {
  /** The chats shown before the response. */
  previous: readonly HarnessSession[];
  /** What events told about chats that no list had brought yet. */
  unlisted: ReadonlyMap<string, Partial<HarnessSession>>;
  /** Chats deleted here; an older response may still list them. */
  deleted: ReadonlySet<string>;
  /** Whether the chat changed here since the request. */
  hasChanged: (sessionId: string) => boolean;
}

/** The listed chats and those created here since; what changed since wins. */
export function mergeSessionList(
  incoming: readonly HarnessSession[],
  { previous, unlisted, deleted, hasChanged }: ListedSince,
): HarnessSession[] {
  const shown = new Map(previous.map((session) => [session.id, session]));
  const listed = new Set(incoming.map(({ id }) => id));
  return [
    ...incoming.map((session) =>
      hasChanged(session.id)
        ? {
            ...session,
            ...(shown.get(session.id) ?? unlisted.get(session.id)),
          }
        : session,
    ),
    ...previous.filter(({ id }) => !listed.has(id) && hasChanged(id)),
  ].filter(({ id }) => !deleted.has(id));
}
