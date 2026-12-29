import { useMemo, useSyncExternalStore } from "react";

import type { ChatControllerSnapshot, ChatSource } from "./chatSnapshot";

/** Reads a part of the source's chat that keeps its identity while it is the `same`. */
function partReader<T>(
  source: ChatSource,
  select: (chat: ChatControllerSnapshot) => T,
  same: (left: T, right: T) => boolean,
): () => T {
  let last: { chat: ChatControllerSnapshot; part: T } | null = null;
  return () => {
    const chat = source.getSnapshot();
    if (last?.chat === chat) return last.part;
    const part = select(chat);
    last = { chat, part: last && same(last.part, part) ? last.part : part };
    return last.part;
  };
}

/**
 * A part of the open chat; the component renders again only when that part
 * changes. A streaming reply publishes a snapshot per token, so what does
 * not show the transcript reads a part without it. Pass a stable `select`
 * and `same`.
 */
export function useChatPart<T>(
  source: ChatSource,
  select: (chat: ChatControllerSnapshot) => T,
  same: (left: T, right: T) => boolean = Object.is,
): T {
  const read = useMemo(
    () => partReader(source, select, same),
    [source, select, same],
  );
  return useSyncExternalStore(source.subscribe, read, read);
}
