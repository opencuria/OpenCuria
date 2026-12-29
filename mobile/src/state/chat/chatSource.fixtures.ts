import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
  type ChatSource,
} from "./chatSnapshot";

/** A chat the test changes: `publish` replaces fields and tells the listeners. */
export function chatSource(
  initial: Partial<ChatControllerSnapshot> = {},
): ChatSource & { publish: (change: Partial<ChatControllerSnapshot>) => void } {
  const listeners = new Set<() => void>();
  let chat: ChatControllerSnapshot = { ...EMPTY_CHAT, ...initial };
  return {
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getSnapshot: () => chat,
    publish: (change) => {
      chat = { ...chat, ...change };
      for (const listener of [...listeners]) listener();
    },
  };
}
